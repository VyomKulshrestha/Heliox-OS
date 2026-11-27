"""Which skill code the person approved, and what a step needs to run a skill whose code they have not seen.

A skill is a ``.py`` file Heliox imports into its own process: the ones shipped with Heliox (``pilot/skills/bundled``)
and the ones in the skills folder of Heliox's config (``CONFIG_DIR/skills``), which the person puts there or a step
writes there (a shell command, a script, code: each asks every time). Imported code runs inside the daemon, with the
daemon's settings, its stored keys and the network within reach, so:

- a shipped skill, and a skill file whose sha256 matches the one recorded when the person approved it, loads at
  start and runs like any installed program (no card);
- any other skill file (new, or changed since it was approved, by the person or by a step of any task) is not
  imported: it waits (``SkillRegistry.pending``). A step that runs it asks every time; its card shows the code, or what
  changed since the approved version (``skill_card_line``), and pins the code it showed (``pin``). The step runs only
  that code: if the file changed after the card, it is refused. Running it records the approval.
- a background job does not run skills (``pilot.security.run_rules``); a trigger's stored step runs a skill only with
  the code its card showed.

The approvals are kept in ``DATA_DIR/skill_approvals.json``: for each file, the sha256 and the approved text (for the
next "what changed" card).
"""

from __future__ import annotations

import difflib
import hashlib
import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger("pilot.skills.approval")

BUNDLED_DIR = Path(__file__).resolve().parent / "bundled"
CARD_CODE_LIMIT = 6000

_registry: Any = None


def use_registry(registry: Any) -> None:
    """The skill registry the rules read (set when a registry loads)."""
    global _registry
    _registry = registry


def _store_path() -> Path:
    from pilot.config import DATA_DIR

    return DATA_DIR / "skill_approvals.json"


def _read_store() -> dict[str, dict[str, str]]:
    try:
        data = json.loads(_store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def file_hash(path: Path | str) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def is_bundled(path: Path | str) -> bool:
    try:
        return Path(path).resolve().parent == BUNDLED_DIR
    except OSError:
        return False


def is_approved(path: Path | str) -> bool:
    """A shipped skill, or a file whose code is the code the person approved."""
    if is_bundled(path):
        return True
    record = _read_store().get(str(Path(path).resolve()))
    current = file_hash(path)
    return bool(record and current and record.get("sha256") == current)


def record_approval(path: Path | str) -> None:
    """The person approved the code now in ``path``."""
    resolved = Path(path).resolve()
    data = resolved.read_bytes()
    store = _read_store()
    store[str(resolved)] = {"sha256": hashlib.sha256(data).hexdigest(), "source": data.decode("utf-8", "replace")}
    target = _store_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(store, indent=1), encoding="utf-8")
    temporary.replace(target)


def pending_path(skill_id: str) -> Path | None:
    """The file of a skill that waits for approval, or None."""
    pending = getattr(_registry, "pending", None) or {}
    path = pending.get(str(skill_id or "").strip())
    return Path(path) if path else None


def what_runs(path: Path) -> str:
    """The code to show: what changed since the approved version, or the whole file."""
    text = path.read_text(encoding="utf-8", errors="replace")
    before = (_read_store().get(str(path.resolve())) or {}).get("source")
    if before:
        diff = "".join(
            difflib.unified_diff(
                before.splitlines(keepends=True), text.splitlines(keepends=True), "approved", "now", n=2
            )
        )
        shown = f"What changed since you approved it:\n{diff}"
    else:
        shown = f"Its code:\n{text}"
    return shown if len(shown) <= CARD_CODE_LIMIT else shown[:CARD_CODE_LIMIT] + "\n(the rest is in " + str(path) + ")"


def skill_card_line(action: Any) -> str:
    """The card's line for a skill whose code the person has not approved, with that code; "" for an approved one."""
    path = pending_path(getattr(action.parameters, "skill_id", ""))
    if path is None:
        return ""
    try:
        shown = what_runs(path)
    except OSError:
        shown = f"Its file {path} could not be read."
    return (
        f"The skill in {path.name} is new or changed since you last approved it. It runs inside Heliox, with "
        f"Heliox's settings, its stored keys and the network within reach. {shown}"
    )


def pin(action: Any) -> None:
    """Record on the step the code its card shows now (a new or changed skill's sha256)."""
    params = getattr(action, "parameters", None)
    if getattr(action, "action_type", None) is None or params is None:
        return
    for step in getattr(params, "steps", None) or []:  # a trigger's stored steps
        pin(step)
    if not hasattr(params, "code_sha256"):
        return
    path = pending_path(getattr(params, "skill_id", ""))
    params.code_sha256 = file_hash(path) if path is not None else ""


def refusal(skill_id: str, pinned: str, approved_step: bool) -> tuple[Path | None, str]:
    """(the pending file, why it may not run) for a skill waiting for approval; (None, "") for an approved skill."""
    path = pending_path(skill_id)
    if path is None:
        return None, ""
    if not approved_step or not pinned:
        return path, (
            f"The skill {skill_id!r} is new or changed since you approved it, so it runs only after you approve its "
            "code on the card."
        )
    if file_hash(path) != pinned:
        return path, f"The skill {skill_id!r} changed after its card showed the code, so it did not run."
    return path, ""


__all__ = ["is_approved", "pin", "record_approval", "refusal", "skill_card_line", "use_registry", "what_runs"]
