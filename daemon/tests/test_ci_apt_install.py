"""The workflows' package step (.github/scripts/apt_install.py) decides from apt's own output whether a failed refresh
may go on: a failed source outside the distribution's archive is named and the install goes on with the lists it has;
a failed distribution mirror fails the step. Captured outputs only: apt is never called."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / ".github" / "scripts" / "apt_install.py"
_spec = importlib.util.spec_from_file_location("apt_install", SCRIPT)
apt_install = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(apt_install)  # type: ignore[union-attr]

THIRD_PARTY_403 = """\
Hit:1 http://azure.archive.ubuntu.com/ubuntu jammy InRelease
Hit:2 http://azure.archive.ubuntu.com/ubuntu jammy-updates InRelease
Hit:3 http://azure.archive.ubuntu.com/ubuntu jammy-backports InRelease
Hit:4 http://azure.archive.ubuntu.com/ubuntu jammy-security InRelease
Err:5 https://packages.microsoft.com/ubuntu/22.04/prod jammy InRelease
  403  Forbidden [IP: 13.107.246.40 443]
Reading package lists...
E: Failed to fetch https://packages.microsoft.com/ubuntu/22.04/prod/dists/jammy/InRelease  403  Forbidden [IP: 13.107.246.40 443]
E: The repository 'https://packages.microsoft.com/ubuntu/22.04/prod jammy InRelease' is no longer signed.
N: Updating from such a repository can't be done securely, and is therefore disabled by default.
"""

UBUNTU_MIRROR_FAILED = """\
Err:1 http://azure.archive.ubuntu.com/ubuntu jammy InRelease
  Could not connect to azure.archive.ubuntu.com:80 (52.252.75.106), connection timed out
Hit:2 https://packages.microsoft.com/ubuntu/22.04/prod jammy InRelease
Reading package lists...
E: Failed to fetch http://azure.archive.ubuntu.com/ubuntu/dists/jammy/InRelease  Could not connect to azure.archive.ubuntu.com:80
E: Some index files failed to download. They have been ignored, or old ones used instead.
"""

SECURITY_AND_THIRD_PARTY_FAILED = """\
Err:4 http://security.ubuntu.com/ubuntu jammy-security InRelease
  Temporary failure resolving 'security.ubuntu.com'
Err:5 https://packages.microsoft.com/ubuntu/22.04/prod jammy InRelease
  403  Forbidden [IP: 13.107.246.40 443]
E: Failed to fetch http://security.ubuntu.com/ubuntu/dists/jammy-security/InRelease  Temporary failure resolving
E: Failed to fetch https://packages.microsoft.com/ubuntu/22.04/prod/dists/jammy/InRelease  403  Forbidden
"""

CLEAN = """\
Hit:1 http://azure.archive.ubuntu.com/ubuntu jammy InRelease
Hit:2 https://packages.microsoft.com/ubuntu/22.04/prod jammy InRelease
Reading package lists...
"""


def test_a_clean_refresh_goes_on() -> None:
    assert apt_install.decide(0, CLEAN) == ("ok", [])


def test_a_third_party_source_answering_403_is_named_and_the_install_goes_on() -> None:
    assert apt_install.decide(100, THIRD_PARTY_403) == ("carry_on", ["packages.microsoft.com"])


def test_a_failed_ubuntu_mirror_fails_the_step() -> None:
    assert apt_install.decide(100, UBUNTU_MIRROR_FAILED) == ("fail", ["azure.archive.ubuntu.com"])


def test_a_failed_security_mirror_fails_the_step_even_beside_a_third_party_failure() -> None:
    verdict, hosts = apt_install.decide(100, SECURITY_AND_THIRD_PARTY_FAILED)
    assert verdict == "fail" and hosts == ["security.ubuntu.com", "packages.microsoft.com"]


def test_a_failure_whose_source_apt_did_not_name_fails_the_step() -> None:
    assert apt_install.decide(100, "E: Could not get lock /var/lib/apt/lists/lock\n") == ("fail", [])


@pytest.mark.parametrize(
    ("host", "distribution"),
    [
        ("archive.ubuntu.com", True),
        ("azure.archive.ubuntu.com", True),
        ("security.ubuntu.com", True),
        ("ports.ubuntu.com", True),
        ("packages.microsoft.com", False),
        ("ppa.launchpadcontent.net", False),
        ("archive.ubuntu.com.example.net", False),
    ],
)
def test_the_distributions_archive_is_known_by_its_host_names(host: str, distribution: bool) -> None:
    assert apt_install.is_distribution_host(host) is distribution


def test_the_script_without_packages_does_nothing_and_says_how_to_use_it(capsys) -> None:
    assert apt_install.main([]) == 2
    assert apt_install.main(["-q", "--no-install-recommends"]) == 2
    assert "usage" in capsys.readouterr().err
