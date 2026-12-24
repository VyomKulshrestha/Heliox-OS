"""The run's report of its real checks (.github/scripts/platform_checks_report.py): a failed check is never silent."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "platform_checks_report.py"
GAPS = ROOT / "daemon" / "tests" / "platform_real" / "known_gaps.json"

spec = importlib.util.spec_from_file_location("platform_checks_report", SCRIPT)
checks = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = checks
spec.loader.exec_module(checks)

JOB = "Platform readers (ubuntu-24.04)"


def log(*lines: str) -> str:
    return "\ufeff" + "\n".join(f"2026-12-24T08:08:53.8744905Z {line}" for line in lines)


AUDIO = (
    "##[group]Run set +e",
    "\x1b[36;1mpython tests/platform_real/audio_check.py taken\x1b[0m",
    "\x1b[36;1mCHECK echoed/script: FAIL\x1b[0m",
    "##[endgroup]",
    "CHECK audio/opens: FAIL - device 'default', error ''",
    "CHECK audio/hears: PASS",
    "CHECK audio/second: SKIP - no sound device",
    "##[error]Process completed with exit code 1.",
)


def test_each_check_is_read_once_with_its_worst_result_and_an_echoed_script_is_not_output():
    found = checks.read_log(JOB, log(*AUDIO, "CHECK audio/hears: FAIL - later", "CHECK audio/opens: PASS"))
    assert [(r.check, r.state, r.detail) for r in found] == [
        ("audio/opens", "FAIL", "device 'default', error ''"),
        ("audio/hears", "FAIL", "later"),
        ("audio/second", "SKIP", "no sound device"),
    ]


def test_a_step_that_stopped_without_a_failed_check_is_a_failure_named_by_its_script():
    found = checks.read_log(
        JOB,
        log(
            *AUDIO,
            "##[group]Run pip install -q pyautogui",
            "\x1b[36;1mpython tests/platform_real/live_end_to_end_check.py\x1b[0m",
            "CHECK live/started: PASS",
            "##[error]Process completed with exit code 1.",
            "##[group]Run failed=",
            "These checks printed a FAIL line or did not finish: hard-kills (their CHECK lines are in their steps)",
            "##[error]Process completed with exit code 1.",
        ),
    )
    assert [r.check for r in found if r.state == "FAIL"] == ["audio/opens", "step: live_end_to_end_check.py"]


@pytest.mark.parametrize(
    ("conclusion", "text", "failed"),
    [
        ("success", log("CHECK a: PASS"), []),
        ("skipped", None, []),
        ("cancelled", log("CHECK a: PASS"), ["job: result"]),
        ("failure", log("CHECK a: FAIL"), ["a"]),
        ("success", None, ["job: log"]),
    ],
)
def test_a_job_with_nothing_to_show_for_its_end_is_a_failure(conclusion, text, failed):
    found = checks.read_job({"name": JOB, "conclusion": conclusion}, text)
    assert [r.check for r in found if r.state == "FAIL"] == failed


GAP = {"check": "audio/opens", "job": "Platform readers (ubuntu", "reason": "why", "added": "2026-12-24"}


def test_a_known_gap_covers_its_own_check_on_its_own_system_only():
    failure = checks.Result(JOB, "audio/opens", "FAIL", "device 'default'")
    summary, unknown = checks.report([failure], [GAP])
    assert unknown == [] and "why (since 2026-12-24)" in summary
    assert checks.report([failure], [{**GAP, "job": "Platform readers (macos"}])[1] == [failure]
    assert checks.report([failure], [{**GAP, "detail": "another reason"}])[1] == [failure]


def test_a_gap_that_passes_is_named_unless_it_fails_only_sometimes():
    passed = checks.Result(JOB, "audio/opens", "PASS")
    assert "take them off the list" in checks.report([passed], [GAP])[0]
    assert "take them off the list" not in checks.report([passed], [{**GAP, "sometimes": True}])[0]


def test_the_command_writes_every_check_and_fails_only_for_an_unlisted_failure(tmp_path, monkeypatch, capsys):
    (tmp_path / "jobs.json").write_text(json.dumps([{"id": 7, "name": JOB, "conclusion": "success"}]), "utf-8")
    (tmp_path / "7.log").write_text(log(*AUDIO), "utf-8")
    gaps = tmp_path / "gaps.json"
    gaps.write_text("[]", "utf-8")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    call = ["--folder", str(tmp_path), "--known-gaps", str(gaps), "--jobs", "Platform readers"]
    assert checks.main(call) == 1
    assert f"::error::{JOB}: audio/opens: device 'default'" in capsys.readouterr().out
    summary = (tmp_path / "summary.md").read_text("utf-8")
    for row in ("| audio/opens | failed |", "| audio/hears | passed |", "| audio/second | skipped |"):
        assert row in summary
    gaps.write_text(json.dumps([GAP]), "utf-8")
    assert checks.main(call) == 0
    assert checks.main([*call, "A job that was renamed"]) == 1


def test_the_recorded_gaps_are_complete():
    gaps = checks.load_gaps(GAPS)
    assert len({(gap["check"], gap["job"]) for gap in gaps}) == len(gaps)


def test_every_job_that_is_allowed_to_fail_is_reported():
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))["jobs"]
    reporter = jobs["platform-checks-report"]
    script = reporter["steps"][-1]["run"]
    allowed = {key for key, job in jobs.items() if job.get("continue-on-error")}
    allowed |= {key for key, job in jobs.items() if key != "platform-checks-report" and "CHECK " in str(job)}
    assert allowed and allowed <= set(reporter["needs"])
    prefixes = script.split("--jobs", 1)[1].split('"')[1::2]
    for key in reporter["needs"]:
        assert any(jobs[key]["name"].startswith(prefix) for prefix in prefixes), key
    assert "continue-on-error" not in reporter and reporter["permissions"] == {"contents": "read", "actions": "read"}
