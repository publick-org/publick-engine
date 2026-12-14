"""The statewide figures saved by pipeline.states.nh.extract, and one town's or district's rows in them
(pipeline/states/figures.py)."""

from __future__ import annotations

from pipeline.states.figures import Figures
from pipeline.states.nh import extract


def same_name(a: str, b: str) -> bool:
    """The state's files write some names with two spaces in one year's file and one in
    another's ("Derry  Cooperative"): the same name, whatever the spaces."""
    return a.split() == b.split()


_figures = Figures(extract, state=extract.STATE, same=same_name)
load, rows, with_state, extracted_at = _figures.load, _figures.rows, _figures.with_state, _figures.extracted_at


def has(kind: str, name: str) -> bool:
    """Whether any saved year of these figures has this name."""
    return any(same_name(key, name) for rows in load(kind)["years"].values() for key in rows)
