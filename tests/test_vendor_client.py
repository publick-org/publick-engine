"""Every reader's client comes from one factory, which knows the vendor of each request (pipeline/http.py
vendor_client, PoliteClient.vendor_of)."""

import ast
from pathlib import Path

import pytest

from pipeline.http import HostLimiter, Lane, PoliteClient, vendor_client

PIPELINE = Path(__file__).resolve().parent.parent / "pipeline"
# A subclass of PoliteClient, and why it builds its own: the new-town survey reads any site, of no one vendor.
SUBCLASSES = {"new_town.py"}


def test_a_vendor_client_keeps_its_vendor_and_the_tables_pace():
    client = vendor_client("boardbook", "publick-test", settings={"request_delay": 5.0}, delay=2.0, timeout=90)
    assert isinstance(client, PoliteClient)
    assert client.vendor == "boardbook" and client.delay == 5.0 and client.timeout == 90
    assert client.session.headers["User-Agent"] == "publick-test"
    # A table without a pace of its own, or no table: the reader's default.
    assert vendor_client("boardbook", "t", settings={}, delay=2.0).delay == 2.0
    assert vendor_client("census", "t").delay == 3.0
    limiter, lanes = HostLimiter(), (Lane("/api", 10.0, 60.0),)
    client = vendor_client("seeclickfix", "t", retries=1, limiter=limiter, lanes=lanes)
    assert client.retries == 1 and client.limiter is limiter and client.lanes == {"/api": lanes[0]}
    # The table is named, never taken for a delay.
    with pytest.raises(TypeError):
        vendor_client("census", "t", {"request_delay": 1.0})


def test_each_request_is_known_by_its_vendor_or_else_its_host():
    one = vendor_client("socrata", "t")
    assert one.vendor_of("https://data.ct.gov/resource/x.json") == "socrata"
    assert one.vendor_of("https://api.us.socrata.com/api/catalog/v1") == "socrata"
    several = vendor_client(None, "t")
    assert several.vendor_of("https://Town.Legistar.com/Calendar.aspx") == "town.legistar.com"
    assert several.vendor_of("https://www.town.example/AgendaCenter") == "www.town.example"
    assert PoliteClient("t").vendor is None


def own_clients(path: Path) -> list[str]:
    """What in a module makes a PoliteClient other than through vendor_client: a call, an import under another
    name, or a subclass."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and "PoliteClient" in (getattr(node.func, "id", None),
                                                             getattr(node.func, "attr", None)):
            found.append(f"{node.lineno}: PoliteClient(...)")
        elif isinstance(node, ast.alias) and node.name == "PoliteClient" and node.asname:
            found.append(f"{node.lineno}: imported as {node.asname}")
        elif isinstance(node, ast.ClassDef) and path.name not in SUBCLASSES and any(
                "PoliteClient" in (getattr(base, "id", None), getattr(base, "attr", None)) for base in node.bases):
            found.append(f"{node.lineno}: class {node.name}(PoliteClient)")
    return found


def test_no_reader_builds_its_own_client():
    found = {str(path.relative_to(PIPELINE)): lines for path in sorted(PIPELINE.rglob("*.py"))
             if path.name != "http.py" and (lines := own_clients(path))}
    assert found == {}, "build a reader's client with pipeline.http.vendor_client"
