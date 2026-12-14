"""A state's statewide figures, saved once a year by its extract command, and one town's or district's rows in them.

A state that publishes its tax and school figures as statewide files has an extract.py that saves
them into its package's figures/ folder ({kind}.json: {"years": {year: {name: row}}, "source",
"source_url", "extracted_at"}), and the engine's release takes them to every town. Its figures.py makes a
Figures of its extract module and gives its sources these readers:

    load(kind)              the saved file (cached; load.cache_clear() after saving another)
    rows(kind, name)        [(year, row)] for every saved year with that name, oldest first
    with_state(kind, name)  [(year, row, the state's row)], oldest first
    extracted_at(*kinds)    when the oldest of those files was saved
"""

from __future__ import annotations

import json
from collections.abc import Callable
from functools import cache
from types import ModuleType

from pipeline.http import FetchError


class Figures:
    def __init__(self, extract: ModuleType, state: str | None = None, names: str = "the state's",
                 same: Callable[[str, str], bool] | None = None):
        """`extract` is the state's extract module: its FIGURES_DIR is read on each load (a test points it
        elsewhere). `state` is the key of the state's own row; `names` says whose names the files use, for
        a name not found; `same` matches a saved name to the one asked for, where the state's files write
        one name more than one way (exactly, by default)."""
        self.extract = extract
        self.state = state
        self.names = names
        self.same = same
        self.load = cache(self._load)

    def _load(self, kind: str) -> dict:
        path = self.extract.FIGURES_DIR / f"{kind}.json"
        if not path.exists():
            raise FetchError(f"no {kind} figures saved yet; run python -m {self.extract.__name__}")
        return json.loads(path.read_text(encoding="utf-8"))

    def rows(self, kind: str, name: str) -> list[tuple[int, dict]]:
        """[(year, row)] for every saved year that has this name, oldest first."""
        years = self.load(kind)["years"].items()
        if self.same is None:
            found = [(int(year), rows[name]) for year, rows in years if name in rows]
        else:
            found = [(int(year), row) for year, rows in years for key, row in rows.items() if self.same(key, name)]
        if not found:
            raise FetchError(f"{name!r} is not in the saved {kind} figures (names are {self.names}, as in its files)")
        return found

    def with_state(self, kind: str, name: str, state: str | None = None) -> list[tuple[int, dict, dict | None]]:
        """[(year, the town's or district's row, the state's row)], oldest first."""
        years = self.load(kind)["years"]
        return [(year, row, years[str(year)].get(self.state if state is None else state)) for year, row in self.rows(kind, name)]

    def extracted_at(self, *kinds: str) -> str:
        """When the oldest of these figures files was last saved: how current the state's figures are here."""
        return min(self.load(kind)["extracted_at"] for kind in kinds)
