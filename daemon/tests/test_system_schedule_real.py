"""System schedules on the real Task Scheduler, launchd and crontab of a CI runner.

Skipped unless HELIOX_REAL_SCHEDULER=1, and even then only on a runner: the changes pass the test suite's guard
(``real_system``) only where CI is set. Every task has a name of its own and is removed at the end, whatever failed.
A runner without what a desktop has (no crontab or cron service, no launchd domain for the person) skips with the
reason. A form the real scheduler refuses fails with that scheduler's own words.
"""

from __future__ import annotations

import os
import shutil
import uuid
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pilot.actions import Action, ActionPlan, ActionResult, ActionType, EmptyParams, ScheduleParams
from pilot.agents.executor import Executor
from pilot.agents.verifier import Verifier
from pilot.config import PilotConfig
from pilot.security.audit import AuditLogger
from pilot.security.gateway import InvocationSource
from pilot.security.permissions import PermissionChecker
from pilot.security.validator import ActionValidator
from pilot.system import schedule_form, scheduler
from pilot.system.platform_detect import CURRENT_PLATFORM, Platform, run_command

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("HELIOX_REAL_SCHEDULER") != "1" or not os.environ.get("CI"),
        reason="changes the real scheduler: only with HELIOX_REAL_SCHEDULER=1 on a CI runner",
    ),
    pytest.mark.real_system(
        "schtasks /create",
        "schtasks /delete",
        "launchctl load",
        "launchctl unload",
        "crontab (writes the scheduled tasks)",
    ),
]

COMMAND = "cmd.exe /c exit 0" if CURRENT_PLATFORM == Platform.WINDOWS else "/usr/bin/true"
FORMS = [
    {"every": "once", "date": (date.today() + timedelta(days=400)).isoformat(), "at": "03:17"},
    {"every": "minutes", "count": 30},
    {"every": "hours", "count": 2},
    {"every": "day", "at": "03:17"},
    {"every": "week", "on": ["mon", "wed", "sun"], "at": "03:17"},
    {"every": "month", "day": 15, "at": "03:17"},
    {"every": "month", "day": 31, "at": "03:17"},
]


async def _missing() -> str:
    """What this runner lacks for a person's schedules, or ""."""
    if CURRENT_PLATFORM == Platform.WINDOWS:
        return ""
    if CURRENT_PLATFORM == Platform.MACOS:
        said = []
        for domain in ("gui", "user"):
            code, out, err = await run_command(["launchctl", "print", f"{domain}/{os.getuid()}"])
            if code == 0:
                return ""
            said.append((err or out).strip()[:200])
        return f"this runner has no launchd domain for the person: {'; '.join(said)}"
    if shutil.which("crontab") is None:
        return "this runner has no crontab program"
    if await scheduler.cron_running() is False:
        return "this runner has no cron service running"
    return ""


@pytest.fixture
async def name():
    missing = await _missing()
    if missing:
        pytest.skip(missing)
    made = f"heliox-ci-{uuid.uuid4().hex[:12]}"
    try:
        yield made
    finally:
        if await scheduler.schedule_exists(made):
            await scheduler.schedule_delete(made)
        assert not await scheduler.schedule_exists(made), f"{made} was left on the runner"


@pytest.fixture
def run(tmp_path):
    config = PilotConfig()
    executor = Executor(
        config, ActionValidator(config), PermissionChecker(config), AuditLogger(audit_file=tmp_path / "audit.jsonl")
    )
    executor._snapshot_mgr = SimpleNamespace(
        create_file_snapshot=AsyncMock(return_value="none"), create_snapshot=AsyncMock(return_value="none")
    )

    async def one(kind: ActionType, params) -> ActionResult:
        """One step through the executor and its own check, failing with the scheduler's own message."""
        action = Action(action_type=kind, target=getattr(params, "name", "") or "scheduled tasks", parameters=params)
        plan = ActionPlan(actions=[action], explanation="CI")
        results = await executor.execute(plan, user_confirmed=True, invocation_source=InvocationSource.INTERACTIVE)
        assert results[0].success, f"{kind.value} {params!r}: {results[0].error}"
        verification = await Verifier(MagicMock()).verify(plan, results)
        assert verification.passed, f"{kind.value} {params!r}: {verification.details}"
        return results[0]

    return one


@pytest.mark.parametrize("form", FORMS, ids=lambda form: "-".join(str(form[key]) for key in form if key != "date"))
async def test_each_kind_is_created_read_back_listed_and_removed(run, name, form):
    wanted = schedule_form.parse(form)
    params = ScheduleParams(name=name, command=COMMAND, schedule=form)
    created = await run(ActionType.SCHEDULE_CREATE, params)

    observed = await scheduler.observe_schedule(name)
    assert observed is not None and observed.form == wanted, observed
    assert await scheduler.existing_task(name) == "heliox"
    if CURRENT_PLATFORM == Platform.WINDOWS:
        assert observed.next_run and "Next run: " in created.output, created.output

    listed = (await run(ActionType.SCHEDULE_LIST, EmptyParams())).output
    assert f"- {name}: {schedule_form.words(wanted)}, run {COMMAND}" in listed, listed

    await run(ActionType.SCHEDULE_DELETE, ScheduleParams(name=name))
    assert not await scheduler.schedule_exists(name)


async def test_heliox_replaces_its_own_task(run, name):
    await run(ActionType.SCHEDULE_CREATE, ScheduleParams(name=name, command=COMMAND, schedule=FORMS[3]))
    await run(ActionType.SCHEDULE_CREATE, ScheduleParams(name=name, command=COMMAND, schedule=FORMS[2]))
    assert (await scheduler.observe_schedule(name)).form == schedule_form.parse(FORMS[2])


async def test_deleting_a_task_that_is_gone_says_so_and_changes_nothing(run, name):
    """A name never used, then one just removed: told from the scheduler's data, not from its words."""
    for _again in range(2):
        with pytest.raises(LookupError, match=f"No scheduled task is called '{name}', so nothing was deleted"):
            await scheduler.schedule_delete(name)
        assert await scheduler.existing_task(name) == ""
        await run(ActionType.SCHEDULE_CREATE, ScheduleParams(name=name, command=COMMAND, schedule=FORMS[3]))
        await run(ActionType.SCHEDULE_DELETE, ScheduleParams(name=name))
    with pytest.raises(LookupError):
        await scheduler.schedule_delete(name)


@pytest.mark.skipif(CURRENT_PLATFORM != Platform.WINDOWS, reason="made with schtasks, as another program would")
async def test_a_task_made_by_something_else_is_not_replaced(run, name):
    made = ["schtasks", "/create", "/tn", name, "/tr", COMMAND, "/sc", "DAILY", "/st", "03:17"]
    code, out, err = await run_command(made)
    assert code == 0, err or out
    with pytest.raises(ValueError, match="Choose another name"):
        await scheduler.schedule_create(name, COMMAND, FORMS[2])
    assert (await scheduler.observe_schedule(name)).form == schedule_form.parse(FORMS[3])
    await run(ActionType.SCHEDULE_DELETE, ScheduleParams(name=name))
