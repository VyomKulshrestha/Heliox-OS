"""The environment a process started for a step gets: the person's ordinary environment, nothing Heliox holds.

Every place a step starts a process uses ``child_environment`` (``pilot.system.platform_detect.run_command`` by
default, the launcher, the pseudo-terminal, the direct code runners, git, apt, dbus and gsettings); a contract test
(tests/test_step_process_rules_contract.py) walks the source tree and fails when a new process start passes no
environment of its own and is not listed as one of Heliox's own fixed commands.

Kept: the person's ordinary variables (PATH, HOME and the profile folders, locale, time zone, terminal, display,
the SSH agent socket, the proxy settings they set in Heliox or the system, and every variable of their own that no
rule below names).

Left out:
- secrets by name (``SECRET_WORDS``: key, token, secret, password, credential, auth, cookie and the like) and the
  model providers' variables (``PROVIDER_PREFIXES``), whatever their value: the daemon reads provider keys into such
  variables, and a command the person approved has no need of them;
- Heliox's own variables (``HELIOX_*``, ``PILOT_*``, the test markers, ``VIRTUAL_ENV`` of Heliox's own Python) and
  the folders of Heliox's own Python on PATH;
- any variable changed in this process since it started, unless it is a proxy setting or the current task set it
  with an env_set step (``note_set``): one task's variables never reach another task's commands, and Heliox's own
  later changes (a graphics library folder on PATH, an offline switch) never reach the person's.

A variable the current task set itself is kept even when its name looks like a secret: the person approved setting
it for the commands that follow.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping

SECRET_WORDS = re.compile(
    r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|CREDENTIAL|COOKIE|PRIVATE|_AUTH|AUTH_|BEARER|SIGNATURE)",
    re.IGNORECASE,
)
# Names that hold no secret although a word above appears in them: the person's ordinary desktop and agent sockets.
ORDINARY_NAMES = frozenset(
    {"SSH_AUTH_SOCK", "XAUTHORITY", "GPG_AGENT_INFO", "DBUS_SESSION_BUS_ADDRESS", "XDG_SESSION_TYPE",
     "XDG_SESSION_ID", "XDG_SESSION_DESKTOP", "XDG_SESSION_CLASS", "DESKTOP_SESSION", "SESSIONNAME",
     "KEYBOARD_LAYOUT"}
)  # fmt: skip
PROVIDER_PREFIXES = (
    "OPENAI_", "ANTHROPIC_", "CLAUDE_", "GEMINI_", "GOOGLE_API", "GOOGLE_APPLICATION_CREDENTIALS", "GROQ_",
    "MISTRAL_", "COHERE_", "DEEPSEEK_", "OPENROUTER_", "AZURE_OPENAI", "XAI_", "TOGETHER_", "PERPLEXITY_",
    "FIREWORKS_", "REPLICATE_", "HF_", "HUGGING", "ELEVENLABS_", "DEEPGRAM_", "VOYAGE_", "CEREBRAS_",
)  # fmt: skip
HELIOX_PREFIXES = ("HELIOX_", "PILOT_", "PYTEST_", "COV_CORE_")
HELIOX_NAMES = frozenset({"VIRTUAL_ENV", "PYTHONHOME", "HF_HUB_OFFLINE", "PULSE_SOURCE", "TRANSFORMERS_OFFLINE"})
PROXY_NAMES = frozenset(
    name
    for base in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "FTP_PROXY")
    for name in (base, base.lower())
)

# The environment this process started with, before Heliox or any task changed it.
_STARTUP: dict[str, str] = dict(os.environ)
# Variables a task set with an env_set step: name -> (task, value).
_SET_BY_TASK: dict[str, tuple[str, str]] = {}


def current_task() -> str:
    """The task a step belongs to: the experience context's task, else its plan."""
    try:
        from pilot.intelligence.experience import get_experience_context

        context = get_experience_context()
        return context.task_id or context.plan_id or ""
    except Exception:
        return ""


def note_set(name: str, value: str, task: str | None = None) -> None:
    """An env_set step set ``name``: later commands of the same task get it; no other task's do."""
    _SET_BY_TASK[name.upper() if os.name == "nt" else name] = (current_task() if task is None else task, value)


def _key(name: str) -> str:
    return name.upper() if os.name == "nt" else name


def leaves_out(name: str) -> bool:
    """Whether ``name`` is never passed to a step's process by its name alone (a secret, a provider's variable or one
    of Heliox's own)."""
    upper = name.upper()
    if upper in ORDINARY_NAMES or upper in PROXY_NAMES:
        return False
    if upper.startswith(HELIOX_PREFIXES) or upper in HELIOX_NAMES:
        return True
    if upper.startswith(PROVIDER_PREFIXES):
        return True
    return bool(SECRET_WORDS.search(upper))


def _own_python_folders() -> tuple[str, ...]:
    if sys.prefix == sys.base_prefix:
        return ()
    return (os.path.normcase(os.path.realpath(sys.prefix)),)


def _without_own_python(path: str) -> str:
    own = _own_python_folders()
    if not own:
        return path
    kept = []
    for entry in path.split(os.pathsep):
        resolved = os.path.normcase(os.path.realpath(entry)) if entry else entry
        if any(resolved == root or resolved.startswith(root + os.sep) for root in own):
            continue
        kept.append(entry)
    return os.pathsep.join(kept)


def child_environment(
    base: Mapping[str, str] | None = None,
    *,
    startup: Mapping[str, str] | None = None,
    task: str | None = None,
) -> dict[str, str]:
    """The environment for a process a step starts (the rules in this module's docstring). ``base`` is the
    environment now (``os.environ``), ``startup`` the one this process started with, ``task`` the current task."""
    now = dict(os.environ if base is None else base)
    began = _STARTUP if startup is None else dict(startup)
    task = current_task() if task is None else task
    own = {name for name, (setter, _value) in _SET_BY_TASK.items() if setter == task and task}
    started_keys = {_key(name): name for name in began}
    result: dict[str, str] = {}
    for name, value in now.items():
        key = _key(name)
        if key in own:
            result[name] = value
            continue
        if leaves_out(name):
            continue
        original_name = started_keys.get(key)
        original = began.get(original_name) if original_name is not None else None
        if value != original and name.upper() not in PROXY_NAMES:
            if original is None:
                continue  # set since start by Heliox or by another task
            value = original  # changed since start: the person's own value
        result[name] = value
    for path_name in [name for name in result if name.upper() == "PATH"]:
        result[path_name] = _without_own_python(result[path_name])
    return result


__all__ = ["child_environment", "current_task", "leaves_out", "note_set"]
