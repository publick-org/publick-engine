"""The statewide figures saved by pipeline.states.me.extract, and one municipality's or district's rows in them
(pipeline/states/figures.py)."""

from __future__ import annotations

from pipeline.states.figures import Figures
from pipeline.states.me import extract

_figures = Figures(extract, state=extract.STATEWIDE)
load, rows, with_state, extracted_at = _figures.load, _figures.rows, _figures.with_state, _figures.extracted_at


def municipality(config: dict) -> str:
    """The town's name as MRS writes it, in capitals ("Lewiston" -> "LEWISTON")."""
    return config["finance"]["mrs_municipality"].strip().upper()
