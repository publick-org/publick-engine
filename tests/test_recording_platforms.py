"""Each video platform's recordings, read from saved listings (pipeline/recordings.py's PLATFORMS)."""

import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fakes import FIXTURES, FakeJSONResponse

from pipeline import cablecast, castus, civicclerk_media, gemini, internet_archive, recordings, telvue, transcribe, youtube


class FakeAPI:
    """Serves each URL that starts with a key the JSON fixture it names."""

    def __init__(self, routes: dict):
        self.routes = routes
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        for start, name in self.routes.items():
            if url.startswith(start):
                return FakeJSONResponse(json.loads((FIXTURES / name).read_text()))
        raise AssertionError(f"unexpected URL {url}")


# ---- CivicClerk --------------------------------------------------------------------------------

PORTLAND = {"platform": "civicclerk", "api_url": "https://portlandme.api.civicclerk.com/v1",
            "portal_url": "https://portlandme.portal.civicclerk.com",
            "media_url": "https://cpmedia.azureedge.net/portlandme",
            "boards": {"Planning Board": "^Planning Board$",
                       "City Council Sustainability and Transportation Committee": "^Sustainability and Transportation"}}


def test_civicclerk_reads_the_events_with_a_recording():
    data = json.loads((FIXTURES / "civicclerk_media_events.json").read_text())
    found = civicclerk_media.parse(data, PORTLAND)
    assert [(f["board"], f["date"], f["listing"], f["seconds"]) for f in found] == [
        ("City Council Sustainability and Transportation Committee", "2026-10-21", "civicclerk-8476", 9831),
        ("Planning Board", "2026-10-27", "civicclerk-8440", 8009)]
    # A live recording and an uploaded one are both at the media host, by their file's name.
    assert civicclerk_media.media(None, PORTLAND, found[0])["url"] == \
        "https://cpmedia.azureedge.net/portlandme/40454366-980f-4a46-9975-101708e7d939.mp4"
    assert civicclerk_media.media(None, PORTLAND, found[1])["url"] == "https://cpmedia.azureedge.net/portlandme/080ae5f365.mp4"
    assert found[1]["url"] == "https://portlandme.portal.civicclerk.com/event/8440/media"
    assert "hasMedia eq true" in civicclerk_media.events_url(PORTLAND["api_url"], "2026-10-15").replace("%20", " ")


def test_civicclerk_recordings_match_their_events_meeting():
    meetings = {"civicclerk-8440": {"id": "civicclerk-8440", "date": "2026-10-27", "body": "Planning Board"},
                "civicclerk-8441": {"id": "civicclerk-8441", "date": "2026-10-27", "body": "Planning Board"}}
    recording = {"board": "Planning Board", "date": "2026-10-27", "listing": "civicclerk-8440"}
    assert recordings.match(recording, meetings) == ("civicclerk-8440", "matched")
    # A listing put together into another meeting is matched to that one.
    assert recordings.match({**recording, "listing": "civicclerk-1"}, meetings, {"civicclerk-1": "civicclerk-8441"})[0] == \
        "civicclerk-8441"


# ---- Internet Archive ------------------------------------------------------------------------------

BURLINGTON = {"platform": "internet_archive", "collection": "cctvvt",
              "boards": {"City Council": r"^Burlington City Council\b", "Board of Finance": r"^Burlington Board of Finance\b",
                         "Development Review Board": r"^Burlington Development Review Board\b"}}


def test_internet_archive_reads_the_towns_meetings_from_a_collection():
    client = FakeAPI({internet_archive.SEARCH: "archive_search.json"})
    found = internet_archive.find(client, BURLINGTON, "2026-10-15", "America/New_York")
    query = parse_qs(urlsplit(client.urls[0]).query)
    assert query["q"] == ["collection:(cctvvt) AND publicdate:[2026-10-15 TO null]"]
    assert [(f["board"], f["date"]) for f in found] == [
        ("City Council", "2026-10-26"), ("Board of Finance", "2026-10-26"), ("Development Review Board", "2026-10-20")]
    council = found[0]
    assert council["id"] == "archive-cctv17vt-Burlington_City_Council_-_10_26_2026-gvXqokBy5k4"
    # Its agenda's event on the city's portal names its meeting.
    assert council["listing"] == "civicclerk-10093"
    assert "listing" not in found[1] or found[1]["listing"].startswith("civicclerk-")


def test_internet_archive_reads_the_mp3_once_converted():
    recording = {"item": "cctv17vt-Burlington_City_Council_-_10_5_2026-rVPnJur1kZc"}
    client = FakeAPI({"https://archive.org/metadata/": "archive_item_derived.json"})
    got = internet_archive.media(client, BURLINGTON, recording)
    assert got["url"] == ("https://archive.org/download/cctv17vt-Burlington_City_Council_-_10_5_2026-rVPnJur1kZc/"
                          "Burlington_City_Council_-_10_5_2026-rVPnJur1kZc.mp3")
    assert recording["seconds"] == 6179


def test_internet_archive_waits_for_the_conversion():
    client = FakeAPI({"https://archive.org/metadata/": "archive_item_pending.json"})
    assert internet_archive.media(client, BURLINGTON, {"item": "x"}) is None
    # With nothing pending and no MP3, the video is read.
    metadata = json.loads((FIXTURES / "archive_item_pending.json").read_text())
    metadata.pop("pending_tasks")
    assert internet_archive.audio_file(metadata)["format"] == "h.264 HD"


@pytest.mark.parametrize("value, seconds", [("6178.46", 6178), ("01:42:59", 6179), ("", None), ("x", None)])
def test_internet_archive_lengths(value, seconds):
    assert internet_archive.length({"length": value}) == seconds


def test_platform_config_checks():
    for name, source, message in [
        ("civicclerk", {"boards": {"City Council": "x"}}, "needs api_url"),
        ("internet_archive", {"boards": {"City Council": "x"}}, "needs collection"),
    ]:
        with pytest.raises(SystemExit, match=message):
            recordings.check({"recordings": {"sources": [{"platform": name, **source}]}})


# ---- TelVue ------------------------------------------------------------------------------------------

class FakeTelVue:
    def __init__(self):
        self.urls = []

    def get(self, url):
        from fakes import FakeResponse
        self.urls.append(url)
        name = ("telvue_playlist_items.html" if "playlist_items?offset=" in url else "telvue_master.m3u8"
                if url.endswith("master.m3u8") else "telvue_media.html" if "/media/" in url else "telvue_playlist.html")
        return FakeResponse((FIXTURES / name).read_bytes())


LOWELL = {"platform": "telvue", "player": "4jeRlBTetCoFJdyT5ssIvBrB9VUvRN0M", "playlists": [1757],
          "boards": {"City Council": "^City Council - ", "Committee of the Whole": r"^Committee of the Whole \d"}}


def test_telvue_reads_a_playlist_page_by_page():
    client = FakeTelVue()
    found = telvue.find(client, LOWELL, "2026-05-01", "America/New_York")
    # The playlist says 19, its page lists 12: the rest are asked for from there.
    assert client.urls[1] == "https://videoplayer.telvue.com/player/4jeRlBTetCoFJdyT5ssIvBrB9VUvRN0M/playlists/1757/playlist_items?offset=12"
    council = found[0]
    assert council == {"id": "telvue-1065910", "platform": "telvue", "board": "City Council", "date": "2026-10-27",
                       "title": "City Council - October 27, 2026",
                       "url": "https://videoplayer.telvue.com/player/4jeRlBTetCoFJdyT5ssIvBrB9VUvRN0M/media/1065910",
                       "seconds": 11960, "part": None, "media_id": "1065910"}
    whole = [f for f in found if f["board"] == "Committee of the Whole"]
    assert [(f["date"], f["part"]) for f in whole] == [("2026-05-18", 2)]
    # Titles with no date aren't read.
    assert all(f["date"] for f in found)


def test_telvue_reads_the_audio_only_stream():
    client = FakeTelVue()
    got = telvue.media(client, LOWELL, {"url": "https://videoplayer.telvue.com/player/x/media/1065910"})
    assert got["url"] == ("https://telvuevod-secure.akamaized.net/vodhls/vod_player/71/media/1065910/1793163525/"
                          "index-saac_128k_0-a1.m3u8")


# ---- Castus --------------------------------------------------------------------------------------------

class FakeCastus:
    def __init__(self):
        self.urls, self.posted = [], []

    def get(self, url):
        from fakes import FakeResponse
        self.urls.append(url)
        if url.endswith(".m3u8"):
            return FakeResponse((FIXTURES / "castus_master.m3u8").read_bytes())
        name = "castus_config.json" if url.startswith(castus.CONFIG) else "castus_playlist.json"
        return FakeJSONResponse(json.loads((FIXTURES / name).read_text()))

    def post_json(self, url, body):
        self.posted.append((url, body))
        return FakeJSONResponse(json.loads((FIXTURES / "castus_media.json").read_text()))


MEDFORD = {"platform": "castus", "channel": "medford", "playlists": ["Medford City Council"],
           "boards": {"City Council": r"^City Council \d",
                      "City Council Public Works and Facilities Committee": r"^City Council Public Works"}}


def test_castus_reads_a_playlist_by_name():
    client = FakeCastus()
    found = castus.find(client, MEDFORD, "2026-10-01", "America/New_York")
    assert client.urls[1] == f"{castus.PLAYLISTS}/65aaf7ac239d4e0df91594c3/playlist/Medford%20City%20Council"
    assert [(f["board"], f["date"], f["seconds"]) for f in found] == [
        ("City Council", "2026-10-27", 11128),
        ("City Council Public Works and Facilities Committee", "2026-10-21", 5118),
        ("City Council", "2026-10-13", 14236)]
    assert found[0]["url"] == "https://cloud.castus.tv/vod/#/medford/video/6ae2605584f38f000225131c"


def test_castus_takes_the_file_name_when_the_title_has_no_date():
    source = {"channel": "westfordcat", "boards": {"Select Board": r"^Select Board"}}
    video = {"_id": "6b0db32ff881120002247743", "access": "open",
             "metadata": {"title": "Select Board Meeting", "filename": "Select Board Meeting - 11/24/2026"}}
    found = castus.parse({"videos": [video]}, source)
    assert [(f["board"], f["date"], f["title"]) for f in found] == [
        ("Select Board", "2026-11-24", "Select Board Meeting - 11/24/2026")]
    # A title with its own date is kept, whatever the file is named.
    video["metadata"] = {"title": "Select Board 11/10/26", "filename": "SB_final.mp4"}
    assert castus.title(video) == "Select Board 11/10/26"
    # A file named for another meeting doesn't stand in for the title.
    video["metadata"] = {"title": "Planning and Community Development", "filename": "07/09/26 Zoning Board"}
    assert castus.title(video) == "Planning and Community Development"
    # With no title, the file name is the title.
    video["metadata"] = {"title": "  ", "filename": "Select Board Meeting - 11/24/2026"}
    assert castus.title(video) == "Select Board Meeting - 11/24/2026"


def test_castus_reads_the_smallest_stream():
    client = FakeCastus()
    got = castus.media(client, MEDFORD, {"video_id": "6ad8d491b2610c0002277ecf"})
    assert client.posted == [(castus.MEDIA, {"file": "6ad8d491b2610c0002277ecf", "type": "HLS", "user": ""})]
    assert got["url"] == "https://dlttx48mxf9m3.cloudfront.net/outputs/6ad8d491b2610c0002277ecf/Default/HLS/out360p.m3u8"


# ---- Cablecast ----------------------------------------------------------------------------------------

class FakeCablecast:
    def __init__(self, shows="cablecast_shows.json"):
        self.shows, self.urls = shows, []

    def get(self, url):
        from fakes import FakeResponse
        self.urls.append(url)
        if url.endswith(".m3u8"):
            return FakeResponse((FIXTURES / "cablecast_vod.m3u8").read_bytes())
        return FakeJSONResponse(json.loads((FIXTURES / self.shows).read_text()))


METHUEN = {"platform": "cablecast", "host": "https://methuentv.cablecast.tv", "projects": [157],
           "boards": {"City Council": r"^City Council (Regular |Special )?Meeting\b"}}


def test_cablecast_reads_a_projects_shows_with_their_recordings():
    client = FakeCablecast()
    found = cablecast.find(client, METHUEN, "2026-09-15", "America/New_York")
    assert client.urls == ["https://methuentv.cablecast.tv/cablecastapi/v1/shows?include=vod&page_size=50&offset=0&project=157"]
    # The title's date, where the show's own is a day off.
    assert [(f["id"], f["date"], f["seconds"]) for f in found] == [
        ("cablecast-8421", "2026-10-19", 8932), ("cablecast-8392", "2026-10-05", 7194),
        ("cablecast-8358", "2026-09-24", 318), ("cablecast-8355", "2026-09-21", 10410)]
    assert found[0]["url"] == "https://methuentv.cablecast.tv/internetchannel/show/8421"


def test_cablecast_reads_the_recordings_audio_track():
    got = cablecast.media(FakeCablecast(), METHUEN, {"vod_url": "https://methuentv.cablecast.tv/store-5/8426-cc-2026-10-19-v2/vod.mp4"})
    assert got["url"] == "https://methuentv.cablecast.tv/store-5/8426-cc-2026-10-19-v2/1080p_audio.m3u8"
    # An older recording, a single file, is read whole.
    old = "http://ondemand.satvonline.org/store-3/3975-Zoning-Board-Meeting-8-17-16-Medium-v1.mp4"
    assert cablecast.media(FakeCablecast(), METHUEN, {"vod_url": old}) == {"url": old}


def test_cablecast_waits_for_files_not_published_but_counts_a_refusal():
    # A playlist not there yet (404) waits without a failed try; a refusal (403, as Beverly's station
    # answers GitHub's runners) is a failed try, so the meeting can fall back to a backup source.
    from pipeline.http import FetchError

    class Processing(FakeCablecast):
        def __init__(self, status):
            super().__init__()
            self.status = status

        def get(self, url):
            if url.endswith(".m3u8"):
                raise FetchError(f"{url}: HTTP {self.status}", status=self.status)
            return super().get(url)

    vod = {"vod_url": "https://bevcam.cablecast.tv/store-4/13353-Beverly-Planning-Board-v2/vod.mp4"}
    assert cablecast.media(Processing(404), METHUEN, vod) is None
    for status in (403, 500):
        with pytest.raises(FetchError):
            cablecast.media(Processing(status), METHUEN, vod)


def test_cablecast_by_category_leaves_shows_without_a_recording():
    salem = {"platform": "cablecast", "host": "http://cc.satvonline.org", "categories": [44],
             "boards": {"Zoning Board of Appeals": r"^Salem Zoning Board of Appeals\b", "City Council": r"City Council"}}
    found = cablecast.find(FakeCablecast("cablecast_shows_category.json"), salem, "2026-10-01", "America/New_York")
    # The council's meetings of 10-22 have no recording yet (one is the live stream's placeholder).
    assert [(f["board"], f["date"]) for f in found] == [("Zoning Board of Appeals", "2026-10-21")]


# ---- YouTube, transcribed by Gemini ------------------------------------------------------------------------

class FakeHTTP:
    """requests.get or requests.post: the response given for each call, and what each was asked."""

    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        status, data = self.responses.pop(0)
        return SimpleNamespace(status_code=status, json=lambda: data, text=json.dumps(data))


METHUEN_SCHOOLS = {"platform": "youtube", "channel": "UCez3QQIzOP9up4JK-B08L5g",
                   "boards": {"School Committee": r"^Methuen School Committee \d"}}


def playlist_item(video_id, title, published="2026-10-27T01:00:00Z"):
    return {"snippet": {"title": title, "publishedAt": published, "resourceId": {"videoId": video_id}},
            "contentDetails": {"videoId": video_id, "videoPublishedAt": published}}


def test_youtube_lists_a_channels_uploads_from_the_data_api_and_their_lengths(monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-key")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    client = SimpleNamespace(get=lambda url: pytest.fail("the RSS feed isn't read with a key"))
    get = FakeHTTP(
        (200, {"items": [playlist_item("4DvgJgx_Q6U", "Methuen School Committee 10/26/2026"),
                         playlist_item("other", "Methuen Planning Board 10/27/2026"),
                         playlist_item("gone", "Deleted video")],
               "nextPageToken": "P2"}),
        (200, {"items": [playlist_item("old", "Methuen School Committee 9/8/2026", "2026-09-09T01:00:00Z")]}),
        (200, {"items": [{"id": "4DvgJgx_Q6U", "snippet": {"liveBroadcastContent": "none"},
                          "contentDetails": {"duration": "PT2H41M7S"}}]}))
    found = youtube.find(client, METHUEN_SCHOOLS, "2026-10-20", "America/New_York", get=get)
    assert [(f["id"], f["date"], f["seconds"]) for f in found] == [("youtube-4DvgJgx_Q6U", "2026-10-26", 9667)]
    assert found[0]["url"] == "https://www.youtube.com/watch?v=4DvgJgx_Q6U"
    # A channel's videos are its uploads playlist, read a page at a time; the key goes in a header, never in the
    # address.
    (url, first), (_, second), (videos, _) = get.calls
    assert url == "https://youtube.googleapis.com/youtube/v3/playlistItems"
    assert first["params"]["playlistId"] == "UU" + METHUEN_SCHOOLS["channel"][2:] and "pageToken" not in first["params"]
    assert second["params"]["pageToken"] == "P2"
    assert videos == "https://youtube.googleapis.com/youtube/v3/videos"
    assert all(kwargs["headers"] == {"x-goog-api-key": "test-key"} and "test-key" not in json.dumps(kwargs["params"])
               for _, kwargs in get.calls)


def test_youtube_lists_a_playlist_and_reads_at_most_list_pages():
    gloucester = {"platform": "youtube", "playlist": "PLTfh1ln9eCuqLMvsNOiCQFEh7rrRC6f9o",
                  "boards": {"City Council": r"^\s*gloucester\s+(?:special\s+)?city\s+council\s+meeting\b"}}
    page = {"items": [playlist_item("Kb0teFwRY1s", "Gloucester City Council Meeting | October 27, 2026")],
            "nextPageToken": "more"}
    get = FakeHTTP(*[(200, page)] * youtube.LIST_PAGES)
    found = youtube.listed(gloucester, "k", get)
    assert len(get.calls) == youtube.LIST_PAGES
    assert get.calls[0][1]["params"]["playlistId"] == "PLTfh1ln9eCuqLMvsNOiCQFEh7rrRC6f9o"
    assert {(f["id"], f["board"], f["date"]) for f in found} == {("youtube-Kb0teFwRY1s", "City Council", "2026-10-27")}


def test_youtube_reads_another_page_only_while_it_could_hold_a_meeting_since():
    page = {"items": [playlist_item("new", "Methuen School Committee 10/26/2026", "2026-10-27T01:00:00Z"),
                      playlist_item("old", "Methuen School Committee 10/6/2026", "2026-10-07T01:00:00Z")],
            "nextPageToken": "more"}
    get = FakeHTTP((200, page))
    found = youtube.listed(METHUEN_SCHOOLS, "k", get, since="2026-10-20")
    # The page reached back past since: one request, a quota unit.
    assert len(get.calls) == 1 and [f["video_id"] for f in found] == ["new", "old"]


AUGUSTA = {"platform": "youtube", "channel": "UCWA4ik3JXCsQQQFMLnt6BjA", "undated_titles": "stream_start",
           "boards": {"City Council": r"^Augusta City Council Meeting"}}


def test_youtube_dates_an_undated_title_by_the_day_its_stream_started(monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-key")
    get = FakeHTTP(
        (200, {"items": [playlist_item("council", "Augusta City Council Meeting", "2026-12-11T13:55:44Z"),
                         playlist_item("abandoned", "Augusta City Council Meeting", "2026-12-10T22:04:28Z"),
                         playlist_item("dated", "Augusta City Council Meeting 12/4/2026", "2026-12-05T13:00:00Z"),
                         playlist_item("old", "Augusta City Council Meeting", "2026-11-01T13:00:00Z")]}),
        (200, {"items": [{"id": "dated", "snippet": {"liveBroadcastContent": "none"},
                          "contentDetails": {"duration": "PT1H"}},
                         {"id": "council", "snippet": {"liveBroadcastContent": "none"},
                          "contentDetails": {"duration": "PT1H40M15S"},
                          # 6:25 pm in Augusta on the 10th; published the next morning.
                          "liveStreamingDetails": {"actualStartTime": "2026-12-10T23:25:38Z"}},
                         {"id": "abandoned", "snippet": {"liveBroadcastContent": "none"},
                          "contentDetails": {"duration": "P0D"},
                          "liveStreamingDetails": {"scheduledStartTime": "2026-12-10T22:04:27Z"}},
                         {"id": "old", "snippet": {"liveBroadcastContent": "none"},
                          "contentDetails": {"duration": "PT1H"},
                          "liveStreamingDetails": {"actualStartTime": "2026-10-31T23:00:00Z"}}]}))
    found = youtube.find(None, AUGUSTA, "2026-11-15", "America/New_York", get=get)
    assert sorted((f["video_id"], f["date"], f["seconds"]) for f in found) == [
        ("council", "2026-12-10", 6015), ("dated", "2026-12-04", 3600)]
    # The streams' starts come with every video's length, in one request.
    assert len(get.calls) == 2 and "liveStreamingDetails" in get.calls[1][1]["params"]["part"]
    # Without a key to ask when a stream started, the source is an error, not a quiet nothing.
    from fakes import FakeResponse

    from pipeline.http import FetchError
    monkeypatch.delenv("YOUTUBE_API_KEY")
    feed = (FIXTURES / "youtube_feed.xml").read_bytes().replace(b"Methuen School Committee 10-26-2026",
                                                                b"Augusta City Council Meeting")
    with pytest.raises(FetchError, match="YOUTUBE_API_KEY"):
        youtube.find(SimpleNamespace(get=lambda url: FakeResponse(feed)), AUGUSTA, "2026-08-01", "America/New_York")


def test_youtube_dates_an_undated_title_by_the_day_it_was_published(monkeypatch):
    from fakes import FakeResponse
    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    feed = (FIXTURES / "youtube_feed.xml").read_bytes().replace(b"Methuen School Committee 10-26-2026",
                                                                b"Methuen School Committee Meeting")
    client = SimpleNamespace(get=lambda url: FakeResponse(feed))
    source = {**METHUEN_SCHOOLS, "boards": {"School Committee": r"^Methuen School Committee"}}
    assert len(youtube.find(client, source, "2026-08-01", "America/New_York")) == 5
    found = youtube.find(client, {**source, "undated_titles": "published"}, "2026-08-01", "America/New_York")
    undated = [f for f in found if f["title"] == "Methuen School Committee Meeting"]
    assert len(found) == 6 and undated[0]["date"] == youtube.local_day(undated[0]["published"], "America/New_York")


def test_youtube_undated_titles_must_name_a_way_to_date_them():
    with pytest.raises(SystemExit, match="undated_titles"):
        youtube.check({**AUGUSTA, "undated_titles": "upload"}, "recordings source 1")
    with pytest.raises(SystemExit, match="listed"):
        youtube.check({**AUGUSTA, "boards": recordings.LISTED}, "recordings source 1")
    youtube.check(AUGUSTA, "recordings source 1")


def test_youtube_data_api_errors_are_fetch_errors():
    from pipeline.http import FetchError
    with pytest.raises(FetchError, match="HTTP 403"):
        youtube.listed(METHUEN_SCHOOLS, "k", FakeHTTP((403, {"error": {"message": "quota"}})))


def test_youtube_without_a_key_finds_videos_that_wait(monkeypatch):
    from fakes import FakeResponse
    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    client = SimpleNamespace(get=lambda url: FakeResponse((FIXTURES / "youtube_feed.xml").read_bytes()))
    found = youtube.find(client, METHUEN_SCHOOLS, "2026-09-01", "America/New_York", get=lambda *a, **k: pytest.fail())
    assert len(found) == 4 and all("seconds" not in f for f in found)
    assert youtube.transcript(None, METHUEN_SCHOOLS, {**found[0], "seconds": 600}) is None


def test_a_live_video_has_no_length_yet():
    get = FakeHTTP((200, {"items": [{"id": "a", "snippet": {"liveBroadcastContent": "live"}, "contentDetails": {"duration": "P0D"}},
                                    {"id": "b", "snippet": {"liveBroadcastContent": "none"}, "contentDetails": {"duration": "PT45M"}}]}))
    assert youtube.details(["a", "b"], "k", get) == {"a": {"seconds": None}, "b": {"seconds": 2700}}


def test_a_video_not_public_or_still_processing_has_no_length_yet():
    def item(id_, privacy="public", upload="processed"):
        return {"id": id_, "snippet": {"liveBroadcastContent": "none"}, "contentDetails": {"duration": "PT3H30M45S"},
                "status": {"privacyStatus": privacy, "uploadStatus": upload}}
    get = FakeHTTP((200, {"items": [item("public"), item("unlisted", privacy="unlisted"),
                                    item("processing", upload="uploaded")]}))
    assert youtube.details(["public", "unlisted", "processing"], "k", get) == {
        "public": {"seconds": 12645}, "unlisted": {"seconds": None}, "processing": {"seconds": None}}
    assert get.calls[0][1]["params"]["part"] == "contentDetails,snippet,status"


def interaction(text, tokens=(1000, 500)):
    return {"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": text}]}],
            "usage": {"total_input_tokens": tokens[0], "total_output_tokens": tokens[1]}}


def test_gemini_transcribes_a_video_a_part_at_a_time(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    post = FakeHTTP(
        (200, interaction("[0:00:05] Good evening. The committee will come to order.\n[0:12:40] Motion to approve the budget.")),
        # The second part's times, given from its own start: moved to the recording's.
        (200, interaction("[0:01:10] The motion carries 5 to 0.\nThe meeting is adjourned.")),
    )
    text, made = youtube.transcript(None, METHUEN_SCHOOLS, {"id": "youtube-abc", "video_id": "abc", "seconds": 1500,
                                                            "title": "School Committee", "date": "2026-10-26"}, post=post)
    assert text == ("[0:00:05] Good evening. The committee will come to order.\n"
                    "[0:12:40] Motion to approve the budget.\n"
                    "[0:21:10] The motion carries 5 to 0. The meeting is adjourned.\n")
    # The model, not the tokens it took: the recording's record is public.
    assert made == {"model": gemini.MODEL}
    first, second = (kwargs["json"] for _, kwargs in post.calls)
    video = first["input"][0]
    assert video["uri"] == "https://www.youtube.com/watch?v=abc"
    # The API takes the offsets as strings of seconds; a number is refused (400, "Invalid input at 'input[0].processing'").
    assert video["processing"] == {"type": "static", "start_offset": "0s", "end_offset": "1200s", "fps": gemini.FPS,
                                   "content_layers": ["audio"]}
    # Asked of the Flex tier, at half the price.
    assert first["service_tier"] == "flex"
    assert second["input"][0]["processing"]["start_offset"] == "1200s" and second["input"][0]["processing"]["end_offset"] == "1500s"
    assert first["store"] is False
    assert "from 0:20:00 to 0:25:00" in second["input"][1]["text"]
    assert post.calls[0][1]["headers"]["x-goog-api-key"] == "test-key"


@pytest.mark.parametrize("start, seconds, expected", [
    (0, 2401, [(0, 1200), (1200, 2401)]),                 # Lowell's 40:01: no part of a second
    (0, 2459, [(0, 1200), (1200, 2459)]),
    (0, 2460, [(0, 1200), (1200, 2400), (2400, 2460)]),   # a minute is a part of its own
    (0, 2400, [(0, 1200), (1200, 2400)]),
    (0, 30, [(0, 30)]),                                   # a video shorter than a minute is one part
    (300, 1530, [(300, 1530)]),                           # from where the meeting starts in the video
])
def test_gemini_never_asks_for_a_last_part_too_short_to_have_a_frame(start, seconds, expected):
    assert gemini.parts(start, seconds) == expected


def test_a_video_whose_last_second_was_refused_is_transcribed_from_the_parts_kept():
    """Lowell's 2026-10-28: its first two parts were answered and kept, and 0:40:00 to 0:40:01 refused (400) twice.
    Asked again, the parts kept are the whole video, and nothing is asked."""
    done = {"model": gemini.MODEL, "clip": gemini.CLIP_SECONDS,
            "parts": {"0": ["[0:00:05] Call to order."], "1200": ["[0:39:50] Adjourned."]}}
    text, usage = gemini.transcribe(FakeHTTP(), "-3u6b6KOhQQ", 2401, "x", "2026-10-28", "k", done=done,
                                    sleep=lambda s: pytest.fail("a part was asked for"))
    assert text == "[0:00:05] Call to order.\n[0:39:50] Adjourned.\n" and usage["requests"] == 0


def test_gemini_errors_are_a_failed_try():
    from pipeline.http import FetchError
    waits = []
    # The day's requests used up: not asked again.
    post = FakeHTTP((429, {"error": {"message": "Rate limit exceeded: requests per day"}}))
    with pytest.raises(gemini.Unavailable, match="HTTP 429"):
        gemini.transcribe(post, "abc", 600, "x", "2026-10-26", "k", sleep=waits.append)
    assert len(post.calls) == 1 and waits == []
    # A request the API refuses (400) isn't asked again either.
    with pytest.raises(FetchError, match="HTTP 400"):
        gemini.transcribe(FakeHTTP((400, {"error": {"message": "Invalid input"}})), "abc", 600, "x", "2026-10-26", "k",
                          sleep=waits.append)
    # Busy every time: shed by Flex twice, then asked of the standard tier at once and after a wait, then unavailable
    # for now.
    post = FakeHTTP(*[(503, {"error": {"message": "high demand"}})] * 4)
    with pytest.raises(gemini.Unavailable, match="HTTP 503"):
        gemini.transcribe(post, "abc", 600, "x", "2026-10-26", "k", sleep=waits.append)
    assert len(post.calls) == 4 and waits == [gemini.RETRY_WAITS[0], gemini.RETRY_WAITS[2]]
    assert [kwargs["json"]["service_tier"] for _, kwargs in post.calls] == ["flex", "flex", "standard", "standard"]
    # Answered with nothing every time: by the model twice and its fallback once, then a failed try.
    post = FakeHTTP(*[(200, interaction("\n"))] * 3)
    with pytest.raises(transcribe.TranscribeError, match="answered a part with nothing"):
        gemini.transcribe(post, "abc", 600, "x", "2026-10-26", "k", sleep=lambda s: None)
    assert len(post.calls) == 3
    # A meeting with no speech at all.
    with pytest.raises(transcribe.TranscribeError, match="heard nothing"):
        gemini.transcribe(FakeHTTP((200, interaction("[no speech]"))), "abc", 600, "x", "2026-10-26", "k")


def test_a_part_flex_sheds_is_asked_of_the_standard_tier():
    waits, paid, gated = [], [], []
    shed = (503, {"error": {"message": "gemini-3.8-flash is currently experiencing high demand"}})
    busy = (429, {"error": {"message": "The flex tier is at capacity"}})
    post = FakeHTTP(shed, busy, (200, interaction("[0:00:05] Good evening.")))
    data, text = gemini.ask(post, gemini.request("abc", 0, 600, "x", "2026-10-26"), "k", sleep=waits.append,
                            gate=lambda: gated.append(1), paid=lambda model, d: paid.append(d["service_tier"]))
    # Shed twice: the standard tier at once, without another of the day's requests counted for the sheds.
    assert [kwargs["json"]["service_tier"] for _, kwargs in post.calls] == ["flex", "flex", "standard"]
    assert waits == [gemini.RETRY_WAITS[0]] and paid == ["standard"] and len(gated) == 1
    # A limit on requests a minute isn't a shed: waited out on Flex.
    waits.clear()
    post = FakeHTTP((429, {"error": {"message": "too many requests a minute"}}), (200, interaction("[0:00:05] Hi.")))
    gemini.ask(post, gemini.request("abc", 0, 600, "x", "2026-10-26"), "k", sleep=waits.append)
    assert [kwargs["json"]["service_tier"] for _, kwargs in post.calls] == ["flex", "flex"] and waits == [30]
    # Past TIMEOUT on Flex counts as a shed.
    calls = []

    def slow_then_answer(url, **kwargs):
        calls.append(kwargs["json"]["service_tier"])
        if len(calls) <= 2:
            raise TimeoutError("Read timed out. (read timeout=960)")
        return SimpleNamespace(status_code=200, json=lambda: interaction("[0:00:05] Late."), text="")

    gemini.ask(slow_then_answer, gemini.request("abc", 0, 600, "x", "2026-10-26"), "k", sleep=lambda s: None)
    assert calls == ["flex", "flex", "standard"]
    # Answered by Flex: paid as Flex.
    paid.clear()
    gemini.ask(FakeHTTP((200, interaction("[0:00:05] Hello."))), gemini.request("abc", 0, 600, "x", "2026-10-26"), "k",
               paid=lambda model, d: paid.append(d["service_tier"]))
    assert paid == ["flex"]


def test_gemini_asks_again_while_busy_or_answering_nothing():
    waits = []
    post = FakeHTTP((503, {"error": {"message": "high demand"}}), (429, {"error": {"message": "too many requests a minute"}}),
                    (200, interaction("\n")), (200, interaction("[0:00:05] Good evening.")))
    text, usage = gemini.transcribe(post, "abc", 600, "x", "2026-10-26", "k", sleep=waits.append)
    assert text == "[0:00:05] Good evening.\n" and len(post.calls) == 4 and waits == list(gemini.RETRY_WAITS)
    assert usage["requests"] == 1


EMPTY = (200, interaction("\n"))


def test_an_answer_of_nothing_is_paid_for_twice_at_most_then_the_fallback_is_asked_once():
    waits, paid = [], []
    # Answered with nothing twice: not asked of the model a third time.
    post = FakeHTTP(EMPTY, EMPTY)
    with pytest.raises(gemini.Empty):
        gemini.ask(post, gemini.request("abc", 0, 600, "x", "2026-10-26"), "k", sleep=waits.append,
                   paid=lambda model, d: paid.append(model))
    assert len(post.calls) == 2 and paid == [gemini.MODEL] * 2 and waits == [gemini.RETRY_WAITS[0]]
    # Then the fallback, once, which answers.
    paid.clear()
    post = FakeHTTP(EMPTY, EMPTY, (200, interaction("[0:00:05] Good evening.")))
    text, usage = gemini.transcribe(post, "abc", 600, "x", "2026-10-26", "k", sleep=lambda s: None,
                                    paid=lambda model, d: paid.append(model))
    assert text == "[0:00:05] Good evening.\n"
    assert paid == [gemini.MODEL, gemini.MODEL, gemini.FALLBACK] and usage["fallback_requests"] == 1


def test_a_part_answered_with_nothing_by_both_models_fails_the_try_with_the_parts_before_it_kept():
    paid, kept = [], []
    # The second part answered with nothing by the model twice and the fallback once: the try fails there, three
    # answers paid for, the first part kept and the third not asked for.
    post = FakeHTTP((200, interaction("[0:00:05] Call to order.")), EMPTY, EMPTY, EMPTY)
    with pytest.raises(gemini.Empty):
        gemini.transcribe(post, "abc", 3600, "x", "2026-10-26", "k", sleep=lambda s: None,
                          keep=lambda done: kept.append(dict(done["parts"])), paid=lambda model, d: paid.append(model))
    assert paid == [gemini.MODEL, gemini.MODEL, gemini.MODEL, gemini.FALLBACK]
    assert [kwargs["json"]["input"][0]["processing"]["start_offset"] for _, kwargs in post.calls] == ["0s"] + ["1200s"] * 3
    assert kept == [{"0": ["[0:00:05] Call to order."]}]
    # Answered with nothing by the model twice, then refused by the fallback: a failed try, not asked for in halves.
    post = FakeHTTP(EMPTY, EMPTY, BLOCKED)
    with pytest.raises(gemini.Empty):
        gemini.transcribe(post, "abc", 1200, "x", "2026-10-26", "k", sleep=lambda s: None)
    assert [kwargs["json"]["model"] for _, kwargs in post.calls] == [gemini.MODEL, gemini.MODEL, gemini.FALLBACK]
    # Refused by the model, then answered with nothing by the fallback twice: a failed try, not split.
    post = FakeHTTP(BLOCKED, EMPTY, EMPTY)
    with pytest.raises(gemini.Empty):
        gemini.transcribe(post, "abc", 1200, "x", "2026-10-26", "k", sleep=lambda s: None)
    assert [kwargs["json"]["model"] for _, kwargs in post.calls] == [gemini.MODEL, gemini.FALLBACK, gemini.FALLBACK]


def test_gemini_asks_for_little_thinking_and_counts_its_thoughts():
    answer = interaction("[0:00:05] Good evening.")
    answer["usage"]["total_thought_tokens"] = 300
    post = FakeHTTP((200, answer))
    _, usage = gemini.transcribe(post, "abc", 600, "x", "2026-10-26", "k")
    assert post.calls[0][1]["json"]["generation_config"]["thinking_level"] == "low"
    # Thoughts are billed as output.
    assert usage == {"requests": 1, "input_tokens": 1000, "output_tokens": 800}


def test_gemini_reads_minutes_past_an_hour_and_drops_no_speech():
    text = "[84:10] Roll call, please.\n[1:24:30] Motion carries.\n[no speech]\n[1:25:00] [inaudible]"
    assert gemini.paragraphs(text, 4800, 6000) == [(5050.0, "Roll call, please."), (5070.0, "Motion carries.")]


def test_gemini_paragraphs_start_at_times_inside_a_line():
    # gemini-3.8-flash wrote a 20-minute part as one line, with its paragraphs' times inline.
    text = "[0:00:02] Come to order. Pledge of Allegiance. [0:00:59] Roll call, Mr. Clerk. 11 present. [0:05:00] Moment of silence."
    assert gemini.paragraphs(text, 0, 1200) == [(2.0, "Come to order. Pledge of Allegiance."),
                                                (59.0, "Roll call, Mr. Clerk. 11 present."), (300.0, "Moment of silence.")]


NOT_PUBLIC = (403, {"error": {"message": "The caller does not have permission", "code": "permission_denied"}})


def test_a_video_gemini_cant_open_waits_then_fails(monkeypatch):
    from datetime import date

    from pipeline.http import FetchError
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    video = {"id": "youtube-Ia9lKnd_lTc", "video_id": "Ia9lKnd_lTc", "seconds": 600, "title": "City Council",
             "date": "2026-11-02"}
    waits = []
    # Asked once: asking again straight away won't make it public.
    post = FakeHTTP(NOT_PUBLIC)
    with pytest.raises(gemini.NotPublic, match="HTTP 403"):
        gemini.transcribe(post, "Ia9lKnd_lTc", 600, "x", "2026-11-02", "k", sleep=waits.append)
    assert len(post.calls) == 1 and waits == []
    # The day after the meeting, and the next: it waits, no failed try.
    for today in (date(2026, 11, 3), date(2026, 11, 4)):
        assert youtube.transcript(None, METHUEN_SCHOOLS, video, post=FakeHTTP(NOT_PUBLIC), today=today) is None
        # The day it was refused is kept, for the network's alert.
        assert video["refused_at"] == today.isoformat()
    # After PUBLIC_WAIT_DAYS, a failed try, with Gemini's answer.
    with pytest.raises(FetchError, match="permission"):
        youtube.transcript(None, METHUEN_SCHOOLS, video, post=FakeHTTP(NOT_PUBLIC), today=date(2026, 11, 5))


def test_a_youtube_transcript_goes_on_from_the_parts_already_answered(monkeypatch, tmp_path):
    from pipeline.documents import LocalDocuments
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    storage = LocalDocuments(tmp_path)
    video = {"id": "youtube-abc", "video_id": "abc", "seconds": 3000, "title": "School Committee", "date": "2026-10-26"}
    # The first part is answered; then the day's requests run out: the video waits, and no try is counted.
    post = FakeHTTP((200, interaction("[0:00:05] Good evening.")),
                    (429, {"error": {"message": "Rate limit exceeded: requests per day"}}))
    assert youtube.transcript(None, METHUEN_SCHOOLS, video, storage, post=post) is None
    kept = json.loads((tmp_path / "meetings" / "transcripts" / "youtube-abc.parts.json").read_text())
    # The parts, without token counts: the documents bucket is public.
    assert kept == {"model": gemini.MODEL, "clip": gemini.CLIP_SECONDS, "parts": {"0": ["[0:00:05] Good evening."]}}
    # The next run asks only for the parts still missing.
    post = FakeHTTP((200, interaction("[0:20:10] Motion to adjourn.")), (200, interaction("[0:40:00] So voted.")))
    text, made = youtube.transcript(None, METHUEN_SCHOOLS, video, storage, post=post)
    assert text == "[0:00:05] Good evening.\n[0:20:10] Motion to adjourn.\n[0:40:00] So voted.\n"
    assert [kwargs["json"]["input"][0]["processing"]["start_offset"] for _, kwargs in post.calls] == ["1200s", "2400s"]
    assert made == {"model": gemini.MODEL}


def test_parts_kept_with_token_counts_lose_them():
    done = {"model": gemini.MODEL, "clip": 600, "usage": {"requests": 1, "input_tokens": 1, "output_tokens": 1},
            "parts": {"0": ["[0:00:05] Kept."]}}
    kept = []
    text, usage = gemini.transcribe(FakeHTTP((200, interaction("[0:10:05] Now heard."))), "abc", 1200, "x", "2026-10-26",
                                    "k", clip=600, done=done, keep=lambda d: kept.append(json.loads(json.dumps(d))))
    assert text == "[0:00:05] Kept.\n[0:10:05] Now heard.\n"
    # This call's tokens are returned; none are kept with the parts.
    assert usage == {"requests": 1, "input_tokens": 1000, "output_tokens": 500}
    assert all("usage" not in d for d in kept)


def test_parts_from_another_model_are_asked_for_again():
    done = {"model": "gemini-old", "clip": gemini.CLIP_SECONDS, "parts": {"0": ["[0:00:05] Old."]},
            "usage": {"requests": 1, "input_tokens": 1, "output_tokens": 1}}
    text, usage = gemini.transcribe(FakeHTTP((200, interaction("[0:00:05] New."))), "abc", 600, "x", "2026-10-26", "k",
                                    done=done)
    assert text == "[0:00:05] New.\n" and usage["requests"] == 1


def test_a_youtube_source_without_a_channel_names_its_boards():
    config = {"recordings": {"sources": [{"platform": "youtube", "boards": ["City Council"]}]}}
    recordings.check(config)
    for boards in ({"City Council": "x"}, [], ["City Council", ""]):
        with pytest.raises(SystemExit, match="must list the boards"):
            recordings.check({"recordings": {"sources": [{"platform": "youtube", "boards": boards}]}})
    # With a channel, they're still patterns.
    with pytest.raises(SystemExit, match="map each board"):
        recordings.check({"recordings": {"sources": [{"platform": "youtube", "channel": "UCez3QQIzOP9up4JK-B08L5g",
                                                       "boards": ["City Council"]}]}})


def test_youtube_videos_linked_from_meetings():
    meetings = {
        "pg-1": {"id": "pg-1", "body": "City Council", "date": "2026-10-20", "title": "City Council Meeting",
                 "video_id": "abc123def45"},
        "pg-2": {"id": "pg-2", "body": "License Commission", "date": "2026-10-21", "video_id": "license0001"},
        "pg-3": {"id": "pg-3", "body": "City Council", "date": "2026-10-06", "video_id": "older000001"},
        "pg-4": {"id": "pg-4", "body": "City Council", "date": "2026-10-27", "video_id": "cancel00001",
                 "status": "cancelled"},
        "pg-5": {"id": "pg-5", "body": "City Council", "date": "2026-10-28"},
        "fs-6": {"id": "fs-6", "body": "Board of Education", "date": "2026-10-22", "video_id": "daystream01",
                 "video_start": 4210},
    }
    found = youtube.linked({"platform": "youtube", "boards": ["City Council", "Board of Education"]}, meetings,
                           "2026-10-15")
    assert [(f["id"], f["board"], f["listing"], f.get("video_start")) for f in found] == [
        ("youtube-abc123def45", "City Council", "pg-1", None),
        ("youtube-daystream01-4210", "Board of Education", "fs-6", 4210)]
    assert found[1]["url"] == "https://www.youtube.com/watch?v=daystream01&t=4210s"


def test_a_linked_video_is_transcribed_from_where_the_meeting_starts(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    post = FakeHTTP((200, interaction("[1:10:20] Call to order.")), (200, interaction("[1:30:10] Adjourned.")))
    text, made = youtube.transcript(None, {"platform": "youtube", "boards": ["Board of Education"]},
                                    {"id": "youtube-daystream01-4210", "video_id": "daystream01", "seconds": 6000,
                                     "video_start": 4210, "title": "Board of Education", "date": "2026-10-22"},
                                    post=post)
    assert [kwargs["json"]["input"][0]["processing"]["start_offset"] for _, kwargs in post.calls] == ["4210s", "5410s"]
    assert text == "[1:10:20] Call to order.\n[1:30:10] Adjourned.\n"


def test_civicclerk_events_keep_their_youtube_link():
    from pipeline import civicclerk
    event = {"id": 7, "startDateTime": "2026-10-19T18:00:00Z", "eventName": "City Council Regular Meeting",
             "externalMediaUrl": "https://www.youtube.com/live/0HBcno0GzaI?si=uFeE7lCLr1KxdiOu"}
    channel = {**event, "id": 8, "externalMediaUrl": "https://www.youtube.com/@schoolcommitteeSPS/streams"}
    first, second = civicclerk.parse_events({"value": [event, channel]}, "https://springfieldma.portal.civicclerk.com")
    assert first["video_id"] == "0HBcno0GzaI" and "video_id" not in second


BLOCKED = (400, {"error": {"message": "Input blocked: This request was blocked by Gemini's filters."}})


def test_a_part_the_model_declines_is_asked_of_the_fallback():
    post = FakeHTTP(BLOCKED, (200, interaction("[0:40:05] We owe $2.7 million.")))
    text, usage = gemini.transcribe(post, "abc", 600, "x", "2026-10-26", "k", clip=600, sleep=lambda s: pytest.fail())
    assert text == "[0:40:05] We owe $2.7 million.\n"
    assert [kwargs["json"]["model"] for _, kwargs in post.calls] == [gemini.MODEL, gemini.FALLBACK]
    assert usage["requests"] == 1 and usage["fallback_requests"] == 1


def test_a_part_both_decline_is_asked_for_in_halves_down_to_a_gap():
    # A 10-minute part refused by both: its halves are asked for; the second, refused again by both at
    # MIN_PIECE, is a gap.
    post = FakeHTTP(BLOCKED, BLOCKED, (200, interaction("[0:00:05] Good evening.")), BLOCKED, BLOCKED)
    text, usage = gemini.transcribe(post, "abc", 600, "x", "2026-10-26", "k", clip=600, sleep=lambda s: pytest.fail())
    assert text == f"[0:00:05] Good evening.\n[0:05:00] {gemini.GAP}\n"
    assert [(kwargs["json"]["model"], kwargs["json"]["input"][0]["processing"]["start_offset"]) for _, kwargs in post.calls] == [
        (gemini.MODEL, "0s"), (gemini.FALLBACK, "0s"), (gemini.MODEL, "0s"), (gemini.MODEL, "300s"),
        (gemini.FALLBACK, "300s")]
    assert usage["requests"] == 1


def test_a_recording_gemini_declines_throughout_is_a_failed_try():
    with pytest.raises(transcribe.TranscribeError, match="declined every part"):
        gemini.transcribe(FakeHTTP(BLOCKED, BLOCKED), "abc", 300, "x", "2026-10-26", "k")


def test_a_part_kept_with_a_gap_is_asked_for_again():
    done = {"model": gemini.MODEL, "clip": 600, "usage": {"requests": 1, "input_tokens": 1, "output_tokens": 1},
            "parts": {"0": ["[0:00:05] Kept."], "600": [f"[0:10:00] {gemini.GAP}"]}}
    post = FakeHTTP((200, interaction("[0:10:05] Now heard.")))
    text, _ = gemini.transcribe(post, "abc", 1200, "x", "2026-10-26", "k", clip=600, done=done)
    assert text == "[0:00:05] Kept.\n[0:10:05] Now heard.\n"
    assert [kwargs["json"]["input"][0]["processing"]["start_offset"] for _, kwargs in post.calls] == ["600s"]


def test_youtube_is_the_backup():
    own = {"id": "telvue-1", "platform": "telvue", "found_at": "2026-10-28T06:00", "source": 0}
    yt = {"id": "youtube-1", "platform": "youtube", "found_at": "2026-10-27T23:00", "source": 1}
    assert recordings.chosen([yt]) == [yt]
    # Found later, the town's own recording is still the one transcribed.
    assert recordings.chosen([yt, own]) == [own]
    # Once a meeting is transcribed, a recording found after it isn't.
    assert recordings.chosen([{**yt, "transcript": {"sha256": "x"}}, own])[0]["id"] == "youtube-1"


def test_a_recording_whose_transcript_is_read_is_chosen_first():
    telvue = {"id": "telvue-1", "platform": "telvue", "found_at": "2026-10-27T23:00", "source": 0}
    zoom_ = {"id": "zoom-1", "platform": "zoom", "found_at": "2026-10-28T06:00", "source": 1}
    yt = {"id": "youtube-1", "platform": "youtube", "found_at": "2026-10-27T22:00", "source": 2}
    assert recordings.reads_transcript("zoom") and not recordings.reads_transcript("telvue")
    # Found later, the Zoom recording, whose captions are the transcript, is the one transcribed.
    assert recordings.chosen([telvue, zoom_, yt]) == [zoom_]
    # A meeting already transcribed keeps its transcript.
    assert recordings.chosen([{**telvue, "transcript": {"sha256": "x"}}, zoom_])[0]["id"] == "telvue-1"
    # A backup platform still comes last, and one that can't be read isn't chosen.
    assert recordings.chosen([yt, zoom_]) == [zoom_]
    assert recordings.chosen([telvue, {**zoom_, "tries": recordings.MAX_TRIES}]) == [telvue]


def test_a_read_transcripts_parts_are_each_chosen():
    telvue = {"id": "telvue-1", "platform": "telvue", "found_at": "2026-10-27T23:00", "source": 0}
    parts = [{"id": f"zoom-{n}", "platform": "zoom", "found_at": "2026-10-28T06:00", "source": 1, "part": n}
             for n in (2, 1)]
    assert [r["id"] for r in recordings.chosen([telvue, *parts])] == ["zoom-1", "zoom-2"]


def test_a_recording_its_platform_has_no_audio_for_comes_after_one_it_has():
    stream = {"id": "youtube-1", "platform": "youtube", "found_at": "2026-10-27T06:00", "source": 1,
              "not_ready_since": "2026-10-27T06:00"}
    upload = {"id": "youtube-2", "platform": "youtube", "found_at": "2026-10-28T06:00", "source": 1}
    assert recordings.chosen([stream, upload]) == [upload]
    # Both waiting, or neither: the first found.
    assert recordings.chosen([stream, {**upload, "not_ready_since": "2026-10-28T06:00"}]) == [stream]
    # The town's own recording comes before a backup platform's even while it waits.
    own = {"id": "telvue-1", "platform": "telvue", "found_at": "2026-10-28T06:00", "source": 0,
           "not_ready_since": "2026-10-28T06:00"}
    assert recordings.chosen([upload, own]) == [own]


def test_youtube_asks_the_data_api_through_the_runs_client(monkeypatch):
    """The Data API is asked through the run's client (pipeline/http.py), as every reader's requests are: spaced,
    retried, and an error says what the API said."""
    from pipeline.http import FetchError, PoliteClient
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-key")
    asked, answers = [], [(200, {"items": [playlist_item("4DvgJgx_Q6U", "Methuen School Committee 10/26/2026")]}),
                          (403, {"error": {"message": "The request cannot be completed: quota exceeded."}})]

    def get(url, timeout, **kwargs):
        asked.append((url, kwargs))
        status, data = answers.pop(0)
        return SimpleNamespace(status_code=status, headers={}, json=lambda: data, text=json.dumps(data),
                               content=json.dumps(data).encode())
    client = PoliteClient("test", delay=0)
    client.session = SimpleNamespace(get=get)
    with pytest.raises(FetchError, match="YouTube Data API: HTTP 403: .*quota exceeded"):
        youtube.find(client, METHUEN_SCHOOLS, "2026-10-20", "America/New_York")
    assert [url for url, _ in asked] == [youtube.PLAYLIST_ITEMS, youtube.VIDEOS]
    assert all(kwargs["headers"] == {"x-goog-api-key": "test-key"} for _, kwargs in asked)
    assert client.request_count == 2


def test_a_failing_data_api_is_retried_once_and_says_why(monkeypatch):
    from pipeline import http
    from pipeline.http import FetchError, PoliteClient
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-key")
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    asked = []

    def get(url, timeout, **kwargs):
        asked.append(timeout)
        return SimpleNamespace(status_code=503, headers={}, text='{"error": {"message": "Backend Error"}}')
    client = PoliteClient("test", delay=0, timeout=30)
    client.session = SimpleNamespace(get=get)
    with pytest.raises(FetchError, match="YouTube Data API: HTTP 503: .*Backend Error") as raised:
        youtube.find(client, METHUEN_SCHOOLS, "2026-10-20", "America/New_York")
    # Asked once and tried again once (each request counts against the key's quota), with the API's own timeout.
    assert asked == [60, 60] and raised.value.status == 503


def test_gemini_is_asked_through_the_runs_client(monkeypatch):
    """Gemini's requests go through the run's client (pipeline/http.py PoliteClient.post), as every request of the run
    does: counted and spaced, each sent once, and its errors answered to Gemini's own loop, which reads them."""
    from pipeline.http import PoliteClient
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    answers = [(503, {"error": {"message": "high demand"}}), (200, interaction("[0:00:05] Good evening.")),
               (429, {"error": {"message": "Rate limit exceeded: requests per day"}})]
    sent, waits = [], []

    def post(url, timeout, **kwargs):
        sent.append((url, kwargs["headers"]))
        status, data = answers.pop(0)
        return SimpleNamespace(status_code=status, headers={}, json=lambda: data, text=json.dumps(data))
    client = PoliteClient("test", delay=0)
    client.session = SimpleNamespace(post=post)
    text, _ = gemini.transcribe(client.post, "abc", 600, "x", "2026-10-26", "test-key", sleep=waits.append)
    # Busy, then answered: Gemini's loop asked again after its own wait; the client didn't retry on its own.
    assert text == "[0:00:05] Good evening.\n" and waits == [gemini.RETRY_WAITS[0]] and client.request_count == 2
    assert all(headers["x-goog-api-key"] == "test-key" for _, headers in sent)
    # The day's requests used up: the client gives Gemini the answer, which it reads in full and stops on, and the
    # transcript waits for another day.
    assert youtube.transcript(client, METHUEN_SCHOOLS, {"id": "youtube-abc", "video_id": "abc", "seconds": 600,
                                                        "title": "x", "date": "2026-10-26"}) is None
    assert client.request_count == 3 and answers == []


# A meeting's first minutes, as Gemini wrote them, and its paragraphs again for a piece asked for twice.
SAID = ("Good evening and welcome to the Biddeford School Committee meeting of October 28th. Will the clerk please "
        "call the roll. Mayor LaFountain, here. Vice Chair Potvin, here. Member Clearwater, here. Member Ruel, here. "
        "Next is the approval of the minutes of October 14th. Motion by Member Potvin, seconded by Member "
        "Clearwater. All in favor? The minutes are approved. Next is the consent agenda with appointments and "
        "resignations as listed in the packet, including the food service and bus driver appointments. ")
INVENTED = ("Okay let's call the meeting to order and all rise for the pledge. Welcome everybody, first item on the "
            "agenda is a letter of interest for the vacancy. Anyone for public forum? Seeing none, motion to close "
            "public forum, made by Vice Chair Doherty, seconded by Mr. Murphy. All in favor? Aye. Item two is the "
            "interview and appointment of the candidates, and each will have five minutes to speak to the board. "
            "Our first candidate taught in the district for twenty years and now runs a tutoring center downtown, "
            "and she says the budget for special education is what brought her to apply. The second candidate is a "
            "parent of three children at the middle school who has served on the parent teacher organization. ")


def meeting_text(text, start=0, every=60, times=5):
    """Paragraphs of text, a minute apart from start: about 90 words each."""
    return "\n".join(f"[{transcribe.stamp(start + i * every)}] {text}" for i in range(times))


def test_a_transcript_gemini_wrote_again_differently_isnt_kept():
    kept = []
    post = FakeHTTP((200, interaction(meeting_text(SAID))), (200, interaction(meeting_text(INVENTED))))
    with pytest.raises(gemini.Inconsistent, match="isn't kept"):
        gemini.transcribe(post, "abc", 600, "School Committee", "2026-10-28", "k", keep=kept.append)
    # The piece with the most words asked for again; then the parts kept are dropped, for the next try.
    assert post.calls[1][1]["json"]["input"][0]["processing"]["start_offset"] == "0s"
    assert post.calls[1][1]["json"]["input"][0]["processing"]["end_offset"] == "300s"
    assert kept[-1] == {"model": gemini.MODEL, "clip": gemini.CLIP_SECONDS, "parts": {}}


def test_a_transcript_gemini_writes_again_alike_is_kept():
    again = meeting_text(SAID.replace("Will the clerk please", "Would the clerk").replace("here", "present"))
    post = FakeHTTP((200, interaction(meeting_text(SAID))), (200, interaction(again)))
    text, usage = gemini.transcribe(post, "abc", 600, "School Committee", "2026-10-28", "k")
    assert text.startswith("[0:00:00] Good evening") and usage["requests"] == 2


def test_a_transcript_too_short_to_tell_by_or_a_check_refused_is_kept():
    post = FakeHTTP((200, interaction("[0:00:05] Call to order. [0:01:00] Adjourned.")))
    gemini.transcribe(post, "abc", 600, "x", "2026-10-28", "k")
    assert len(post.calls) == 1
    post = FakeHTTP((200, interaction(meeting_text(SAID))), BLOCKED)
    text, _ = gemini.transcribe(post, "abc", 600, "x", "2026-10-28", "k")
    assert text.startswith("[0:00:00] Good evening") and len(post.calls) == 2


def test_the_pieces_checked_are_the_busiest_and_never_too_short_for_the_api():
    lines = [f"[0:00:10] {'word ' * 20}", f"[0:06:00] {'word ' * 200}", f"[0:10:30] {'word ' * 300}"]
    # The busiest five minutes first, cut to the video's end; none with fewer than CHECK_WORDS.
    assert gemini.busiest(lines, 0, 1800) == [(600, 900), (300, 600)]
    assert gemini.busiest(lines, 0, 640) == [(340, 640), (300, 600)]
    assert gemini.busiest(lines[:1], 0, 1800) == []
    # From where the meeting starts in the video (a link's &t=).
    assert gemini.busiest(lines, 100, 1800) == [(400, 700), (100, 400)]
    assert gemini.busiest([f"[0:07:00] {'word ' * 200}"], 130, 1800) == [(130, 430)]


def test_a_second_piece_that_agrees_keeps_the_transcript(monkeypatch):
    monkeypatch.setattr(gemini, "CHECK_TRIGRAMS", 20)
    text = meeting_text(SAID) + "\n" + meeting_text(INVENTED, start=600)
    elsewhere = meeting_text("The snow plows will run all night on the north side, and parking bans begin at "
                             "eight on every posted street until the storm is over and the roads are clear. ")
    # The busiest piece (INVENTED's, 0:10:00) answered unlike the transcript; the next (0:00:00) alike.
    post = FakeHTTP((200, interaction(text)), (200, interaction(elsewhere)), (200, interaction(meeting_text(SAID))))
    kept, usage = gemini.transcribe(post, "abc", 1200, "x", "2026-10-28", "k")
    assert kept.startswith("[0:00:00] Good evening") and usage["requests"] == 3
    assert [kwargs["json"]["input"][0]["processing"]["start_offset"] for _, kwargs in post.calls[1:]] == ["600s", "0s"]


def test_no_speech_where_the_transcript_has_words_disagrees():
    post = FakeHTTP((200, interaction(meeting_text(SAID))), (200, interaction(gemini.NO_SPEECH)),
                    (200, interaction(gemini.NO_SPEECH)))
    with pytest.raises(gemini.Inconsistent, match="0%"):
        gemini.transcribe(post, "abc", 600, "x", "2026-10-28", "k")


def test_a_check_gemini_cant_answer_doesnt_cost_a_try_or_the_transcript():
    post = FakeHTTP((200, interaction(meeting_text(SAID))), (400, {"error": {"message": "Request contains an invalid argument"}}))
    text, _ = gemini.transcribe(post, "abc", 600, "x", "2026-10-28", "k")
    assert text.startswith("[0:00:00] Good evening")


def test_a_check_gemini_is_unavailable_for_waits_with_the_parts_kept():
    kept = []
    post = FakeHTTP((200, interaction(meeting_text(SAID))),
                    (429, {"error": {"message": "Quota exceeded for requests per day"}}))
    with pytest.raises(gemini.Unavailable):
        gemini.transcribe(post, "abc", 600, "x", "2026-10-28", "k", keep=kept.append)
    assert kept[-1]["parts"]["0"]
    # The next try asks only for the check.
    post = FakeHTTP((200, interaction(meeting_text(SAID))))
    text, usage = gemini.transcribe(post, "abc", 600, "x", "2026-10-28", "k", done=kept[-1])
    assert usage["requests"] == 1 and post.calls[0][1]["json"]["input"][0]["processing"]["end_offset"] == "300s"


def test_gemini_is_given_the_meetings_agenda_to_spell_its_streets_and_names(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    post = FakeHTTP((200, interaction("[0:00:05] The hearing on 41 Hurd Street is continued.")))
    recording = {"id": "youtube-abc", "video_id": "abc", "seconds": 600, "title": "Planning Board", "date": "2026-11-02"}
    youtube.transcript(None, METHUEN_SCHOOLS, recording, post=post,
                       agenda="1. 41 HURD ST - Variance. Applicant: Thyrin Development.")
    prompt = post.calls[0][1]["json"]["input"][1]["text"]
    assert prompt.startswith(gemini.PROMPT.format(title="Planning Board", date="2026-11-02", start="0:00:00", end="0:10:00"))
    assert prompt.endswith("Don't write any of them unless it is said: Hurd Street, Thyrin")


def test_gemini_without_an_agenda_is_asked_as_before():
    body = gemini.request("abc", 0, 600, "Planning Board", "2026-11-02")
    assert body["input"][1]["text"] == gemini.PROMPT.format(title="Planning Board", date="2026-11-02",
                                                            start="0:00:00", end="0:10:00")
    assert gemini.request("abc", 0, 600, "Planning Board", "2026-11-02", vocabulary="") == body


def test_a_part_gemini_refuses_is_asked_of_the_fallback_and_in_halves_with_the_agenda():
    # Refused by the model and its fallback whole, then each half answered by the model.
    post = FakeHTTP(BLOCKED, BLOCKED, (200, interaction("[0:00:05] Hurd Street.")), (200, interaction("[0:10:05] Adjourned.")))
    gemini.transcribe(post, "abc", 1200, "x", "2026-10-26", "k", vocabulary="Hurd Street, Thyrin")
    assert [kwargs["json"]["model"] for _, kwargs in post.calls] == [gemini.MODEL, gemini.FALLBACK, gemini.MODEL, gemini.MODEL]
    assert all(kwargs["json"]["input"][1]["text"].endswith(": Hurd Street, Thyrin") for _, kwargs in post.calls)


def test_a_part_kept_from_before_the_agenda_is_kept():
    done = {"model": gemini.MODEL, "clip": 600, "parts": {"0": ["[0:00:05] Kept."]}}
    post = FakeHTTP((200, interaction("[0:10:05] Asked with the agenda.")))
    text, _ = gemini.transcribe(post, "abc", 1200, "x", "2026-10-26", "k", clip=600, done=done, vocabulary="Hurd Street")
    assert text == "[0:00:05] Kept.\n[0:10:05] Asked with the agenda.\n"
    assert len(post.calls) == 1
