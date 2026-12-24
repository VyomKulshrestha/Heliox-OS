"""What a person says or types is logged with secrets left out, on every path.

``LogFilter`` sits on the handlers, where every logging call passes, so the rule holds for each value a call logs
(words, a model's reply, a command line, a page's text, an error that quotes any of them) and needs nothing at the
call. Each secret becomes "[left out: a PIN]" (pilot.conversation.withheld) and each secret web address is masked
(pilot.security.secret_urls). Numbers and the message's own words stay as they are.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any

from pilot.security.secret_urls import SecretUrlFilter, redact_text

UNREADABLE = "[left out]"  # a value the rule could not be run on is not written
_ENTRY = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\S* \[[^\]]*\] [A-Z]+: )(.*)$", re.DOTALL)


def logged_text(text: str) -> str:
    """The words as a log may hold them."""
    try:
        # Imported here: the first line of a log must not wait for the conversation package to load.
        from pilot.conversation.withheld import for_log

        return for_log(text)
    except Exception:
        return UNREADABLE


def logged_value(value: Any) -> Any:
    """One value of a logging call. What holds no secret is returned as it is, so "%d" and "%r" print as before."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return logged_text(value)
    if type(value) in (list, tuple, set, frozenset):
        return type(value)(logged_value(item) for item in value)
    if type(value) is dict:
        return {key: logged_value(item) for key, item in value.items()}
    try:
        text = str(value)
    except Exception:
        return value  # logging reports a value that cannot be printed
    kept = logged_text(text)
    return value if kept == text else kept


def logged_traceback(text: str) -> str:
    """A traceback: its file lines keep their line numbers, every other line goes through the rule."""
    return "\n".join(
        line if line.startswith('  File "') or line.startswith("Traceback ") else logged_text(line)
        for line in text.split("\n")
    )


def logged_line(line: str) -> str:
    """One line of a log file already written, by this version or an older one."""
    entry = _ENTRY.match(line)
    kept = entry.group(1) + logged_text(entry.group(2)) if entry else logged_traceback(line)
    return redact_text(kept) or ""


class LogFilter(SecretUrlFilter):
    """Leaves secrets out of a record's values and traceback, then masks its secret web addresses."""

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "secrets_left_out", False):
            return True  # another handler's filter already did: once is enough, and the message is whole by now
        if isinstance(record.args, Mapping):
            record.args = {key: logged_value(value) for key, value in record.args.items()}
        elif record.args:
            record.args = tuple(logged_value(value) for value in record.args)
        else:
            record.msg = logged_value(record.msg)  # an f-string or an exception: the values are in the message
        kept = super().filter(record)
        if record.exc_text:
            record.exc_text = logged_traceback(record.exc_text)
        record.secrets_left_out = True
        return kept


def filter_handlers() -> None:
    """Put the rule on every handler of this process's root logger. Called right after ``logging.basicConfig``."""
    for handler in logging.getLogger().handlers:
        handler.addFilter(LogFilter())


__all__ = ["LogFilter", "filter_handlers", "logged_line", "logged_text", "logged_traceback", "logged_value"]
