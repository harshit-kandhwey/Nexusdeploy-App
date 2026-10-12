# Load test

A Locust profile and a seed command, so an infrastructure change can be measured against the same workload every time. Nothing here is part of the deployment contract or of any image.

## Run it

Start the stack with the rate-limit settings a load test needs (see [compose.yml](compose.yml) for why), seed a database of a realistic size, then load it.

```bash
# The one password every seeded user gets, and that Locust signs in with. Choose your own; there is no default.
export SEED_DEMO_PASSWORD='<a password of your choice>'
export LOAD_PASSWORD="$SEED_DEMO_PASSWORD"

# LOADTEST=1 is required (any non-empty value enables the override, `0` included): it turns rate limiting off,
# so it never starts by accident.
LOADTEST=1 docker compose -f docker-compose.yml -f loadtest/compose.yml up -d --build

# 5 teams x 10 users, 15 projects, 1,500 tasks, 3,000 comments (these are the defaults)
docker compose run --rm --no-deps -e SEED_DEMO_PASSWORD api -m src.cli.seed_demo

pip install -r loadtest/requirements.txt
locust -f loadtest/locustfile.py --host http://localhost:5000
```

`src.cli.seed_demo` refuses to run when `ENV` is production or unset, skips a team that already exists (so a second run adds only what is missing) and prints how to log in. Its arguments set the sizes (`--teams`, `--users-per-team`, `--projects-per-team`, `--tasks-per-project`, `--comments-per-task`); if you change the number of teams or users, give the same numbers to Locust as `LOAD_TEAMS` and `LOAD_USERS_PER_TEAM`. For a run without the web UI, add `--headless -u 50 -r 10 --reset-stats -t 90s`.

**Restore the database before each run you want to compare with another.** The load profile creates tasks and comments, so a second run starts against a larger data set than the first and its response times are not comparable. Take a dump after `seed_demo` and restore it (or recreate the database and seed it again) before every run.

The profile is read-heavy: each simulated user signs in as one seeded account and then lists projects and tasks, opens a task, creates and updates tasks, comments, checks notifications and calls `/health`, staying inside its own team.

## Baseline

One run per level of 90 seconds each, with the load generator on the same machine as the stack. These are single observations for comparing one change against another, not benchmarks and not sizing advice.

Environment: Docker Desktop on Windows (WSL2) with 16 CPUs and 8 GiB of memory available and no container limits; the root `docker-compose.yml` with the settings above, so the api ran the image defaults (2 gunicorn workers of 2 threads), against PostgreSQL 15 and Redis 7 in containers. Data: 5 teams, 50 users, 15 projects, 1,500 tasks, 3,000 comments. Locust ran in a container on the same network, ramping at 10 users a second and resetting its statistics once every user was running.

| Users | Requests/s | Median | 95th percentile | 99th percentile | Failures |
| --- | --- | --- | --- | --- | --- |
| 10 | 8.3 | 21 ms | 250 ms | 1,000 ms | 0 of 742 |
| 50 | 35.7 | 37 ms | 1,000 ms | 3,700 ms | 0 of 3,055 |
| 200 | 66.1 | 280 ms | 11,000 ms | 12,000 ms | 1 of 4,682 (a connection reset) |

Peak use over the three runs, sampled every 5 seconds: the api container 324% of one core and 187 MiB, PostgreSQL 50% and 54 MiB, the worker 8% and 187 MiB, Redis 7% and 7 MiB.

What it shows: up to 50 users the medians stay in the tens of milliseconds and the throughput grows with the users. At 200 users the throughput stops growing (66 requests/s against 36 at 50 users) while latency climbs by two orders of magnitude, which fits an api that serves four requests at a time (`WEB_CONCURRENCY` 2 times `GUNICORN_THREADS` 2) with the rest waiting. Other worker and thread settings were not measured.
