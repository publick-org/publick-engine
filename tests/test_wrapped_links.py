"""Links an email filter rewrote, read back to the address they wrap (pipeline/wrapped_links.py)."""

from pipeline.wrapped_links import unwrap

SHARE = "https://hamden.zoom.us/rec/share/tx0ryb.2ZZl6t?pwd=DJEB_SA-AA"


def test_barracuda_linkprotect():
    # Hamden's Police Commission of 2026-09-04, as its CivicClerk event links it.
    wrapped = ("https://linkprotect.cudasvc.com/url?a=https%3a%2f%2fhamden.zoom.us%2frec%2fshare%2ftx0ryb.2ZZl6t"
               "%3fpwd%3dDJEB_SA-AA&c=E,1,9ZbAMl4Fcb3E4DvjpIDxvpRS8wcQ,,&typo=1")
    assert unwrap(wrapped) == SHARE


def test_microsoft_safe_links():
    wrapped = ("https://nam12.safelinks.protection.outlook.com/?url=https%3A%2F%2Fhamden.zoom.us%2Frec%2Fshare%2F"
               "tx0ryb.2ZZl6t%3Fpwd%3DDJEB_SA-AA&data=05%7C02%7Cclerk%40example.gov%7C&sdata=x&reserved=0")
    assert unwrap(wrapped) == SHARE


def test_proofpoint_v2():
    wrapped = ("https://urldefense.proofpoint.com/v2/url?u=https-3A__hamden.zoom.us_rec_share_tx0ryb.2ZZl6t-3Fpwd-3D"
               "DJEB-5FSA-2DAA&d=DwMFaQ&c=abc&r=def&m=ghi&s=jkl&e=")
    assert unwrap(wrapped) == SHARE


def test_proofpoint_v3():
    # Each "*" is the next character encoded after the ";": "?" and "=" here, base64url "Pz0".
    wrapped = "https://urldefense.com/v3/__https://hamden.zoom.us/rec/share/tx0ryb.2ZZl6t*pwd*DJEB_SA-AA__;Pz0!!abc$"
    assert unwrap(wrapped) == SHARE
    # A run: "**A" is the next two characters.
    assert unwrap("https://urldefense.com/v3/__https://a.zoom.us/rec/share/x**Ay__;Pz0!!abc$") == (
        "https://a.zoom.us/rec/share/x?=y")
    # Nothing encoded.
    assert unwrap("https://urldefense.com/v3/__https://a.zoom.us/rec/share/x__!!abc$") == "https://a.zoom.us/rec/share/x"


def test_wrapped_twice_and_not_wrapped():
    inner = "https://linkprotect.cudasvc.com/url?a=https%3a%2f%2fhamden.zoom.us%2frec%2fshare%2fx&c=E,1,,&typo=1"
    outer = "https://nam12.safelinks.protection.outlook.com/?url=" + inner.replace("%", "%25").replace("&", "%26")
    assert unwrap(outer) == "https://hamden.zoom.us/rec/share/x"
    for url in (SHARE, " https://www.youtube.com/watch?v=x ", "", "https://linkprotect.cudasvc.com/url?c=E"):
        assert unwrap(url) == url.strip()
    # A wrapper whose parameter isn't an address is left as it is.
    assert unwrap("https://linkprotect.cudasvc.com/url?a=javascript%3aalert(1)") == (
        "https://linkprotect.cudasvc.com/url?a=javascript%3aalert(1)")


def test_government_wrappers_and_a_link_that_cant_be_read():
    assert unwrap("https://gcc02.safelinks.protection.office365.us/?url=https%3A%2F%2Fa.zoom.us%2Frec%2Fshare%2Fx"
                  "&data=05") == "https://a.zoom.us/rec/share/x"
    assert unwrap("https://urldefense.us/v3/__https://a.zoom.us/rec/share/x__;!!abc$") == "https://a.zoom.us/rec/share/x"
    # An address urlsplit can't read (an unclosed "[") is left as it is, wrapped or not, rather than raising.
    assert unwrap("http://[bad") == "http://[bad"
    wrapped = "https://nam12.safelinks.protection.outlook.com/?url=https%3A%2F%2F%5Bbad&data=05"
    assert unwrap(wrapped) == wrapped


def test_google_docs_viewer():
    # Stamford's Granicus agenda links redirect here, the PDF's address in its url parameter.
    pdf = "https://cityofstamford.granicus.com/DocumentViewer.php?file=cityofstamford_06f435fab60bf4b8.pdf&view=1"
    wrapped = ("https://docs.google.com/gview?url=https%3A%2F%2Fcityofstamford.granicus.com%2FDocumentViewer.php"
               "%3Ffile%3Dcityofstamford_06f435fab60bf4b8.pdf%26view%3D1&embedded=true")
    assert unwrap(wrapped) == pdf
    # Unencoded, as some of the same site's links give it, and by the viewer's older path.
    plain = "https://docs.google.com/gview?url=http://boardofreps.org/Data/Sites/43/userfiles/a.pdf&embedded=true"
    assert unwrap(plain) == "http://boardofreps.org/Data/Sites/43/userfiles/a.pdf"
    assert unwrap("https://docs.google.com/viewer?url=https%3A%2F%2Fa.example%2Fb.pdf") == "https://a.example/b.pdf"
    # Its current path, and under a Workspace domain.
    assert unwrap("https://docs.google.com/viewerng/viewer?url=https://a.example/b.pdf") == "https://a.example/b.pdf"
    assert unwrap("https://docs.google.com/a/city.example/viewer?url=https%3A%2F%2Fa.example%2Fb.pdf") == (
        "https://a.example/b.pdf")
    # A Google document itself, or the viewer with no address, isn't a wrapper.
    for link in ("https://docs.google.com/document/d/abc/edit?url=https%3A%2F%2Fa.example",
                 "https://docs.google.com/gview?embedded=true"):
        assert unwrap(link) == link
