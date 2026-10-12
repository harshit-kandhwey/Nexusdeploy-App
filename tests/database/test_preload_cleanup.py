"""The counts a list route attaches are never left on an object, and the zero counts are not shared."""

from unittest.mock import patch

import pytest

from src.models import preload
from src.models.task import Task


def _task(task_id):
    return Task(id=task_id, title="t", project_id=1, creator_id=1)


def test_a_serialisation_that_raises_leaves_no_attached_counts(app):
    tasks = [_task(1), _task(2), _task(3)]
    fake = {
        t.id: {"subtask_count": 9, "comment_count": 9, "attachment_count": 9, "watcher_count": 9, "total_minutes": 9}
        for t in tasks
    }
    calls = []

    def to_dict(self, **options):
        calls.append(self.id)
        if len(calls) == 2:
            raise RuntimeError("boom")
        return {"id": self.id}

    with (
        app.app_context(),
        patch.object(preload, "task_counts", return_value=fake),
        patch.object(Task, "to_dict", to_dict),
    ):
        with pytest.raises(RuntimeError):
            preload.tasks_to_dicts(tasks)
    assert [t for t in tasks if "_counts" in t.__dict__] == []


def test_the_zero_counts_of_an_unsaved_object_are_a_copy():
    first = preload.counts_of_task(Task())
    first["comment_count"] = 99
    assert preload.counts_of_task(Task())["comment_count"] == 0
