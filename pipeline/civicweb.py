"""A city's meetings from its CivicWeb portal: Diligent Community under its older name (<city>.civicweb.net).

Hartford, Connecticut posts its Court of Common Council's, the council's committees' and its boards' and
commissions' meetings on a CivicWeb portal, while its school district posts the Board of Education's on a
Diligent Community one. Both are the same software, read the same way (pipeline/diligent.py); the city's
portal is its own table, [civicweb_meetings], beside the district's [diligent_meetings], and its meetings are
the city's own (source "civicweb"), not a school district's.

This module is the table's check and the page the site links; the run is pipeline/fetch_civicweb_meetings.py.
"""

from __future__ import annotations

from pipeline import diligent

SOURCE = "civicweb"
TABLE = "civicweb_meetings"


def check(config: dict) -> None:
    """A town's [civicweb_meetings] table, checked when its config is loaded, as [diligent_meetings] is."""
    diligent.check(config, TABLE, example="https://example.civicweb.net/Portal/", who="the city's name")


def page_url(settings: dict) -> str:
    """The portal's address, which the site links as the city's meeting portal."""
    return diligent.page_url(settings)
