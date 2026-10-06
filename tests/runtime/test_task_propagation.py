import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from celery.signals import before_task_publish, task_postrun, task_prerun

from src import create_app
from src.runtime.request_id import current_request_id

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def app():
    return create_app("testing")


def _record_request_id():
    factory = logging.getLogRecordFactory()
    return factory("probe", logging.INFO, __file__, 1, "message", (), None).request_id


class FakeTask:
    """Stands in for a running Celery task: a signal's sender must be hashable, so not a SimpleNamespace."""

    def __init__(self, request_id):
        self.request = type("Request", (), {"request_id": request_id})()


def _run_task(request_id, task_id="t-1"):
    task = FakeTask(request_id)
    task_prerun.send(sender=task, task_id=task_id, task=task)
    return task, task_id


def test_a_task_published_in_a_request_carries_its_id(app):
    headers = {}
    with app.test_request_context("/", headers={"X-Request-ID": "req-abc"}):
        app.preprocess_request()  # runs the before_request hook that assigns the ID, as a real request does
        before_task_publish.send(sender="tasks.example", headers=headers)

    assert headers["request_id"] == "req-abc"


def test_a_task_published_outside_a_request_carries_none(app):
    headers = {}
    before_task_publish.send(sender="tasks.example", headers=headers)

    assert "request_id" not in headers


def test_a_running_task_has_the_id_of_the_request_that_queued_it(app):
    assert current_request_id() is None
    task, task_id = _run_task("req-abc")

    assert current_request_id() == "req-abc"
    assert _record_request_id() == "req-abc"  # so its log lines carry it

    task_postrun.send(sender=task, task_id=task_id, task=task)
    assert current_request_id() is None


def test_a_task_published_by_a_task_passes_the_id_on(app):
    """A retry is published from inside the task; without this it would lose the ID."""
    task, task_id = _run_task("req-abc")
    headers = {}
    before_task_publish.send(sender="tasks.example", headers=headers)
    task_postrun.send(sender=task, task_id=task_id, task=task)

    assert headers["request_id"] == "req-abc"


@pytest.mark.parametrize("supplied", [None, "", "line\nbreak", "abc\n", "x" * 65, "has space", 123])
def test_an_id_that_could_forge_a_log_field_is_not_adopted(app, supplied):
    task, task_id = _run_task(supplied)

    assert current_request_id() is None
    task_postrun.send(sender=task, task_id=task_id, task=task)


# ── end to end: a real worker, a real broker, real tracing ───────────────────

END_TO_END = r"""
import json, logging, sys, uuid
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

exporter = InMemorySpanExporter()
provider = TracerProvider()
provider.add_span_processor(SimpleSpanProcessor(exporter))
trace.set_tracer_provider(provider)

from celery.contrib.testing.worker import start_worker
from src import create_app
from src.config import Config
from src.extensions import celery
from src.runtime import otel
from src.runtime.logs import current_trace_id
from src.runtime.request_id import current_request_id

queue = "e2e-" + uuid.uuid4().hex[:8]
Config.CELERY_BROKER_URL = Config.CELERY_RESULT_BACKEND = "redis://localhost:6379/15"
Config.CELERY_TASK_QUEUE = queue
app = create_app("testing")
otel._enabled = True
otel.instrument(app)  # the production path: Flask, SQLAlchemy, Redis and Celery instrumentors

@celery.task(name="tasks.e2e_probe")
def probe():
    # What a log line written here would carry: the record factory adds request_id, the formatter adds trace_id.
    record = logging.getLogRecordFactory()("e2e", logging.WARNING, "e2e.py", 1, "inside the task", (), None)
    return {"request_id": record.request_id, "current": current_request_id(), "trace_id": current_trace_id()}


app.add_url_rule("/e2e", "e2e", lambda: probe.delay().id)

with start_worker(celery, queues=[queue], pool="solo", perform_ping_check=False, loglevel="ERROR"):
    response = app.test_client().get("/e2e", headers={"X-Request-ID": "req-e2e"})
    result = celery.AsyncResult(response.get_data(as_text=True)).get(timeout=30)

finished = exporter.get_finished_spans()
by_name = {s.name: s for s in finished}


def find(prefix):
    return next(s for name, s in by_name.items() if name.startswith(prefix))


server, publish, run = find("GET /e2e"), find("apply_async/tasks.e2e_probe"), find("run/tasks.e2e_probe")
print(json.dumps({
    "task": result,
    "server_trace_id": format(server.context.trace_id, "032x"),
    "same_trace": len({server.context.trace_id, publish.context.trace_id, run.context.trace_id}) == 1,
    "publish_under_server": publish.parent.span_id == server.context.span_id,
    "run_under_publish": run.parent.span_id == publish.context.span_id,
}))
"""


@pytest.fixture(scope="module")
def end_to_end():
    result = subprocess.run(
        [sys.executable, "-c", END_TO_END],
        cwd=REPO_ROOT,
        env={**os.environ, "ENV": "testing"},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-3000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_the_task_runs_with_the_request_id_of_the_request_that_queued_it(end_to_end):
    assert end_to_end["task"]["current"] == "req-e2e"
    assert end_to_end["task"]["request_id"] == "req-e2e"  # what its log lines carry


def test_the_request_and_the_task_are_one_trace(end_to_end):
    assert end_to_end["same_trace"] is True
    assert end_to_end["publish_under_server"] is True
    assert end_to_end["run_under_publish"] is True


def test_the_task_log_line_carries_the_trace_id_of_the_request(end_to_end):
    assert end_to_end["task"]["trace_id"] == end_to_end["server_trace_id"]
