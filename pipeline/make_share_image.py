"""Draw the image shown when a page is shared on social media or in a message.

A 1200 x 630 PNG of the site's masthead (its icon, name, and tagline), in the
site's own fonts and colors: the town's main color as a band across the top,
its name, and the rule, and the site's ink for the text. Also writes PNG copies of the favicon for phones and search results, and favicon.ico. Run it once per town, from the town's repository, or again after changing the
name or tagline. It writes the town's site/static/share/<town>.png, which the
build links when it exists, and PNG icons only for a town with its own
site/static/favicon.svg (other towns use the engine's).
Needs Playwright (requirements-dev.txt).

Usage:
    python -m pipeline.make_share_image [--town gloucester]
"""

from __future__ import annotations

import argparse
import base64
import struct
from html import escape
from pathlib import Path

from pipeline.config import DEFAULT_TOWN, ENGINE_DIR, TOWN_STATIC_DIR, colors, load_config

STATIC = ENGINE_DIR / "site" / "static"
# The site's --ink (site/static/css/site.css), for the cards' text: small type in a town's color is
# hard to read in some (a dark red), so the town's color is kept to the band, its name, and the rule.
INK = "#1b1f24"


def font_url(name: str) -> str:
    # Inline, because a page set from a string can't load local files.
    data = (STATIC / "fonts" / f"{name}.woff2").read_bytes()
    return "data:font/woff2;base64," + base64.b64encode(data).decode()


def svg_url(name: str) -> str:
    path = TOWN_STATIC_DIR / name if (TOWN_STATIC_DIR / name).exists() else STATIC / name
    return "data:image/svg+xml;base64," + base64.b64encode(path.read_bytes()).decode()


def share_html(config: dict) -> str:
    """The masthead as it appears at the top of every page, with the site's icon."""
    site, sections = config["site"], config["sections"]
    ink, town, network = INK, colors(config)["primary"], colors(config)["network"]
    # The street lookup is built only for a town with a source for it (see build_site).
    street = " · Your street" if any(t in config for t in ("meetings", "permits", "seeclickfix")) else ""
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
@font-face {{ font-family: "Public Sans"; font-weight: 400; src: url("{font_url("public-sans-400")}"); }}
@font-face {{ font-family: "Source Serif 4"; font-weight: 700; src: url("{font_url("source-serif-4-700")}"); }}
html, body {{ margin: 0; width: 1200px; height: 630px; }}
body {{ font-family: "Public Sans", sans-serif; background: #fff; color: {ink}; box-sizing: border-box;
  display: flex; flex-direction: column; justify-content: center; padding: 0 96px; border-top: 20px solid {town}; }}
.brand {{ display: flex; align-items: center; gap: 40px; }}
.mark {{ width: 150px; height: 150px; border: 3px solid {ink}; }}
.name {{ color: {town}; font-family: "Source Serif 4", serif; font-weight: 700; font-size: 100px; letter-spacing: -0.01em; line-height: 1; }}
.name span {{ color: {network}; }}
.line {{ margin: 28px 0 0; font-size: 36px; color: #3d444c; }}
.rule {{ margin: 44px 0 0; border-top: 2px solid {town}; border-bottom: 8px double {town}; height: 6px; }}
.tagline {{ margin: 36px 0 0; font-size: 34px; font-weight: 400; line-height: 1.35; color: {ink}; }}
</style></head><body>
<div class="brand"><img class="mark" src="{svg_url("favicon.svg")}" alt="">
<div class="name">{escape(site["name_prefix"])}<span>{escape(site["name_suffix"])}</span></div></div>
<p class="line">{escape(site["masthead"])}</p>
<div class="rule"></div>
<p class="tagline">{" · ".join(escape(s.get("nav", s["title"])) for s in sections if s["slug"] != "about")}{street}</p>
</body></html>"""


def ico(png: bytes, size: int) -> bytes:
    """A favicon.ico holding one PNG, as every browser and search engine since 2007 reads it."""
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), 6 + 16)
    return header + entry + png


def write_icons(page, out: Path = TOWN_STATIC_DIR) -> None:
    """PNG copies of the SVG icon, for phones' home screens, older browsers, and search results
    (Google shows a site's icon beside it, and asks for one a multiple of 48 pixels across);
    and favicon.ico, which the build also puts at the site's root, where crawlers look first."""
    for size, name in ((180, "apple-touch-icon.png"), (96, "favicon-96.png"), (48, "favicon.ico"), (32, "favicon-32.png")):
        page.set_viewport_size({"width": size, "height": size})
        page.set_content(f'<html><body style="margin:0"><img src="{svg_url("favicon.svg")}" '
                         f'style="display:block;width:{size}px;height:{size}px"></body></html>')
        png = page.screenshot()
        (out / name).write_bytes(ico(png, size) if name.endswith(".ico") else png)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN, help="config/<town>.toml to use")
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright

    config = load_config(args.town)
    out = TOWN_STATIC_DIR / "share" / f"{args.town}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1200, "height": 630})
        page.set_content(share_html(config))
        page.evaluate("document.fonts.ready")
        page.screenshot(path=str(out))
        if (TOWN_STATIC_DIR / "favicon.svg").exists():
            write_icons(page)
        browser.close()
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
