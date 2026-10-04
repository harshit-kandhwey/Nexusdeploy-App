"""The public docs must not print the seed passwords: a copied quick start would put a known admin login
on whatever host it ran against. They show a placeholder and point to SEED_ADMIN_PASSWORD."""

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEFAULTS = ("ChangeMe-Admin-2024!", "ChangeMe-Manager-2024!", "ChangeMe-Dev-2024!")


def test_no_doc_prints_a_default_seed_password():
    for name in ("README.md", "docs/INTEGRATION.md", "RUNBOOK.md", "CONTRIBUTING.md", ".env.example"):
        text = (REPO / name).read_text(encoding="utf-8")
        for password in DEFAULTS:
            assert password not in text, f"{name} prints {password!r}"
