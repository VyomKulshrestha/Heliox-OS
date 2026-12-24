"""Public evidence must stay generated from current repository authorities."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

from pilot.actions import ActionType


def _generate(repo_root: Path, output: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            str(repo_root / "scripts" / "generate_public_proof.py"),
            "--output",
            str(output),
        ],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )


def test_public_proof_exposes_evidence_boundaries(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    latest_software_evidence = sorted((repo_root / "docs" / "evidence").glob("software-benchmarks-*.json"))[-1].name
    output = tmp_path / "proof.md"
    _generate(repo_root, output)
    text = output.read_text(encoding="utf-8")

    assert "162" in text
    assert "executor result without an independent post-condition" in text
    assert "not proven live brain control" in text
    assert "result is intentionally linked rather than copied as “green”" in text
    assert "f2df192" in text
    assert "59/59 cases" in text
    assert "25,200 training" in text
    assert "Event-loop responsiveness" in text
    assert latest_software_evidence in text
    assert "Subscription-backed planning" in text
    assert "3/3 fixed planning cases" in text
    assert "side-effect-free planning only; no action was executed" in text
    assert "subscription-planning-codex-2026-08-16.json" in text
    assert "simulated users only; tuning families, in-sample; no claim about people" in text
    assert "does not beat the plain interface for every simulated family" in text
    assert "No model was promoted by this benchmark" in text


def test_committed_public_proof_is_current(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    output = tmp_path / "proof.md"
    _generate(repo_root, output)
    # Line endings depend on the platform and checkout settings, not on the evidence.
    generated = output.read_bytes().replace(b"\r\n", b"\n")
    assert generated == (repo_root / "proof.md").read_bytes().replace(b"\r\n", b"\n")


def test_current_source_documentation_matches_runtime_contracts() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    capabilities = json.loads((repo_root / "capabilities.json").read_text(encoding="utf-8"))
    action_count = len(ActionType)
    independent_count = capabilities["summary"]["independent_postcondition_verifiers"]

    readme = (repo_root / "README.md").read_text(encoding="utf-8")
    daemon_readme = (repo_root / "daemon" / "README.md").read_text(encoding="utf-8")
    architecture = (repo_root / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
    neural = (repo_root / "docs" / "NEURAL_INTENT.md").read_text(encoding="utf-8")
    ipc = (repo_root / "IPC_MESSAGE_FORMATS.md").read_text(encoding="utf-8")

    assert f"{action_count} declared action types" in readme
    effect_count = capabilities["summary"].get("effect_actions", action_count)
    declared_count = capabilities["summary"].get("declared_postcondition_verifiers", 0)
    assert f"The other {effect_count - independent_count - declared_count}" in readme
    assert f"{action_count}-action system interface" in daemon_readme
    assert "system_health_review" in architecture
    assert "OpenRouter" in architecture
    assert "stage up to eight explicit autonomous goals" in neural

    server_tree = ast.parse((repo_root / "daemon" / "pilot" / "server.py").read_text(encoding="utf-8"))
    handler_counts = [
        len(node.value.keys)
        for node in ast.walk(server_tree)
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Dict)
        and any(isinstance(target, ast.Attribute) and target.attr == "_handlers" for target in node.targets)
    ]
    assert len(handler_counts) == 1
    assert f"**{handler_counts[0]} WebSocket RPC methods**" in ipc
    assert f"**{action_count} action" in ipc


def test_ipc_tier_table_matches_the_capability_catalog() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    catalog = json.loads((repo_root / "capabilities.json").read_text(encoding="utf-8"))
    ipc = (repo_root / "IPC_MESSAGE_FORMATS.md").read_text(encoding="utf-8")
    in_catalog: dict[str, list[str]] = {}
    for action in catalog["actions"]:
        in_catalog.setdefault(action["permission"]["name"], []).append(action["id"])

    rows = re.findall(r"^\| (Read-only|User write|System modify|Destructive) \((\d+)\) \| (.+) \|$", ipc, re.MULTILINE)
    in_table = {
        label.lower().replace("-", "_").replace(" ", "_"): re.findall(r"`(\w+)`", ids) for label, _, ids in rows
    }

    assert {tier: sorted(ids) for tier, ids in in_table.items()} == {t: sorted(i) for t, i in in_catalog.items()}
    assert [int(count) for _, count, _ in rows] == [len(ids) for ids in in_table.values()]
