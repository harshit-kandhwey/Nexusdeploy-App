# 0009: A task can only be assigned to a member of its project's team

## Context

`POST /tasks` and `PUT /tasks/<id>` accepted any valid `assignee_id`, including a user from a different team or with no team at all. Given 0007 and 0008, such a user could then be assigned a task they could not necessarily see or act on.

## Decision

Refuse with a 400. An assignee must belong to the same team as the task's project; a user from another team, or with no team, is rejected — for admins too, since the rule is about the assignee's relationship to the project, not the caller's role. The check applies only when `assignee_id` is being set: a task that already has an outside assignee (from before this rule) can still be edited without being forced to reassign, and `assignee_id: null` always unassigns.

## Consequences

- Contract change: assignment requests that previously succeeded across teams now get a 400 with `"assignee_id must belong to the project's team"`.
- Existing rows with a cross-team assignee are left as-is; the rule is enforced only going forward, on writes that set the field.
