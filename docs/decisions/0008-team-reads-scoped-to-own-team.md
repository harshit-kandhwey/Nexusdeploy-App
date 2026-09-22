# 0008: Team reads are scoped to the caller's team

## Context

Same access-control audit as 0007: `GET /teams` and `GET /teams/<id>` had no declared policy, so any authenticated user could list or read every team.

## Decision

Own team only. `GET /teams` lists a non-admin only their own team (an admin still sees every team). `GET /teams/<id>` refuses anyone but an admin unless the team is theirs (403 otherwise).

## Consequences

- Contract change: non-admin team reads are narrower. A manager or developer who previously browsed another team's page now gets an empty list or a 403 on the single-team route.
- Consistent with 0007: a non-admin's view of the system is bounded by their own team across both the user and team directories.
