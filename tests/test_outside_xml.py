"""XML read from other servers (a town's feeds, the network's sitemap index, Word files) is parsed with defusedxml,
which refuses a document that declares entities rather than expanding them."""

import io
import zipfile

import pytest

from pipeline import meetings_query as mq
from pipeline import opengov, wordfile, youtube
from pipeline.http import FetchError

# Ten entities, each ten of the one before: a few hundred bytes that expand to 10**9 "lol"s.
LAUGHS = ("<!DOCTYPE {root} [<!ENTITY lol0 \"lol\">"
          + "".join(f"<!ENTITY lol{i} \"{f'&lol{i - 1};' * 10}\">" for i in range(1, 10))
          + "]>")


def billion_laughs(root: str, inside: str, attributes: str = "") -> bytes:
    return (f'<?xml version="1.0"?>{LAUGHS.format(root=root)}'
            f"<{root}{attributes}>{inside.format(lol='&lol9;')}</{root}>").encode()


def test_a_youtube_feed_that_expands_entities_is_refused():
    feed = billion_laughs("feed", "<entry><title>{lol}</title></entry>", ' xmlns="http://www.w3.org/2005/Atom"')
    with pytest.raises(FetchError, match=r"isn't a feed \(EntitiesForbidden"):
        youtube.parse(feed, {"boards": ["City Council"]})


def test_an_opengov_feed_that_expands_entities_is_not_a_feed():
    feed = billion_laughs("rss", "<channel><item><title>{lol}</title></item></channel>")
    with pytest.raises(ValueError, match=r"^not a feed \(EntitiesForbidden"):
        opengov.parse_feed(feed)


def test_a_word_file_that_declares_entities_is_unreadable():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", billion_laughs("document", "<body><p>{lol}</p></body>"))
    with pytest.raises(wordfile.Unreadable, match=r"a Word \(.docx\) file that can't be read \(EntitiesForbidden"):
        wordfile.as_pdf(out.getvalue(), "https://example.org/a.docx")


def test_a_sitemap_index_that_declares_an_entity_is_refused():
    # One entity that expands to one town: the standard library's parser would read it as a town.
    body = (b'<?xml version="1.0"?><!DOCTYPE sitemapindex [<!ENTITY town "https://salem-ma.publick.org/sitemap.xml">]>'
            b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            b"<sitemap><loc>&town;</loc></sitemap></sitemapindex>")

    class Session:
        headers = {}

        def get(self, url, timeout):
            return type("Response", (), {"status_code": 200, "content": body})()

    with pytest.raises(mq.ReadError, match="isn't XML"):
        mq.SiteReader(session=Session()).towns()
