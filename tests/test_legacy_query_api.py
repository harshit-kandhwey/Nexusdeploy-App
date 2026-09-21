"""
Primary-key lookups use the SQLAlchemy 2 session API (db.session.get / db.get_or_404).
Query.get() and Query.get_or_404() are legacy: SQLAlchemy warns about them and Flask-SQLAlchemy
plans to remove them.
"""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
LEGACY = re.compile(r"\.query\.(get|get_or_404)\(")


def test_no_legacy_primary_key_lookups_remain():
    offenders = [
        f"{path.relative_to(SRC.parent)}:{number}: {line.strip()}"
        for path in sorted(SRC.rglob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if LEGACY.search(line)
    ]

    assert offenders == []
