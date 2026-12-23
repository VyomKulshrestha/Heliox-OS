"""``pilot-daemon`` starts the daemon as before, and ``pilot-daemon mcp`` the local MCP server and no daemon.

Fakes stand in for both modules, so these run whichever version of the ``mcp`` package is installed.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
import types
from pathlib import Path

import pytest

from pilot import command

DAEMON = Path(__file__).resolve().parents[1]


@pytest.fixture
def started(monkeypatch):
    calls: list[tuple] = []
    server = types.ModuleType("pilot.server")
    server.main = lambda: calls.append(("daemon", sys.argv[1:]))
    mcp_server = types.ModuleType("pilot.mcp_server")
    mcp_server.main = lambda argv=None, *, prog=None: calls.append(("mcp", argv, prog))
    monkeypatch.setitem(sys.modules, "pilot.server", server)
    monkeypatch.setitem(sys.modules, "pilot.mcp_server", mcp_server)
    return calls


def test_mcp_reaches_the_mcp_server_and_starts_no_daemon(started, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["pilot-daemon", "mcp", "--daemon-url", "ws://127.0.0.1:9"])
    command.main()
    assert started == [("mcp", ["--daemon-url", "ws://127.0.0.1:9"], "pilot-daemon mcp")]


@pytest.mark.parametrize("words", [[], ["--dry-run"], ["--export-logs"], ["--replace-pid", "7"], ["--dry-run", "mcp"]])
def test_every_other_command_line_starts_the_daemon_with_its_own_arguments(started, monkeypatch, words):
    monkeypatch.setattr(sys, "argv", ["pilot-daemon", *words])
    command.main()
    assert started == [("daemon", words)]


def test_the_daemon_s_module_is_never_imported_and_nothing_is_printed_for_mcp():
    """In a process of its own: standard output belongs to the MCP protocol, and pilot.server is not loaded."""
    script = (
        "import json, sys, types\n"
        "fake = types.ModuleType('pilot.mcp_server')\n"
        "fake.main = lambda argv=None, *, prog=None: None\n"
        "sys.modules['pilot.mcp_server'] = fake\n"
        "sys.argv = ['pilot-daemon', 'mcp']\n"
        "from pilot.command import main\n"
        "main()\n"
        "print(json.dumps('pilot.server' in sys.modules), file=sys.stderr)\n"
    )
    done = subprocess.run([sys.executable, "-c", script], cwd=DAEMON, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert done.stdout == ""
    assert json.loads(done.stderr.strip().splitlines()[-1]) is False


def test_the_package_s_commands():
    scripts = tomllib.loads((DAEMON / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
    assert scripts == {
        "pilot-daemon": "pilot.command:main",
        "pilot-neurod": "pilot.neural.rpc_client:main",
        "pilot-neurod-export": "pilot.neural.recording:export_main",
        "pilot-neurod-benchmark": "pilot.neural.benchmark:main",
        "heliox-mcp": "pilot.mcp_server:main",
    }


def test_the_readme_carries_the_registry_name_of_the_server():
    """The MCP registry publishes a PyPI package only when its README names the server."""
    readme = (DAEMON / "README.md").read_text(encoding="utf-8")
    assert readme.count("mcp-name: io.github.VyomKulshrestha/heliox-os -->") == 1
