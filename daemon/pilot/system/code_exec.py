"""Code Generation & Dynamic Execution — run arbitrary code safely.

Generate and execute Python/PowerShell/Bash scripts on the fly.
All execution goes to the SecureExecutionSandbox layer (pilot.system.sandbox_exec says what each backend
isolates); only sandbox_mode='none' runs code directly.

Supports sandboxed execution, output capture, and timeout control.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import tempfile

from pilot.security.child_env import child_environment
from pilot.system.sandbox_exec import SandboxConfig, SecureExecutionSandbox
from pilot.timeouts import bounded

logger = logging.getLogger("pilot.system.code_exec")

# Module-level sandbox instance — initialised lazily via _get_sandbox()
_sandbox: SecureExecutionSandbox | None = None


def _get_sandbox(sandbox_cfg: SandboxConfig | None = None) -> SecureExecutionSandbox:
    """Return (and lazily create) the module-level sandbox instance.

    If *sandbox_cfg* is provided the sandbox is (re-)initialised with it.
    This allows the Executor to push the live config down on first use.
    """
    global _sandbox
    if sandbox_cfg is not None or _sandbox is None:
        cfg = sandbox_cfg or SandboxConfig()
        _sandbox = SecureExecutionSandbox(cfg)
    return _sandbox


# ---------------------------------------------------------------------------
# Public helpers — called by the Executor
# ---------------------------------------------------------------------------


async def execute_python(
    code: str,
    timeout: int = 30,
    capture_output: bool = True,
    sandbox_cfg: SandboxConfig | None = None,
    require_isolation: bool = False,
) -> str:
    """Execute Python code and return the output.

    Runs in the resolved sandbox backend; a direct subprocess only when sandbox_mode is 'none'. With
    ``require_isolation`` only an isolating backend runs it (``pilot.system.sandbox_exec.backend_isolates``).
    """
    sandbox = _get_sandbox(sandbox_cfg)
    result = await sandbox.run(code, "python", require_isolation=require_isolation)
    if result is not None:
        return result

    # sandbox_mode='none' — legacy direct execution
    return await _direct_python(code, timeout, capture_output)


async def execute_powershell(
    code: str,
    timeout: int = 30,
    sandbox_cfg: SandboxConfig | None = None,
    require_isolation: bool = False,
) -> str:
    """Execute PowerShell code and return the output."""
    sandbox = _get_sandbox(sandbox_cfg)
    result = await sandbox.run(code, "powershell", require_isolation=require_isolation)
    if result is not None:
        return result

    return await _direct_powershell(code, timeout)


async def execute_bash(
    code: str,
    timeout: int = 30,
    sandbox_cfg: SandboxConfig | None = None,
    require_isolation: bool = False,
) -> str:
    """Execute Bash code and return the output."""
    sandbox = _get_sandbox(sandbox_cfg)
    result = await sandbox.run(code, "bash", require_isolation=require_isolation)
    if result is not None:
        return result

    return await _direct_bash(code, timeout)


async def execute_code(
    code: str,
    language: str = "python",
    timeout: int = 30,
    sandbox_cfg: SandboxConfig | None = None,
    require_isolation: bool = False,
) -> str:
    """Execute code in the specified language.

    language: 'python', 'powershell', 'bash', 'cmd', 'javascript'

    Every language goes to the resolved sandbox backend; only sandbox_mode 'none' runs it directly. With
    ``require_isolation`` a backend that does not isolate runs nothing and the answer is an ERROR line
    (``pilot.system.sandbox_exec.isolation_refusal``).
    """
    language = language.lower().strip()
    isolated = require_isolation

    if language in ("python", "py", "python3"):
        return await execute_python(code, timeout, sandbox_cfg=sandbox_cfg, require_isolation=isolated)
    elif language in ("powershell", "ps1", "pwsh"):
        return await execute_powershell(code, timeout, sandbox_cfg=sandbox_cfg, require_isolation=isolated)
    elif language in ("bash", "sh", "shell"):
        return await execute_bash(code, timeout, sandbox_cfg=sandbox_cfg, require_isolation=isolated)
    elif language in ("cmd", "batch", "bat"):
        sandbox = _get_sandbox(sandbox_cfg)
        result = await sandbox.run(code, "cmd", require_isolation=isolated)
        if result is not None:
            return result
        return await _execute_cmd(code, timeout)
    elif language in ("javascript", "js", "node"):
        sandbox = _get_sandbox(sandbox_cfg)
        result = await sandbox.run(code, "javascript", require_isolation=isolated)
        if result is not None:
            return result
        return await _execute_node(code, timeout)
    else:
        raise ValueError(f"Unsupported language: {language}. Use: python, powershell, bash, cmd, javascript")


async def generate_and_execute(
    task_description: str,
    language: str = "python",
    timeout: int = 30,
    sandbox_cfg: SandboxConfig | None = None,
) -> str:
    """Generate code from a task description using the LLM, then execute it.

    Nobody sees this code before it runs, so it runs only in a backend that isolates it
    (``require_isolation``); anywhere else the answer is an ERROR line with the code.
    """
    try:
        from pilot.models.ollama import OllamaClient

        client = OllamaClient()
        if not await client.is_available():
            return "ERROR: Ollama not available for code generation"

        models = await client.list_models()
        if not models:
            return "ERROR: No models available"

        model = models[0]  # Use whatever's available

        prompt = (
            f"Write a {language} script that accomplishes the following task:\n"
            f"{task_description}\n\n"
            f"RULES:\n"
            f"- Output ONLY the code, no explanations\n"
            f"- No markdown code fences\n"
            f"- The script should print its results to stdout\n"
            f"- Handle errors gracefully\n"
            f"- Keep it concise and efficient"
        )

        code = await client.generate(
            model,
            prompt,
            system=f"You are a {language} code generator. Output ONLY executable code.",
            temperature=0.1,
        )

        # Clean up — remove markdown fences if the model added them
        code = code.strip()
        if code.startswith("```"):
            lines = code.split("\n")
            code = "\n".join(lines[1:])  # Remove first line
        if code.endswith("```"):
            code = code[:-3].rstrip()

        result = await execute_code(code, language, timeout, sandbox_cfg=sandbox_cfg, require_isolation=True)
        if result.strip().upper().startswith("ERROR:"):
            # Keep the backend's failure first, where the executor looks for it.
            return f"{result.strip()}\n\n[GENERATED CODE]\n{code}"
        return f"[GENERATED CODE]\n{code}\n\n[OUTPUT]\n{result}"

    except Exception as e:
        return f"ERROR: Code generation failed: {e}"


# ---------------------------------------------------------------------------
# Direct (unsandboxed) execution — used only when sandbox_mode='none'
# ---------------------------------------------------------------------------


async def _direct_python(code: str, timeout: int, capture_output: bool) -> str:
    """Execute Python code directly in a subprocess (no sandbox)."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False, encoding="utf-8") as f:
        f.write(code)
        script_path = f.name

    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            script_path,
            env=child_environment(),
            stdout=asyncio.subprocess.PIPE if capture_output else None,
            stderr=asyncio.subprocess.PIPE if capture_output else None,
        )
        try:
            stdout, stderr = await bounded(proc.communicate(), timeout=timeout)
        except TimeoutError:
            proc.kill()
            return f"ERROR: Script timed out after {timeout}s"

        output = ""
        if stdout:
            output += stdout.decode("utf-8", errors="replace")
        if stderr:
            err = stderr.decode("utf-8", errors="replace")
            if err.strip():
                output += f"\n[STDERR]\n{err}"
        if proc.returncode != 0:
            output += f"\n[EXIT CODE: {proc.returncode}]"

        return output.strip() or "(no output)"
    finally:
        os.unlink(script_path)


async def _direct_powershell(code: str, timeout: int) -> str:
    """Execute PowerShell code directly (no sandbox)."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".ps1", delete=False, encoding="utf-8") as f:
        f.write(code)
        script_path = f.name

    try:
        shell = "pwsh" if os.path.exists("C:/Program Files/PowerShell") else "powershell"
        proc = await asyncio.create_subprocess_exec(
            shell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            script_path,
            env=child_environment(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await bounded(proc.communicate(), timeout=timeout)
        except TimeoutError:
            proc.kill()
            return f"ERROR: Script timed out after {timeout}s"

        output = ""
        if stdout:
            output += stdout.decode("utf-8", errors="replace")
        if stderr:
            err = stderr.decode("utf-8", errors="replace")
            if err.strip():
                output += f"\n[STDERR]\n{err}"

        return output.strip() or "(no output)"
    finally:
        os.unlink(script_path)


async def _direct_bash(code: str, timeout: int) -> str:
    """Execute Bash code directly (no sandbox)."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".sh", delete=False, encoding="utf-8") as f:
        f.write("#!/bin/bash\nset -e\n" + code)
        script_path = f.name

    try:
        os.chmod(script_path, 0o755)
        proc = await asyncio.create_subprocess_exec(
            "bash",
            script_path,
            env=child_environment(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await bounded(proc.communicate(), timeout=timeout)
        except TimeoutError:
            proc.kill()
            return f"ERROR: Script timed out after {timeout}s"

        output = ""
        if stdout:
            output += stdout.decode("utf-8", errors="replace")
        if stderr:
            err = stderr.decode("utf-8", errors="replace")
            if err.strip():
                output += f"\n[STDERR]\n{err}"

        return output.strip() or "(no output)"
    finally:
        os.unlink(script_path)


async def _execute_cmd(code: str, timeout: int = 30) -> str:
    """Execute Windows CMD batch script directly (no sandbox)."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".cmd", delete=False, encoding="utf-8") as f:
        f.write("@echo off\n" + code)
        script_path = f.name

    try:
        from pilot.system.command_line import UnsafeCommandLine, batch_file_command

        try:
            command = batch_file_command(script_path)
        except UnsafeCommandLine as refusal:
            return f"ERROR: {refusal}"
        proc = await asyncio.create_subprocess_exec(
            *command,
            env=child_environment(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await bounded(proc.communicate(), timeout=timeout)
        except TimeoutError:
            proc.kill()
            return f"ERROR: Script timed out after {timeout}s"

        output = ""
        if stdout:
            output += stdout.decode("utf-8", errors="replace")
        if stderr:
            output += stderr.decode("utf-8", errors="replace")
        return output.strip() or "(no output)"
    finally:
        os.unlink(script_path)


async def _execute_node(code: str, timeout: int = 30) -> str:
    """Execute JavaScript via Node.js directly (no sandbox)."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".js", delete=False, encoding="utf-8") as f:
        f.write(code)
        script_path = f.name

    try:
        proc = await asyncio.create_subprocess_exec(
            "node",
            script_path,
            env=child_environment(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await bounded(proc.communicate(), timeout=timeout)
        except TimeoutError:
            proc.kill()
            return f"ERROR: Script timed out after {timeout}s"

        output = ""
        if stdout:
            output += stdout.decode("utf-8", errors="replace")
        if stderr:
            output += stderr.decode("utf-8", errors="replace")
        return output.strip() or "(no output)"
    finally:
        os.unlink(script_path)
