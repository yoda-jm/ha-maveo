"""cli.py runs the integration's own API code, and without Home Assistant."""

from __future__ import annotations

import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

from aiohttp import ClientSession

from custom_components.maveo.api.auth import AuthResult
from custom_components.maveo.api.client import GuestUser, MaveoClient
from custom_components.maveo.api.config import get_config

ROOT = Path(__file__).parent.parent
API = ROOT / "custom_components" / "maveo" / "api"

# Importing a module that is None in sys.modules fails, as if it was missing.
WITHOUT_HOME_ASSISTANT = "import sys; sys.modules['homeassistant'] = None; "


def run_python(code: str, *args: str, cwd: Path) -> str:
    result = subprocess.run(
        [sys.executable, "-c", WITHOUT_HOME_ASSISTANT + code, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_the_library_is_the_code_of_the_integration() -> None:
    names = sorted(p.stem for p in API.glob("*.py") if p.stem != "__init__")
    assert names
    out = run_python(
        "from importlib import import_module\n"
        "for name in sys.argv[1:]: print(import_module('maveo.' + name).__file__)",
        *names,
        cwd=ROOT,
    )
    assert [Path(line) for line in out.splitlines()] == [
        API / f"{name}.py" for name in names
    ]


def test_the_command_line_runs_without_home_assistant(tmp_path: Path) -> None:
    """From any folder, it reads back a link that the integration made."""
    auth = AuthResult("", "", "", "", "", "", datetime.now(UTC))
    client = MaveoClient(Mock(ClientSession), auth, get_config())
    guest = GuestUser("u-1", "guest-token", "1", "4102444800")
    link = client.generate_guest_link(guest, "d-1", "Garage")

    out = run_python(
        "import runpy\n"
        "path = sys.argv.pop(1); sys.path.insert(0, path)\n"
        "runpy.run_path(path + '/cli.py', run_name='__main__')",
        str(ROOT),
        "decode-link",
        link,
        cwd=tmp_path,
    )
    assert "guest-token" in out
