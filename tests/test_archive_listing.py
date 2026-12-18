"""The document archive's listing pass (pipeline/archive_listing.py) and the listing-only answers it reads with
(pipeline/http.py Session.send)."""

import json
import sys
from pathlib import Path
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import requests
from requests.adapters import BaseAdapter

from pipeline import archive_listing as listing
from pipeline import config as config_module
from pipeline import http, meeting_sources, update
from pipeline.config import load_config

NOW = datetime(2026, 12, 10, 9, 0, tzinfo=ZoneInfo("America/New_York"))
TODAY = NOW.date().isoformat()


def meeting(id, day, **fields):
    return {"id": id, "date": day, "body": "City Council", "title": "City Council", "source": "civicplus", **fields}


def doc(url, **fields):
    return {"id": url.rsplit("/", 1)[-1], "file": "x.pdf", "sha256": "0" * 64, "source_url": url, **fields}


# open_window: each reader family's start settings, wherever its table keeps them.

@pytest.mark.parametrize("table", [
    "meetings",                                    # the city's listings
    "archive",                                     # CivicPlus Archive Center minutes
    *(s.table for s in meeting_sources.SOURCES),   # every reader with a table of its own
])
def test_each_readers_since_is_opened_back(table):
    config = {table: {"since": "2026-07-01", "minutes_since": "2026-06-28", "agendas_since": "2026-08-01",
                      "max_minutes_per_run": 20}}
    opened = listing.open_window(config, "2025-01-01")[table]
    assert (opened["since"], opened["minutes_since"], opened["agendas_since"]) == ("2025-01-01",) * 3
    # Every cap a reader reads is lifted, whether the town set it or the reader's own default applies; a reader read
    # holding a vendor's turn gets what fits the turn.
    caps = getattr(listing.reader_of_table(table), "turn_caps", None) or {}
    assert all(opened[key] == caps.get(key, listing.CAP) for key in listing.CAP_KEYS)
    assert config[table] == {"since": "2026-07-01", "minutes_since": "2026-06-28", "agendas_since": "2026-08-01",
                             "max_minutes_per_run": 20}   # the town's own config is left as it was


def test_the_portals_caps_fit_its_turn():
    # Each a request the reader's delay apart, its answer taking as long again at most half the time: its feeds (the
    # upcoming one, and the past and the town's, each a quarter at a time for a whole history), the pages it reads to
    # place meetings, and those it reads for their documents or a look for changes, within a turn less the time to
    # save. Its documents are listed, not asked for.
    from pipeline import fetch_opengov_meetings, opengov
    reader = fetch_opengov_meetings.READER
    assert listing.reader_of_table("opengov_meetings") is reader
    caps = reader.turn_caps
    feeds = 1 + 2 * len(opengov.quarters(date(2026, 12, 15)))
    requests = feeds + caps["max_pages_per_run"] + caps["max_page_reads_per_run"]
    assert caps["max_rechecks_per_run"] <= caps["max_page_reads_per_run"]
    assert requests * reader.delay * 1.5 <= listing.TURN_STEP_SECONDS - listing.STOP_GRACE
    assert http.DOCUMENT_ADDRESS.search(opengov.file_url("\\Notices\\3959\\2026\\568418.pdf"))
    assert set(caps) <= set(listing.CAP_KEYS)


def test_a_portal_step_capped_to_its_turn_ends_with_more_and_runs_again(tmp_path):
    town = make_town(tmp_path)
    portal = {"opengov_meetings": {"page_url": "https://opengov.sos.ri.gov", "prefix": "Warren", "every_body": True,
                                   "since": "2025-01-01"}}
    left = {"meetings_waiting": 4, "tries": {"9": {"n": 1, "last": "2026-12-14"}}}
    plain = fake_steps({}, {})
    statuses_seen = []

    def run_step(source, name, timeout, env, held, grace=0.0):
        result = plain(source, name, timeout, env, held, grace)
        if source.name == "Fetch Open Meetings portal meetings":
            path = f"{env['PUBLICK_TOWN_DIR']}/data/meetings/opengov_status.json"
            try:
                with open(path) as f:
                    statuses_seen.append(json.load(f))
            except OSError:
                statuses_seen.append(None)
            with open(path, "w") as f:
                json.dump(left, f)
            if left.get("meetings_waiting"):
                # It got somewhere: a meeting placed.
                from pipeline import data_format
                from pipeline.meeting_store import load_store, meetings_dir
                data = Path(env["PUBLICK_TOWN_DIR"]) / "data"
                store = load_store(data)
                n = len(store)
                store[f"opengov-{n}"] = {"id": f"opengov-{n}", "source": "opengov", "body": "Town Council",
                                         "date": "2025-03-04", "documents": {}}
                data_format.save("meetings", meetings_dir(data) / "meetings.json", store)
        return result
    found = listing.list_documents("warren-ri", town / "config", town / "data", {"slug": "warren-ri", **portal}, {},
                                   "2025-01-01", NOW, run_step=run_step)
    step = found["steps"]["Fetch Open Meetings portal meetings"]
    assert step["ok"] is False and step["more"] is True and "more to read" in step["error"]
    assert found["complete"] is False and listing.step_due(step, NOW + timedelta(hours=1))
    # What it set aside (the pages it tries again) is kept with the step, and the next pass's run reads it.
    assert step["carried"] == {"opengov_status.json": {"tries": {"9": {"n": 1, "last": "2026-12-14"}}}}
    left = {"meetings_waiting": 0, "documents_added": 2}
    found = listing.list_documents("warren-ri", town / "config", town / "data", {"slug": "warren-ri", **portal}, {},
                                   "2025-01-01", NOW + timedelta(hours=1), earlier=found, run_step=run_step)
    assert statuses_seen[-1]["tries"] == {"9": {"n": 1, "last": "2026-12-14"}}
    # Nothing left waiting: it ends ok.
    assert found["steps"]["Fetch Open Meetings portal meetings"]["ok"] is True


def test_the_portals_history_is_carried_with_the_kept_store_and_only_with_it(tmp_path):
    town = make_town(tmp_path)
    portal = {"opengov_meetings": {"page_url": "https://opengov.sos.ri.gov", "prefix": "Warren", "every_body": True,
                                   "since": "2025-01-01"}}
    config = {"slug": "warren-ri", **portal}
    step = "Fetch Open Meetings portal meetings"
    history = {"Warren": {"since": "2025-01-01", "bodies": ["*every body*"], "read": "2026-12-10",
                          "reconciled": "2026-12-10"}}
    unread = {"5": {"date": "2025-04-01", "start_time": None, "location": "", "status": "scheduled"}}
    plain = fake_steps({}, {})
    seen = []

    def run_step(source, name, timeout, env, held, grace=0.0):
        result = plain(source, name, timeout, env, held, grace)
        if source.name == step:
            path = Path(env["PUBLICK_TOWN_DIR"]) / "data" / "meetings" / "opengov_status.json"
            seen.append(json.loads(path.read_text()) if path.exists() else {})
            path.write_text(json.dumps({"history": history, "unread": unread, "tries": {}, "pages_read": 1}))
        return result
    kept = []
    first = listing.list_documents("warren-ri", town / "config", town / "data", config, {}, "2025-01-01", NOW,
                                   run_step=run_step, keep=lambda m, n: kept.append((m, n)))
    assert seen[-1] == {}                                   # a first pass: nothing to go on from
    meetings, notes = kept[-1]
    assert notes == {"opengov_status.json": {"history": history, "unread": unread}}
    # Never with the step (listing.json), only with the store.
    assert "history" not in json.dumps(first["steps"][step])
    # The next pass gets them back with the store they describe, in the reader's status file.
    content = listing.kept_file(meetings, "warren-ri", NOW, notes)
    assert listing.kept_listing(content, NOW + timedelta(days=1)) == (meetings, notes)
    later = NOW + timedelta(days=1)
    store_back, notes_back = listing.kept_listing(content, later)
    listing.list_documents("warren-ri", town / "config", town / "data", config, {}, "2025-01-01", later, first,
                           run_step=run_step, kept=store_back, kept_notes=notes_back, relist_days=1)
    assert seen[-1]["history"] == history and seen[-1]["unread"] == unread
    # A store too old to start from drops its notes with it, and so does one that couldn't be read.
    assert listing.kept_listing(content, NOW + timedelta(days=listing.KEPT_DAYS)) == (None, {})
    for store_given in (None, listing.UNREADABLE):
        listing.list_documents("warren-ri", town / "config", town / "data", config, {}, "2025-01-01",
                               later + timedelta(days=1), first, run_step=run_step, kept=store_given,
                               kept_notes=notes, relist_days=1)
        assert "history" not in seen[-1] and "unread" not in seen[-1]
    # A run stopped while the portal step ran keeps the notes it wrote in its grace with the store it saved.
    newer = {"Warren": {**history["Warren"], "read": "2026-12-12"}}

    def stopped(source, name, timeout, env, held, grace=0.0):
        if source.name != step:
            return plain(source, name, timeout, env, held, grace)
        path = Path(env["PUBLICK_TOWN_DIR"]) / "data" / "meetings" / "opengov_status.json"
        path.write_text(json.dumps({"history": newer, "unread": {}}))
        raise SystemExit(143)
    kept.clear()
    with pytest.raises(SystemExit):
        listing.list_documents("warren-ri", town / "config", town / "data", config, {}, "2025-01-01",
                               later + timedelta(days=2), first, run_step=stopped, kept=store_back,
                               kept_notes=notes_back, keep=lambda m, n: kept.append((m, n)), relist_days=1)
    assert kept[-1][1] == {"opengov_status.json": {"history": newer, "unread": {}}}


def test_a_step_with_more_to_read_is_due_the_next_pass():
    step = {"ok": False, "more": True, "at": NOW.isoformat(), "error": "read what fits its turn"}
    assert listing.step_due(step, NOW + timedelta(hours=1))
    # A failure is not: it waits RETRY_HOURS.
    assert not listing.step_due({"ok": False, "at": NOW.isoformat(), "error": "HTTP 500"}, NOW + timedelta(hours=1))


def test_a_capped_reader_that_left_meetings_waiting_has_more(tmp_path):
    import os
    folder = tmp_path / "meetings"
    folder.mkdir()
    (folder / "opengov_status.json").write_text(json.dumps({"meetings_waiting": 3}))
    (folder / "other_status.json").write_text(json.dumps({"meetings_waiting": 0}))
    os.utime(folder / "opengov_status.json", (1, 1))
    before = {p.name: p.stat().st_mtime for p in folder.glob("*status.json")}
    # A status the step didn't write isn't read.
    assert listing.written_statuses(folder, before) == {}
    os.utime(folder / "opengov_status.json", (2, 2))
    statuses = listing.written_statuses(folder, before)
    assert list(statuses) == ["opengov_status.json"] and listing.left_more(statuses) is True
    # Pages that failed aren't waiting: the reader tries them on its own terms.
    assert listing.left_more({"opengov_status.json": {"meetings_waiting": 0, "unread": {"7": {}},
                                                      "tries": {"7": {"n": 1}}}}) is False


def test_a_readers_carried_notes_go_into_the_next_runs_status(tmp_path):
    from pipeline import fetch_opengov_meetings
    status = {"meetings_waiting": 2, "not_meetings": {"5": "annual calendar"}, "tries": {}, "errors": ["x"]}
    carried = listing.carried_notes(fetch_opengov_meetings.READER, {"opengov_status.json": status})
    assert carried == {"opengov_status.json": {"not_meetings": {"5": "annual calendar"}, "tries": {}}}
    folder = tmp_path / "meetings"
    folder.mkdir()
    # Beside what the scratch copy's status has (a reader's blocks); a name that isn't a status file is passed by.
    (folder / "opengov_status.json").write_text(json.dumps({"opengov_blocked": True}))
    listing.put_carried(folder, {**carried, "../x_status.json": {"a": 1}, "notes.json": {"a": 1}})
    assert json.loads((folder / "opengov_status.json").read_text()) == {
        "opengov_blocked": True, "not_meetings": {"5": "annual calendar"}, "tries": {}}
    assert sorted(p.name for p in folder.iterdir()) == ["opengov_status.json"]


def test_a_capped_step_that_got_nowhere_fails_and_waits(tmp_path):
    town = make_town(tmp_path)
    portal = {"opengov_meetings": {"page_url": "https://opengov.sos.ri.gov", "prefix": "Warren", "every_body": True,
                                   "since": "2025-01-01"}}
    plain = fake_steps({}, {})

    def run_step(source, name, timeout, env, held, grace=0.0):
        result = plain(source, name, timeout, env, held, grace)
        if source.name == "Fetch Open Meetings portal meetings":
            # Meetings waiting, but none placed and nothing listed: every page it read failed.
            with open(f"{env['PUBLICK_TOWN_DIR']}/data/meetings/opengov_status.json", "w") as f:
                json.dump({"meetings_waiting": 30}, f)
        return result
    found = listing.list_documents("warren-ri", town / "config", town / "data", {"slug": "warren-ri", **portal}, {},
                                   "2025-01-01", NOW, run_step=run_step)
    step = found["steps"]["Fetch Open Meetings portal meetings"]
    assert step["ok"] is False and "more" not in step and "got no further" in step["error"]
    assert not listing.step_due(step, NOW + timedelta(hours=1))


def test_every_cap_the_pipeline_reads_is_known():
    from pathlib import Path
    import re
    read = set()
    for path in Path(listing.__file__).parent.glob("*.py"):
        read |= set(re.findall(r"""\.get\(["'](max_\w+|\w+_per_run)["']""", path.read_text(encoding="utf-8")))
    assert read <= set(listing.CAP_KEYS) | set(listing.NOT_CAPS), (
        f"a new max_ setting ({sorted(read - set(listing.CAP_KEYS) - set(listing.NOT_CAPS))}): add it to "
        "archive_listing.CAP_KEYS if a meeting reader reads it, else to NOT_CAPS")


def test_the_city_listings_sub_tables_and_lists_are_opened():
    config = {"meetings": {"agenda_center": {"since": "2026-07-01"}, "civicclerk": {"since": date(2026, 4, 1)},
                           "file_list": [{"since": "2026-07-01", "max_documents_per_run": 5}]}}
    opened = listing.open_window(config, "2025-01-01")["meetings"]
    assert opened["agenda_center"]["since"] == "2025-01-01"
    assert opened["agenda_center"]["max_documents_per_run"] == listing.CAP
    assert opened["civicclerk"]["since"] == date(2025, 1, 1)   # a date stays a date
    assert opened["file_list"][0]["since"] == "2025-01-01"
    assert opened["file_list"][0]["max_documents_per_run"] == listing.CAP


def test_a_readers_mapping_of_names_gets_no_settings():
    config = {"meetings": {"base_url": "https://town.example", "aliases": {"Council": "City Council"}},
              "finalsite_meetings": {"page_url": "https://x.example", "bodies": {"School Board": "School Committee"}}}
    opened = listing.open_window(config, "2025-01-01")
    assert opened["meetings"]["aliases"] == {"Council": "City Council"}
    assert opened["finalsite_meetings"]["bodies"] == {"School Board": "School Committee"}
    assert opened["meetings"]["max_event_pages"] == listing.CAP


def test_an_earlier_since_and_tables_that_arent_readers_are_left():
    config = {"meetings": {"civicplus": {"history_since": "2024-01", "since": "2024-06-01"}},
              "summaries": {"since": "2026-08-01", "max_per_run": 50},
              "recordings": {"since": "2026-11-01"}, "document_archive": {"since": "2025-01-01"},
              "seeclickfix": {"history_since": "2024-01", "since": "2026-01-01"}}
    opened = listing.open_window(config, "2025-01-01")
    assert opened["meetings"]["civicplus"]["since"] == "2024-06-01"
    assert opened["meetings"]["civicplus"]["history_since"] == "2024-01"
    assert {k: v for k, v in opened.items() if k != "meetings"} == {k: v for k, v in config.items() if k != "meetings"}


def test_load_config_opens_the_window_only_in_a_listing_step(monkeypatch):
    assert load_config("gloucester")["archive"]["minutes_since"] == "2026-06-28"
    monkeypatch.setenv(http.LISTING_ENV, "2025-01-01")
    assert load_config("gloucester")["archive"]["minutes_since"] == "2025-01-01"
    assert load_config("gloucester")["summaries"] == config_module.read_config(
        config_module.CONFIG_DIR / "gloucester.toml", config_module.NETWORK_DIR)["summaries"]


def test_every_window_constant_is_there_and_opened(monkeypatch):
    for module, name, _ in listing.WINDOWS:
        found = __import__(module, fromlist=[name])
        monkeypatch.setattr(found, name, getattr(found, name))   # put back after the test
    listing.open_constants("2025-01-01", date(2026, 12, 10))
    from pipeline import fetch_meetings, fetch_proudcity_meetings
    days = (date(2026, 12, 10) - date(2025, 1, 1)).days + 31
    assert fetch_meetings.PAST_LINK_DAYS == days
    assert fetch_proudcity_meetings.LISTING_PAGES == listing.PAGES


def test_a_renamed_window_constant_stops_the_step(monkeypatch):
    monkeypatch.setattr(listing, "WINDOWS", (("pipeline.fetch_meetings", "NO_SUCH_CONSTANT", "days"),))
    with pytest.raises(SystemExit, match="WINDOWS"):
        listing.open_constants("2025-01-01", date(2026, 12, 10))


# The steps run.

def test_sources_are_the_towns_meeting_readers_run_by_the_listing_step():
    config = {"meetings": {}, "archive": {}, "drive_meetings": {}}
    found = {s.name: s for s in listing.sources(config)}
    assert "Fetch meetings" in found and "Fetch minutes" in found
    assert "Fetch School Committee documents" in found          # the Drive reader, which the town has
    assert "Fetch Open Meetings portal meetings" not in found   # one it hasn't
    assert "Summarize agendas" not in found and "Fetch tax bill" not in found
    step = found["Fetch meetings"]
    assert update.command(step, "gloucester")[1:] == ["-m", "pipeline.archive_listing", "step",
                                                      "pipeline.fetch_meetings", "--town", "gloucester"]


def test_the_scratch_copy_keeps_identities_and_nothing_else_of_the_meetings(tmp_path):
    town = tmp_path / "town"
    (town / "config").mkdir(parents=True)
    (town / "config" / "x.toml").write_text("")
    meetings = town / "data" / "meetings"
    (meetings / "agendas").mkdir(parents=True)
    (meetings / "meetings.json").write_text("{}")
    (meetings / "identities.json").write_text('{"a": 1}')
    (meetings / "agendas" / "1.pdf").write_bytes(b"%PDF")
    copied = listing.scratch_copy(town / "config", town / "data", tmp_path / "scratch")
    assert sorted(p.name for p in (copied / "data" / "meetings").iterdir()) == ["identities.json"]
    assert (meetings / "meetings.json").exists() and (meetings / "agendas" / "1.pdf").exists()


def make_town(tmp_path):
    town = tmp_path / "town"
    (town / "config").mkdir(parents=True)
    (town / "data" / "meetings").mkdir(parents=True)
    (town / "data" / "meetings" / "meetings.json").write_text("{}")
    return town


def fake_steps(lists, fails=(), seen=None, read=None):
    """A run_step that writes what each step lists into the scratch copy's store, as a reader would. A step stopped
    for time saves what it had read when asked to stop (read: its meetings, by step), else nothing."""
    def run_step(source, name, timeout, env, held, grace=0.0):
        if seen is not None:
            seen.append((source.name, env, held))
        path = f"{env['PUBLICK_TOWN_DIR']}/data/meetings/meetings.json"
        try:
            with open(path) as f:
                store = json.load(f)
        except FileNotFoundError:
            store = {}
        failed = fails.get(source.name) if isinstance(fails, dict) else None
        if "stopped after" in str(failed):
            if read and source.name in read:
                assert grace == listing.STOP_GRACE
                store.update(read[source.name])
                with open(path, "w") as f:
                    json.dump(store, f)
            return {"name": source.name, "ok": False, "error": failed}
        store.update(lists.get(source.name, {}))
        with open(path, "w") as f:
            json.dump(store, f)
        return {"name": source.name, "ok": failed is None, "error": failed}
    return run_step


CITY = {"meetings": {"base_url": "https://town.example"}, "archive": {"index": "Archive.aspx"}}


def test_a_pass_runs_each_step_on_the_scratch_copy_and_gives_its_links(tmp_path):
    town = make_town(tmp_path)
    seen = []
    lists = {"Fetch minutes": {"7": meeting("7", "2025-03-04", minutes=[doc("https://city.example/m7")])}}
    held = {"blocked.example": {"until": "2026-12-20"}}
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW, held=held, run_step=fake_steps(lists, {}, seen))
    assert [s[0] for s in seen] == ["Fetch meetings", "Fetch minutes"]
    for _, env, given in seen:
        assert env[http.LISTING_ENV] == "2025-01-01" and env[http.DRY_RUN_ENV] == "1" and given == held
        assert not env["PUBLICK_TOWN_DIR"].startswith(str(town))
    assert found["listed_from"] == "2025-01-01" and found["complete"]
    assert set(found["steps"]) == {"Fetch meetings", "Fetch minutes"}
    assert [link["key"] for link in found["links"]] == ["7|minutes|https://city.example/m7"]
    assert found["links"][0]["meeting"] == meeting("7", "2025-03-04")
    assert (town / "data" / "meetings" / "meetings.json").read_text() == "{}"   # the town's own data as it was


def test_a_later_pass_reruns_only_whats_due_and_keeps_the_links_found(tmp_path):
    town = make_town(tmp_path)
    config = {"slug": "gloucester", **CITY, "proudcity_meetings": {"site_url": "https://city.example"}}
    website = "Fetch the city website's meetings"
    lists = {"Fetch meetings": {"1": meeting("1", "2025-02-03", agenda_url="https://city.example/a1")},
             website: {"2": meeting("2", "2025-05-05", agenda_url="https://city.example/a2")}}
    first = listing.list_documents("gloucester", town / "config", town / "data", config, {}, "2025-01-01", NOW,
                                   run_step=fake_steps(lists, {"Fetch the city website's meetings":
                                                               "stopped after 3600 seconds"}))
    assert not first["complete"] and first["steps"]["Fetch the city website's meetings"]["timed_out"]
    assert [w["url"] for w in first["links"]] == ["https://city.example/a1"]
    assert listing.due(first, "2025-01-01", NOW + timedelta(days=1), config)   # stopped for time: the next night
    seen = []
    second = listing.list_documents("gloucester", town / "config", town / "data", config, {}, "2025-01-01",
                                    NOW + timedelta(days=1), first, run_step=fake_steps(lists, {}, seen))
    assert [s[0] for s in seen] == ["Fetch the city website's meetings"]
    assert second["complete"] and [w["url"] for w in second["links"]] == ["https://city.example/a2",
                                                                           "https://city.example/a1"]
    assert not listing.due(second, "2025-01-01", NOW + timedelta(days=90), config)


def test_a_step_stopped_partway_keeps_what_it_read_and_the_next_night_goes_on_from_there(tmp_path):
    town = make_town(tmp_path)
    config = {"slug": "gloucester", **CITY, "proudcity_meetings": {"site_url": "https://city.example"}}
    website = "Fetch the city website's meetings"
    read = {website: {"2": meeting("2", "2025-05-05", agenda_url="https://city.example/a2")}}
    lists = {website: {"3": meeting("3", "2025-03-03", agenda_url="https://city.example/a3")}}
    kept = []
    first = listing.list_documents("gloucester", town / "config", town / "data", config, {}, "2025-01-01", NOW,
                                   run_step=fake_steps({}, {website: "stopped after 1680 seconds"}, read=read),
                                   keep=lambda m, n: kept.append(m))
    step = first["steps"][website]
    # What it had read is kept: its links, and the store the next night starts from.
    assert step["timed_out"] and step["listed"] == 1 and step["timeouts"] == 0 and not first["complete"]
    assert [w["url"] for w in first["links"]] == ["https://city.example/a2"] and "2" in kept[-1]
    assert listing.step_due(step, NOW + timedelta(days=1))

    def reader(store_seen):
        steps = fake_steps(lists)

        def run_step(source, *args, **kwargs):
            env = args[2]
            with open(f"{env['PUBLICK_TOWN_DIR']}/data/meetings/meetings.json") as f:
                store_seen[source.name] = json.load(f)
            return steps(source, *args, **kwargs)
        return run_step
    seen = {}
    second = listing.list_documents("gloucester", town / "config", town / "data", config, {}, "2025-01-01",
                                    NOW + timedelta(days=1), first, run_step=reader(seen), kept=kept[-1],
                                    keep=lambda m, n: kept.append(m))
    assert list(seen) == [website] and "2" in seen[website]   # it starts from what it read the night before
    assert second["complete"] and not listing.due(second, "2025-01-01", NOW + timedelta(days=90), config)
    assert [w["url"] for w in second["links"]] == ["https://city.example/a2", "https://city.example/a3"]
    assert {"2", "3"} <= set(kept[-1])


def test_a_since_moved_earlier_starts_from_what_the_last_pass_read(tmp_path):
    town = make_town(tmp_path)
    config = {"slug": "gloucester", **CITY}
    earlier = {"listed_from": "2025-06-01", "links": [{"key": "2|agenda|u2", "kind": "agenda", "url": "u2",
                                                       "meeting": meeting("2", "2025-07-07")}],
               "steps": {"Fetch meetings": {"ok": True, "at": NOW.isoformat()},
                         "Fetch minutes": {"ok": True, "at": NOW.isoformat()}}}
    assert listing.due(earlier, "2025-01-01", NOW, config)
    kept = {"2": meeting("2", "2025-07-07", agenda_url="u2")}
    seen = []

    def run_step(source, name, timeout, env, held, grace=0.0):
        with open(f"{env['PUBLICK_TOWN_DIR']}/data/meetings/meetings.json") as f:
            seen.append((source.name, env[http.LISTING_ENV], set(json.load(f))))
        return fake_steps({"Fetch meetings": {"1": meeting("1", "2025-02-02", agenda_url="u1")}})(
            source, name, timeout, env, held)
    found = listing.list_documents("gloucester", town / "config", town / "data", config, {}, "2025-01-01", NOW,
                                   earlier, run_step=run_step, kept=kept)
    # Each reader opened back to the new since, from the meetings it read back to the old one: those it has read
    # (and their links) it goes on from, by its own rules, and reads the months before.
    assert seen[0] == ("Fetch meetings", "2025-01-01", {"2"})
    assert [w["url"] for w in found["links"]] == ["u2", "u1"] and found["complete"]


def test_a_step_stopped_three_nights_listing_nothing_new_goes_weekly_and_one_listing_more_doesnt(tmp_path):
    town = make_town(tmp_path)
    earlier = {"listed_from": "2025-01-01", "links": [],
               "steps": {"Fetch meetings": {"ok": False, "timed_out": True, "timeouts": 2, "at": NOW.isoformat()},
                         "Fetch minutes": {"ok": True, "at": NOW.isoformat()}}}
    read = {"Fetch meetings": {"5": meeting("5", "2025-04-04", agenda_url="https://city.example/a5")}}
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW, earlier,
                                   run_step=fake_steps({}, {"Fetch meetings": "stopped after 1800 seconds",
                                                            "Fetch minutes": None}, read=read))
    step = found["steps"]["Fetch meetings"]
    assert step["timeouts"] == 0 and "weekly" not in step["error"] and "listing 1 documents more" in step["error"]
    assert listing.step_due(step, NOW + timedelta(days=1))
    # The third night running that lists nothing more: weekly.
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW, earlier,
                                   run_step=fake_steps({}, {"Fetch meetings": "stopped after 1800 seconds",
                                                            "Fetch minutes": None}))
    step = found["steps"]["Fetch meetings"]
    assert step["timeouts"] == 3 and "listing nothing more" in step["error"] and "weekly" in step["error"]
    assert not listing.step_due(step, NOW + timedelta(days=1))
    # Stopped only because it held a vendor's turn (TURN_STEP_SECONDS): not counted, so never made weekly for it.
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW, earlier, gate=Gate(),
                                   run_step=fake_steps({}, {"Fetch meetings": "stopped after 480 seconds",
                                                            "Fetch minutes": None}))
    step = found["steps"]["Fetch meetings"]
    assert step["timeouts"] == 2 and "weekly" not in step["error"]


def test_a_kept_store_that_couldnt_be_read_is_left_as_it_was(tmp_path):
    town = make_town(tmp_path)
    kept = []
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW, run_step=fake_steps({}), kept=listing.UNREADABLE,
                                   keep=lambda m, n: kept.append(m))
    assert found["complete"] and kept == []


def test_a_real_step_asked_to_stop_saves_what_its_reader_read(tmp_path):
    """python -m pipeline.archive_listing step <reader>, stopped at its time through update.run_alone's grace: the
    store the reader held is saved, and the child it started doesn't outlive it."""
    import os
    import time
    data = tmp_path / "data"
    (data / "meetings").mkdir(parents=True)
    child = tmp_path / "child"
    (tmp_path / "slow_reader.py").write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        "from pipeline.meeting_store import load_store\n"
        "def main():\n"
        f"    store = load_store(Path({str(data)!r}))\n"
        "    store['1'] = {'id': '1', 'date': '2025-02-02', 'agenda_url': 'https://city.example/a1'}\n"
        "    p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"    open({str(child)!r}, 'w').write(str(p.pid))\n"
        "    time.sleep(60)\n")
    env = {**os.environ, http.LISTING_ENV: "2025-01-01",
           "PYTHONPATH": os.pathsep.join([str(tmp_path), os.getcwd()])}
    started = time.monotonic()
    code, timed_out = update.run_alone([sys.executable, "-m", "pipeline.archive_listing", "step", "slow_reader"],
                                       env, 8, grace=30)
    assert timed_out and time.monotonic() - started < 30
    assert set(json.loads((data / "meetings" / "meetings.json").read_text())) >= {"1"}
    pid = int(child.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("the step's child outlived it")


def test_the_kept_store_is_read_back_and_one_that_cant_be_is_none():
    store = {"1": meeting("1", "2025-02-02", agenda_url="https://city.example/a1")}
    assert listing.kept_meetings(listing.kept_file(store, "gloucester", NOW)) == store
    kept = listing.kept_file(store, "gloucester", NOW)
    assert listing.kept_meetings(kept, NOW + timedelta(days=listing.KEPT_DAYS - 1)) == store
    # Stale: its readers read from the start, finding what was posted since for the meetings it had read.
    assert listing.kept_meetings(kept, NOW + timedelta(days=listing.KEPT_DAYS)) is None
    assert listing.kept_meetings(None) is None and listing.kept_meetings(b"not gzip") is None
    import gzip
    assert listing.kept_meetings(gzip.compress(b'{"format": "other", "meetings": {}}')) is None
    # A file from before notes were kept with the store reads with none.
    assert listing.kept_listing(kept, NOW) == (store, {})


def test_a_step_asked_to_stop_saves_what_its_reader_holds(tmp_path, monkeypatch):
    import os
    import signal

    from pipeline import meeting_store
    data = tmp_path / "data"
    (data / "meetings").mkdir(parents=True)
    monkeypatch.setenv(http.LISTING_ENV, "2025-01-01")
    monkeypatch.setattr(meeting_store, "_OPEN", {})
    monkeypatch.setattr(listing, "open_constants", lambda since, today: None)
    import pipeline.fetch_meetings as fm

    def main():
        store = meeting_store.load_store(data)
        store["1"] = meeting("1", "2025-02-02", agenda_url="https://city.example/a1")
        os.kill(os.getpid(), signal.SIGTERM)
        raise AssertionError("not stopped")
    monkeypatch.setattr(fm, "main", main)
    previous = signal.getsignal(signal.SIGTERM)
    try:
        assert listing.step_main(["pipeline.fetch_meetings", "--town", "gloucester"]) == 0
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert set(meeting_store.load_store(data)) == {"1"}


def test_a_store_is_kept_for_a_stop_only_in_a_listing_step(tmp_path, monkeypatch):
    from pipeline import meeting_store
    monkeypatch.setattr(meeting_store, "_OPEN", {})
    monkeypatch.delenv(http.LISTING_ENV, raising=False)
    meeting_store.load_store(tmp_path)
    assert meeting_store.open_stores() == []


def test_the_minutes_step_runs_with_the_meetings_it_reads_against(tmp_path):
    town = make_town(tmp_path)
    earlier = {"listed_from": "2025-01-01", "links": [],
               "steps": {"Fetch meetings": {"ok": True, "at": NOW.isoformat()},
                         "Fetch minutes": {"ok": False, "not_run": True, "at": NOW.isoformat()}}}
    seen = []
    listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                           "2025-01-01", NOW, earlier, run_step=fake_steps({}, {}, seen))
    assert [s[0] for s in seen] == ["Fetch meetings", "Fetch minutes"]


def test_a_pass_from_another_since_runs_every_step_again_and_keeps_the_links_still_wanted(tmp_path):
    town = make_town(tmp_path)
    earlier = {"listed_from": "2026-01-01", "links": [{"key": "x|agenda|u", "kind": "agenda", "url": "u",
                                                       "meeting": meeting("x", "2026-02-02")}],
               "steps": {"Fetch meetings": {"ok": True, "at": NOW.isoformat()}}}
    seen = []
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW, earlier, run_step=fake_steps({}, {}, seen))
    assert len(seen) == 2 and [w["key"] for w in found["links"]] == ["x|agenda|u"]
    # since moved later, past the link's meeting: it's no longer wanted.
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2026-03-01", NOW, earlier, run_step=fake_steps({}, {}))
    assert found["links"] == []


def test_a_readers_held_back_vendor_waits(tmp_path, monkeypatch):
    town = make_town(tmp_path)
    config = {"slug": "gloucester", **CITY, "proudcity_meetings": {"site_url": "https://city.example"}}
    vendor = listing.step_vendor(next(s for s in listing.sources(config) if "website" in s.name))
    assert vendor   # ProudCity's reader names its vendor
    seen = []
    found = listing.list_documents("gloucester", town / "config", town / "data", config, {}, "2025-01-01", NOW,
                                   skip_vendors=(vendor,), run_step=fake_steps({}, {}, seen))
    assert "Fetch the city website's meetings" not in [s[0] for s in seen]
    assert found["steps"]["Fetch the city website's meetings"]["not_run"] and not found["complete"]


def test_a_pass_out_of_time_runs_no_more_steps(tmp_path):
    town = make_town(tmp_path)
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW, timeout=0,
                                   run_step=lambda *a, **k: pytest.fail("no step should run"))
    assert not found["complete"] and all(s["not_run"] for s in found["steps"].values())


# What's kept of what the readers listed.

def test_links_are_the_documents_the_data_doesnt_hold_or_link():
    listed = {
        "1": meeting("1", "2025-02-03", agendas=[doc("https://city.example/a1-old"), doc("https://city.example/a1")]),
        "2": meeting("2", "2025-02-10", minutes_url="https://city.example/m2"),
        "3": meeting("3", "2026-08-03", agendas=[doc("https://city.example/a3")]),        # the data holds its agenda
        "4": meeting("4", "2025-03-03", agendas=[doc("https://city.example/held")]),      # a file the data holds
        "5": meeting("5", "2025-03-10", agenda_url="https://city.example/linked"),        # one it links
        "6": meeting("6", "2025-04-07", agendas=[doc("https://city.example/a6")], status="cancelled"),
        "7": meeting("7", "2024-12-30", agendas=[doc("https://city.example/a7")]),        # before since
        "8": meeting("8", TODAY, agendas=[doc("https://city.example/a8")]),               # not past
        "9": meeting("9", "2025-05-05", agendas=[{"id": "x", "file": "x.pdf"}]),          # no address
    }
    listed["10"] = meeting("10", "2025-06-02", agendas=[doc("https://city.example/a10")])   # the data links another
    store = {"3": meeting("3", "2026-08-03", agendas=[doc("https://city.example/other")]),
             "10": meeting("10", "2025-06-02", agenda_url="https://city.example/a10-elsewhere"),
             "40": meeting("40", "2025-03-03", agendas=[doc("https://city.example/held")]),
             "50": meeting("50", "2025-03-10", agenda_url="https://city.example/linked")}
    found = listing.links(listed, store, "2025-01-01", TODAY)
    assert [(w["meeting"]["id"], w["kind"], w["url"]) for w in found] == [
        ("2", "minutes", "https://city.example/m2"), ("1", "agenda", "https://city.example/a1")]
    assert found[1]["key"] == "1|agenda|https://city.example/a1"


def test_a_document_made_from_a_page_is_listed_as_a_page():
    # An agenda typed into a meeting's notice, saved as a PDF of its text: its address is the notice's page.
    listed = {"1": meeting("1", "2025-02-03", agendas=[doc("https://city.example/notice/1", converted_from="html")]),
              "2": meeting("2", "2025-02-04", agendas=[doc("https://city.example/notice/2", converted_from="html"),
                                                       doc("https://city.example/a2.pdf")]),
              "3": meeting("3", "2025-02-05", minutes=[doc("https://city.example/m3.docx", converted_from="docx")])}
    found = {w["meeting"]["id"]: w for w in listing.listed_links(listed)}
    assert found["1"]["page"] is True and found["1"]["url"] == "https://city.example/notice/1"
    # The latest is a file: no page.
    assert "page" not in found["2"] and found["2"]["url"] == "https://city.example/a2.pdf"
    assert "page" not in found["3"]


def test_still_wanted_drops_what_the_data_has_since_held_or_linked():
    items = [{"key": f"{i}|agenda|u{i}", "kind": "agenda", "url": f"u{i}", "meeting": meeting(str(i), "2025-02-03")}
             for i in range(1, 5)]
    store = {"1": meeting("1", "2025-02-03", agendas=[doc("v")]), "20": meeting("20", "2025-02-03", agenda_url="u2"),
             "30": meeting("30", "2025-02-03", agendas=[doc("u3")])}
    assert [w["url"] for w in listing.still_wanted(items, store, "2025-01-01", TODAY)] == ["u4"]
    assert listing.still_wanted(items, {}, "2025-03-01", TODAY) == []


def test_a_pass_is_due_once_and_again_when_since_moves_or_a_step_failed_a_week_ago():
    config = {"slug": "gloucester", **CITY}
    # Each step done at its reader's version now (Fetch minutes, with an Archive Center, is at 2).
    ok = {"ok": True, "at": NOW.isoformat(), "version": 2}
    assert listing.due(None, "2025-01-01", NOW, config)
    done = {"listed_from": "2025-01-01", "steps": {"Fetch meetings": ok, "Fetch minutes": ok}}
    assert not listing.due(done, "2025-01-01", NOW + timedelta(days=60), config)
    assert not listing.due(done, "2026-01-01", NOW, config)
    assert listing.due(done, "2024-01-01", NOW, config)
    # A reader the town has added since.
    assert listing.due(done, "2025-01-01", NOW, {**config, "proudcity_meetings": {"site_url": "https://x"}})
    failed = {**done, "steps": {**done["steps"], "Fetch minutes": {"ok": False, "error": "refused",
                                                                   "failures": listing.QUICK_RETRIES + 1,
                                                                   "at": NOW.isoformat()}}}
    assert not listing.due(failed, "2025-01-01", NOW + timedelta(days=listing.RELIST_DAYS - 1), config)
    assert listing.due(failed, "2025-01-01", NOW + timedelta(days=listing.RELIST_DAYS), config)


def test_a_complete_listing_is_due_again_after_relist_days_and_not_before():
    """A town with no daily run of its own (an archive-only town) has its listings read again, so its new documents
    are found; one with a daily run doesn't."""
    config = {"slug": "gloucester", **CITY}
    ok = {"ok": True, "at": NOW.isoformat(), "version": 2}
    done = {"listed_from": "2025-01-01", "steps": {"Fetch meetings": ok, "Fetch minutes": ok}, "complete": True}
    days = listing.RELIST_DAYS
    assert not listing.due(done, "2025-01-01", NOW + timedelta(days=days - 1), config, days)
    assert listing.due(done, "2025-01-01", NOW + timedelta(days=days), config, days)
    assert not listing.due(done, "2025-01-01", NOW + timedelta(days=days), config)
    assert listing.due(done, "2025-01-01", NOW + timedelta(days=3), config, 3)
    # Each step on its own: one read more recently waits its own days.
    later = {**done, "steps": {**done["steps"], "Fetch meetings": {"ok": True, "at": (NOW + timedelta(days=2)).isoformat()}}}
    assert listing.due_steps(later["steps"], ["Fetch meetings", "Fetch minutes"], NOW + timedelta(days=days), config,
                             days) == {"Fetch minutes", "Fetch meetings"}   # the minutes step brings its meetings'
    assert listing.step_due(ok, NOW + timedelta(days=days), 2, days)
    assert not listing.step_due(later["steps"]["Fetch meetings"], NOW + timedelta(days=days), 1, days)


def test_a_daily_relist_is_due_a_little_early_and_relist_now_makes_every_ok_step_due():
    ok = {"ok": True, "at": NOW.isoformat()}
    # A nightly job that starts a few minutes earlier than the last still finds the step due.
    assert listing.step_due(ok, NOW + timedelta(hours=23, minutes=50), 1, 1)
    assert not listing.step_due(ok, NOW + timedelta(hours=24 - listing.RELIST_SLACK_HOURS - 1), 1, 1)
    # relist_days 0 (document_archive --relist-now): every step that ended ok, however recently.
    assert listing.step_due(ok, NOW + timedelta(minutes=5), 1, 0)
    # A failing step keeps its wait.
    failed = {"ok": False, "at": NOW.isoformat(), "error": "HTTP 403", "failures": listing.QUICK_RETRIES + 1}
    assert not listing.step_due(failed, NOW + timedelta(days=1), 1, 0)


def test_a_relist_goes_on_from_the_kept_store_and_finds_whats_new(tmp_path):
    town = make_town(tmp_path)
    config = {"slug": "gloucester", **CITY}
    old = {"1": meeting("1", "2025-02-03", agenda_url="https://city.example/a1")}
    new = {"2": meeting("2", "2026-12-08", agenda_url="https://city.example/a2")}
    kept = []
    first = listing.list_documents("gloucester", town / "config", town / "data", config, {}, "2025-01-01", NOW,
                                   run_step=fake_steps({"Fetch meetings": old}), keep=lambda m, n: kept.append(m))
    assert first["complete"]
    seen = {}

    def reader(source, *args, **kwargs):
        with open(f"{args[2]['PUBLICK_TOWN_DIR']}/data/meetings/meetings.json") as f:
            seen[source.name] = json.load(f)
        return fake_steps({"Fetch meetings": new})(source, *args, **kwargs)
    later = NOW + timedelta(days=listing.RELIST_DAYS)
    assert not listing.due(first, "2025-01-01", later, config)
    second = listing.list_documents("gloucester", town / "config", town / "data", config, {}, "2025-01-01", later,
                                    first, run_step=reader, kept=kept[-1], keep=lambda m, n: kept.append(m),
                                    relist_days=listing.RELIST_DAYS)
    # Read again from the store the last pass left, so its reader reads only what it hadn't.
    assert "1" in seen["Fetch meetings"]
    assert [w["url"] for w in second["links"]] == ["https://city.example/a2", "https://city.example/a1"]
    assert second["complete"] and second["steps"]["Fetch meetings"]["at"] == later.isoformat(timespec="seconds")
    assert {"1", "2"} <= set(kept[-1])


def test_the_listing_and_its_store_are_kept_after_each_step(tmp_path):
    town = make_town(tmp_path)
    config = {"slug": "gloucester", **CITY}
    lists = {"Fetch meetings": {"1": meeting("1", "2025-02-03", agenda_url="https://city.example/a1")},
             "Fetch minutes": {"7": meeting("7", "2025-03-04", minutes=[doc("https://city.example/m7")])}}
    kept, written = [], []
    found = listing.list_documents("gloucester", town / "config", town / "data", config, {}, "2025-01-01", NOW,
                                   run_step=fake_steps(lists), keep=lambda m, n: kept.append(m), write=written.append)
    assert len(kept) == len(written) == 2
    assert list(written[0]["steps"]) == ["Fetch meetings"] and not written[0]["complete"]
    assert [w["url"] for w in written[0]["links"]] == ["https://city.example/a1"] and "1" in kept[0]
    assert written[-1] == found


def test_a_listing_that_cant_be_written_partway_goes_on(tmp_path):
    town = make_town(tmp_path)

    def write(found):
        raise http.FetchError("503")
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW, run_step=fake_steps({}), write=write)
    assert found["complete"]


def test_a_run_stopped_during_a_step_keeps_what_it_read_and_the_steps_before(tmp_path):
    town = make_town(tmp_path)
    config = {"slug": "gloucester", **CITY, "proudcity_meetings": {"site_url": "https://city.example"}}
    website = "Fetch the city website's meetings"
    done = fake_steps({"Fetch meetings": {"1": meeting("1", "2025-02-03", agenda_url="https://city.example/a1")}})

    def run_step(source, *args, **kwargs):
        if source.name != website:
            return done(source, *args, **kwargs)
        # What the step saved in its grace (update.run_alone), then the run's stop going on.
        path = f"{args[2]['PUBLICK_TOWN_DIR']}/data/meetings/meetings.json"
        with open(path) as f:
            store = json.load(f)
        store["2"] = meeting("2", "2025-05-05", agenda_url="https://city.example/a2")
        with open(path, "w") as f:
            json.dump(store, f)
        raise SystemExit(143)
    kept, written = [], []
    with pytest.raises(SystemExit):
        listing.list_documents("gloucester", town / "config", town / "data", config, {}, "2025-01-01", NOW,
                               run_step=run_step, keep=lambda m, n: kept.append(m), write=written.append)
    last = written[-1]
    assert last["steps"]["Fetch meetings"]["ok"] and last["steps"][website]["stopped"] and not last["complete"]
    assert [w["url"] for w in last["links"]] == ["https://city.example/a2", "https://city.example/a1"]
    assert {"1", "2"} <= set(kept[-1])
    # The stopped step goes on the next night; the one done isn't read again.
    assert listing.due_steps(last["steps"], ["Fetch meetings", "Fetch minutes", website], NOW + timedelta(days=1),
                             config) == {website}


def test_a_run_stopped_before_any_step_ran_keeps_nothing(tmp_path, monkeypatch):
    town = make_town(tmp_path)

    def run_step(source, *args, **kwargs):
        raise AssertionError("not run")

    def turns(gate, names, why=None):
        raise SystemExit(143)
    monkeypatch.setattr(listing, "turns", turns)
    kept, written = [], []
    with pytest.raises(SystemExit):
        listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                               "2025-01-01", NOW, run_step=run_step, keep=lambda m, n: kept.append(m), write=written.append)
    assert kept == written == []


def test_a_listing_is_refreshed_when_a_reader_leaves_the_config():
    config = {"slug": "gloucester", **CITY, "proudcity_meetings": {"site_url": "https://city.example"}}
    website = "Fetch the city website's meetings"
    # Each step done at its reader's version now (Fetch minutes, with an Archive Center, is at 2).
    ok = {"ok": True, "at": NOW.isoformat(), "version": 2}
    failed = {"ok": False, "error": "refused", "at": NOW.isoformat()}
    earlier = {"listed_from": "2025-01-01", "complete": False, "links": [],
               "steps": {"Fetch meetings": ok, "Fetch minutes": ok, website: failed}}
    assert listing.refresh(earlier, config) is None                     # as the readers stand: nothing to change
    # The website's reader taken out: its step goes and the listing is complete, though no pass is due.
    del config["proudcity_meetings"]
    assert not listing.due(earlier, "2025-01-01", NOW, config)
    refreshed = listing.refresh(earlier, config)
    assert refreshed == {**earlier, "complete": True, "steps": {"Fetch meetings": ok, "Fetch minutes": ok}}
    assert listing.refresh(refreshed, config) is None
    assert earlier["steps"][website] == failed                          # the listing read isn't changed
    # Another reader still failing keeps it incomplete; its step stays.
    failing = {**earlier, "steps": {"Fetch meetings": ok, "Fetch minutes": failed, website: failed}}
    assert listing.refresh(failing, config) == {**failing, "steps": {"Fetch meetings": ok, "Fetch minutes": failed}}
    # A reader added since (no step yet) leaves it incomplete: its pass is due.
    added = {**config, "proudcity_meetings": {"site_url": "https://city.example"}}
    assert listing.refresh(refreshed, added) == {**refreshed, "complete": False}
    assert listing.refresh(None, config) is None and listing.refresh({"steps": []}, config) is None


def test_the_step_runner_needs_the_pass_and_runs_the_readers_main(monkeypatch):
    monkeypatch.delenv(http.LISTING_ENV, raising=False)
    with pytest.raises(SystemExit, match=http.LISTING_ENV):
        listing.step_main(["pipeline.fetch_meetings", "--town", "gloucester"])
    monkeypatch.setenv(http.LISTING_ENV, "2025-01-01")
    opened = []
    monkeypatch.setattr(listing, "open_constants", lambda since, today: opened.append(since))
    import pipeline.fetch_meetings as fm
    monkeypatch.setattr(fm, "main", lambda: (opened.append(sys.argv), 0)[1])
    assert listing.step_main(["pipeline.fetch_meetings", "--town", "gloucester"]) == 0
    assert opened == ["2025-01-01", ["pipeline.fetch_meetings", "--town", "gloucester"]]


# Listing-only answers (pipeline/http.py).

class Files(BaseAdapter):
    """Answers each address with a fixed type and body, counting what was read."""

    def __init__(self, answers):
        super().__init__()
        self.answers = answers

    def send(self, request, stream=False, **kwargs):
        kind, body = self.answers[request.url]
        response = requests.Response()
        response.status_code, response.url, response.request = 200, request.url, request
        response.headers["Content-Type"] = kind
        import io
        response.raw = io.BytesIO(body)
        return response

    def close(self):
        pass


def session(answers):
    s = http.Session()
    s.mount("https://", Files(answers))
    return s


ANSWERS = {"https://city.example/a.pdf": ("application/pdf", b"%PDF-1.7 the agenda itself"),
           "https://city.example/page": ("text/html", b"<html>a listing</html>")}


def test_a_listing_reads_no_documents_body(monkeypatch):
    monkeypatch.setenv(http.LISTING_ENV, "2025-01-01")
    s = session(ANSWERS)
    agenda = s.get("https://city.example/a.pdf")
    assert agenda.content.startswith(b"%PDF") and b"the agenda itself" not in agenda.content
    assert agenda.headers["Content-Type"] == "application/pdf"
    assert s.get("https://city.example/page").text == "<html>a listing</html>"


def test_each_stub_is_its_own_file():
    assert http.stub_pdf("https://city.example/a") != http.stub_pdf("https://city.example/b")


def test_without_a_listing_the_body_is_read(monkeypatch):
    monkeypatch.delenv(http.LISTING_ENV, raising=False)
    assert session(ANSWERS).get("https://city.example/a.pdf").content == b"%PDF-1.7 the agenda itself"


def test_what_a_document_is():
    def answer(kind="", named=""):
        r = requests.Response()
        r.headers.update({"Content-Type": kind, **({"Content-Disposition": named} if named else {})})
        return r
    assert http.is_document(answer("application/pdf"))
    assert http.is_document(answer("application/vnd.openxmlformats-officedocument.wordprocessingml.document"))
    assert http.is_document(answer("application/octet-stream", 'attachment; filename="Agenda.PDF"'))
    assert http.is_document(answer("binary/octet-stream", 'attachment; filename="minutes.docx"'))
    # A file of any kind not named as a document is read as usual: a calendar feed, a listing served as a file.
    assert not http.is_document(answer("application/octet-stream"))
    assert not http.is_document(answer("application/octet-stream", 'attachment; filename="calendar.ics"'))
    assert not http.is_document(answer("text/html; charset=utf-8"))
    assert not http.is_document(answer("application/json"))


def test_a_feed_served_as_a_plain_file_is_read_in_a_listing(monkeypatch):
    monkeypatch.setenv(http.LISTING_ENV, "2025-01-01")
    feed = b"BEGIN:VCALENDAR\nEND:VCALENDAR\n"
    s = session({"https://city.example/calendar.ics": ("application/octet-stream", feed),
                 "https://city.example/file.pdf": ("application/octet-stream", b"%PDF-1.4 body")})
    assert s.get("https://city.example/calendar.ics").content == feed
    assert b"body" not in s.get("https://city.example/file.pdf").content


def test_a_listing_stubs_through_the_client_and_follows_a_redirect(monkeypatch):
    monkeypatch.setenv(http.LISTING_ENV, "2025-01-01")

    class Redirect(Files):
        def send(self, request, stream=False, **kwargs):
            if request.url.endswith("/short"):
                response = requests.Response()
                response.status_code, response.url, response.request = 302, request.url, request
                response.headers["Location"] = "https://city.example/doc"
                import io
                response.raw = io.BytesIO(b"")
                return response
            return super().send(request, stream=stream, **kwargs)

    client = http.PoliteClient("test", delay=0)
    client.session.mount("https://", Redirect({"https://city.example/doc": ("application/pdf", b"%PDF-1.7 body")}))
    answer = client.get("https://city.example/short")
    assert answer.content.startswith(b"%PDF") and b"body" not in answer.content


def test_where_a_short_link_leads_is_still_asked(monkeypatch):
    monkeypatch.setenv(http.LISTING_ENV, "2025-01-01")
    client = http.PoliteClient("test", delay=0)
    asked = []

    def head(url, **kwargs):
        asked.append(url)
        r = requests.Response()
        r.status_code, r.url = 302, url
        r.headers["Location"] = "https://city.example/file.pdf"
        return r
    monkeypatch.setattr(client.session, "head", head)
    assert client.location("https://city.example/go/agenda.pdf") == "https://city.example/file.pdf"
    assert asked == ["https://city.example/go/agenda.pdf"]


def test_a_documents_known_address_is_answered_without_asking_or_waiting(monkeypatch):
    monkeypatch.setenv(http.LISTING_ENV, "2025-01-01")
    client = http.PoliteClient("test", delay=3600)
    monkeypatch.setattr(client.session, "get", lambda *a, **k: pytest.fail("no request for a document's address"))
    monkeypatch.setattr(client, "_wait", lambda *a, **k: pytest.fail("no wait for a document's address"))
    for url in ("https://www.town.example/Archive.aspx?ADID=20149", "https://www.town.example/AgendaCenter/ViewFile/"
                "Agenda/_01062026-123", "https://town.api.civicclerk.com/v1/Meetings/GetMeetingFileStream(fileId=7)",
                "https://files.example/minutes.pdf", "https://files.example/agenda.docx?x=1"):
        answer = client.get(url)
        assert answer.content.startswith(b"%PDF") and answer.url == url


def test_a_civicweb_or_diligent_document_is_answered_without_asking(monkeypatch):
    monkeypatch.setenv(http.LISTING_ENV, "2025-01-01")
    for url in ("https://hartford.civicweb.net/document/136597/?printPdf=true",
                "https://hartford.civicweb.net/document/136596",
                "https://hartfordschools.community.highbond.com/document/9403/?printPdf=true"):
        assert http.DOCUMENT_ADDRESS.search(url)
    for url in ("https://hartford.civicweb.net/Services/MeetingsService.svc/meetings/17086/meetingDocuments",
                "https://hartford.civicweb.net/Portal/MeetingInformation.aspx?Id=17086",
                "https://www.example.gov/document/12/notes.html"):
        assert not http.DOCUMENT_ADDRESS.search(url)


def test_a_civicweb_document_is_asked_for_outside_a_listing(monkeypatch):
    """The daily run downloads a portal's documents as before: the stub is a listing pass's only."""
    monkeypatch.delenv(http.LISTING_ENV, raising=False)
    client = http.PoliteClient("test", delay=0)
    asked = []
    monkeypatch.setattr(client, "_send_checked", lambda url, *a, **k: asked.append(url) or "answer")
    monkeypatch.setattr(client, "_crawl_delay", lambda *a: None)
    assert client.get("https://hartford.civicweb.net/document/136597/?printPdf=true") == "answer"
    assert asked == ["https://hartford.civicweb.net/document/136597/?printPdf=true"]


def test_a_listing_page_is_asked_as_usual(monkeypatch):
    monkeypatch.setenv(http.LISTING_ENV, "2025-01-01")
    for url in ("https://www.town.example/Archive.aspx?AMID=40", "https://www.town.example/AgendaCenter/Search/?a=1",
                "https://www.town.example/pdf-library/"):
        assert not http.DOCUMENT_ADDRESS.search(url)


def test_a_readers_kept_errors_are_warnings_and_a_failed_step_holds_back_the_minutes(tmp_path):
    town = make_town(tmp_path)

    def run_step(source, name, timeout, env, held, grace=0.0):
        folder = f"{env['PUBLICK_TOWN_DIR']}/data/meetings"
        if source.name == "Fetch meetings":
            # One past meeting's page gone: the daily run prints it and goes on.
            with open(f"{folder}/status.json", "w") as f:
                json.dump({"errors": ["https://town.example/Calendar.aspx?EID=9: HTTP 404"]}, f)
        return {"name": source.name, "ok": True, "error": None}
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW, run_step=run_step)
    step = found["steps"]["Fetch meetings"]
    assert step["ok"] and step["warnings"] == 1 and "HTTP 404" in step["first_warnings"][0] and found["complete"]
    # A meetings step that fails holds back the minutes read against it.
    failed = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY},
                                    {}, "2025-01-01", NOW, run_step=fake_steps({}, {"Fetch meetings": "exited 1"}))
    assert failed["steps"]["Fetch minutes"]["not_run"] and not failed["complete"]


def test_a_step_with_too_little_time_isnt_started_or_charged(tmp_path):
    town = make_town(tmp_path)
    earlier = {"listed_from": "2025-01-01", "links": [],
               "steps": {"Fetch meetings": {"ok": False, "timed_out": True, "timeouts": 2, "at": NOW.isoformat()}}}
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW, earlier, timeout=listing.MIN_STEP_SECONDS - 1,
                                   run_step=lambda *a, **k: pytest.fail("no step should start"))
    assert found["steps"]["Fetch meetings"] == {"ok": False, "not_run": True, "at": NOW.isoformat(timespec="seconds"),
                                                "timeouts": 2, "error": "not run: the pass's time was up"}


def test_the_third_timeout_says_the_step_goes_weekly(tmp_path):
    town = make_town(tmp_path)
    earlier = {"listed_from": "2025-01-01", "links": [],
               "steps": {"Fetch meetings": {"ok": False, "timed_out": True, "timeouts": 2, "at": NOW.isoformat()},
                         "Fetch minutes": {"ok": True, "at": NOW.isoformat()}}}
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW, earlier,
                                   run_step=fake_steps({}, {"Fetch meetings": "stopped after 1800 seconds",
                                                            "Fetch minutes": None}))
    step = found["steps"]["Fetch meetings"]
    assert step["timeouts"] == 3 and "weekly" in step["error"]
    assert not listing.step_due(step, NOW + timedelta(days=1))


def test_a_listing_of_the_wrong_shape_is_listed_again():
    assert listing.due({"listed_from": "2025-01-01", "steps": ["Fetch meetings"]}, "2025-01-01", NOW, CITY)


def test_a_reader_stopped_for_time_three_nights_waits_a_week():
    step = {"ok": False, "timed_out": True, "timeouts": listing.MAX_TIMEOUTS - 1, "at": NOW.isoformat()}
    assert listing.step_due(step, NOW + timedelta(days=1))
    step = {**step, "timeouts": listing.MAX_TIMEOUTS}
    assert not listing.step_due(step, NOW + timedelta(days=1))
    assert listing.step_due(step, NOW + timedelta(days=listing.RELIST_DAYS))


def test_a_reader_whose_documents_are_linked_only_isnt_run():
    config = {**CITY, "laserfiche_meetings": {"portal_url": "https://portal.example", "download": False}}
    assert "Fetch the town's Laserfiche documents" not in [s.name for s in listing.sources(config)]
    config["laserfiche_meetings"]["download"] = True
    assert "Fetch the town's Laserfiche documents" in [s.name for s in listing.sources(config)]


def test_a_readers_blocks_go_with_it_and_nothing_else_of_its_status(tmp_path):
    town = make_town(tmp_path)
    blocked = {"until": "2026-12-20", "why": "browser check"}
    (town / "data" / "meetings" / "laserfiche_status.json").write_text(json.dumps(
        {"downloads_blocked": blocked, "newest_modified": "2026-12-01", "errors": []}))
    copied = listing.scratch_copy(town / "config", town / "data", tmp_path / "scratch")
    assert json.loads((copied / "data" / "meetings" / "laserfiche_status.json").read_text()) == {
        "downloads_blocked": blocked}


def test_a_reader_named_by_its_hosts_waits_only_while_one_of_its_hosts_is_held_back(tmp_path):
    town = make_town(tmp_path)
    config = {"slug": "gloucester", **CITY}
    [host] = listing.step_hosts(next(s for s in listing.sources(config) if s.name == "Fetch meetings"), config)
    found = listing.list_documents("gloucester", town / "config", town / "data", config, {},
                                   "2025-01-01", NOW, skip_vendors=(host,),
                                   run_step=lambda *a, **k: pytest.fail("no step should run"))
    assert found["steps"]["Fetch meetings"]["not_run"] and not found["complete"]
    # A vendor held back that the reader isn't set to read (another reader's, "opengov") doesn't hold it up.
    ran = []
    found = listing.list_documents("gloucester", town / "config", town / "data", config, {},
                                   "2025-01-01", NOW, skip_vendors=("opengov",),
                                   run_step=lambda source, *a, **k: ran.append(source.name) or {"ok": True})
    assert "Fetch meetings" in ran and not found["steps"]["Fetch meetings"].get("not_run")


def test_a_sources_listings_keep_their_own_settings():
    config = {"meetingdocs_meetings": {"site_url": "https://city.example", "listings": [
        {"url": "https://city.example/a", "body": "City Council"},
        {"url": "https://city.example/b", "body": "School Committee", "max_documents_per_run": 5}]}}
    listings = listing.open_window(config, "2025-01-01")["meetingdocs_meetings"]["listings"]
    assert listings[0] == {"url": "https://city.example/a", "body": "City Council"}
    assert listings[1]["max_documents_per_run"] == listing.CAP


def test_a_step_whose_reader_lists_more_now_runs_once_more(tmp_path):
    """A town listed back to since, every step done, before the Archive Center's collections were read in full: its
    minutes step (and the meetings step it reads against) runs once more, its links added to those kept, and the
    step records the version it ran at, so it isn't run again."""
    assert listing.step_version("Fetch minutes", CITY) == 2
    assert listing.step_version("Fetch minutes", {"meetings": CITY["meetings"]}) == 1  # no Archive Center
    assert listing.step_version("Fetch meetings", CITY) == 1
    kept = {"key": "1|minutes|https://city.example/m1", "kind": "minutes", "url": "https://city.example/m1",
            "meeting": meeting("1", "2026-07-14")}
    earlier = {"listed_from": "2025-01-01", "links": [kept], "complete": True,
               "steps": {"Fetch meetings": {"ok": True, "at": NOW.isoformat()},
                         "Fetch minutes": {"ok": True, "at": NOW.isoformat()}}}
    config = {"slug": "gloucester", **CITY}
    assert listing.due(earlier, "2025-01-01", NOW, config)
    assert not listing.due(earlier, "2025-01-01", NOW, {"slug": "gloucester", "meetings": CITY["meetings"],
                                                         "agenda_center": {"since": "2026-01-01"}})
    town = make_town(tmp_path)
    seen = []
    lists = {"Fetch minutes": {"7": meeting("7", "2025-03-04", minutes=[doc("https://city.example/m7")])}}
    found = listing.list_documents("gloucester", town / "config", town / "data", config, {}, "2025-01-01", NOW,
                                   earlier, run_step=fake_steps(lists, seen=seen))
    assert [name for name, *_ in seen] == ["Fetch meetings", "Fetch minutes"]
    assert found["steps"]["Fetch minutes"] == {"ok": True, "at": NOW.isoformat(timespec="seconds"), "version": 2}
    assert "version" not in found["steps"]["Fetch meetings"]
    assert {w["url"] for w in found["links"]} == {"https://city.example/m1", "https://city.example/m7"}
    assert not listing.due(found, "2025-01-01", NOW, config)
    # A step that ran at a version that isn't a number runs again.
    assert listing.step_due({"ok": True, "version": "2"}, NOW, 2)


def test_a_step_waiting_on_a_failed_step_doesnt_bring_it_back_nightly():
    """Fetch minutes not run because Fetch meetings timed out its third night: neither runs until Fetch meetings'
    weekly retry, rather than Fetch minutes bringing it back every night."""
    config = {"slug": "gloucester", **CITY}
    meetings = {"ok": False, "timed_out": True, "timeouts": listing.MAX_TIMEOUTS, "at": NOW.isoformat(),
                "error": "stopped after 1800 seconds"}
    waiting = {"listed_from": "2025-01-01", "links": [],
               "steps": {"Fetch meetings": meetings,
                         "Fetch minutes": {"ok": False, "not_run": True, "at": NOW.isoformat(),
                                           "error": "not run: Fetch meetings failed"}}}
    assert not listing.due(waiting, "2025-01-01", NOW + timedelta(days=1), config)
    assert listing.due_steps(waiting["steps"], ["Fetch meetings", "Fetch minutes"],
                             NOW + timedelta(days=listing.RELIST_DAYS), config) == {"Fetch meetings", "Fetch minutes"}
    # Before its third night, Fetch meetings is due anyway, and Fetch minutes runs after it.
    waiting["steps"]["Fetch meetings"] = {**meetings, "timeouts": 1}
    assert listing.due_steps(waiting["steps"], ["Fetch meetings", "Fetch minutes"], NOW + timedelta(days=1),
                             config) == {"Fetch meetings", "Fetch minutes"}



def portal_item(i: str, day: str, body: str, kind: str = "agenda", start: str | None = None, source="opengov") -> dict:
    return {"key": f"{i}|{kind}|p{i}", "kind": kind, "url": f"p{i}",
            "meeting": {**meeting(i, day), "source": source, "body": body},
            **({"start_time": start} if start else {})}


def test_a_state_portals_copy_of_a_document_the_towns_own_listings_give_isnt_archived_too():
    # The town's data holds the Town Council's agenda of February 3; its own listing gives the Planning Board's of
    # February 4. The portal has both, the Harbor Commission's (the town's own don't), and the council's minutes.
    store = {"1": {**meeting("1", "2025-02-03"), "body": "Town Council", "agendas": [doc("t1")]}}
    wanted = [portal_item("opengov-1", "2025-02-03", "Town Council"),
              portal_item("opengov-1", "2025-02-03", "Town Council", "minutes"),
              portal_item("opengov-2", "2025-02-04", "Planning Board"),
              portal_item("opengov-3", "2025-02-04", "Harbor Commission"),
              portal_item("2", "2025-02-04", "Planning Board", source="civicplus")]
    assert listing.portal_copies(wanted, store, lambda w: True) == {"opengov-1|agenda|popengov-1",
                                                                    "opengov-2|agenda|popengov-2"}
    # A town link that won't be archived (given up, or linked only) leaves the portal's wanted.
    assert listing.portal_copies(wanted, store, lambda w: False) == {"opengov-1|agenda|popengov-1"}
    # Without the town's own, every portal link is wanted.
    assert listing.portal_copies(wanted[:4], {}, lambda w: True) == set()


def test_a_boards_two_meetings_of_a_day_on_the_portal_are_two():
    # The town's own listing has the council's 7 PM meeting; the portal has its 6 PM work session too.
    wanted = [portal_item("opengov-10", "2026-03-10", "Town Council", start="18:00"),
              portal_item("opengov-11", "2026-03-10", "Town Council", start="19:00"),
              portal_item("5", "2026-03-10", "Town Council", start="19:00", source="civicplus")]
    assert listing.portal_copies(wanted, {}, lambda w: True) == {"opengov-11|agenda|popengov-11"}
    # A town agenda with no time, and both on the portal: which is the copy can't be told, so both are kept.
    untimed = [*wanted[:2], {k: v for k, v in wanted[2].items() if k != "start_time"}]
    assert listing.portal_copies(untimed, {}, lambda w: True) == set()
    # Neither side timed (links listed before times were kept): one portal link for one town document is a copy.
    bare = [{k: v for k, v in w.items() if k != "start_time"} for w in (wanted[0], wanted[2])]
    assert listing.portal_copies(bare, {}, lambda w: True) == {"opengov-10|agenda|popengov-10"}
    # A portal link already archived isn't counted as left out.
    assert listing.portal_copies(bare, {}, lambda w: True, archived=lambda w: w["meeting"]["source"] == "opengov") == set()


def test_a_cancelled_town_meeting_gives_no_document():
    cancelled = portal_item("5", "2026-03-10", "Town Council", source="civicplus")
    cancelled["meeting"]["status"] = "cancelled"
    wanted = [portal_item("opengov-10", "2026-03-10", "Town Council"), cancelled]
    assert listing.portal_copies(wanted, {}, lambda w: True) == set()


class Gate:
    """A stand-in for the archive's vendor gate: each enter and release, in order; busy: the names with no turn free
    (every name, with True)."""

    def __init__(self, busy=(), only=None, broken=False):
        self.busy, self.calls, self.only, self.broken = busy, [], only, broken

    def limits(self, name):
        return self.only is None or name in self.only

    def enter(self, name):
        self.calls.append(("enter", name))
        if self.busy is True or name in self.busy:
            raise listing.FetchError(f"{name}: no turn free", None,
                                     listing.GATE_ERROR_KIND if self.broken else "vendor_busy")

    def release(self, name):
        self.calls.append(("release", name))


def test_turns_takes_each_name_or_none_and_lets_go_of_what_it_took():
    assert listing.turns(None, ["a"]) == []
    gate = Gate()
    assert listing.turns(gate, ["a", "b"]) == ["a", "b"] and gate.calls == [("enter", "a"), ("enter", "b")]
    gate = Gate(busy={"b"})
    assert listing.turns(gate, ["a", "b"]) is None
    assert gate.calls == [("enter", "a"), ("enter", "b"), ("release", "a"), ("release", "b")]
    # A name the gate doesn't limit takes no turn.
    gate = Gate(busy={"b"}, only={"a"})
    assert listing.turns(gate, ["a", "b"]) == ["a"] and gate.calls == [("enter", "a")]


def test_a_listing_step_runs_holding_its_turn_or_waits_for_one(tmp_path):
    town = make_town(tmp_path)
    seen, gate = [], Gate()
    steps = fake_steps({}, {}, seen)
    held_while_running = []

    timeouts = []

    def run_step(*a, **k):
        # The step runs holding its turn: the gate's last word is an enter, not yet let go.
        held_while_running.append(gate.calls[-1][0] == "enter")
        timeouts.append(a[2])
        return steps(*a, **k)
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW, run_step=run_step, gate=gate)
    assert seen and all(step["ok"] for step in found["steps"].values()) and all(held_while_running)
    # Holding a turn, a step runs at most TURN_STEP_SECONDS, even in a pass with no time limit.
    assert timeouts and all(t == listing.TURN_STEP_SECONDS - listing.STOP_GRACE for t in timeouts)
    # Each step's turns are taken before it and all let go after it: as many releases as enters, none left held.
    entered = [n for kind, n in gate.calls if kind == "enter"]
    assert entered and sorted(entered) == sorted(n for kind, n in gate.calls if kind == "release")
    # A gate that failed: not run, due again, but not waiting for a turn.
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW, run_step=fake_steps({}, {}), gate=Gate(busy=True, broken=True))
    failed = [step for step in found["steps"].values() if "gate failed" in step["error"]]
    assert failed and not any(step.get("turn_wait") for step in found["steps"].values())
    assert all(listing.step_due(step, NOW + timedelta(hours=1)) for step in failed)
    # No turn free anywhere: no step runs, each says why, and it's due again.
    seen, gate = [], Gate(busy=True)
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW, run_step=fake_steps({}, {}, seen), gate=gate)
    # (A step that needs another one reports that one as not run.)
    errors = [step["error"] for step in found["steps"].values()]
    assert seen == [] and any("no turn free" in e for e in errors)
    assert all("no turn free" in e or "wasn't run" in e for e in errors)
    # Put off for a turn: waiting for one, due the next pass, with nothing yet read.
    assert all(step.get("turn_wait") and not step.get("more")
               for step in found["steps"].values() if "no turn free" in step["error"])
    assert all(listing.step_due(step, NOW + timedelta(days=1)) for step in found["steps"].values())


@pytest.mark.parametrize("town, own, portal, copy", [
    # Bristol's own site names its council with the town's name; the portal's every_body board doesn't.
    ("Bristol", "Bristol Town Council", "Town Council", True),
    ("Bristol", "Town Council", "Town Council", True),
    # Warren's School Committee isn't the regional district's, whose name has Warren in it, nor is Bristol's.
    ("Warren", "School Committee", "Bristol Warren Regional School District School Committee", False),
    ("Bristol", "School Committee", "Bristol Warren Regional School District School Committee", False),
    ("Warren", "Warren Town Council", "Town Council", True),
    ("Warren", "Zoning Board", "Zoning Board of Review", False),
])
def test_namesake_boards(town, own, portal, copy):
    wanted = [portal_item("opengov-1", "2026-03-10", portal),
              portal_item("1", "2026-03-10", own, source="civicplus")]
    found = listing.portal_copies(wanted, {}, lambda w: True, town=town)
    assert found == ({"opengov-1|agenda|popengov-1"} if copy else set())


def test_a_failed_step_is_tried_again_soon_twice_then_weekly(tmp_path):
    town = make_town(tmp_path)
    config = {"slug": "gloucester", **CITY}
    failing = fake_steps({}, {"Fetch meetings": "Rhode Island's portal could not be read: not a feed"})
    found, at = None, NOW
    for n in range(1, listing.QUICK_RETRIES + 2):
        found = listing.list_documents("gloucester", town / "config", town / "data", config, {}, "2025-01-01", at,
                                       found, run_step=failing)
        step = found["steps"]["Fetch meetings"]
        assert step["failures"] == n
        soon = at + timedelta(hours=listing.RETRY_HOURS)
        assert listing.step_due(step, soon) is (n <= listing.QUICK_RETRIES)
        assert not listing.step_due(step, soon - timedelta(minutes=1))
        at = soon
    assert listing.step_due(step, at - timedelta(hours=listing.RETRY_HOURS) + timedelta(days=listing.RELIST_DAYS))
    # A pass that ends ok counts none: the next failure is a first again.
    later = at - timedelta(hours=listing.RETRY_HOURS) + timedelta(days=listing.RELIST_DAYS)
    found = listing.list_documents("gloucester", town / "config", town / "data", config, {}, "2025-01-01", later, found,
                                   run_step=fake_steps({}))
    assert "failures" not in found["steps"]["Fetch meetings"]


def test_a_failure_from_before_failures_were_counted_is_a_first():
    step = {"ok": False, "at": NOW.isoformat(), "error": "exited with status 1"}
    assert listing.step_due(step, NOW + timedelta(hours=listing.RETRY_HOURS))


def test_a_turn_that_got_nowhere_or_a_weekly_timeout_waits_relist_days():
    for step in ({"ok": False, "got_nowhere": True, "error": "read what fits its turn, and got no further"},
                 {"ok": False, "timed_out": True, "timeouts": listing.MAX_TIMEOUTS}):
        step = {**step, "at": NOW.isoformat()}
        assert not listing.step_due(step, NOW + timedelta(days=1))
        assert listing.step_due(step, NOW + timedelta(days=listing.RELIST_DAYS))


def test_a_step_waiting_for_a_turn_keeps_its_failures(tmp_path):
    town = make_town(tmp_path)

    class Busy:
        @staticmethod
        def limits(name):
            return True

        @staticmethod
        def enter(name):
            raise listing.FetchError("busy", kind="turn")

        @staticmethod
        def release(name):
            pass

    earlier = {"listed_from": "2025-01-01", "links": [],
               "steps": {"Fetch meetings": {"ok": False, "failures": 2, "at": NOW.isoformat(), "error": "HTTP 500"},
                         "Fetch minutes": {"ok": True, "at": NOW.isoformat()}}}
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW + timedelta(days=1), earlier, gate=Busy(),
                                   run_step=lambda *a, **k: pytest.fail("no step should start"))
    assert found["steps"]["Fetch meetings"]["failures"] == 2


def test_a_step_held_up_by_the_one_it_needs_keeps_its_failures(tmp_path):
    town = make_town(tmp_path)
    earlier = {"listed_from": "2025-01-01", "links": [],
               "steps": {"Fetch meetings": {"ok": True, "at": NOW.isoformat()},
                         "Fetch minutes": {"ok": False, "failures": 2, "at": NOW.isoformat(), "error": "HTTP 500"}}}
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW + timedelta(days=listing.RELIST_DAYS), earlier,
                                   run_step=fake_steps({}, {"Fetch meetings": "HTTP 500"}))
    assert found["steps"]["Fetch minutes"]["not_run"]
    assert found["steps"]["Fetch minutes"]["failures"] == 2


def test_a_failure_count_that_isnt_a_number_counts_as_none(tmp_path):
    town = make_town(tmp_path)
    earlier = {"listed_from": "2025-01-01", "links": [],
               "steps": {"Fetch meetings": {"ok": False, "failures": "2", "at": NOW.isoformat(), "error": "HTTP 500"}}}
    found = listing.list_documents("gloucester", town / "config", town / "data", {"slug": "gloucester", **CITY}, {},
                                   "2025-01-01", NOW + timedelta(days=listing.RELIST_DAYS), earlier,
                                   run_step=fake_steps({}, {"Fetch meetings": "HTTP 500"}))
    assert found["steps"]["Fetch meetings"]["failures"] == 1
