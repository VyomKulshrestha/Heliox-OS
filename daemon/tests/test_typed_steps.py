"""Plan steps written in the form Heliox's own actions take (pilot.agents.typed_steps). No model, no network."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from pilot.actions import Action, ActionPlan, ActionResult, ActionType, GitParams
from pilot.agents.planner import Planner
from pilot.agents.typed_steps import repository_files
from pilot.config import PilotConfig
from pilot.result_sentences import effect_said, step_said
from pilot.security.sanitizer import SanitizationError, Sanitizer


def planned(actions: list[dict], request: str = "do it") -> ActionPlan:
    planner = Planner(MagicMock(), MagicMock())
    return planner._parse_response(json.dumps({"explanation": "x", "actions": actions}), request)


# ── git steps: file names in the repository ─────────────────────────────────────────────────────────────────────


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    folder = tmp_path / "repo"
    (folder / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main", str(folder)], check=True, capture_output=True)
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "t"), ("commit.gpgsign", "false")):
        subprocess.run(["git", "-C", str(folder), "config", key, value], check=True, capture_output=True)
    (folder / "README.md").write_text("# one\n", encoding="utf-8")
    (folder / "src" / "a.py").write_text("print(1)\n", encoding="utf-8")
    return folder


def _git_step(kind: str, repo: Path, files: list[str]) -> dict:
    parameters = {"repo_path": str(repo), "files": files, "message": "Update readme"}
    return {"action_type": kind, "target": str(repo), "parameters": parameters}


@pytest.mark.parametrize("kind", ["git_stage", "git_commit"])
def test_a_relative_file_is_the_full_path_in_the_plan_the_card_shows(repo, kind):
    plan = planned([_git_step(kind, repo, ["README.md", "src/a.py"])])
    assert plan.actions[0].parameters.files == [str(repo / "README.md"), str(repo / "src" / "a.py")]
    check = Sanitizer(PilotConfig())
    for name in plan.actions[0].parameters.files:
        check.validate_path(name, 0)


@pytest.mark.parametrize("name", ["../outside.txt", "src/../../outside.txt", "..", "~/notes.txt", ":(top)", "*.py"])
def test_a_name_that_leaves_the_repository_or_is_a_pattern_is_still_refused(repo, name):
    files = planned([_git_step("git_stage", repo, [name])]).actions[0].parameters.files
    assert files == [name]
    with pytest.raises(SanitizationError):
        Sanitizer(PilotConfig()).validate_path(files[0], 0)


def test_a_link_out_of_the_repository_is_still_refused(repo, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("x", encoding="utf-8")
    link = repo / "linked"
    if os.name == "nt":  # a junction needs no special right
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    try:
        assert repository_files(str(repo), ["linked/secret.txt"]) == ["linked/secret.txt"]
    finally:
        os.rmdir(link) if os.name == "nt" else link.unlink()


def test_full_paths_and_a_step_without_a_repository_folder_stay_as_written(repo, tmp_path):
    elsewhere = str(tmp_path / "x.txt")
    assert repository_files(str(repo), [elsewhere, ""]) == [elsewhere, ""]
    assert repository_files(".", ["README.md"]) == ["README.md"]
    assert repository_files("", ["README.md"]) == ["README.md"]


def test_a_trigger_s_git_step_is_read_the_same_way(repo):
    step = {
        "action_type": "trigger_create",
        "target": "t",
        "parameters": {
            "name": "t",
            "trigger_type": "file_modified",
            "condition": {"path": str(repo / "README.md")},
            "action_command": "stage it",
            "steps": [_git_step("git_stage", repo, ["README.md"])],
        },
    }
    assert planned([step]).actions[0].parameters.steps[0].parameters.files == [str(repo / "README.md")]


@pytest.mark.asyncio
async def test_stage_and_commit_by_relative_name_work_the_first_time(repo):
    from pilot.agents.git_agent import GitAgent

    for kind in ("git_stage", "git_commit"):
        action = planned([_git_step(kind, repo, ["README.md"])]).actions[0]
        done = await GitAgent(repo_path=str(repo)).execute(kind, action.parameters.model_dump())
        assert done["success"], done
        said = step_said(ActionResult(action=action, success=True, output=json.dumps(done))).spoken
        assert said == (
            "Staged README.md in repo."
            if kind == "git_stage"
            else 'Committed 1 file to repo on main: "Update readme".'
        )


def test_the_whole_repository_is_still_called_every_change(repo):
    action = planned([_git_step("git_stage", repo, ["."])]).actions[0]
    assert action.parameters.files == [str(repo)]
    assert effect_said(action).shown == "Stage every change in repo."
    assert step_said(ActionResult(action=action, success=True, output="{}")).spoken == "Staged every change in repo."
    one = Action(
        action_type=ActionType.GIT_STAGE,
        target=str(repo),
        parameters=GitParams(repo_path=str(repo), files=[str(repo / "README.md")]),
    )
    assert effect_said(one).shown == "Stage README.md in repo."
