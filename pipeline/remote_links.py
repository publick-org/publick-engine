"""A meeting's link to join it online (remote_url), as it's read from its listings.

A town types the link into its calendar by hand, and what it types isn't
always an address: Gloucester's calendar gave its Shellfish Advisory
Commission's Zoom link as https://gloucester-ma-%20gov.zoom.us/j/..., a space
pasted into the city's Zoom subdomain. A host name never has a space in it, so
one inside the host (as typed, or written %20) is taken out, and the address is
kept where what's left is a host name. One that still can't be a host name
(another character a host name can't have, a label too long, a number for a
top-level domain) isn't a link to give: the meeting is shown without it, as one
whose listing gives none.

Read when the meetings are put together (pipeline/listings.py), so every
source's links are, and those already saved.
"""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote, urlsplit, urlunsplit

# One label of a host name: letters, digits and hyphens, not starting or ending with a hyphen.
LABEL = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)", re.I)
# Spaces of any kind, including the no-break space a copied link can carry.
SPACES = re.compile(r"\s+")
# A link typed without its scheme: a host name, then its path.
NO_SCHEME = re.compile(r"(?i)[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:[:/?#]|$)")
MAX_HOST = 253


def valid_host(host: str) -> bool:
    """Whether host is a DNS name with a top-level domain: two labels or more, each LABEL, the last not a number."""
    host = host.rstrip(".")
    labels = host.split(".")
    return (0 < len(host) <= MAX_HOST and len(labels) >= 2 and all(LABEL.fullmatch(label) for label in labels)
            and not labels[-1].isdigit())


def cleaned(url: str | None) -> str | None:
    """The link as an address to give: with any space or invisible character in its host taken out, and https:// in
    front of one typed without its scheme, or None where its host can't be a host name, it isn't an http(s) address,
    or there's none. Its path and query are kept as they were.
    'https://gloucester-ma-%20gov.zoom.us/j/883' -> 'https://gloucester-ma-gov.zoom.us/j/883'."""
    if not isinstance(url, str) or not url.strip():
        return None
    url = url.strip()
    if NO_SCHEME.match(url):
        # "us02web.zoom.us/j/123": a link without its scheme, which a page would read as a path on its own site.
        url = "https://" + url
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or "@" in parts.netloc:
        return None
    # Spaces, and characters that show as nothing (a zero-width space), taken out of the host.
    netloc = "".join(ch for ch in SPACES.sub("", unquote(parts.netloc)) if unicodedata.category(ch) != "Cf")
    host, _, port = netloc.rpartition(":") if re.search(r":\d*$", netloc) else (netloc, "", "")
    try:
        # A name in another script, as its ASCII form (IDNA).
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if not valid_host(ascii_host) or (port and not 0 < int(port) < 65536):
        return None
    return urlunsplit((parts.scheme.lower(), host + (f":{port}" if port else ""), parts.path, parts.query, parts.fragment))
