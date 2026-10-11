# 0007: Access is scoped to the caller's team

## Context

The route-discovery access-control matrix (D18) flagged three areas with no declared policy. Every authenticated user could list and read every user (`GET /users`, `GET /users/<id>`) and every team (`GET /teams`, `GET /teams/<id>`), and `POST /tasks` and `PUT /tasks/<id>` accepted any valid `assignee_id`, including a user from another team or with no team, who could then be assigned a task they could not see or act on.

## Decision

One rule, three applications: a non-admin's view of the system is bounded by their own team. Admins are unrestricted, except in the third case.

- **User directory.** `GET /users` returns an admin every user, and anyone else only the users of their own team (a user with no team lists no one). `GET /users/<id>` refuses anyone but an admin unless the target is the caller or a member of the caller's own team (404 otherwise, the same answer as for an id that does not exist); a user with no team can read only themselves. Emails stay visible to admins, managers and the user themselves, unchanged.
- **Team reads.** `GET /teams` lists a non-admin only their own team. `GET /teams/<id>` refuses anyone but an admin unless the team is theirs (404 otherwise).
- **Task assignment.** An assignee must belong to the same team as the task's project; a user from another team, or with no team, is refused with a 400, for admins too, since the rule is about the assignee's relationship to the project, not the caller's role. The check applies only when `assignee_id` is being set: a task that already has an outside assignee (from before this rule) can still be edited without being forced to reassign, and `assignee_id: null` always unassigns.

## Consequences

- Contract change: the user and team directories are narrower for non-admins. A consumer that listed or read users or teams outside the caller's team now gets an empty page or a 404.
- Contract change: assignment requests that previously succeeded across teams now get a 400 with `"assignee_id must belong to the project's team"`. Existing rows with a cross-team assignee are left as they are; the rule is enforced only on writes that set the field.
- The access-control matrix (`tests/auth/test_access_control.py`) pins this as the enforced policy, not an open question.
- Merged from three records (0007 user directory, 0008 team reads, 0009 task assignment), which were one decision applied in three places. Numbers 0008 and 0009 are retired.
