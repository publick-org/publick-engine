"""The statewide figures saved by pipeline.states.ri.extract, and one municipality's rows in them
(pipeline/states/figures.py)."""

from __future__ import annotations

from pipeline.states.figures import Figures
from pipeline.states.ri import extract

_figures = Figures(extract, state=extract.STATE, names="the DMF's")
load, rows, with_state, extracted_at = _figures.load, _figures.rows, _figures.with_state, _figures.extracted_at
