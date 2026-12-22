"""The executor's model router: wired in by set_model_router, and optional for the two steps that use it."""

import json
from pathlib import Path

import pytest

import pilot.system.code_exec as code_exec
import pilot.system.sandbox_exec as sandbox_exec
from pilot.actions import Action, ActionType, CodeExecParams, LogAnalyzeParams
from pilot.agents.executor import Executor
from pilot.security.audit import AuditLogger
from pilot.security.permissions import PermissionChecker
from pilot.security.validator import ActionValidator


class _FakeRouter:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[tuple[object, dict]] = []

    async def generate(self, prompt, **kwargs) -> str:
        self.calls.append((prompt, kwargs))
        return self.reply


def _executor(default_config, tmp_path: Path) -> Executor:
    return Executor(
        default_config,
        ActionValidator(default_config),
        PermissionChecker(default_config),
        AuditLogger(audit_file=tmp_path / "audit.log"),
    )


def _log_action(tmp_path: Path) -> Action:
    log = tmp_path / "auth.log"
    log.write_text(
        "May 25 14:03:15 server sshd[1235]: Failed password for admin from 192.0.2.10 port 49152 ssh2\n",
        encoding="utf-8",
    )
    return Action(
        action_type=ActionType.LOG_ANALYZE,
        parameters=LogAnalyzeParams(log_path=str(log), llm_contextual=True),
    )


async def test_log_analyze_fills_the_contextual_part_from_the_router(default_config, tmp_path):
    executor = _executor(default_config, tmp_path)
    router = _FakeRouter("Invented incident report.")
    executor.set_model_router(router)

    report = json.loads(await executor._exec_log_analyze(_log_action(tmp_path)))

    assert report["contextual_analysis"] == "Invented incident report."
    assert "contextual_analysis_note" not in report
    assert len(router.calls) == 1


async def test_log_analyze_without_a_router_returns_the_report_and_says_so(default_config, tmp_path):
    executor = _executor(default_config, tmp_path)

    report = json.loads(await executor._exec_log_analyze(_log_action(tmp_path)))

    assert report["summary"].startswith("Log analysis completed")
    assert "contextual_analysis" not in report
    assert "no contextual analysis" in report["contextual_analysis_note"]


def _failing_code_run(monkeypatch) -> list[str]:
    runs: list[str] = []

    async def fake_execute_code(code, language, timeout, sandbox_cfg=None):
        runs.append(code)
        return "ERROR: invented failure" if len(runs) == 1 else "fixed output"

    monkeypatch.setattr(code_exec, "execute_code", fake_execute_code)
    monkeypatch.setattr(sandbox_exec, "isolation_available", lambda: True)
    return runs


def _code_action() -> Action:
    return Action(action_type=ActionType.CODE_EXECUTE, parameters=CodeExecParams(code="print(1)"))


async def test_code_fix_is_skipped_without_a_router(default_config, tmp_path, monkeypatch):
    runs = _failing_code_run(monkeypatch)
    executor = _executor(default_config, tmp_path)

    with pytest.raises(RuntimeError, match="invented failure"):
        await executor._exec_code_execute(_code_action())

    assert len(runs) == 1


async def test_code_fix_uses_the_router_when_there_is_one(default_config, tmp_path, monkeypatch):
    runs = _failing_code_run(monkeypatch)
    executor = _executor(default_config, tmp_path)
    router = _FakeRouter("print(2)")
    executor.set_model_router(router)

    assert await executor._exec_code_execute(_code_action()) == "fixed output"
    assert len(runs) == 2
    assert "print(2)" in runs[1]
