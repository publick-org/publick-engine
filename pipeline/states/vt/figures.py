"""The statewide figures saved by pipeline.states.vt.extract, and one town's or district's rows in them
(pipeline/states/figures.py)."""

from __future__ import annotations

from pipeline.states.figures import Figures
from pipeline.states.vt import extract
from pipeline.states.vt.extract import STATE

_figures = Figures(extract, state=STATE)
load, rows, with_state, extracted_at = _figures.load, _figures.rows, _figures.with_state, _figures.extracted_at
