"""Refresh the runner's package lists and install packages, surviving a broken package source the job does not need.

    python3 .github/scripts/apt_install.py [apt-get install options] PACKAGE...

``apt-get update`` is tried up to REFRESH_TRIES times with a pause between. When it still fails, the sources that
failed are named. If every one of them is outside the distribution's own archive (``DISTRIBUTION_HOSTS``), the
install goes on with the lists that were fetched and one line says so; a failure of the distribution's archive fails
the step. The packages are then installed with the options given (``-y`` is always passed); an install that fails to
fetch a package is tried once more after a fresh refresh. No source file on the runner is read, deleted or edited:
only apt's own output decides.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from urllib.parse import urlsplit

REFRESH_TRIES = 3
PAUSE_SECONDS = 15

# The distribution's own archive and security mirrors (Ubuntu on GitHub's runners): a failure of any of these fails
# the step. Every other source (Microsoft's, a PPA, a cloud vendor's) is one the jobs' packages do not come from.
DISTRIBUTION_HOSTS = frozenset({"archive.ubuntu.com", "security.ubuntu.com", "ports.ubuntu.com"})
DISTRIBUTION_SUFFIXES = (".archive.ubuntu.com", ".security.ubuntu.com", ".ports.ubuntu.com")

# The lines apt prints for a source it could not use, each with the source's address.
_FAILED_SOURCE = re.compile(
    r"^(?:Err:\d+\s+|[EW]: Failed to fetch\s+|[EW]: The repository ')(?P<url>[a-z][a-z0-9+.-]*://[^\s']+)",
    re.MULTILINE,
)
_FETCH_FAILED = re.compile(r"(?:Failed|Unable) to fetch", re.IGNORECASE)


def failed_hosts(output: str) -> list[str]:
    """The hosts of the sources ``apt-get update`` reported as failed, in the order first seen."""
    hosts: list[str] = []
    for match in _FAILED_SOURCE.finditer(output or ""):
        host = (urlsplit(match.group("url")).hostname or "").lower()
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def is_distribution_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    return host in DISTRIBUTION_HOSTS or host.endswith(DISTRIBUTION_SUFFIXES)


def decide(returncode: int, output: str) -> tuple[str, list[str]]:
    """What to do after ``apt-get update`` ended with ``returncode`` and printed ``output``: ("ok", []) when it
    succeeded; ("carry_on", hosts) when it failed only for sources outside the distribution's archive; ("fail",
    hosts) otherwise, including a failure whose source apt did not name."""
    if returncode == 0:
        return "ok", []
    hosts = failed_hosts(output)
    if hosts and not any(is_distribution_host(host) for host in hosts):
        return "carry_on", hosts
    return "fail", hosts


def _run(command: list[str]) -> tuple[int, str]:
    process = subprocess.run(command, capture_output=True, text=True)
    output = process.stdout + process.stderr
    sys.stdout.write(output)
    sys.stdout.flush()
    return process.returncode, output


def refresh() -> None:
    """``apt-get update`` with retries; exits the step on a failure of the distribution's own archive."""
    verdict, hosts = "fail", []
    for attempt in range(1, REFRESH_TRIES + 1):
        code, output = _run(["sudo", "apt-get", "update", "-q"])
        verdict, hosts = decide(code, output)
        if verdict == "ok":
            return
        if attempt < REFRESH_TRIES:
            print(
                f"apt_install: the package lists did not refresh (try {attempt} of {REFRESH_TRIES}); again in "
                f"{PAUSE_SECONDS} s",
                flush=True,
            )
            time.sleep(PAUSE_SECONDS)
    if verdict == "carry_on":
        print(
            f"apt_install: these package sources failed and are not the distribution's archive, so the install "
            f"goes on with the lists that were fetched: {', '.join(hosts)}",
            flush=True,
        )
        return
    named = f": {', '.join(hosts)}" if hosts else " (apt named no source)"
    print(
        f"apt_install: the distribution's package lists could not be refreshed{named}", flush=True
    )
    sys.exit(1)


def main(arguments: list[str]) -> int:
    if not arguments or all(argument.startswith("-") for argument in arguments):
        print("usage: apt_install.py [apt-get install options] PACKAGE...", file=sys.stderr)
        return 2
    refresh()
    command = ["sudo", "apt-get", "install", "-y", *arguments]
    code, output = _run(command)
    if code != 0 and _FETCH_FAILED.search(output):
        print(
            "apt_install: a package could not be fetched; refreshing the lists and trying once more",
            flush=True,
        )
        refresh()
        code, _output = _run(command)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
