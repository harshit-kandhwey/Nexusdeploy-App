import importlib.util
import os
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from prometheus_client import generate_latest
from redis import Redis

from src import create_app
from src.config import Config, TestingConfig
from src.extensions import record_dead_letter
from src.runtime import queue_metrics
from src.runtime.queue_metrics import QueueDepthCollector, collector_from_env, queue_list_keys

REPO_ROOT = Path(__file__).resolve().parents[2]
BROKER = TestingConfig.REDIS_URL  # where the app writes: this test worker's database (conftest)


@pytest.fixture
def queue():
    """A queue name no other test uses, and its lists removed afterwards."""
    name = f"qm-{uuid.uuid4().hex[:8]}"
    yield name
    client = Redis.from_url(BROKER)
    client.delete(*queue_list_keys(name), queue_metrics.dead_letter_key(name))


def _samples(collector):
    return {(m.name, s.labels["queue"]): s.value for m in collector.collect() for s in m.samples}


def test_it_counts_the_base_list_and_every_priority_list(queue):
    client = Redis.from_url(BROKER)
    keys = queue_list_keys(queue)
    client.rpush(keys[0], "a", "b", "c")
    client.rpush(keys[1], "d", "e")

    assert _samples(QueueDepthCollector(BROKER, queue))[("celery_queue_length", queue)] == 5


def test_it_counts_no_other_queue(queue):
    client = Redis.from_url(BROKER)
    other = f"{queue}-other"
    client.rpush(other, "x", "y")
    try:
        assert _samples(QueueDepthCollector(BROKER, queue))[("celery_queue_length", queue)] == 0
    finally:
        client.delete(other)


def test_it_reports_the_dead_letter_list(queue):
    Redis.from_url(BROKER).rpush(queue_metrics.dead_letter_key(queue), "1", "2", "3", "4")

    assert _samples(QueueDepthCollector(BROKER, queue))[("celery_dead_letter_length", queue)] == 4


def test_an_answering_broker_reports_up(queue):
    assert _samples(QueueDepthCollector(BROKER, queue))[("celery_queue_metrics_up", queue)] == 1


def test_an_unreachable_broker_is_not_reported_as_an_empty_queue(queue):
    """The bug it guards: a length of 0 during an outage would tell an autoscaler to scale down."""
    samples = _samples(QueueDepthCollector("redis://localhost:1/0", queue))

    assert samples == {("celery_queue_metrics_up", queue): 0}


def test_a_task_the_app_dead_letters_shows_up_in_the_gauge(monkeypatch, queue):
    """Through the real writer: the app records a failed task, and the gauge for that queue counts it."""
    monkeypatch.setattr(Config, "CELERY_TASK_QUEUE", queue)
    app = create_app("testing")

    with app.app_context():
        record_dead_letter("tasks.example", "id-1", [], {}, RuntimeError("boom"))

    assert _samples(QueueDepthCollector(BROKER, queue))[("celery_dead_letter_length", queue)] == 1


def test_the_defaults_are_the_configs_defaults(monkeypatch):
    monkeypatch.delenv("CELERY_BROKER_URL", raising=False)
    monkeypatch.delenv("CELERY_TASK_QUEUE", raising=False)
    collector = collector_from_env({})

    assert (collector._broker_url, collector._queue) == (queue_metrics.DEFAULT_BROKER_URL, queue_metrics.DEFAULT_QUEUE)
    assert queue_metrics.DEFAULT_BROKER_URL == "redis://localhost:6379/0"
    assert queue_metrics.DEFAULT_QUEUE == "celery"
    assert (Config.CELERY_BROKER_URL, Config.CELERY_TASK_QUEUE) == (
        queue_metrics.DEFAULT_BROKER_URL,
        queue_metrics.DEFAULT_QUEUE,
    )


# ── the api's /metrics ───────────────────────────────────────────────────────


def test_metrics_carries_the_queue_gauges(monkeypatch, queue):
    monkeypatch.setattr(Config, "CELERY_BROKER_URL", BROKER)
    monkeypatch.setattr(Config, "CELERY_TASK_QUEUE", queue)
    Redis.from_url(BROKER).rpush(queue, "a", "b")
    client = create_app("testing").test_client()

    body = client.get("/metrics").get_data(as_text=True)

    assert f'celery_queue_length{{queue="{queue}"}} 2.0' in body
    assert f'celery_dead_letter_length{{queue="{queue}"}} 0.0' in body
    assert "app_requests_total" in body  # the process's own metrics are still there


def test_the_queue_gauges_are_current_on_every_scrape(monkeypatch, queue):
    monkeypatch.setattr(Config, "CELERY_BROKER_URL", BROKER)
    monkeypatch.setattr(Config, "CELERY_TASK_QUEUE", queue)
    client = create_app("testing").test_client()
    assert f'celery_queue_length{{queue="{queue}"}} 0.0' in client.get("/metrics").get_data(as_text=True)

    Redis.from_url(BROKER).rpush(queue, "a")

    assert f'celery_queue_length{{queue="{queue}"}} 1.0' in client.get("/metrics").get_data(as_text=True)


# ── the gunicorn master's internal port ──────────────────────────────────────


def _load_conf():
    spec = importlib.util.spec_from_file_location("gunicorn_conf_queue_under_test", REPO_ROOT / "gunicorn.conf.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _master_scrape(monkeypatch, tmp_path):
    """What the master serves on METRICS_PORT, without opening a port."""
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    monkeypatch.setenv("METRICS_PORT", "9100")
    monkeypatch.setenv("METRICS_BIND", "127.0.0.1")
    with patch("prometheus_client.start_http_server") as start:
        _load_conf().when_ready(server=None)
    return generate_latest(start.call_args.kwargs["registry"]).decode()


def test_the_master_serves_the_queue_gauges_on_the_internal_port(monkeypatch, tmp_path, queue):
    monkeypatch.setenv("CELERY_BROKER_URL", BROKER)
    monkeypatch.setenv("CELERY_TASK_QUEUE", queue)
    Redis.from_url(BROKER).rpush(queue, "a", "b", "c")

    assert f'celery_queue_length{{queue="{queue}"}} 3.0' in _master_scrape(monkeypatch, tmp_path)


def test_the_master_reads_a_broker_url_given_as_a_file_without_putting_it_in_its_environment(
    monkeypatch, tmp_path, queue
):
    url_file = tmp_path / "broker-url"
    url_file.write_text(BROKER + "\n")
    monkeypatch.delenv("CELERY_BROKER_URL", raising=False)
    monkeypatch.setenv("CELERY_BROKER_URL_FILE", str(url_file))
    monkeypatch.setenv("CELERY_TASK_QUEUE", queue)
    Redis.from_url(BROKER).rpush(queue, "a")

    scraped = _master_scrape(monkeypatch, tmp_path)

    assert f'celery_queue_length{{queue="{queue}"}} 1.0' in scraped
    assert "CELERY_BROKER_URL" not in os.environ


def test_the_master_does_not_import_the_app_package(monkeypatch, tmp_path):
    """Importing src loads the whole app; the master must serve metrics without doing that before it forks."""
    import subprocess
    import sys

    code = (
        "import importlib.util, sys, os\n"
        f"spec = importlib.util.spec_from_file_location('conf', r'{REPO_ROOT / 'gunicorn.conf.py'}')\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        "m._queue_collector()\n"
        "print('src' in sys.modules, 'src.app' in sys.modules)\n"
    )
    env = {**os.environ, "PROMETHEUS_MULTIPROC_DIR": str(tmp_path)}
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False False"
