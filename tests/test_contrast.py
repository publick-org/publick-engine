"""Every town's colors on every background the pages use (pipeline/contrast.py, site/color-pairs.toml)."""

import re
from pathlib import Path

import pytest

from pipeline import contrast
from pipeline.config import DEFAULT_COLORS
from pipeline.contrast import Pair, check, check_folders, load_pairs, palette, ratio, stylesheet_colors

FIXTURES = Path(__file__).parent / "fixtures"
ENGINE = Path(__file__).resolve().parent.parent
# Falls short on --soft (4.18:1) and passes on white (4.57:1), like the darker reds and oranges towns pick.
NEAR_ACCENT = "#cc4a32"


def town_config(name: str, state: str = "MA", colors: dict | None = None) -> str:
    lines = [f'[town]\nname = "{name.title()}"\nstate_abbr = "{state}"\n',
             f'[site]\nname = "{name.title()} Record"\ndomain = "{name}.example"\n']
    if colors:
        lines.append("[site.colors]\n" + "".join(f'{k} = "{v}"\n' for k, v in colors.items()))
    return "\n".join(lines)


def network(tmp_path: Path, towns: dict[str, dict | None]) -> Path:
    """A network repository: towns/<name>-ma/config/<name>.toml for each town, and a defaults/ layer."""
    (tmp_path / "defaults").mkdir()
    (tmp_path / "defaults" / "network.toml").write_text('[site]\nnetwork = "Publick"\n')
    for name, colors in towns.items():
        folder = tmp_path / "towns" / f"{name}-ma" / "config"
        folder.mkdir(parents=True)
        (folder / f"{name}.toml").write_text(town_config(name, colors=colors))
    return tmp_path


def test_ratio_matches_wcag():
    assert ratio("#000000", "#ffffff") == pytest.approx(21)
    assert ratio("#ffffff", "#ffffff") == pytest.approx(1)
    # The lightest gray that passes 4.5:1 on white, and the first that doesn't.
    assert ratio("#767676", "#ffffff") == pytest.approx(4.54, abs=0.01)
    assert ratio("#777777", "#ffffff") < 4.5


def test_stylesheet_colors_are_read_from_root():
    base = stylesheet_colors()
    assert base["--soft"] == "#f3f5f8"
    assert base["--bg"] == "#ffffff"
    assert base["--accent"] == "#581824"


def test_every_pair_names_known_colors_and_rules_still_in_the_stylesheet():
    base = palette({"site": {}}, stylesheet_colors())
    selectors = {selector for selector, _ in contrast.stylesheet_rules()}
    pairs = load_pairs()
    assert pairs
    for pair in pairs:
        for color in (pair.text, pair.on):
            assert contrast.HEX.fullmatch(color) or color in base, f"{color} isn't in site.css's :root"
        assert pair.where, f"{pair.text} on {pair.on} names no rule"
        for rule in pair.where:
            if rule.startswith("site/"):
                assert (ENGINE / rule).is_file(), f"{pair.text} on {pair.on}: no {rule}"
            else:
                assert rule in selectors, f"{pair.text} on {pair.on}: no rule {rule!r} in site.css"


def test_stylesheet_defaults_match_the_engine_defaults():
    """A town without [site.colors] gets site.css's :root; the check reads the engine's defaults for it."""
    base = stylesheet_colors()
    for name, value in DEFAULT_COLORS.items():
        assert base[f"--{name.replace('_', '-')}"] == value


def test_every_rule_with_a_town_color_is_in_the_pair_list():
    """A rule added to site.css with a town's color fails here until its pair is in site/color-pairs.toml."""
    listed = {(rule, color) for p in load_pairs() for rule in p.where for color in (p.text, p.on)}
    uses = contrast.town_color_uses()
    assert ("a", "--primary") in uses and (".notice h3", "--accent") in uses
    missing = sorted(f"{selector} ({color})" for selector, color in uses - listed)
    assert not missing, f"Add a pair for these rules to site/color-pairs.toml: {missing}"


def test_a_town_color_with_a_fallback_or_in_a_media_rule_is_seen(tmp_path):
    css = tmp_path / "site.css"
    css.write_text(":root { --accent: #581824; }\n/* .old { color: var(--accent); } */\n"
                   ".a { color: var(--primary, #000); }\n@media (min-width: 40rem) {\n  .b,\n  .c { border: 1px solid var( --accent); }\n}\n")
    assert contrast.town_color_uses(css) == {(".a", "--primary"), (".b, .c", "--accent")}


def test_every_template_with_a_town_color_is_in_the_pair_list():
    """A template that sets a town's color in its own markup (palette.accent) is listed under a pair with that
    color, as a rule in site.css is."""
    listed = {(rule, color) for p in load_pairs() for rule in p.where for color in (p.text, p.on)}
    missing = []
    for path in sorted((ENGINE / "site").rglob("*.html")):
        rel = path.relative_to(ENGINE).as_posix()
        for name in sorted(set(re.findall(r"palette\.(\w+)", path.read_text(encoding="utf-8")))):
            if (rel, f"--{name.replace('_', '-')}") not in listed:
                missing.append(f"{rel} ({name})")
    assert not missing, f"Add a pair for these to site/color-pairs.toml: {missing}"


def test_engine_towns_pass():
    count, problems, unread = check_folders([FIXTURES / "town", ENGINE / "starter"])
    assert count == 2
    assert not unread
    assert not problems, [str(p) for p in problems]


def test_network_towns_are_read_from_their_configs(tmp_path):
    root = network(tmp_path, {"gloucester": {"accent": "#7c2629"}, "beverly": None})
    count, problems, unread = check_folders([root])
    assert (count, problems, unread) == (2, [], [])


def test_a_light_accent_fails_with_the_pair_and_ratio_named(tmp_path, capsys):
    root = network(tmp_path, {"gloucester": None, "lighttown": {"accent": "#e07a5f"}})
    assert contrast.main([str(root)]) == 1
    out = capsys.readouterr().out
    line = next(line for line in out.splitlines() if line.startswith("lighttown-ma:"))
    assert "--accent #e07a5f on --bg #ffffff is 2.9" in line
    assert "text needs 4.5:1" in line
    assert ".nav-list a[aria-current]" in line
    assert "gloucester" not in out.split("\n2 towns")[0]
    assert out.splitlines()[-1].startswith("2 towns,") and "short of contrast in 1 towns." in out


def test_accent_on_soft_fails_where_white_passes():
    """A pairing a template adds (accent text on --soft) fails a town whose accent passes on white."""
    base = stylesheet_colors()
    colors = palette({"site": {"colors": {"accent": NEAR_ACCENT}}}, base)
    on_white = Pair("--accent", "--bg", "text", ("x",))
    on_soft = Pair("--accent", "--soft", "text", ("x",))
    assert check("neartown", colors, [on_white]) == []
    [problem] = check("neartown", colors, [on_soft])
    assert problem.ratio == pytest.approx(4.19, abs=0.01)
    assert str(problem).startswith("neartown: --accent #cc4a32 on --soft #f3f5f8 is 4.18:1, text needs 4.5:1")
    # Large text and graphics need only 3:1.
    assert check("neartown", colors, [Pair("--accent", "--soft", "large", ("x",))]) == []
    # A background given as a color is named once.
    [problem] = check("neartown", colors, [Pair("--accent", "#f3f5f7", "text", ("x",))])
    assert str(problem).startswith("neartown: --accent #cc4a32 on #f3f5f7 is 4.18:1")


def test_a_bad_config_is_listed_and_the_rest_still_checked(tmp_path, capsys):
    root = network(tmp_path, {"gloucester": None, "lighttown": {"accent": "#e07a5f"}})
    (root / "towns" / "gloucester-ma" / "config" / "gloucester.toml").write_text(
        town_config("gloucester", colors={"accent": "red"}))
    count, problems, unread = check_folders([root])
    assert count == 2
    assert [p.town for p in problems] and {p.town for p in problems} == {"lighttown-ma"}
    assert len(unread) == 1 and unread[0].startswith("gloucester-ma:")


def test_a_folder_without_configs_fails(tmp_path, capsys):
    assert contrast.main([str(FIXTURES / "town"), str(tmp_path / "nowhere")]) == 1
    assert "nowhere: no town configs (not checked)" in capsys.readouterr().out


def test_unknown_kind_is_refused(tmp_path):
    pairs = tmp_path / "pairs.toml"
    pairs.write_text('[[pair]]\ntext = "--accent"\non = "--bg"\nkind = "body"\nwhere = ["x"]\n')
    with pytest.raises(SystemExit, match="kind 'body'"):
        load_pairs(pairs)


def test_readable_darkens_only_as_far_as_it_needs():
    assert contrast.readable("#581824", contrast.EMAIL_PANEL) == "#581824"
    shade = contrast.readable(NEAR_ACCENT, contrast.EMAIL_PANEL)
    assert ratio(shade, contrast.EMAIL_PANEL) >= 4.5
    # Its hue kept: each channel scaled down by the same step.
    r, g, b = (int(shade[i:i + 2], 16) for i in (1, 3, 5))
    assert (r, g, b) != (0xcc, 0x4a, 0x32) and abs(r / 0xcc - b / 0x32) < 0.05
    # One step lighter would fall short.
    lighter = "#" + "".join(f"{min(255, round(int(shade[i:i + 2], 16) * 1.012)):02x}" for i in (1, 3, 5))
    assert ratio(lighter, contrast.EMAIL_PANEL) < 4.5


def test_the_emails_accent_label_uses_the_readable_shade():
    config = {"site": {"colors": {"accent": NEAR_ACCENT}}}
    palette_ = contrast.email_palette(config)
    assert palette_["accent"] == NEAR_ACCENT and palette_["accent_text"] != NEAR_ACCENT
    assert check("neartown", palette(config, stylesheet_colors()), load_pairs()) == []
    template = (ENGINE / "site" / "templates" / "digest_email.html").read_text(encoding="utf-8")
    assert "background:#f3f5f7" in template and "color:{{ palette.accent_text }}" in template
