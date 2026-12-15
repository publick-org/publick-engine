"""Gemini's requests for YouTube transcripts (pipeline/youtube.py's Meter): each answered one is a line in the
town's cost log, priced by [recordings] gemini_prices, and each one sent is first counted against the network's
requests for the day ([recordings] gemini_daily_requests, cost_log.DailyRequests), across towns running at once.
Gemini is a stand-in (no API calls); the private store a stand-in bucket."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fakes import FakePrivateBucket
from test_recording_platforms import FakeHTTP, interaction

from pipeline import cost_log, fetch_recordings, gemini, recordings, youtube
from pipeline.config import LAYER_KEYS

NOW = datetime(2026, 11, 3, 9, 30, tzinfo=ZoneInfo("America/New_York"))
MONTH = "2026-11"
PRICES = {gemini.MODEL: {"input_price": 2.0, "output_price": 10.0},
          gemini.FALLBACK: {"input_price": 1.0, "output_price": 5.0}}
SOURCE = {"platform": "youtube", "boards": ["City Council"]}


def town(slug="lowell", **recording_settings):
    return {"slug": slug, "site": {"timezone": "America/New_York"},
            "recordings": {"sources": [SOURCE], "gemini_prices": PRICES, **recording_settings}}


def video(seconds=2400, video_id="abc"):
    return {"id": f"youtube-{video_id}", "video_id": video_id, "seconds": seconds, "title": "City Council",
            "date": "2026-11-02"}


def answer(text, id_, tokens=(100_000, 2_000), thoughts=500):
    data = interaction(text, tokens)
    data["usage"]["total_thought_tokens"] = thoughts
    return {**data, "id": id_}


def logged(store, month=MONTH):
    return cost_log.read_month(store, month)


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("PUBLICK_NETWORK_DIR", raising=False)
    for name in cost_log.PRIVATE_KEYS:
        monkeypatch.delenv(name, raising=False)


def test_each_answered_request_is_a_line_in_the_towns_log_and_counts_in_its_month(tmp_path, key):
    meter = youtube.Meter(town(), tmp_path, NOW, warn=pytest.fail)
    post = FakeHTTP((200, answer("[0:00:05] Good evening.", "int-1")),
                    # Answered with nothing: paid for all the same, and asked again.
                    (200, answer("", "int-2", tokens=(90_000, 0), thoughts=0)),
                    (200, answer("[0:01:00] Motion carries.", "int-3")))
    text, _ = youtube.transcript(None, SOURCE, video(), post=post, meter=meter, today=NOW.date())
    meter.close()
    assert text.startswith("[0:00:05] Good evening.")
    lines = logged(cost_log.LocalStore(tmp_path))
    assert [(e["kind"], e["key"], e["doc"], e["model"]) for e in lines] == [
        ("recording", f"gemini:int-{n}", "youtube-abc", gemini.MODEL) for n in (1, 2, 3)]
    # Thoughts are billed as output.
    assert lines[0]["usage"] == {"input_tokens": 100_000, "output_tokens": 2_500}
    assert lines[0]["cost"] == pytest.approx((100_000 * 2.0 + 2_500 * 10.0) / 1e6)
    assert lines[1]["cost"] == pytest.approx(90_000 * 2.0 / 1e6)
    row = json.loads((tmp_path / cost_log.LEDGER).read_text())[MONTH]
    assert row["recording_cost"] == pytest.approx(sum(e["cost"] for e in lines), abs=1e-4)
    assert cost_log.month_cost(row) == pytest.approx(row["recording_cost"])
    # Out of git, as every line is.
    assert (tmp_path / "costs" / ".gitignore").read_text() == cost_log.GITIGNORE


def test_a_model_with_no_price_is_logged_with_its_tokens_and_said_once(tmp_path, key):
    warned = []
    config = town()
    del config["recordings"]["gemini_prices"]
    meter = youtube.Meter(config, tmp_path, NOW, warn=warned.append)
    post = FakeHTTP((200, answer("[0:00:05] One.", "a")), (200, answer("[0:20:05] Two.", "b")))
    youtube.transcript(None, SOURCE, video(), post=post, meter=meter, today=NOW.date())
    lines = logged(cost_log.LocalStore(tmp_path))
    assert [e["cost"] for e in lines] == [0.0, 0.0] and lines[0]["usage"]["input_tokens"] == 100_000
    assert len(warned) == 1 and gemini.MODEL in warned[0]
    # Nothing about amounts: the run's log is public.
    assert "$" not in warned[0]


def test_the_days_limit_holds_across_towns_running_at_once(tmp_path, key):
    bucket, warned = FakePrivateBucket(), []

    def meter(slug):
        store = cost_log.BucketStore(bucket, "private", slug, tmp_path / slug)
        return youtube.Meter(town(slug, gemini_daily_requests=3), tmp_path / slug, NOW, warn=warned.append,
                             store=store, sleep=lambda s: None)

    lowell, salem = meter("lowell-ma"), meter("salem-ma")
    two_parts = [(200, answer("[0:00:05] One.", "l1")), (200, answer("[0:20:05] Two.", "l2"))]
    assert youtube.transcript(None, SOURCE, video(), post=FakeHTTP(*two_parts), meter=lowell, today=NOW.date())
    # Room for one more request today: Salem's first part is asked for, its second isn't, and the video waits.
    post = FakeHTTP((200, answer("[0:00:05] Salem.", "s1")))
    kept = {}
    storage = type("Storage", (), {"get": lambda self, *a: (_ for _ in ()).throw(OSError()),
                                   "put": lambda self, folder, name, body: kept.update({name: json.loads(body)})})()
    assert youtube.transcript(None, SOURCE, video(video_id="def"), storage=storage, post=post, meter=salem,
                              today=NOW.date()) is None
    assert len(post.calls) == 1 and list(kept["youtube-def.parts.json"]["parts"]) == ["0"]
    # Said in the run's log and its status; the other town's run was never stopped.
    assert len(warned) == 1 and "used up" in warned[0] and salem.stopped and not lowell.stopped
    day = datetime.now(ZoneInfo(gemini.QUOTA_ZONE)).date().isoformat()
    assert json.loads(bucket.objects[f"costs/_network/requests/gemini/{day}.json"]) == {"requests": 3}
    # Each town's requests are in its own log.
    for meter_, keys in ((lowell, ["gemini:l1", "gemini:l2"]), (salem, ["gemini:s1"])):
        meter_.close()
        assert [e["key"] for e in logged(meter_.store)] == keys


def test_a_count_another_run_wrote_first_is_read_again(tmp_path):
    bucket = FakePrivateBucket()
    store = cost_log.BucketStore(bucket, "private", "lowell-ma", tmp_path)
    counter = cost_log.DailyRequests(store, "gemini", "2026-11-03", sleep=lambda s: None)
    assert counter.take(5)
    other = cost_log.DailyRequests(cost_log.BucketStore(bucket, "private", "salem-ma", tmp_path), "gemini", "2026-11-03")
    # Salem's request lands between Lowell's read and its write: Lowell's write fails its condition, and counts again.
    bucket.before_put = lambda: other.take(5)
    assert counter.take(5)
    assert json.loads(bucket.objects["costs/_network/requests/gemini/2026-11-03.json"]) == {"requests": 3}


def test_without_the_private_store_the_count_is_the_towns_own_and_out_of_git(tmp_path):
    counter = cost_log.DailyRequests(cost_log.LocalStore(tmp_path), "gemini", "2026-11-03")
    assert [counter.take(2) for _ in range(3)] == [True, True, False]
    assert json.loads((tmp_path / "costs/_network/requests/gemini/2026-11-03.json").read_text()) == {"requests": 2}
    assert (tmp_path / "costs" / ".gitignore").exists()
    # Not a month of the town's lines.
    assert cost_log.LocalStore(tmp_path).months() == []


def test_a_store_that_cant_be_counted_in_sends_nothing(tmp_path, key):
    bucket = FakePrivateBucket()
    bucket.failing = None
    store = cost_log.BucketStore(bucket, "private", "lowell-ma", tmp_path)
    warned = []
    meter = youtube.Meter(town(gemini_daily_requests=10), tmp_path, NOW, store=store, sleep=lambda s: None,
                          warn=warned.append)
    post = FakeHTTP()
    assert youtube.transcript(None, SOURCE, video(), post=post, meter=meter, today=NOW.date()) is None
    assert post.calls == [] and meter.stopped and warned


def test_a_count_that_cant_be_read_stops_gemini_not_the_run(tmp_path, key):
    day = datetime.now(ZoneInfo(gemini.QUOTA_ZONE)).date().isoformat()
    count = tmp_path / f"costs/_network/requests/gemini/{day}.json"
    count.parent.mkdir(parents=True)
    count.write_text("{cut sh")
    meter = youtube.Meter(town(gemini_daily_requests=10), tmp_path, NOW, warn=lambda line: None)
    post = FakeHTTP()
    assert youtube.transcript(None, SOURCE, video(), post=post, meter=meter, today=NOW.date()) is None
    assert post.calls == []


def test_once_the_days_requests_are_used_up_the_run_asks_nothing_more(tmp_path, key):
    meter = youtube.Meter(town(gemini_daily_requests=1), tmp_path, NOW, warn=lambda line: None)
    post = FakeHTTP((200, answer("[0:00:05] One.", "a")))
    assert youtube.transcript(None, SOURCE, video(), post=post, meter=meter, today=NOW.date()) is None
    assert "used up" in meter.stopped
    reads = []
    meter.store = type("Unread", (), {"private": False, "__getattr__": lambda self, name: reads.append(name)})()
    assert youtube.transcript(None, SOURCE, video(video_id="def"), post=post, meter=meter, today=NOW.date()) is None
    assert len(post.calls) == 1 and reads == []


@pytest.mark.parametrize("by", ["env", "folder"])
def test_a_network_town_without_the_private_store_writes_no_costs_to_its_folder(tmp_path, key, monkeypatch, by):
    # Its data folder is committed to the network's repository: nothing about what was spent goes there.
    monkeypatch.delenv("PUBLICK_NETWORK_DIR", raising=False)
    if by == "env":
        monkeypatch.setenv("PUBLICK_NETWORK_DIR", str(tmp_path))
        data = tmp_path / "data"
    else:
        data = tmp_path / "network" / "towns" / "lowell-ma" / "data"
    warned = []
    meter = youtube.Meter(town(gemini_daily_requests=5), data, NOW, warn=warned.append)
    post = FakeHTTP((200, answer("[0:00:05] One.", "a")))
    assert youtube.transcript(None, SOURCE, video(seconds=600), post=post, meter=meter, today=NOW.date())
    meter.close()
    assert len(post.calls) == 1
    assert not (data / cost_log.LEDGER).exists() and cost_log.LocalStore(data).months() == []
    # Only the day's count, in data/costs/, which keeps itself out of git.
    written = sorted(str(f.relative_to(data)) for f in data.rglob("*") if f.is_file())
    assert written == ["costs/.gitignore", f"costs/_network/requests/gemini/{datetime.now(ZoneInfo(gemini.QUOTA_ZONE)).date()}.json"]
    assert any("aren't written to the cost log" in w for w in warned) and any("this town alone" in w for w in warned)


def test_only_the_networks_defaults_set_its_daily_limit(tmp_path):
    from pipeline.config import read_config

    (tmp_path / "defaults/states").mkdir(parents=True)
    (tmp_path / "defaults/network.toml").write_text("[recordings]\ngemini_daily_requests = 100\n")
    folder = tmp_path / "towns/lowell-ma/config"
    folder.mkdir(parents=True)
    own = '[site]\nname = "Lowell"\n[town]\nstate_abbr = "MA"\n[recordings]\nrecent_meetings = 2\n'
    (folder / "lowell.toml").write_text(own)
    assert read_config(folder / "lowell.toml", tmp_path)["recordings"]["gemini_daily_requests"] == 100
    (folder / "lowell.toml").write_text(own + "gemini_daily_requests = 5000\n")
    with pytest.raises(SystemExit, match="network.toml"):
        read_config(folder / "lowell.toml", tmp_path)
    (folder / "lowell.toml").write_text(own)
    (tmp_path / "defaults/states/ma.toml").write_text("[recordings]\ngemini_daily_requests = 5000\n")
    with pytest.raises(SystemExit, match="network.toml"):
        read_config(folder / "lowell.toml", tmp_path)


def test_the_recordings_run_gives_its_meter_to_youtube_only(tmp_path, monkeypatch):
    given = {}

    class Platform:
        METERED = False

        @staticmethod
        def transcript(client, source, recording, storage, today=None, **kwargs):
            given[recording["id"]] = kwargs
            return None

    monkeypatch.setattr(recordings, "platform", lambda name: Platform)
    config = {"recordings": {"sources": [SOURCE]}, "site": {"user_agent": "test"}}
    meter = object()
    for metered in (False, True):
        Platform.METERED = metered
        fetch_recordings.transcribe_one(config, None, {"id": str(metered), "source": 0}, None, None, "test",
                                        NOW.isoformat(), meter=meter)
    assert given == {"False": {}, "True": {"meter": meter}}
    assert youtube.METERED


@pytest.mark.parametrize("settings, message", [
    ({"gemini_daily_requests": -1}, "gemini_daily_requests"),
    ({"gemini_daily_requests": "2000"}, "gemini_daily_requests"),
    ({"gemini_prices": {gemini.MODEL: {"input_price": 1.0}}}, "gemini_prices"),
    # The fallback model's requests are paid for too.
    ({"gemini_prices": {gemini.MODEL: {"input_price": 1.0, "output_price": 2.0}}}, gemini.FALLBACK),
])
def test_a_limit_or_price_that_cant_work_stops_the_run(settings, message):
    with pytest.raises(SystemExit, match=message):
        recordings.check({"recordings": {"sources": [SOURCE], **settings}})


def test_the_network_can_set_the_limit_and_prices_for_every_town():
    assert LAYER_KEYS["recordings"]["gemini_daily_requests"] is int
    assert "gemini_prices" in LAYER_KEYS["recordings"]


def test_a_recording_line_counts_in_the_months_row():
    row = cost_log.totals([{"kind": "summary", "key": "a", "doc": "d", "cost": 0.5},
                           {"kind": "recording", "key": "b", "doc": "youtube-x", "cost": 0.25}])
    assert row["recording_cost"] == 0.25 and cost_log.month_cost(row) == 0.75


def test_gemini_s_own_budget_stops_it_and_not_the_summaries(tmp_path, key, monkeypatch):
    """Gemini's transcripts count against [recordings] gemini_monthly_budget, kept apart in the network's total,
    and not against the summary budget's (cost_log.SUMMARY_COSTS)."""
    # Each line's cost in the network's total at once (a run writes it every TOTAL_EVERY seconds; a part takes
    # Gemini minutes).
    monkeypatch.setattr(cost_log, "TOTAL_EVERY", 0)
    bucket, warned = FakePrivateBucket(), []

    def meter(slug, budget):
        store = cost_log.BucketStore(bucket, "private", slug, tmp_path / slug)
        return youtube.Meter(town(slug, gemini_monthly_budget=budget), tmp_path / slug, NOW, warn=warned.append,
                             store=store, sleep=lambda s: None)

    lowell = meter("lowell-ma", 0.5)
    # Each part: 100,000 tokens in, 2,500 out (thoughts included) at 2.0 and 10.0 a million: 0.225.
    two_parts = [(200, answer("[0:00:05] One.", "l1")), (200, answer("[0:20:05] Two.", "l2"))]
    assert youtube.transcript(None, SOURCE, video(), post=FakeHTTP(*two_parts), meter=lowell, today=NOW.date())
    lowell.close()
    total, _ = cost_log.NetworkTotal(bucket, "private").read(MONTH)
    assert total["recordings"]["lowell-ma"] == pytest.approx(0.45)
    # Not in the summary budget's total.
    assert total["towns"]["lowell-ma"] == 0
    # Another town's run: one more request fits under 0.5 (0.45 spent), then the budget is spent.
    salem = meter("salem-ma", 0.5)
    post = FakeHTTP((200, answer("[0:00:05] Salem.", "s1")), (200, answer("[0:20:05] Two.", "s2")))
    assert youtube.transcript(None, SOURCE, video(video_id="def"), post=post, meter=salem, today=NOW.date()) is None
    assert len(post.calls) == 1 and "budget for the month is spent" in salem.stopped
    assert any("gemini_monthly_budget" in w for w in warned)
    # A town that paid Gemini nothing isn't listed in the total.
    cost_log.NetworkTotal(bucket, "private").record(MONTH, "beverly-ma", 1.0, recordings=0.0)
    assert "beverly-ma" not in cost_log.NetworkTotal(bucket, "private").read(MONTH)[0]["recordings"]


def test_a_town_s_own_spend_counts_at_once_against_the_budget(tmp_path, key):
    """The network's total has a town's own Gemini spend from up to TOTAL_EVERY ago: its run counts its own from
    its log, so a run alone can't pass the budget between the total's writes."""
    bucket, warned = FakePrivateBucket(), []
    store = cost_log.BucketStore(bucket, "private", "lowell-ma", tmp_path)
    meter = youtube.Meter(town("lowell-ma", gemini_monthly_budget=0.2), tmp_path, NOW, warn=warned.append,
                          store=store, sleep=lambda s: None)
    post = FakeHTTP((200, answer("[0:00:05] One.", "l1")), (200, answer("[0:20:05] Two.", "l2")))
    assert youtube.transcript(None, SOURCE, video(), post=post, meter=meter, today=NOW.date()) is None
    # 0.225 paid after the first part, past 0.2: the second isn't asked for.
    assert len(post.calls) == 1 and "budget for the month is spent" in meter.stopped


def test_the_summary_budget_leaves_gemini_out():
    row = cost_log.totals([{"kind": "summary", "key": "a", "doc": "d", "cost": 0.5},
                           {"kind": "recording", "key": "b", "doc": "youtube-x", "cost": 0.25}])
    assert cost_log.summary_month_cost(row) == 0.5 and cost_log.recording_month_cost(row) == 0.25
    assert cost_log.month_cost(row) == 0.75


@pytest.mark.parametrize("settings, message", [
    ({"gemini_monthly_budget": -1, "gemini_prices": PRICES}, "gemini_monthly_budget"),
    ({"gemini_monthly_budget": "50", "gemini_prices": PRICES}, "gemini_monthly_budget"),
    # Without prices nothing would count against it.
    ({"gemini_monthly_budget": 50}, "needs gemini_prices"),
])
def test_a_gemini_budget_that_cant_work_stops_the_run(settings, message):
    with pytest.raises(SystemExit, match=message):
        recordings.check({"recordings": {"sources": [SOURCE], **settings}})
