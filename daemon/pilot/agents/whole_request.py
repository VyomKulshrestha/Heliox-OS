"""Does a request ask for more than the one thing a shortcut answers?

A shortcut (a plan or an answer made in code, without the planner's model) answers a request only when it covers the
whole of it. "Read a.txt and write a summary of it to b.txt" is not a read of a.txt: the second half would be lost and
the reply would still say it went well. ``asks_for_more`` finds that second half; ``only_reports`` says that what follows
a read asks for nothing but showing it. In doubt a request has more in it, and the planner gets it whole.

The words are English. A request in another language matches none of the shortcuts, which are English too.
"""

from __future__ import annotations

import re

_QUOTED = re.compile(r"```.*?```|\"[^\"\n]*\"|“[^”\n]*”|`[^`\n]*`|(?<![\w])'[^'\n]*'(?!\w)", re.DOTALL)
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
_JOIN = r"(?:;|[.!?](?= )|\band\b|\bthen\b|\bbut\b|\balso\b|\bplus\b|\bbefore you\b|\bafter that\b|&|\+)"
_VERB = rf"{_FILL}(?P<verb>{_JOB_VERBS})\b(?!'s| not\b)"
_SECOND = re.compile(rf"\s*{_JOIN},? ?{_VERB}", re.IGNORECASE)
# A comma alone starts a second job only after a first one: "open notepad, type hello", never "during focus, tell me".
_AFTER_COMMA = re.compile(rf"\s*, ?{_VERB}", re.IGNORECASE)
_STARTS_A_JOB = re.compile(
    rf"^\W*(?:(?:hey|ok|okay|heliox|please|just|can you|could you|would you|will you),? )*"
    rf"(?:{_JOB_VERBS}|what|what's|when|where|where's|who|how|which)\b",
    re.IGNORECASE,
)

_IT = r"(?:it|them|this|that|both|(?:the |its |their |his )?(?:whole |full |exact )?(?:contents?|text|output|stdout|results?|errors?|findings?|lines?))"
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
    rf"|{_NO_CHANGES}|nothing else|read[- ]only))*[\s,.:;!?]*(?:(?:please|thanks|thank you|for me|now)[\s,.;!?]*)*$",
    re.IGNORECASE,
)


def _masked(request: str) -> str:
    """The request, as long as it was, with what stands in quotes, in a path or in an address made one word."""
    text = str(request or "").replace("’", "'")
    text = _QUOTED.sub(lambda found: "Q" * len(found.group(0)), text)
    # The mark after a path stays: "open C:\\a.txt, then ...".
    return re.sub(r"[\t\r\n]", " ", _PLACE.sub(lambda found: re.sub(r".(?=.)|[^,;.!?]", "P", found.group(0)), text))


def later_verbs(request: str) -> list[str]:
    """The verb of each job after the first, in order, in lower case. A clause that only forbids ("and do not delete
    anything") is no job."""
    text = _masked(request)
    found = list(_SECOND.finditer(text))
    if _STARTS_A_JOB.match(text):
        found += _AFTER_COMMA.finditer(text)
    return [match["verb"].casefold() for match in sorted(found, key=lambda match: match.start("verb"))]


def first_job(request: str) -> tuple[str, str]:
    """The request's first job and the words after it ("" when it has one), both as the person wrote them."""
    whole, text = str(request or ""), _masked(request)
    starts = [found.start()] if (found := _SECOND.search(text)) else []
    if _STARTS_A_JOB.match(text) and (found := _AFTER_COMMA.search(text)):
        starts.append(found.start())
    return (whole[: min(starts)], whole[min(starts) :]) if starts else (whole, "")


def asks_for_more(request: str) -> bool:
    """Whether ``request`` asks for another thing after its first. Showing the first one's result, or a clause that
    forbids something, is nothing more."""
    _first, rest = first_job(request)
    return bool(rest) and not only_reports(rest)


def only_reports(rest: str) -> bool:
    """Whether the words after a read ask for nothing more than showing what was read, or forbid something:
    "and tell me what it says", "and report the exact error without changing anything"."""
    return _REPORTS.match(" ".join(str(rest or "").replace("’", "'").split())) is not None


__all__ = ["asks_for_more", "first_job", "later_verbs", "only_reports"]
