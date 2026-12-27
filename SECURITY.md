# Security Policy

## Supported versions

Pre-1.0: only the latest commit on `main` is supported. There is no long-term support branch yet.

## Reporting a vulnerability

Please report suspected vulnerabilities privately, using GitHub's [private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing/privately-reporting-a-security-vulnerability) for this repository (the "Report a vulnerability" button under the Security tab), rather than a public issue or pull request.

Please include: the affected version or commit, the endpoint or component, reproduction steps, and the impact you'd expect. A proof-of-concept is welcome but not required.

## Scope

This repository is the application (the Flask API and Celery workload) only. It contains no infrastructure or deployment code for any target — see [Repository boundaries](README.md#repository-boundaries). A vulnerability in how a consumer deploys this workload (Ephemeral-Deploy's AWS Terraform, Kubeforge's Kubernetes manifests) belongs in that repository instead.

## What's in scope here

- Authentication, authorization and session handling (`src/api/v1/auth.py`, `src/utils/decorators.py`)
- Team/project/task access-control scoping
- API keys (`src/services/api_keys.py`): a `read` key reaches search and task export; a `write` key can also create and update tasks and create comments and time entries. A key reaching any other route, or exceeding its owner's role or team, is a vulnerability
- Input validation (`src/schemas/`, `src/utils/validation.py`)
- Dependency vulnerabilities (`requirements.txt`; CI runs `pip-audit` and `bandit` on every push)
- Secret handling (`src/config/secret_files.py`, the `<NAME>_FILE` convention)

## What's out of scope

- Findings that require an already-compromised admin account
- Denial of service against a single deployment's own resources (rate limiting is documented, not a hard guarantee)
- Vulnerabilities in third-party dependencies with no known exploit path through this app's usage of them (report those upstream)
