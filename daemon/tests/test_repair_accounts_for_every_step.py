"""After a repair, the reply, the status and the receipt are about every step of what the person asked for
(pilot.agents.accounted): a step the second plan leaves out is named with its reason, never forgotten."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from pilot.actions import Action, ActionPlan, ActionResult, ActionType, ApiRequestParams, FileParams, VerificationResult
from pilot.agents.accounted import account, all_done, another_way_said, not_all_done
from pilot.agents.executor import Executor
from pilot.agents.left_out import NOT_STARTED, VALIDATION_FAILED
from pilot.conversation.layer import SPOKEN_WORD_CAP
from pilot.failure_sentences import FailureKind, classify
from pilot.response_contract import success_reply
from pilot.security.audit import AuditLogger
from pilot.security.permissions import PermissionChecker
from pilot.security.validator import ActionValidator
from tests.test_execute_tracked import _FakeWs, _server_ready_for_handle_execute
from tests.test_step_left_out import _read, _Verifier, _write, config  # noqa: F401 - a fixture


def _ok(action: Action, output: str = "Milk, eggs.") -> ActionResult:
    return ActionResult(action=action, success=True, output=output)


def _bad(action: Action, error: str, **more) -> ActionResult:
    return ActionResult(action=action, success=False, error=error, **more)


def _get(url: str, kind: ActionType = ActionType.API_REQUEST) -> Action:
    return Action(action_type=kind, target=url, parameters=ApiRequestParams(url=url))


# ── which steps were done ──


def test_a_step_no_later_step_did_is_missing_and_the_rest_is_done():
    write, read = _write("C:/p/a.txt"), _read("C:/d/list.txt")
    asked = [
        _bad(write, "Validation failed", executed=False, skip_reason=VALIDATION_FAILED),
        _bad(read, "Not started", executed=False, skip_reason=NOT_STARTED),
    ]
    later = _ok(_read("C:\\d\\list.txt"))
    found = account(asked, (), [later])
    assert found.missing == (0,) and found.steps == (asked[0], later) and found.done == [later] and found.helped


def test_the_same_step_again_and_another_way_are_told_apart():
    asked = [_bad(_read("C:/d/plan.docx"), "not text"), _bad(_get("https://a.example/x", ActionType.API_SCRAPE), "500")]
    parse = Action(action_type=ActionType.FILE_PARSE, target="p", parameters=FileParams(path="C:/d/plan.docx"))
    found = account(asked, (), [_ok(parse), _ok(_get("https://a.example/x", ActionType.API_SCRAPE))])
    assert found.missing == () and found.another_way == (0,)


@pytest.mark.parametrize(
    ("asked", "later"),
    [
        (_write("C:/p/a.txt"), _read("C:/p/a.txt")),  # a look at the file is not the write
        (_write("C:/p/a.txt"), _write("C:/p/b.txt")),
        (_read("C:/p/a.txt"), _read("C:/p/b.txt")),
        (_read("C:/p/a.txt"), Action(action_type=ActionType.FILE_LIST, target="p", parameters=FileParams(path="C:/p"))),
    ],
)
def test_a_step_on_something_else_does_not_stand_in(asked, later):
    found = account([_bad(asked, "no")], (), [_ok(later)])
    assert found.missing == (0,) and not found.helped and len(found.extra) == 1


def test_the_right_file_in_place_of_the_planners_guess_is_the_step_asked_for():
    guess, right = _bad(_read("C:/d/notes.txt"), "not found"), _ok(_read("C:/d/notes.md"))
    found = account([guess], (), [right], "Show me my notes file in C:/d")
    assert found.missing == () and found.another_way == ()
    assert account([guess], (), [right], "Show me C:/d/notes.txt").missing == (0,)  # they named that one


def test_a_step_that_went_well_the_first_time_is_done_and_one_the_check_refused_is_not():
    one, two = _ok(_write("C:/d/a.txt")), _ok(_write("C:/d/b.txt"))
    assert account([one, two], (1,), []).missing == (1,)
    again = _ok(_write("C:/d/b.txt"))
    assert account([one, two], (1,), [again]).done == [one, again]


# ── what is said ──


def test_the_reply_names_the_step_its_reason_and_the_rest():
    write = _write("C:/home/Private/a.txt")
    reason = r"Validation failed: Action [0]: Path C:\home\Private\a.txt is in protected folder C:\home\Private"
    asked = [
        _bad(write, reason, executed=False, skip_reason=VALIDATION_FAILED),
        _bad(_read("C:/d/list.txt"), "x", executed=False, skip_reason=NOT_STARTED),
    ]
    said = not_all_done(account(asked, (), [_ok(_read("C:/d/list.txt"))]), "write it and show me the list")
    assert said.shown == (
        "I couldn't write a.txt in Private: that folder is protected. You can change that in Settings, or choose "
        "another place. The other step is done.\nlist.txt: Milk, eggs."
    )
    assert said.spoken.startswith("I couldn't write a.txt in Private: that folder is protected.")
    assert classify(reason, platform="linux") is FailureKind.PROTECTED_FOLDER


def test_several_missing_steps_are_all_named():
    asked = [
        _bad(
            _write("/p/a.txt"), "Path /p/a.txt is in protected folder /p", executed=False, skip_reason=VALIDATION_FAILED
        ),
        _bad(_write("/d/b.txt"), "Not started", executed=False, skip_reason=NOT_STARTED),
        _bad(_read("/d/c.txt"), "Not started", executed=False, skip_reason=NOT_STARTED),
    ]
    said = not_all_done(account(asked, (), [_ok(_read("/d/c.txt"))]), "")
    assert "Not done either: file write, b.txt." in said.shown and "The other step is done." in said.shown
    assert "1 more step was not done." in said.spoken


def test_another_way_is_said_and_a_reply_about_the_last_plan_covers_the_first_steps():
    first = _bad(_read("/d/plan.docx"), "not a text file")
    parse = _ok(
        Action(action_type=ActionType.FILE_PARSE, target="/d/plan.docx", parameters=FileParams(path="/d/plan.docx"))
    )
    found = account([_ok(_write("/d/a.txt"), "Written 1 bytes"), first], (), [parse])
    plan = ActionPlan(actions=[parse.action], explanation="x")
    check = VerificationResult(passed=True, independently_observed_actions=[0])
    said = all_done(found, [parse], "", success_reply(plan, [parse], check, dry_run=False))
    assert "a.txt" in said.shown  # done in the first round, still in the reply
    both = another_way_said(found, [found.steps[0], first], said)
    assert "The first way did not work (I couldn't read plan.docx" in both.shown
    assert "so I did it with another step: file parse, plan.docx." in both.shown


# ── through the server ──


class _Repairs:
    """The first plan writes into a protected folder and reads; the plan after the error is ``repair``."""

    def __init__(self, first: ActionPlan, repair: ActionPlan) -> None:
        self.plans, self.errors = [first, repair], []

    async def plan(self, user_input, error_context="", **_kwargs):
        self.errors.append(error_context)
        return self.plans[min(len(self.errors), 2) - 1]


@pytest.fixture
def run(config, tmp_path):  # noqa: F811
    good = tmp_path / "shopping.txt"
    good.write_text("Milk, eggs.", encoding="utf-8")
    first = ActionPlan(actions=[_write(tmp_path / "private" / "a.txt"), _read(good)], explanation="x")
    executor = Executor(
        config, ActionValidator(config), PermissionChecker(config), AuditLogger(audit_file=tmp_path / "audit.jsonl")
    )

    async def go(repair: ActionPlan):
        server = _server_ready_for_handle_execute(executor, first)
        server.config = config
        server._permission_checker = PermissionChecker(config)
        server._verifier = _Verifier()
        server._task_receipts = MagicMock()
        server._planner = _Repairs(first, repair)

        async def approve(plan_id, shown_plan, ws, **kwargs):
            rows = set(range(len(shown_plan.actions)))
            return True, rows, rows

        server._wait_for_confirmation = approve
        return server, await server._handle_execute({"input": "write hello there and show me the list"}, _FakeWs())

    return go


async def test_a_repair_that_drops_the_step_does_not_end_in_success(run, tmp_path):
    server, reply = await run(ActionPlan(actions=[_read(tmp_path / "shopping.txt")], explanation="skipped the write"))
    assert reply["status"] == "partial_failure"
    assert reply["message"].startswith("I couldn't write a.txt in private: that folder is protected.")
    assert "The other step is done." in reply["message"] and "Milk, eggs." in reply["message"]
    assert [step["success"] for step in reply["results"]] == [False, True]
    assert reply["verification"]["failed_actions"] == [0]
    (kept,) = [
        c.args for c in server._task_receipts.record_action.call_args_list if c.args[3].skip_reason == VALIDATION_FAILED
    ]
    assert kept[2].parameters.path.endswith("a.txt")
    assert "protected" in server._planner.errors[1]


async def test_a_repair_that_only_looks_around_reports_the_first_failure(run, tmp_path):
    look = Action(action_type=ActionType.FILE_LIST, target=str(tmp_path), parameters=FileParams(path=str(tmp_path)))
    _server, reply = await run(ActionPlan(actions=[look], explanation="looked"))
    assert reply["status"] == "partial_failure" and "a.txt" in reply["message"]
    assert len(reply["results"]) == 2 and not any(step["success"] for step in reply["results"])


def test_the_spoken_form_starts_within_the_cap():
    asked = [_bad(_write("/p/a.txt"), "Path /p/a.txt is in protected folder /p", skip_reason=VALIDATION_FAILED)]
    said = not_all_done(account([*asked, _ok(_write("/d/b.txt"), "Written")], (), []), "")
    assert len(said.spoken.split()) <= SPOKEN_WORD_CAP + 15  # two or three sentences, the failure first
