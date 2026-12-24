"""What the real checks said, in one table, and a failing job when one failed that is not a recorded gap.

    GITHUB_TOKEN=... python3 platform_checks_report.py --repo OWNER/NAME --run RUN_ID \
        --known-gaps daemon/tests/platform_real/known_gaps.json --jobs "Platform readers" "First run" ...
    python3 platform_checks_report.py --folder LOGS --known-gaps ... --jobs ...   # logs already on disk

The jobs named by ``--jobs`` (the start of their names) run checks that must not stop one another, so their steps, or
the whole job, are allowed to fail. Each check prints one line: ``CHECK <name>: PASS``, ``FAIL`` or ``SKIP``, with
`` - <detail>``. This reads those lines from the finished jobs' logs, writes them to the run's summary, and exits 1 for:

- a check that failed and is not in the known gaps;
- a step that ended in an error without a failed check of its own (a script that stopped, a time limit);
- a job that failed or was cancelled with nothing in its log to say why, or whose log cannot be read.

A known gap is ``{"check", "job", "reason", "added"}``: the check's whole name, the start of its job's name, why it
fails, and the date it was recorded (YYYY-MM-DD). ``"detail"`` narrows it to failures whose detail holds that text.
``"sometimes": true`` marks one that passes on most runs. A gap that is not marked so and passes everywhere is named
in the summary, so that it is taken off the list.
``--folder`` holds ``jobs.json`` (the jobs API's entries) and ``<job id>.log`` files.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import sys
import time
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path

STAMP = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ")
CHECK = re.compile(r"^CHECK (\S.*?): (PASS|FAIL|SKIP)(?: - (.*))?$")
STEP = "##[group]Run "
ECHOED = "\x1b["  # the script a step runs is printed first, in colour
SCRIPT = re.compile(r"platform_real/([\w-]+\.(?:py|sh))")
ERROR = "##[error]"
# The last step of "Real faults" fails its job when a step above failed; that step's own lines are what is reported.
SUMMED_UP = "These checks printed a FAIL line or did not finish:"
API = "https://api.github.com"
BUDGET = 480.0  # seconds for every read together; the job itself has 15 minutes
LOG_SECONDS = 30.0  # for one log, its tries and pauses included
PAUSES = (3.0, 7.0)  # before the second and the third try
SOCKET_SECONDS = 10.0
RANK = {"PASS": 0, "SKIP": 1, "FAIL": 2}
WORD = {"PASS": "passed", "SKIP": "skipped", "FAIL": "failed"}


@dataclass(frozen=True)
class Result:
    job: str
    check: str
    state: str  # PASS, SKIP or FAIL
    detail: str = ""


def read_log(job: str, text: str) -> list[Result]:
    """One Result per check of this log (the worst, when a check ran more than once), and one per step that ended in
    an error without a failed check. The script a step echoes before it runs is coloured, so it is never taken for
    output."""
    found: dict[str, Result] = {}
    step, failed_here, summed_up = "", False, False
    scripts: dict[str, None] = {}
    for raw in text.splitlines():
        line = STAMP.sub("", raw).rstrip()
        if line.startswith(STEP):
            step, failed_here, summed_up, scripts = line[len(STEP) :], False, False, {}
            continue
        if line.startswith(ECHOED):
            scripts.update(dict.fromkeys(SCRIPT.findall(line)))
            continue
        summed_up = summed_up or line.startswith(SUMMED_UP)
        match = CHECK.match(line)
        if match:
            name, state, detail = match.group(1), match.group(2), match.group(3) or ""
            failed_here = failed_here or state == "FAIL"
        elif line.startswith(ERROR) and not failed_here and not summed_up:
            name, state, detail = (
                f"step: {', '.join(scripts) or step[:120] or 'setup'}",
                "FAIL",
                line[len(ERROR) :],
            )
        else:
            continue
        if name not in found or RANK[state] > RANK[found[name].state]:
            found[name] = Result(job, name, state, detail)
    return list(found.values())


def read_job(job: dict, text: str | None, problem: str = "") -> list[Result]:
    name, conclusion = str(job["name"]), str(job.get("conclusion") or "not finished")
    if conclusion == "skipped":
        return []
    if text is None:
        why = f"its log could not be read (the job ended: {conclusion})"
        return [Result(name, "job: log", "FAIL", f"{why}: {problem}" if problem else why)]
    results = read_log(name, text)
    if conclusion != "success" and not any(result.state == "FAIL" for result in results):
        results.append(Result(name, "job: result", "FAIL", f"the job ended: {conclusion}"))
    return results


def load_gaps(path: Path) -> list[dict]:
    gaps = json.loads(path.read_text(encoding="utf-8"))
    for gap in gaps:
        if set(gap) - {"sometimes", "detail"} != {"check", "job", "reason", "added"} or not all(
            gap.values()
        ):
            raise ValueError(
                f"a known gap needs check, job, reason and added, each filled in: {gap}"
            )
        date.fromisoformat(gap["added"])
    return gaps


def gap_for(result: Result, gaps: list[dict]) -> dict | None:
    return next(
        (gap for gap in gaps if _covers(gap, result) and gap.get("detail", "") in result.detail),
        None,
    )


def _covers(gap: dict, result: Result) -> bool:
    return gap["check"] == result.check and result.job.startswith(gap["job"])


def _cell(text: str, limit: int = 400) -> str:
    text = text if len(text) <= limit else text[: limit - 3] + "..."
    return text.replace("&", "&amp;").replace("<", "&lt;").replace("|", "\\|")


def _table(head: tuple[str, ...], rows: list[tuple[str, ...]]) -> list[str]:
    lines = ["| " + " | ".join(head) + " |", "|" + " --- |" * len(head)]
    return [*lines, *("| " + " | ".join(_cell(cell) for cell in row) + " |" for row in rows), ""]


def report(results: list[Result], gaps: list[dict]) -> tuple[str, list[Result]]:
    """(the summary in Markdown, the failures no known gap covers)"""
    failed = [result for result in results if result.state == "FAIL"]
    unknown = [result for result in failed if gap_for(result, gaps) is None]
    known = [(result, gap) for result in failed if (gap := gap_for(result, gaps)) is not None]
    skipped = [result for result in results if result.state == "SKIP"]
    closed = [
        gap
        for gap in gaps
        if not gap.get("sometimes")
        and (states := {result.state for result in results if _covers(gap, result)})
        and states == {"PASS"}
    ]
    lines = [
        "## Checks on real systems",
        "",
        f"{sum(result.state == 'PASS' for result in results)} passed, {len(unknown)} failed, "
        f"{len(known)} failed as recorded in the known gaps, {len(skipped)} skipped.",
        "",
    ]
    if unknown:
        lines += [
            "### Failed",
            "",
            *_table(("Job", "Check", "Detail"), [(r.job, r.check, r.detail) for r in unknown]),
        ]
    if known:
        rows = [
            (r.job, r.check, r.detail, f"{gap['reason']} (since {gap['added']})")
            for r, gap in known
        ]
        lines += [
            "### Failed, a known gap",
            "",
            *_table(("Job", "Check", "Detail", "Reason"), rows),
        ]
    if closed:
        rows = [(gap["job"], gap["check"], gap["added"]) for gap in closed]
        lines += [
            "### Known gaps that passed: take them off the list",
            "",
            *_table(("Job", "Check", "Added"), rows),
        ]
    if skipped:
        lines += [
            "### Skipped",
            "",
            *_table(("Job", "Check", "Reason"), [(r.job, r.check, r.detail) for r in skipped]),
        ]
    for job in dict.fromkeys(result.job for result in results):
        rows = [(result.check, WORD[result.state]) for result in results if result.job == job]
        lines += [f"<details><summary>{_cell(job)}: {len(rows)} checks</summary>", ""]
        lines += [*_table(("Check", "Result"), rows), "</details>", ""]
    return "\n".join(lines), unknown


class Unreadable(Exception):
    """An address that could not be read, with the last error's text."""


class GitHub:
    """Reads GitHub's REST API with the job's token, within a budget of seconds for the whole report.

    Straight over HTTP and not through ``gh``: some of its versions refuse to print a log that holds terminal colours.
    A log's address answers with a redirect to a signed address on another host. The token is an unredirected header,
    so it goes to the first host only."""

    def __init__(
        self,
        token: str,
        opener=None,
        clock=time.monotonic,
        sleep=time.sleep,
        budget: float = BUDGET,
    ) -> None:
        self._token = token
        self._open = (opener or urllib.request.build_opener()).open
        self._clock, self._sleep = clock, sleep
        self._budget = budget
        self._end = clock() + budget

    def read(self, path: str) -> str:
        """The text at ``path``; Unreadable after three tries, LOG_SECONDS, or the end of the whole budget."""
        end = min(self._end, self._clock() + LOG_SECONDS)
        error = f"the report's {self._budget:.0f} s were used up before it was asked for"
        for pause in (0.0, *PAUSES):
            if self._clock() + pause >= end:
                break
            if pause:
                self._sleep(pause)
            try:
                return self._once(path, end)
            except (OSError, http.client.HTTPException) as problem:  # urllib's errors are OSErrors
                error = f"{type(problem).__name__}: {problem}"
                print(f"{path}: {error[:300]}", flush=True)
        raise Unreadable(error[:300])

    def _once(self, path: str, end: float) -> str:
        request = urllib.request.Request(
            f"{API}/{path}", headers={"Accept": "application/vnd.github+json"}
        )
        request.add_unredirected_header("Authorization", f"Bearer {self._token}")
        parts = []
        with self._open(
            request, timeout=max(1.0, min(SOCKET_SECONDS, end - self._clock()))
        ) as answer:
            while part := answer.read(1 << 16):
                parts.append(part)
                if self._clock() >= end:
                    raise TimeoutError("the answer was still arriving when its time was up")
        return b"".join(parts).decode("utf-8", "replace")

    def jobs(self, repo: str, run: str) -> list[dict]:
        found: list[dict] = []
        for page in range(1, 11):
            answer = json.loads(
                self.read(f"repos/{repo}/actions/runs/{run}/jobs?per_page=100&page={page}")
            )
            found += answer["jobs"]
            if not answer["jobs"] or len(found) >= answer["total_count"]:
                break
        return found


def main(argv: list[str] | None = None, github: GitHub | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo")
    parser.add_argument("--run")
    parser.add_argument("--folder", type=Path)
    parser.add_argument("--known-gaps", type=Path, required=True)
    parser.add_argument("--jobs", nargs="+", required=True)
    args = parser.parse_args(argv)
    gaps = load_gaps(args.known_gaps)

    results: list[Result] = []
    github = None if args.folder else github or GitHub(os.environ["GITHUB_TOKEN"])
    if github is None:
        jobs = json.loads((args.folder / "jobs.json").read_text(encoding="utf-8"))
    else:
        try:
            jobs = github.jobs(args.repo, args.run)
        except (Unreadable, ValueError, KeyError) as problem:
            results.append(
                Result("This run", "job: list", "FAIL", f"its jobs could not be listed: {problem}")
            )
            jobs, args.jobs = [], []

    for prefix in args.jobs:
        named = [job for job in jobs if str(job["name"]).startswith(prefix)]
        if not named:
            results.append(
                Result(prefix, "job: listed", "FAIL", "the run has no job whose name starts so")
            )
        for job in named:
            text, problem = None, ""
            if job.get("conclusion") == "skipped":
                pass
            elif github is None:
                log = args.folder / f"{job['id']}.log"
                text = log.read_text(encoding="utf-8") if log.exists() else None
            else:
                try:
                    text = github.read(f"repos/{args.repo}/actions/jobs/{job['id']}/logs")
                except Unreadable as unreadable:
                    problem = str(unreadable)
            results += read_job(job, text, problem)

    summary, unknown = report(results, gaps)
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as out:
            out.write(summary + "\n")
    print("\n".join(summary.split("<details>", 1)[0].splitlines()))
    for result in unknown:
        print(f"::error::{result.job}: {result.check}: {result.detail[:300]}")
    return 1 if unknown else 0


if __name__ == "__main__":
    sys.exit(main())
