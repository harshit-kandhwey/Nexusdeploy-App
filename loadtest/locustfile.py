"""
A load profile for the API: a team member who lists projects and tasks, opens a task, creates and updates tasks and
comments, and checks notifications. Run it against a database made by `python -m src.cli.seed_demo` (see README.md).

Each simulated user signs in as one of the seeded accounts and only touches its own team's data, as a real client
would. The mix is read-heavy; the weights on the tasks below are the only tuning.

Settings, from the environment:
    LOAD_PASSWORD         the shared password of the seeded users (required: the SEED_DEMO_PASSWORD the
                          database was seeded with; there is no built-in default)
    LOAD_TEAMS            how many seeded teams to spread users over (default 5)
    LOAD_USERS_PER_TEAM   accounts per team (default 10)
"""

import itertools
import os
import random
import time

from locust import HttpUser, between, task

PASSWORD = os.environ.get("LOAD_PASSWORD")
if not PASSWORD:
    raise SystemExit("LOAD_PASSWORD is required: the password the database was seeded with (SEED_DEMO_PASSWORD)")
TEAMS = int(os.environ.get("LOAD_TEAMS", "5"))
USERS_PER_TEAM = int(os.environ.get("LOAD_USERS_PER_TEAM", "10"))

_next_user = itertools.count()


def account_for(number):
    """The seeded username for the nth simulated user; users beyond the seeded accounts share them."""
    index = number % (TEAMS * USERS_PER_TEAM)
    return f"load-t{index // USERS_PER_TEAM + 1:03d}-u{index % USERS_PER_TEAM + 1:03d}"


def address_for(number):
    """A distinct client address per simulated user (a /16 of private space, then wrapping)."""
    return f"10.{(number // 250) % 250 + 1}.{number % 250 + 1}.1"


class TeamMember(HttpUser):
    wait_time = between(0.5, 2)

    def on_start(self):
        number = next(_next_user)
        # Every simulated user is a different client address. That takes TRUSTED_PROXY_COUNT=1 on the api, as
        # behind an ingress; without it the per-address login limit (10 a minute) would measure the limiter.
        self.client.headers["X-Forwarded-For"] = address_for(number)
        self._sign_in(account_for(number))
        self.project_ids = self._ids("/api/v1/projects", "projects")
        self.task_ids = self._ids("/api/v1/tasks?per_page=100", "tasks")

    def _sign_in(self, username):
        attempts = 6
        for attempt in range(attempts):
            with self.client.post(
                "/api/v1/auth/login",
                json={"username": username, "password": PASSWORD},
                name="/auth/login",
                catch_response=True,
            ) as response:
                if response.status_code == 429:
                    if attempt == attempts - 1:
                        # Every attempt was limited: this response is the failed login, so the run cannot look
                        # healthy while no authenticated workload ran.
                        response.failure("login rate-limited on every attempt")
                        self.environment.runner.quit()
                        return
                    response.success()  # locked or limited: wait as told and try again
                    time.sleep(int(response.headers.get("Retry-After", "5")))
                    continue
                if response.status_code != 200:
                    response.failure(f"login {response.status_code}")
                    self.environment.runner.quit()
                    return
                self.client.headers["Authorization"] = "Bearer " + response.json()["access_token"]
                return

    def _ids(self, path, key):
        with self.client.get(path, name=path.split("?")[0] + " (setup)", catch_response=True) as response:
            if response.status_code != 200:
                response.failure(f"{path} {response.status_code}")
                return []
            return [item["id"] for item in response.json().get(key, [])]

    @task(3)
    def list_projects(self):
        self.client.get("/api/v1/projects", name="/projects")

    @task(5)
    def list_tasks(self):
        self.client.get(f"/api/v1/tasks?page={random.randint(1, 3)}&per_page=20", name="/tasks?page")

    @task(4)
    def open_a_task(self):
        if self.task_ids:
            self.client.get(f"/api/v1/tasks/{random.choice(self.task_ids)}", name="/tasks/[id]")

    @task(2)
    def create_a_task(self):
        if not self.project_ids:
            return
        with self.client.post(
            "/api/v1/tasks",
            json={"title": f"Load task {random.randint(1, 10**9)}", "project_id": random.choice(self.project_ids)},
            name="POST /tasks",
            catch_response=True,
        ) as response:
            if response.status_code == 201:
                self.task_ids.append(response.json()["id"])
            else:
                response.failure(f"create {response.status_code}")

    @task(2)
    def update_a_task(self):
        if self.task_ids:
            self.client.put(
                f"/api/v1/tasks/{random.choice(self.task_ids)}",
                json={"status": random.choice(("todo", "in_progress", "done"))},
                name="PUT /tasks/[id]",
            )

    @task(1)
    def comment_on_a_task(self):
        if self.task_ids:
            self.client.post(
                f"/api/v1/tasks/{random.choice(self.task_ids)}/comments",
                json={"content": "Looks good to me"},
                name="POST /tasks/[id]/comments",
            )

    @task(1)
    def check_notifications(self):
        self.client.get("/api/v1/notifications", name="/notifications")

    @task(1)
    def health(self):
        self.client.get("/health", name="/health")
