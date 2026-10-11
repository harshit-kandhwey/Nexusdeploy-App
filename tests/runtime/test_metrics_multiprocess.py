import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src import create_app
from src.config import parse_metrics_port

REPO_ROOT = Path(__file__).resolve().parents[2]
CONF = REPO_ROOT / "gunicorn.conf.py"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("METRICS_PORT", raising=False)
    # An unset ENV is production, where gunicorn.conf.py requires METRICS_BIND (see test_metrics_bind_required.py);
    # these tests are about the port, so they run as development.
    monkeypatch.setenv("ENV", "development")
    # setenv-then-delenv: gunicorn.conf.py defaults the variable at import, and
    # monkeypatch must remove it again at teardown so it cannot leak.
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", "unused")
    monkeypatch.delenv("PROMETHEUS_MULTIPROC_DIR")


def _run(code, multiproc_dir):
    """Run Python in a fresh process: prometheus_client fixes its storage at first import."""
    env = {**os.environ, "PROMETHEUS_MULTIPROC_DIR": str(multiproc_dir), "ENV": "testing"}
    env.pop("TEST_DATABASE_URL", None)
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


HIT_LIVE = """
from src import create_app
client = create_app("testing").test_client()
for _ in range({n}):
    assert client.get("/live").status_code == 200
"""

SCRAPE = """
from src import create_app
client = create_app("testing").test_client()
client.get("/live")
print(client.get("/metrics").get_data(as_text=True))
"""


def _live_count(text):
    match = re.search(r'app_requests_total\{endpoint="live",method="GET",status="200"\} ([0-9.]+)', text)
    return float(match.group(1)) if match else 0.0


def test_a_scrape_aggregates_counters_from_every_process(tmp_path):
    """The bug: under gunicorn each worker kept its own counters, so a scrape saw one worker's share."""
    _run(HIT_LIVE.format(n=3), tmp_path)  # worker 1
    _run(HIT_LIVE.format(n=4), tmp_path)  # worker 2

    scraped = _run(SCRAPE, tmp_path)  # the scraping process adds 1 more

    assert _live_count(scraped) == 3 + 4 + 1


def test_without_multiprocess_mode_a_process_sees_only_itself(tmp_path):
    """Control for the test above: the default mode really is per-process."""
    env = {k: v for k, v in os.environ.items() if k != "PROMETHEUS_MULTIPROC_DIR"}
    env.update(ENV="testing")
    env.pop("TEST_DATABASE_URL", None)
    subprocess.run([sys.executable, "-c", HIT_LIVE.format(n=3)], cwd=REPO_ROOT, env=env, check=True, timeout=60)
    result = subprocess.run(
        [sys.executable, "-c", SCRAPE], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=60
    )

    assert _live_count(result.stdout) == 1


# ── exposure ─────────────────────────────────────────────────────────────────


def test_metrics_is_on_the_public_port_by_default(client):
    assert client.get("/metrics").status_code == 200


def test_metrics_is_hidden_from_the_public_port_when_an_internal_port_is_set(monkeypatch):
    monkeypatch.setenv("METRICS_PORT", "9100")
    client = create_app("testing").test_client()

    assert client.get("/metrics").status_code == 404
    assert client.get("/live").status_code == 200


@pytest.mark.parametrize("raw,expected", [(None, None), ("", None), ("  ", None), ("9100", 9100), (" 65535 ", 65535)])
def test_parse_metrics_port(raw, expected):
    assert parse_metrics_port(raw) == expected


@pytest.mark.parametrize("raw", ["abc", "5000", "80", "1023", "65536", "-1", "9100.5"])
def test_invalid_metrics_port_fails_startup(monkeypatch, raw):
    monkeypatch.setenv("METRICS_PORT", raw)

    with pytest.raises(RuntimeError, match="METRICS_PORT"):
        create_app("testing")


# ── gunicorn.conf.py hooks ───────────────────────────────────────────────────


def _load_conf():
    spec = importlib.util.spec_from_file_location("gunicorn_conf_metrics_under_test", CONF)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_conf_defaults_the_multiprocess_directory():
    _load_conf()

    assert os.environ["PROMETHEUS_MULTIPROC_DIR"].endswith("nexusdeploy-prometheus")


def test_conf_keeps_a_configured_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))

    _load_conf()

    assert os.environ["PROMETHEUS_MULTIPROC_DIR"] == str(tmp_path)


def test_master_start_clears_stale_metric_files(monkeypatch, tmp_path):
    (tmp_path / "counter_123.db").write_text("stale")
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))

    _load_conf().on_starting(server=None)

    assert list(tmp_path.iterdir()) == []


def test_master_start_removes_only_the_files_the_metrics_library_writes(monkeypatch, tmp_path, capsys):
    metric_files = ["counter_1.db", "histogram_22.db", "summary_3.db", "gauge_livesum_4.db", "gauge_all_5.db"]
    others = ["notes.txt", "app.db", "counter.db", "counter_x.db", "counter_1.db.bak", "gauge_1.db"]
    for name in metric_files + others:
        (tmp_path / name).write_text("x")
    (tmp_path / "subdir").mkdir()
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))

    _load_conf().on_starting(server=None)

    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(others + ["subdir"])
    warning = capsys.readouterr().err
    assert "not metric files" in warning and "notes.txt" in warning and "dedicated directory" in warning


def test_master_start_is_quiet_when_the_directory_holds_only_metric_files(monkeypatch, tmp_path, capsys):
    (tmp_path / "counter_9.db").write_text("x")
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))

    _load_conf().on_starting(server=None)

    assert capsys.readouterr().err == ""


def test_master_start_creates_a_missing_directory(monkeypatch, tmp_path):
    target = tmp_path / "does" / "not" / "exist"
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(target))

    _load_conf().on_starting(server=None)

    assert target.is_dir()


def test_a_dead_worker_is_marked_dead(monkeypatch, tmp_path):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    worker = MagicMock(pid=4242)

    with patch("prometheus_client.multiprocess.mark_process_dead") as mark:
        _load_conf().child_exit(server=None, worker=worker)

    mark.assert_called_once_with(4242)


def test_conf_serves_metrics_on_the_internal_port_from_the_master(monkeypatch, tmp_path):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    monkeypatch.setenv("METRICS_PORT", "9100")

    with patch("prometheus_client.start_http_server") as start:
        _load_conf().when_ready(server=None)

    assert start.call_args.args == (9100,)
    assert start.call_args.kwargs["addr"] == "0.0.0.0"  # the default: the scraper uses the pod network


def test_conf_serves_nothing_extra_without_an_internal_port(monkeypatch, tmp_path):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))

    with patch("prometheus_client.start_http_server") as start:
        _load_conf().when_ready(server=None)

    start.assert_not_called()


@pytest.mark.parametrize("raw", ["abc", "5000", "80"])
def test_conf_rejects_an_invalid_internal_port(monkeypatch, tmp_path, raw):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    monkeypatch.setenv("METRICS_PORT", raw)

    with pytest.raises(RuntimeError, match="METRICS_PORT"):
        _load_conf()


@pytest.mark.parametrize("address", ["127.0.0.1", "10.1.2.3", "::1"])
def test_conf_binds_the_internal_port_to_the_configured_address(monkeypatch, tmp_path, address):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    monkeypatch.setenv("METRICS_PORT", "9100")
    monkeypatch.setenv("METRICS_BIND", address)

    with patch("prometheus_client.start_http_server") as start:
        _load_conf().when_ready(server=None)

    assert start.call_args.kwargs["addr"] == address


@pytest.mark.parametrize("raw", ["localhost", "10.1.2", "not-an-address", "0.0.0.0/0"])
def test_conf_rejects_an_address_that_is_not_an_ip(monkeypatch, tmp_path, raw):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    monkeypatch.setenv("METRICS_PORT", "9100")
    monkeypatch.setenv("METRICS_BIND", raw)

    with pytest.raises(RuntimeError, match="METRICS_BIND must be an IP address"):
        _load_conf()


def test_conf_reports_a_bad_port_and_a_bad_address_together(monkeypatch, tmp_path):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    monkeypatch.setenv("METRICS_PORT", "80")
    monkeypatch.setenv("METRICS_BIND", "nope")

    with pytest.raises(RuntimeError) as raised:
        _load_conf()

    assert "METRICS_PORT" in str(raised.value) and "METRICS_BIND" in str(raised.value)
