"""
gunicorn runs with --chdir src, which puts src/ first on sys.path. A package or module in src/ named like a
standard-library module then replaces it for everything gunicorn imports afterwards. src/platform did that:
the API image failed to start ("module 'platform' has no attribute 'system'") from the restructure until the
package was renamed, and no test noticed because none ran the app under that path.
"""

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"


def test_nothing_in_src_shadows_a_standard_library_module():
    top_level = {path.stem for path in SRC.iterdir() if path.suffix == ".py" or (path / "__init__.py").exists()}

    assert sorted(top_level & set(sys.stdlib_module_names)) == []
