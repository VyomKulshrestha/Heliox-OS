"""Does a request ask for more than the one thing a shortcut answers?

A shortcut (a plan or an answer made in code, without the planner's model) answers a request only when it covers the
whole of it. "Read a.txt and write a summary of it to b.txt" is not a read of a.txt: the second half would be lost and
the reply would still say it went well. ``second_job`` finds that second half; ``only_reports`` says that what follows
a read asks for nothing but showing it. In doubt a request has more in it, and the planner gets it whole.

The words are English. A request in another language matches none of the shortcuts, which are English too.
"""

from __future__ import annotations

import re

_QUOTED = re.compile(r"\"[^\"\n]*\"|“[^”\n]*”|`[^`\n]*`|(?<![\w])'[^'\n]*'(?!\w)|```.*?```", re.DOTALL)
# A path or an address is one thing, whatever words are in it ("C:\\and then\\run.txt").
_PLACE = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+|(?<!\w)(?:[A-Za-z]:[\\/]|\\\\|~?/)\S+")
_JOB_VERBS = (
    "add|analy[sz]e|append|archive|arrange|ask|attach|back up|build|calculate|call|cancel|change|check|clean|clear|"
    "click|close|commit|compare|compress|convert|copy|count|create|delete|describe|disable|do|download|draft|drop|edit|"
    "email|empty|enable|erase|explain|export|extract|fetch|fill|find|fix|format|generate|get|give|go|import|insert|"
    "install|kill|launch|let|list|locate|lock|look|make|mail|merge|message|minimi[sz]e|maximi[sz]e|move|mute|navigate|"
    "note|notify|open|organi[sz]e|paste|pause|play|post|press|print|pull|push|put|quit|read|remind|remove|rename|"
    "replace|reply|report|restart|resume|run|save|schedule|scroll|search|select|send|set|share|show|shut|sort|speak|"
    "split|start|stop|store|summari[sz]e|switch|take|tell|text|translate|trash|turn|type|uninstall|unmute|unzip|update|"
    "upgrade|upload|use|visit|wait|watch|write|zip"
)
_FILL = (
    r"(?:(?:then|also|please|next|after that|afterwards|finally|now|just|first|can you|could you|would you|will you|"
    r"i want you to|i(?:'d| would) like you to|heliox|you),? )*"
)
_JOIN = r"(?:[,;]|[.!?](?= )|\band\b|\bthen\b|\bbut\b|\balso\b|\bplus\b|\bbefore you\b|\bafter that\b|&|\+)"
_SECOND = re.compile(rf"\s*{_JOIN},? ?{_FILL}(?:{_JOB_VERBS})\b(?!['’]s)", re.IGNORECASE)

_IT = r"(?:it|them|this|that|both|(?:the |its |their |his )?(?:whole |full |exact )?(?:contents?|text|output|results?|errors?|findings?|lines?))"
_NO_CHANGES = (
    r"(?:(?:do not|don'?t|never|without|not) (?:\w+ing|\w+)(?:(?:,? (?:or|and) |, )\w+)* "
    r"(?:anything(?: else)?|it|them|the file|any(?: other)? files?))"
)
_REPORTS = re.compile(
    r"^(?:[\s,.;!?]*(?:(?:and|then|but|also|please|thanks|thank you|just|for me|now|only)\b[\s,]*)*(?:"
    rf"(?:report|show|give|print|display|read|return)(?: me| us)? {_IT}(?: back)?(?: out loud| aloud)?"
    r"(?: (?:to me|here|in (?:the )?chat|on (?:the )?screen|exactly|verbatim|as it is))?"
    r"|(?:tell|show|let)(?: me| us)?(?: know| see)? (?:what (?:it|they|this|that)(?: \w+)? (?:says?|contains?|reads?|holds?)"
    r"|what(?:'?s| is) (?:in (?:it|there|them)|inside(?: it)?|there))"
    rf"|{_NO_CHANGES}|nothing else|read[- ]only))*[\s,.;!?]*(?:(?:please|thanks|thank you|for me|now)[\s,.;!?]*)*$",
    re.IGNORECASE,
)


def _bare(text: str) -> str:
    flat = str(text or "").replace("’", "'")
    flat = _PLACE.sub(
        lambda found: "PLACE" + "".join(re.findall(r"[,;.!?]+$", found.group(0))), _QUOTED.sub("QUOTE", flat)
    )
    return " ".join(flat.split())


def second_job(request: str) -> bool:
    """Whether ``request`` asks for another thing after its first: a joining word or mark and a second verb. What
    stands in quotes, in a path or in an address is not read, and a clause that only forbids ("and don't delete
    anything") is no job."""
    return _SECOND.search(_bare(request)) is not None


def first_job(request: str) -> tuple[str, str]:
    """The request's first job and the words after it ("" when it has one), both as the person wrote them."""
    text = str(request or "")
    masked = _QUOTED.sub(lambda found: "Q" * len(found.group(0)), text)
    masked = _PLACE.sub(lambda found: re.sub(r"[^,;.!?](?=.)|[,;.!?](?=.)", "P", found.group(0)), masked)
    found = _SECOND.search(masked)
    return (text[: found.start()], text[found.start() :]) if found else (text, "")


def only_reports(rest: str) -> bool:
    """Whether the words after a read ask for nothing more than showing what was read, or forbid something:
    "and tell me what it says", "and report the exact error without changing anything"."""
    return _REPORTS.match(" ".join(str(rest or "").replace("’", "'").split())) is not None


__all__ = ["first_job", "only_reports", "second_job"]
