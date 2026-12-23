"""The ``pilot-daemon`` command: the daemon, or with ``mcp`` as its first word the local MCP server.

MCP clients that read the MCP registry start a server by its package's name (``uvx pilot-daemon mcp``), so this command
reaches both. The MCP server speaks its protocol on standard output and talks to the daemon that is already running:
the daemon's module is not even imported for it, so nothing of a second daemon can start, listen or print.
"""

from __future__ import annotations

import sys


def main() -> None:
    if sys.argv[1:2] == ["mcp"]:
        from pilot.mcp_server import main as serve_mcp

        serve_mcp(sys.argv[2:], prog="pilot-daemon mcp")
        return
    from pilot.server import main as run_daemon

    run_daemon()


if __name__ == "__main__":
    main()
