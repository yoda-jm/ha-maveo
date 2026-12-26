"""The library files in maveo/ and custom_components/maveo/ stay identical.

maveo/ is used by cli.py; custom_components/maveo/ by Home Assistant, which
cannot import from outside the integration. Until maveo/ is published as a
package (see TODO.md), a fix applied to one copy must be applied to both.
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
LIBRARY = ROOT / "maveo"
INTEGRATION = ROOT / "custom_components" / "maveo"

# The package __init__.py files differ on purpose.
# The command line tool alone uses the Firebase and MaveoPro clients.
SHARED = sorted(
    p.name
    for p in LIBRARY.glob("*.py")
    if p.name not in ("__init__.py", "firebase.py", "maveopro.py")
)


def test_every_library_file_is_in_the_integration() -> None:
    assert SHARED
    missing = [name for name in SHARED if not (INTEGRATION / name).exists()]
    assert not missing


@pytest.mark.parametrize("name", SHARED)
def test_copies_are_identical(name: str) -> None:
    library = (LIBRARY / name).read_text()
    integration = (INTEGRATION / name).read_text()
    assert library == integration, (
        f"maveo/{name} and custom_components/maveo/{name} differ: "
        "apply the change to both copies"
    )
