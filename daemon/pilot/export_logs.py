"""export_logs.py — Bundles the logs, the config and the state folder's small files into a zip for bug reports."""

from __future__ import annotations

import re
import zipfile
from datetime import datetime
from pathlib import Path

from pilot.config import CONFIG_FILE, LOG_FILE, STATE_DIR
from pilot.security.log_redaction import logged_line
from pilot.security.secret_urls import redact_text


def _redact_config(config_text: str) -> str:
    """Redact API keys, secrets and secret web addresses from config before including in zip."""
    redacted = re.sub(
        r"""(api_key|secret|token|password)\s*=\s*("[^"]*"|'[^']*')""",
        r'\1 = "[REDACTED]"',
        config_text,
        flags=re.IGNORECASE,
    )
    return redact_text(redacted) or ""


def _is_log(name: str) -> bool:
    """pilot.log and the older ones it rolled over to (pilot.log.1 to .3)."""
    return re.search(r"\.log(\.\d+)?$", name) is not None


def _add_log(zf: zipfile.ZipFile, log_file: Path, arcname: str) -> None:
    """A log file line by line, each with secrets left out: an older version may have written it."""
    info = zipfile.ZipInfo.from_file(log_file, arcname)
    info.compress_type = zf.compression
    with open(log_file, encoding="utf-8", errors="replace") as lines, zf.open(info, "w", force_zip64=True) as kept:
        for line in lines:
            kept.write((logged_line(line.rstrip("\n")) + "\n").encode("utf-8"))


def export_logs() -> Path:
    """Package the log files with secrets left out, config.toml with its secrets replaced, and the other files of the
    state folder (counts and the record of runs) into a zip on the Desktop."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    desktop = Path.home() / "Desktop"
    desktop.mkdir(parents=True, exist_ok=True)
    zip_path = desktop / f"heliox_bugreport_{timestamp}.zip"

    log_dir = STATE_DIR
    config_file = CONFIG_FILE

    files_added = 0

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # Add all log files
        if log_dir.exists():
            for log_file in sorted(log_dir.rglob("*")):
                if log_file.is_file():
                    arcname = "logs/" + log_file.relative_to(log_dir).as_posix()
                    if _is_log(log_file.name):
                        _add_log(zf, log_file, arcname)
                    else:
                        zf.write(log_file, arcname=arcname)
                    files_added += 1
        else:
            print(f"[warn] Log directory not found: {log_dir}")

        # Add redacted config.toml
        if config_file.exists():
            raw = config_file.read_text(encoding="utf-8", errors="replace")
            zf.writestr("config.toml", _redact_config(raw))
            files_added += 1
        else:
            print(f"[warn] Config file not found: {config_file}")

    print(f"[heliox] Bug report created: {zip_path} ({files_added} files)")
    return zip_path
