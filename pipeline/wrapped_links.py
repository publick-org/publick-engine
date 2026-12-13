"""Links an email-security filter has rewritten, read back to the address they wrap.

A town's clerk often pastes a link copied from an email, which the town's
mail filter rewrote to pass through its own server first: Barracuda's
linkprotect (linkprotect.cudasvc.com/url?a=<address>), Microsoft's Safe Links
(<region>.safelinks.protection.outlook.com/?url=<address>), Proofpoint's URL
Defense v2 (urldefense.proofpoint.com/v2/url?u=<address, "%" written "-" and
"/" written "_">) and v3 (urldefense.com/v3/__<address>__;<base64>!!..., each
"*" in the address one of the characters encoded after the ";"). The address
is read from the wrapper's own parameter; the wrapper itself is never
requested. Hamden's CivicClerk portal links a Police Commission recording
through Barracuda's.

Google Docs' viewer (docs.google.com/gview?url=<address>, /viewer or /viewerng/viewer) wraps a
document to show it in a frame: a Granicus site's agenda and minutes links
redirect to it (pipeline/granicus.py). It's read back the same way, and the
viewer is never asked for the document.
"""

from __future__ import annotations

import base64
import binascii
import re
import string
from urllib.parse import parse_qs, unquote, urlsplit

BARRACUDA = re.compile(r"(?:[\w-]+\.)*linkprotect\.cudasvc\.com", re.I)
# Safe Links, and its government cloud's.
SAFE_LINKS = re.compile(r"(?:[\w-]+\.)*safelinks\.protection\.(?:outlook\.com|office365\.us)", re.I)
# Google Docs' viewer of a document at another address: /gview, its older name /viewer, its current /viewerng/viewer,
# and each under a Workspace domain's /a/<domain>/.
GOOGLE_VIEWER = re.compile(r"docs\.google\.com", re.I)
GOOGLE_VIEWER_PATH = re.compile(r"(?:/a/[^/]+)?/(?:gview|viewer|viewerng/viewer)/?", re.I)
PROOFPOINT_V2 = re.compile(r"urldefense\.(?:proofpoint\.com|us)", re.I)
# URL Defense v3, and its government service's (urldefense.us).
PROOFPOINT_V3 = re.compile(r"https?://urldefense(?:\.proofpoint)?\.(?:com|us)/v3/__(?P<url>.+?)__(?:;(?P<chars>[^!]*))?!",
                           re.I)
# Proofpoint v3: "**" and a letter stands for a run of the encoded characters, 2 for "A", 3 for "B", and on.
RUNS = {c: n for n, c in enumerate(string.ascii_uppercase + string.ascii_lowercase + string.digits + "-_", start=2)}
# A wrapper can wrap another's link (a message forwarded between two towns' filters).
MAX_LAYERS = 3


def _query(url: str, name: str) -> str | None:
    values = parse_qs(urlsplit(url).query).get(name)
    return values[0] if values and values[0] else None


def _parts(url: str):
    """urlsplit(), or None for an address it can't read (an unclosed "[" in its host)."""
    try:
        return urlsplit(url)
    except ValueError:
        return None


def _v3(found: re.Match) -> str | None:
    address = unquote(found.group("url"))
    chars = found.group("chars") or ""
    try:
        decoded = base64.urlsafe_b64decode(chars + "=" * (-len(chars) % 4)).decode("utf-8") if chars else ""
    except (binascii.Error, ValueError):
        return None
    out, used = [], 0
    for token in re.split(r"(\*\*.|\*)", address):
        if token == "*":
            out.append(decoded[used:used + 1])
            used += 1
        elif token.startswith("**") and len(token) == 3:
            run = RUNS.get(token[2])
            if run is None:
                return None
            out.append(decoded[used:used + run])
            used += run
        else:
            out.append(token)
    return "".join(out) if used <= len(decoded) else None


def unwrap_once(url: str) -> str | None:
    """The address one wrapper wraps, or None where url isn't a wrapper's link (or its parameter is missing,
    or the link can't be read)."""
    parts = _parts(url)
    if parts is None:
        return None
    host = (parts.hostname or "").rstrip(".")
    if BARRACUDA.fullmatch(host):
        return _query(url, "a")
    if SAFE_LINKS.fullmatch(host):
        return _query(url, "url")
    if GOOGLE_VIEWER.fullmatch(host) and GOOGLE_VIEWER_PATH.fullmatch(parts.path):
        return _query(url, "url")
    if PROOFPOINT_V2.fullmatch(host) and parts.path.startswith("/v2/"):
        u = _query(url, "u")
        return unquote(u.replace("-", "%").replace("_", "/")) if u else None
    if found := PROOFPOINT_V3.match(url):
        return _v3(found)
    return None


def unwrap(url: str) -> str:
    """The address a link wraps, through each wrapper around it; the link itself where none is. Nothing is
    requested."""
    url = (url or "").strip()
    for _ in range(MAX_LAYERS):
        inner = unwrap_once(url)
        if not inner or not re.match(r"https?://", inner, re.I) or _parts(inner) is None:
            break
        url = inner.strip()
    return url
