# 0007: The user directory is scoped to the caller's team

## Context

The route-discovery access-control matrix (D18) flagged `GET /users` and `GET /users/<id>` as undecided policy: every authenticated user could list and read every other user, regardless of team.

## Decision

Own team only. `GET /users` returns an admin every user, and anyone else only the users of their own team (a user with no team lists no one). `GET /users/<id>` refuses anyone but an admin unless the target is the caller themselves or a member of the caller's own team (403 otherwise); a user with no team can read only themselves. Emails stay visible to admins, managers and the user themselves, unchanged.

## Consequences

- Contract change: the directory is narrower than before for non-admins. Any consumer that listed or read users outside the caller's team will now get an empty page or a 403.
- The access-control matrix (`tests/test_access_control.py`) now pins this as the enforced policy, not an open question.
