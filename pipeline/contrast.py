"""Every town's colors against every background the pages put them on (WCAG 2.2 AA contrast).

A build checks one town's pages as they are, so a pairing a template adds is
only checked in the towns whose pages the tests build. This checks the pairs
themselves: each pair in site/color-pairs.toml (a town's color as text, or as a
border or bar, on a background), with the colors each town's config gives
([site.colors] over the engine's defaults; a network's layers can't set them)
and the rest from site.css's :root. Text needs 4.5:1; large text and graphics 3:1.

    python -m pipeline.contrast [FOLDER ...]

A FOLDER is a network repository (every towns/*/config/*.toml in it), a town's
own repository (its config/*.toml), or a config file. Without one, the current
folder. It reads each config once, in one pass, and only its [site.colors], so
a config another engine version reads differently still has its colors checked.
It lists every pair that falls short, with the town, the colors, and the ratio,
and exits 1 if any does, or if a config's colors can't be read. Nothing but the
standard library, so a network's pull request check can run it without the
engine's packages.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from pipeline.config import DEFAULT_COLORS, colors

ENGINE_DIR = Path(__file__).resolve().parent.parent
PAIRS_FILE = ENGINE_DIR / "site" / "color-pairs.toml"
STYLESHEET = ENGINE_DIR / "site" / "static" / "css" / "site.css"
# The least contrast WCAG 2.2 AA asks of each kind of pair (1.4.3 text, 1.4.11 non-text).
MINIMUM = {"text": 4.5, "large": 3.0, "graphic": 3.0}
HEX = re.compile(r"#[0-9a-fA-F]{6}")
# The custom properties a town's [site.colors] sets: --primary, --primary-dark, ...
TOWN_PROPERTIES = {f"--{name.replace('_', '-')}" for name in DEFAULT_COLORS}


@dataclass(frozen=True)
class Pair:
    text: str          # a custom property (--accent) or a hex color: the text, border, or bar
    on: str            # the background, the same way
    kind: str          # text, large, or graphic
    where: tuple[str, ...]

    @property
    def minimum(self) -> float:
        return MINIMUM[self.kind]


@dataclass(frozen=True)
class Problem:
    town: str
    pair: Pair
    text: str          # the colors, as hex
    on: str
    ratio: float

    def __str__(self) -> str:
        p = self.pair
        shown = int(self.ratio * 100) / 100   # rounded down, so 4.497 doesn't print as 4.50
        def named(name: str, value: str) -> str:
            return value if HEX.fullmatch(name) else f"{name} {value}"
        return (f"{self.town}: {named(p.text, self.text)} on {named(p.on, self.on)} is {shown:.2f}:1, "
                f"{p.kind} needs {p.minimum:g}:1 ({', '.join(p.where)})")


def load_pairs(path: Path = PAIRS_FILE) -> list[Pair]:
    pairs = []
    for i, row in enumerate(tomllib.loads(path.read_text(encoding="utf-8")).get("pair", []), 1):
        if row.get("kind") not in MINIMUM:
            raise SystemExit(f"{path.name}: pair {i} has kind {row.get('kind')!r}; use {', '.join(MINIMUM)}.")
        pairs.append(Pair(row["text"], row["on"], row["kind"], tuple(row.get("where", ()))))
    return pairs


def stylesheet_rules(path: Path = STYLESHEET) -> Iterator[tuple[str, str]]:
    """Each rule in site.css as (selector, declarations), the selector with its spaces made single."""
    css = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        yield " ".join(selector.split()), body


def stylesheet_colors(path: Path = STYLESHEET) -> dict[str, str]:
    """The colors site.css's :root sets: {"--soft": "#f3f5f8", ...}."""
    found = {}
    for selector, body in stylesheet_rules(path):
        if selector == ":root":
            found.update((name, value.lower()) for name, value in
                         re.findall(r"(--[\w-]+)\s*:\s*(#[0-9a-fA-F]{6})\b", body))
    return found


def town_color_uses(path: Path = STYLESHEET) -> set[tuple[str, str]]:
    """(selector, color) for each rule in site.css that uses one of a town's colors, in any property."""
    return {(selector, color) for selector, body in stylesheet_rules(path) if selector != ":root"
            for color in re.findall(r"var\(\s*(--[\w-]+)", body) if color in TOWN_PROPERTIES}


def palette(config: dict, base: dict[str, str]) -> dict[str, str]:
    """The stylesheet's colors with the town's own over them, as the build appends them, and the shades made
    from them (shades())."""
    town = {**colors(config), **shades(config)}
    return {**base, **{f"--{name.replace('_', '-')}": value.lower() for name, value in town.items()}}


# The weekly email's top story sits on this light gray panel (site/templates/digest_email.html).
EMAIL_PANEL = "#f3f5f7"


def readable(color: str, background: str, minimum: float = MINIMUM["text"]) -> str:
    """The color as it is if it reaches minimum on background, else darkened (its red, green and blue scaled
    down together, so its hue stays) by as little as it takes."""
    rgb = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
    for step in range(100, -1, -1):
        shade = "#" + "".join(f"{round(c * step / 100):02x}" for c in rgb)
        if ratio(shade, background) >= minimum:
            return shade
    return "#000000"


# Each shade shades() makes, and the town color it's made from.
SHADE_SOURCES = {"accent_text": "accent"}


def shades(config: dict) -> dict[str, str]:
    """Colors made from the town's own where a page needs one darker than the town's: accent_text, the accent
    for text on the email's gray panel (some towns' accents pass on white and not on light gray)."""
    town = colors(config)
    return {"accent_text": readable(town["accent"], EMAIL_PANEL)}


def email_palette(config: dict) -> dict[str, str]:
    """The colors the weekly email's markup uses: the town's, and the shades made from them."""
    return {**colors(config), **shades(config)}


def luminance(hex_color: str) -> float:
    """WCAG relative luminance."""
    def channel(c: int) -> float:
        s = c / 255
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def ratio(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def resolve(color: str, colors_: dict[str, str]) -> str:
    if HEX.fullmatch(color):
        return color.lower()
    if color not in colors_:
        raise SystemExit(f"{PAIRS_FILE.name}: no color {color} in site.css's :root or [site.colors].")
    return colors_[color]


def check(town: str, colors_: dict[str, str], pairs: Iterable[Pair]) -> list[Problem]:
    problems = []
    for pair in pairs:
        text, on = resolve(pair.text, colors_), resolve(pair.on, colors_)
        r = ratio(text, on)
        if r < pair.minimum:
            problems.append(Problem(town, pair, text, on, r))
    return problems


def config_files(folder: Path) -> Iterator[Path]:
    """The configs a folder holds: a network's towns/*/config/*.toml, a town's config/*.toml, or the file itself."""
    if folder.is_file():
        yield folder
    elif (folder / "towns").is_dir():
        yield from sorted((folder / "towns").glob("*/config/*.toml"))
    else:
        yield from sorted((folder / "config").glob("*.toml"))


def town_name(path: Path) -> str:
    """towns/worcester-ma/config/worcester.toml -> worcester-ma; config/gloucester.toml in its own repository
    -> gloucester. A network town folder with more than one config is named by the file too."""
    if path.parent.parent.parent.name == "towns":
        folder = path.parent.parent.name
        return folder if len(list(path.parent.glob("*.toml"))) == 1 else f"{folder}/{path.stem}"
    return path.stem


def town_colors(path: Path) -> dict:
    """A config reduced to what the colors need: its [site.colors], checked as the build checks them."""
    own = tomllib.loads(path.read_text(encoding="utf-8")).get("site", {}).get("colors", {})
    config = {"site": {"colors": own}}
    colors(config)
    return config


def check_folders(folders: Iterable[Path], pairs: list[Pair] | None = None,
                  base: dict[str, str] | None = None) -> tuple[int, list[Problem], list[str]]:
    """Every town's problems, in one pass over the configs: (towns read, problems, configs whose colors
    couldn't be read, and folders with none). One that can't be read doesn't stop the rest being checked."""
    pairs = load_pairs() if pairs is None else pairs
    base = stylesheet_colors() if base is None else base
    count, problems, unread = 0, [], []
    for folder in folders:
        paths = list(config_files(folder.resolve()))
        if not paths:
            unread.append(f"{folder}: no town configs")
        for path in paths:
            count += 1
            name = town_name(path)
            try:
                town = palette(town_colors(path), base)
            except (SystemExit, OSError, tomllib.TOMLDecodeError, AttributeError) as e:
                unread.append(f"{name}: {e}")
                continue
            problems += check(name, town, pairs)
    return count, problems, unread


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("folders", nargs="*", type=Path, default=[Path.cwd()],
                        help="network repositories, town repositories, or config files (default: here)")
    args = parser.parse_args(argv)
    pairs = load_pairs()
    count, problems, unread = check_folders(args.folders, pairs)
    for problem in problems:
        print(problem)
    for line in unread:
        print(f"{line} (not checked)")
    towns = len({p.town for p in problems})
    summary = f"{len(problems)} pairs short of contrast in {towns} towns" if problems else "no pair short of contrast"
    if unread:
        summary += f", {len(unread)} not checked"
    print(f"{count} towns, {len(pairs)} color pairs: {summary}.")
    return 1 if problems or unread else 0


if __name__ == "__main__":
    sys.exit(main())
