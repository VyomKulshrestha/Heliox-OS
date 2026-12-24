"""The run's report of its real checks (.github/scripts/platform_checks_report.py): a failed check is never silent."""

from __future__ import annotations

import email.message
import importlib.util
import io
import json
import sys
import urllib.request
import urllib.response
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
    # Its own log, still being written while it runs, is not among those it reads; and it runs whatever they ended with.
    assert not any(reporter["name"].startswith(prefix) for prefix in prefixes)
    assert reporter["if"] == "always()" and "GITHUB_TOKEN" in reporter["steps"][-1]["env"]
    assert reporter["timeout-minutes"] * 60 > checks.BUDGET + checks.LOG_SECONDS
    assert "continue-on-error" not in reporter and reporter["permissions"] == {"contents": "read", "actions": "read"}


class Web(urllib.request.HTTPSHandler):
    """The HTTPS layer under urllib: answers from a table, counts the seconds, and keeps what each host was sent.
    urllib's own redirect and error handling run above it."""

    def __init__(self, answers: dict[str, tuple[int, str]], seconds: float = 1.0) -> None:
        super().__init__()
        self.answers, self.seconds, self.now = answers, seconds, 0.0
        self.sent: list[tuple[str, str | None]] = []

    def https_open(self, request):
        self.now += self.seconds
        self.sent.append((request.full_url, request.get_header("Authorization")))
        status, body = self.answers.get(request.full_url, (404, "Not Found"))
        headers = email.message.Message()
        if status == 302:
            headers["Location"], body = body, ""
        answer = urllib.response.addinfourl(io.BytesIO(body.encode("utf-8")), headers, request.full_url, status)
        answer.msg = "status"
        return answer

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def github(self, budget: float = 480.0):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), self)
        return checks.GitHub("the-token", opener, clock=lambda: self.now, sleep=self.sleep, budget=budget)


RUN = f"{checks.API}/repos/o/r/actions/runs/5/jobs?per_page=100&page=1"
SIGNED = "https://logs.example/7?sig=abc"


def log_address(job: int) -> str:
    return f"{checks.API}/repos/o/r/actions/jobs/{job}/logs"


def listed(*ids: int) -> tuple[int, str]:
    jobs = [{"id": n, "name": f"Platform readers ({n})", "conclusion": "success"} for n in ids]
    return 200, json.dumps({"total_count": len(jobs), "jobs": jobs})


def run_report(web, tmp_path, monkeypatch, budget: float = 480.0) -> tuple[int, str]:
    (tmp_path / "gaps.json").write_text("[]", "utf-8")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    call = ["--repo", "o/r", "--run", "5", "--known-gaps", str(tmp_path / "gaps.json"), "--jobs", "Platform readers"]
    code = checks.main(call, github=web.github(budget))
    return code, (tmp_path / "summary.md").read_text("utf-8")


def test_a_log_with_terminal_colours_is_read_and_the_token_stays_with_github(tmp_path, monkeypatch):
    coloured = log("\x1b[36;1mCHECK echoed/script: FAIL\x1b[0m", "\x1b[31mred\x1b[0m", "CHECK a: PASS")
    web = Web({RUN: listed(7), log_address(7): (302, SIGNED), SIGNED: (200, coloured)})
    assert web.github().read("repos/o/r/actions/jobs/7/logs") == coloured
    web.sent.clear()
    code, summary = run_report(web, tmp_path, monkeypatch)
    assert code == 0 and "1 passed, 0 failed" in summary and "echoed/script" not in summary
    assert web.sent == [(RUN, "Bearer the-token"), (log_address(7), "Bearer the-token"), (SIGNED, None)]


@pytest.mark.parametrize("status", [404, 503])
def test_an_unreadable_log_is_named_within_seconds_and_the_others_are_still_reported(
    status, tmp_path, monkeypatch, capsys
):
    web = Web({RUN: listed(7, 8), log_address(7): (status, "no"), log_address(8): (200, log("CHECK b: PASS"))})
    code, summary = run_report(web, tmp_path, monkeypatch)
    assert code == 1 and "| b | passed |" in summary
    error = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("::error::"))
    assert error.startswith("::error::Platform readers (7): job: log: its log could not be read")
    assert f"HTTP Error {status}" in error
    assert [url for url, _token in web.sent].count(log_address(7)) == 3
    assert web.now == 1 + (3 + sum(checks.PAUSES)) + 1  # the list, three tries with their pauses, the other log


def test_the_whole_report_ends_within_its_budget_when_nothing_can_be_read(tmp_path, monkeypatch):
    ids = range(1, 24)
    web = Web({RUN: listed(*ids)}, seconds=checks.SOCKET_SECONDS)
    code, summary = run_report(web, tmp_path, monkeypatch, budget=100.0)
    assert code == 1 and web.now <= 100.0 + checks.SOCKET_SECONDS
    assert all(f"| Platform readers ({n}) | job: log |" in summary for n in ids)
    assert "the report's 100 s were used up before it was asked for" in summary


def test_a_run_whose_jobs_cannot_be_listed_fails_and_says_so(tmp_path, monkeypatch):
    code, summary = run_report(Web({}), tmp_path, monkeypatch)
    assert code == 1 and "its jobs could not be listed: HTTPError: HTTP Error 404" in summary
