from ..utils.validation import DESCRIPTION_MAX, TASK_PRIORITIES, TASK_STATUSES, TITLE_MAX
from . import BodySchema
from .fields import Choice, DateTime, Integer, Labels, Text


class TaskCreate(BodySchema):
    title = Text(TITLE_MAX, required=True)
    project_id = Integer(required=True)
    description = Text(DESCRIPTION_MAX, non_empty=False, allow_null=True, strip=False, load_default="")
    priority = Choice(TASK_PRIORITIES, load_default="medium")
    status = Choice(TASK_STATUSES, load_default="todo")
    assignee_id = Integer(allow_null=True)
    due_date = DateTime(allow_null=True)
    labels = Labels(load_default=list)
    parent_task_id = Integer(allow_null=True)


class TaskUpdate(BodySchema):
    """Load with partial=True: only the fields the body contains are validated and returned."""

    title = Text(TITLE_MAX)
    description = Text(DESCRIPTION_MAX, non_empty=False, allow_null=True, strip=False)
    priority = Choice(TASK_PRIORITIES)
    status = Choice(TASK_STATUSES)
    assignee_id = Integer(allow_null=True)
    due_date = DateTime(allow_null=True)
    labels = Labels()
    parent_task_id = Integer(allow_null=True)
