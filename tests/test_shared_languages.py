"""What a town's languages share in one build (build_site.Shared), and the glossary's patterns compiled once and
tested only on texts with a term's words (pipeline/glossary.py): the same pages, files and findings as working
each out again."""

import filecmp
import re
import tempfile
from pathlib import Path

import pytest

from conftest import BUILT_AT
from pipeline import build_site, glossary, translate
from pipeline.config import load_config
from test_glossary import TERMS, config_with

# The letters other than ASCII's that a pattern ignoring case matches to an ASCII letter, in words as a summary
# could write them; and an accent, a curly quote and a symbol, which match none.
TEXTS = [
    "Granted two special permits.", "SPECIAL PERMIT granted", "Special-permits", "a specialpermit", "special\npermit",
    "The Board of Selectmen voted.", "The SELECTBOARD met.", "the ADA ramp", "the ada ramp", "M.G.L. c. 40A",
    "Set the tax levy.", "Voted to levy a fine.", "Specıal permit", "İndex of special permıts",
    "ſpecial permit", "Select Board in Kingston", "ADA’s rules", "Sélect Board", "50¢ levy",
    "", "permit special", "Board of Selectmen’s", "the select boards' votes", "ADAs", "an ADA-compliant ramp",
]


def literal_words(term: str) -> list[str]:
    """A term's words written with each letter a pattern ignoring case also matches: "ı" and "İ" for "i", "ſ" for
    "s", "K" for "k"."""
    swaps = {"i": ["ı", "İ"], "s": ["ſ"], "k": ["K"]}
    return [term[:i] + other + term[i + 1:] for i, c in enumerate(term) for other in swaps.get(c.lower(), [])]


@pytest.mark.parametrize("entry", glossary.entries(config_with()) + glossary.entries(config_with(terms={
    "Kingston Board": {"en": {"definition": "d", "also": ["KB", "sİte plan"]}},
    "café": {"en": {"definition": "d"}}})), ids=lambda e: e["term"])
def test_a_term_is_found_where_its_pattern_finds_it_and_only_there(entry):
    texts = TEXTS + [f"The {w} met." for w in literal_words(glossary.english(entry))] + ["Café hours", "CAFÉ"]
    for text in texts:
        found, searched = glossary.found(entry, text), glossary.pattern(entry).search(text)
        assert (found and found.span()) == (searched and searched.span()), text


def test_only_four_letters_other_than_asciis_match_an_ascii_letter_ignoring_case():
    letters = re.compile("[a-z]", re.I)
    assert {c for c in map(chr, range(128, 0x30000)) if letters.fullmatch(c)} == {"İ", "ı", "ſ", "K"}


def test_a_terms_pattern_is_compiled_once_for_its_wording():
    one, again = glossary.entries(config_with()), glossary.entries(config_with())
    for a, b in zip(one, again):
        assert glossary.pattern(a) is glossary.pattern(b)
        assert glossary.pattern(a, "es") is glossary.pattern(b, "es")


def test_the_glossarys_words_are_its_english_terms_other_ways_and_definitions():
    terms = glossary.entries(config_with())
    expected = set()
    for e in terms:
        for text in (e["term"], *e["languages"].get("en", {}).get("also", []), e["definition"]):
            expected |= {w.lower() for w in re.findall(r"[A-Za-z]+", text)}
    assert translate.glossary_words(terms) == frozenset(expected)
    assert "selectmen" in expected and "permission" in expected


class Unkept(dict):
    """A Shared cache that keeps nothing: each language works everything out again."""

    def __setitem__(self, key, value):
        pass


class UnkeptTemplates(build_site.MemoryBytecodeCache):
    def dump_bytecode(self, bucket) -> None:
        pass


def two_languages(town):
    config = load_config(town)
    config["site"]["languages"] = ["en", "es"]
    config["terms"] = TERMS
    return config


def build(data_dir: Path, shared) -> Path:
    out = Path(tempfile.mkdtemp(prefix="publick-shared-")) / "site"
    real_load, real_shared = build_site.load_config, build_site.Shared
    build_site.load_config, build_site.Shared = two_languages, shared
    try:
        build_site.build("gloucester", out, data_dir=data_dir, now=BUILT_AT, missing={})
    finally:
        build_site.load_config, build_site.Shared = real_load, real_shared
    return out


def differing(a: Path, b: Path) -> list[str]:
    compared = filecmp.dircmp(a, b)
    out = [str(Path(a, name)) for name in compared.left_only + compared.right_only + compared.diff_files]
    out += [f for name in compared.common_dirs for f in differing(a / name, b / name)]
    # filecmp compares sizes and times first: read the files themselves.
    out += [str(a / name) for name in compared.same_files if (a / name).read_bytes() != (b / name).read_bytes()]
    return out


def test_a_site_in_two_languages_is_the_same_whether_they_share_their_work_or_not(data_dir):
    shared = build(data_dir, build_site.Shared)
    real = build_site.Shared
    unshared = build(data_dir, lambda: real(glossary_matches=Unkept(), templates=UnkeptTemplates(), addresses=Unkept()))
    assert (shared / "es" / "meetings" / "index.html").exists()
    assert differing(shared, unshared) == []
    # A filter given a constant runs in each language (not folded into the template the languages share).
    spanish = (shared / "es" / "about" / "accessibility" / "index.html").read_text(encoding="utf-8")
    assert "de septiembre de 2026" in spanish and "September" not in spanish
