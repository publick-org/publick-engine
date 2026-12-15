"""A state's coverage state brought up to the night (pipeline/coverage_state.py)."""

from datetime import date, timedelta

from pipeline import archive_coverage as ac
from pipeline import coverage_state as cs

TODAY = date(2026, 12, 20)
SID = "town/minutes/civicclerk"
ROWS = [{"state": "MA", "name": "Example", "kind": "town", "geoid": "2507000", "geo_type": "cousub",
         "population": "1000", "population_vintage": "2025"},
        {"state": "MA", "name": "Other", "kind": "city", "geoid": "2508000", "geo_type": "cousub",
         "population": "3000", "population_vintage": "2025"}]


def day(n):
    return (TODAY - timedelta(days=n)).isoformat()


def obs(result, n=0, geoid="2507000", source=SID, **extra):
    return {"geoid": geoid, "source": source, "at": f"{day(n)}T03:00:00-05:00", "check": "recheck", "result": result,
            "scope": "town", "kind": "minutes", "place": "civicclerk", "platform": "CivicClerk", "vendor": "civicclerk",
            **extra}


def held(total=10, scanned=0):
    return {"sources": {SID: {"first_document": "2025-01-07", "last_document": day(3), "by_kind": {"agenda": 0,
                                                                                                    "minutes": total},
                              "scanned": scanned, "total": total}}}


def merge(previous=None, observations=(), holdings=None, verifications=None, switches=None, sites=None, today=TODAY,
          rows=ROWS):
    return cs.merge(previous, "MA", rows, list(observations), holdings or {}, verifications or {}, switches or {},
                    sites or {}, today, since="2025-01-01")


def source(state, geoid="2507000", sid=SID):
    return state["towns"][geoid]["sources"][sid]


def test_every_municipality_is_a_town():
    state, events = merge()
    assert state["format"] == ac.INTERNAL_FORMAT and state["state"] == "ma"
    assert set(state["towns"]) == {"2507000", "2508000"}
    assert state["towns"]["2508000"] == {"geo_type": "cousub", "name": "Other", "kind": "city", "population": 3000,
                                         "population_vintage": "2025", "site_town": None, "site": None,
                                         "archive": None, "archive_since": None, "slug": None, "had_site": False, "website": None, "website_at": None, "switch": None, "switch_ref": None, "sources": {}}
    assert events == []


def test_a_refusal_is_unconfirmed_then_blocked_a_week_on():
    state, events = merge(observations=[obs("refused", code="browser_check", host="x.civicclerk.com")])
    s = source(state)
    assert (s["status"], s["public_status"], s["reason"], s["platform"]) == (
        "blocked_unconfirmed", "not_in_archive", "browser_check", "CivicClerk")
    assert s["recheck"]["cadence"] == "weekly" and events == []
    later = TODAY + timedelta(days=8)
    state, events = merge(state, [obs("refused", n=-8, code="browser_check", host="x.civicclerk.com")], today=later)
    s = source(state)
    assert (s["status"], s["public_status"], s["blocked_since"]) == ("blocked", "blocked", day(0))
    assert [e["event"] for e in events] == ["blocked"] and events[0]["vendor"] == "civicclerk"
    state, events = merge(state, [obs("readable", n=-9)], today=later + timedelta(days=1))
    assert source(state)["status"] == "no_reader" and source(state)["reason"] is None
    assert [e["event"] for e in events] == ["unblocked"]


def test_nothing_found_is_not_found_then_not_online():
    state, _ = merge(observations=[obs("none", listing_read=True)])
    assert source(state)["status"] == "not_found" and source(state)["recheck"]["cadence"] == "weekly"
    # A second "none" a day on, from the archive, doesn't confirm or slow the rechecks.
    state, _ = merge(state, [dict(obs("none", n=-1, listing_read=True), check="archive")], today=TODAY + timedelta(days=1))
    assert source(state)["status"] == "not_found" and source(state)["recheck"]["cadence"] == "weekly"
    state, _ = merge(state, [obs("none", n=-8, listing_read=True)], today=TODAY + timedelta(days=8))
    assert source(state)["status"] == "not_online" and source(state)["recheck"]["cadence"] == "quarterly"


def test_a_source_opens_once_its_documents_check_out():
    first = [obs("readable", reader_exists=True, reader="civicclerk")]
    state, events = merge(observations=first, holdings={"2507000": held()})
    assert source(state)["status"] == "opening" and events == []
    state, events = merge(state, holdings={"2507000": held()},
                          verifications={"2507000": {SID: {"passed": True, "checked": 5, "failed": []}}})
    s = source(state)
    assert (s["status"], s["public_status"], s["opened_at"]) == ("held", "held", TODAY.isoformat())
    assert [e["event"] for e in events] == ["opened"]


def test_a_full_towns_holdings_are_held_without_a_check():
    state, events = merge(holdings={"2507000": held()},
                          sites={"2507000": {"site_town": "example-ma", "site": "https://example.publick.org"}})
    assert source(state)["status"] == "held"
    assert state["towns"]["2507000"]["site_town"] == "example-ma"
    assert [e["event"] for e in events] == ["opened"]


def test_last_grew_is_the_night_the_total_rose():
    sites = {"2507000": {"site_town": "example-ma"}}
    state, _ = merge(holdings={"2507000": held(10)}, sites=sites)
    assert source(state)["holdings"]["last_grew"] == TODAY.isoformat()
    later = TODAY + timedelta(days=1)
    state, _ = merge(state, holdings={"2507000": held(10)}, sites=sites, today=later)
    assert source(state)["holdings"]["last_grew"] == TODAY.isoformat()
    state, _ = merge(state, holdings={"2507000": held(11)}, sites=sites, today=later + timedelta(days=1))
    assert source(state)["holdings"]["last_grew"] == (later + timedelta(days=1)).isoformat()


def test_a_source_the_holdings_no_longer_list_is_closed_after_some_nights():
    sites = {"2507000": {"site_town": "example-ma"}}
    state, _ = merge(holdings={"2507000": held()}, sites=sites)
    for n in range(1, cs.ABSENT_NIGHTS):
        state, events = merge(state, holdings={"2507000": {"sources": {}}}, sites=sites, today=TODAY + timedelta(days=n))
        assert source(state)["status"] == "held" and events == []
    # Back the next night: still held, nothing said.
    back, events = merge(state, holdings={"2507000": held()}, sites=sites, today=TODAY + timedelta(days=cs.ABSENT_NIGHTS))
    assert source(back)["status"] == "held" and events == [] and "absent" not in source(back)["holdings"]
    state, events = merge(state, holdings={"2507000": {"sources": {}}}, sites=sites,
                          today=TODAY + timedelta(days=cs.ABSENT_NIGHTS))
    assert source(state)["status"] != "held" and source(state)["holdings"]["total"] == 0
    assert [e["event"] for e in events] == ["closed"]
    # No file for the town (its fetch failed): what it held stands.
    state2, _ = merge(state, holdings={"2507000": held()}, sites=sites, today=TODAY + timedelta(days=2))
    state2, _ = merge(state2, holdings={}, sites=sites, today=TODAY + timedelta(days=3))
    assert source(state2)["status"] == "held"


def test_a_dip_and_recovery_isnt_growth():
    sites = {"2507000": {"site_town": "example-ma"}}
    state, _ = merge(holdings={"2507000": held(10)}, sites=sites)
    state, _ = merge(state, holdings={"2507000": held(9)}, sites=sites, today=TODAY + timedelta(days=1))
    state, _ = merge(state, holdings={"2507000": held(10)}, sites=sites, today=TODAY + timedelta(days=2))
    assert source(state)["holdings"]["last_grew"] == TODAY.isoformat()


def test_stopped_growing_by_the_usual_gap():
    sites = {"2507000": {"site_town": "example-ma"}}
    h = held(50)
    h["sources"][SID]["first_document"] = day(49 * 7)   # weekly documents: twice the gap is 14 days
    state, _ = merge(holdings={"2507000": h}, sites=sites)
    state, events = merge(state, holdings={"2507000": h}, sites=sites, today=TODAY + timedelta(days=31))
    assert source(state)["stopped_growing_since"] == TODAY.isoformat()


def test_stopped_growing():
    sites = {"2507000": {"site_town": "example-ma"}}
    state, _ = merge(holdings={"2507000": held(5)}, sites=sites)
    much_later = TODAY + timedelta(days=cs.STOPPED_DAYS + 1)
    state, events = merge(state, holdings={"2507000": held(5)}, sites=sites, today=much_later)
    assert source(state)["stopped_growing_since"] == TODAY.isoformat()
    assert "stopped_growing" in [e["event"] for e in events]
    state, events = merge(state, holdings={"2507000": held(5)}, sites=sites, today=much_later + timedelta(days=1))
    assert "stopped_growing" not in [e["event"] for e in events]


def test_a_switch_turns_a_town_or_a_source_off():
    sites = {"2507000": {"site_town": "example-ma"}}
    state, _ = merge(holdings={"2507000": held()}, sites=sites)
    state, events = merge(state, holdings={"2507000": held()}, sites=sites, switches={"off": {"2507000": "why"}})
    assert source(state)["status"] == "switched_off" and state["towns"]["2507000"]["switch_ref"] == "why"
    assert [e["event"] for e in events] == ["switched_off"]
    state, events = merge(state, holdings={"2507000": held()}, sites=sites,
                          switches={"off": {f"2507000:{SID}": "drafts"}})
    assert source(state)["status"] == "switched_off" and events == []
    state, events = merge(state, holdings={"2507000": held()}, sites=sites)
    assert source(state)["status"] == "held" and [e["event"] for e in events] == ["opened"]
    assert events[0]["cause"] == "switch" and source(state)["opened_at"] == TODAY.isoformat()


def test_a_blocked_source_switched_off_says_so():
    first = [obs("refused", n=8, code="browser_check", host="h"), obs("refused", code="browser_check", host="h")]
    state, _ = merge(observations=first)
    assert source(state)["status"] == "blocked"
    state, events = merge(state, switches={"off": {"2507000": "why"}}, today=TODAY + timedelta(days=1))
    assert [e["event"] for e in events] == ["switched_off"]


def many_towns(n):
    return [{"state": "MA", "name": f"T{i}", "kind": "town", "geoid": f"25{i:05d}", "geo_type": "cousub",
             "population": "10"} for i in range(n)]


def test_a_states_first_night_isnt_held():
    rows = many_towns(30)
    state, events = merge(holdings={r["geoid"]: held() for r in rows}, sites={r["geoid"]: {"site_town": "x"}
                                                                               for r in rows}, rows=rows)
    assert [e["event"] for e in events] == ["opened"] * 30


def test_an_unusual_night_is_held_until_released():
    rows = many_towns(30)
    sites = {r["geoid"]: {"site_town": r["name"]} for r in rows}
    holdings = {r["geoid"]: held() for r in rows}
    quiet, _ = merge(rows=rows, today=TODAY - timedelta(days=1))
    h = holdings["2500000"]["sources"][SID]
    h["first_document"] = "2026-06-02"
    state, events = merge(quiet, holdings=holdings, sites=sites, rows=rows)
    hold_id = f"ma-{TODAY.isoformat()}"
    assert [e["event"] for e in events] == ["held"] * 30 and {e["hold_id"] for e in events} == {hold_id}
    s = source(state, "2500000")
    assert s["pending"] == {"hold_id": hold_id, "transition": "opened"}
    assert (s["status"], s["public_status"], s.get("opened_at"), s["gap"], s["stopped_growing_since"]) == (
        "opening", "not_in_archive", None, None, None)
    # The next night it still waits, under its own hold, with nothing new to say.
    later = TODAY + timedelta(days=1)
    state, events = merge(state, holdings=holdings, sites=sites, rows=rows, today=later)
    assert events == [] and source(state, "2500000")["pending"]["hold_id"] == hold_id
    # Released: applied, not held again.
    state, events = merge(state, holdings=holdings, sites=sites, rows=rows, today=later,
                          switches={"release": [hold_id]})
    assert [e["event"] for e in events] == ["opened"] * 30
    assert source(state, "2500000")["status"] == "held" and "pending" not in source(state, "2500000")
    assert source(state, "2500000")["opened_at"] == later.isoformat()


def test_a_held_block_isnt_public():
    rows = many_towns(30)
    first = [obs("refused", n=8, geoid=r["geoid"], code="browser_check", host="h") for r in rows]
    state, _ = merge(observations=first, rows=rows, today=TODAY - timedelta(days=1))
    state, events = merge(state, observations=[obs("refused", geoid=r["geoid"], code="browser_check", host="h")
                                               for r in rows], rows=rows)
    s = source(state, "2500000")
    assert [e["event"] for e in events] == ["held"] * 30
    assert (s["status"], s["public_status"], s["blocked_since"], s["pending"]["transition"]) == (
        "blocked_unconfirmed", "not_in_archive", None, "blocked")
    assert ac.public_view(state, TODAY)["counts"]["blocked"] == 0


def test_a_launch_cause_expires():
    state, _ = merge(observations=[obs("readable", reader_exists=True, reader="by hand", cause="reader in v1")])
    assert source(state)["status"] == "needs_config" and "cause" not in source(state)
    state, _ = merge(observations=[obs("readable", reader_exists=True, reader="civicclerk", cause="reader in v1")])
    assert source(state)["cause"] == "reader in v1"
    state, _ = merge(state, today=TODAY + timedelta(days=cs.CAUSE_DAYS + 1))
    assert "cause" not in source(state)


def test_switched_back_on_and_held_waits_as_opening():
    rows = many_towns(30)
    sites = {r["geoid"]: {"site_town": r["name"]} for r in rows}
    holdings = {r["geoid"]: held() for r in rows}
    off = {"off": {r["geoid"]: "why" for r in rows}}
    state, _ = merge(holdings=holdings, sites=sites, rows=rows, switches=off)
    state, events = merge(state, holdings=holdings, sites=sites, rows=rows, today=TODAY + timedelta(days=1))
    assert [e["event"] for e in events] == ["held"] * 30 and events[0]["cause"] == "switch"
    assert source(state, "2500000")["status"] == "opening"


def test_a_readers_launch_is_counted_apart():
    rows = many_towns(30)
    observations = [obs("readable", geoid=r["geoid"], reader_exists=True, reader="civicclerk", cause="reader in v2")
                    for r in rows]
    state, _ = merge(observations=observations, holdings={r["geoid"]: held() for r in rows}, rows=rows)
    # The night verification passes has no observation saying why: the source remembers.
    later = TODAY + timedelta(days=1)
    state, events = merge(state, holdings={r["geoid"]: held() for r in rows}, rows=rows, today=later,
                          verifications={r["geoid"]: {SID: {"passed": True}} for r in rows[:5]})
    assert [e["event"] for e in events] == ["opened"] * 5 and events[0]["cause"] == "reader in v2"
    assert "cause" not in source(state, "2500000")
    # More than the limit of a launch's openings in one night is held, apart from the night's others.
    state, events = merge(state, holdings={r["geoid"]: held() for r in rows}, rows=rows, today=later,
                          verifications={r["geoid"]: {SID: {"passed": True}} for r in rows})
    assert [e["event"] for e in events] == ["held"] * 25 and events[0]["cause"] == "reader in v2"


def test_the_unusual_limit_grows_with_the_state():
    assert cs.unusual_limit(10) == cs.UNUSUAL_MIN
    assert cs.unusual_limit(4000) == 200


def test_observations_one_a_day_a_check_kept_for_the_window():
    s = {}
    cs.add_observations(s, [obs("refused", n=1), obs("readable", n=1, at=f"{day(1)}T05:00:00-05:00"),
                            obs("readable", n=ac.OBSERVATION_DAYS + 1), dict(obs("readable", n=1), check="archive")],
                        TODAY)
    assert [(o["at"][:10], o["check"], o["result"]) for o in s["observations"]] == [
        (day(1), "recheck", "readable"), (day(1), "archive", "readable")]
    assert all("source" not in o for o in s["observations"])


def test_rechecks_are_spread_across_towns_and_stable():
    rows = many_towns(200)
    first = [dict(obs("readable", geoid=r["geoid"]), check="site-check-2026-12-14") for r in rows]
    state, _ = merge(observations=first, rows=rows)
    days = {source(state, r["geoid"])["recheck"]["next_at"] for r in rows}
    assert len(days) > 10                      # one vendor's sources aren't all due on one night
    assert cs.spread("2507000:town/minutes/x", 30) == cs.spread("2507000:town/minutes/x", 30)


def test_the_monthly_recheck_counts_from_the_last_recheck_not_the_archive():
    s = {"observations": [dict(obs("readable", n=0), check="archive"), obs("readable", n=29)]}
    r = cs.recheck("k", "held", s["observations"], TODAY)
    assert r["last_at"] == day(29) and date.fromisoformat(r["next_at"]) <= TODAY + timedelta(days=8)


def test_overdue_rechecks_are_spread_over_the_week():
    due = {cs.recheck(f"25{i:05d}:{SID}", "held", [obs("readable", n=120)], TODAY)["next_at"] for i in range(100)}
    assert len(due) > 3 and all(TODAY < date.fromisoformat(d) <= TODAY + timedelta(days=7) for d in due)


def test_a_recheck_not_yet_made_or_overdue_comes_due():
    for observations in ([], [obs("readable", n=120)]):
        key = "2507000:town/minutes/x"
        due = date.fromisoformat(cs.recheck(key, "held", observations, TODAY)["next_at"])
        # The nights before it give the same day; on it, it's due (next_at moves past it only then).
        for n in range(1, (due - TODAY).days):
            later = [dict(o, at=o["at"]) for o in observations]
            assert cs.recheck(key, "held", later, TODAY + timedelta(days=n))["next_at"] == due.isoformat()


def test_slot():
    days = {cs.slot(f"k{i}", 7, TODAY) for i in range(100)}
    assert days == {TODAY + timedelta(days=n) for n in range(1, 8)}
    assert cs.slot("k", 7, TODAY) == cs.slot("k", 7, TODAY + timedelta(days=1)) or \
        cs.slot("k", 7, TODAY) == TODAY + timedelta(days=1)


def test_a_gap_is_flagged_once():
    sites = {"2507000": {"site_town": "example-ma"}}
    h = held()
    h["sources"][SID]["first_document"] = "2026-06-02"
    state, _ = merge(holdings={"2507000": h}, sites=sites)
    s = source(state)
    s["listed_from"] = "2025-01-06"
    state, events = merge(state, holdings={"2507000": h}, sites=sites, today=TODAY + timedelta(days=1))
    assert source(state)["gap"]["days"] > ac.GAP_DAYS and [e["event"] for e in events] == ["gap_flagged"]
    state, events = merge(state, holdings={"2507000": h}, sites=sites, today=TODAY + timedelta(days=2))
    assert events == []


def test_what_cant_be_placed_is_named():
    problems = []
    state, _ = cs.merge({"format": ac.INTERNAL_FORMAT, "towns": {"2599999": {"name": "Gone", "sources": {"x": {}}}}},
                        "MA", ROWS, [obs("readable", source=None), obs("readable", geoid=None),
                                     obs("readable", geoid="2599998"), obs("readable", source="bad")],
                        {"2599997": held(), "2507000": {"sources": {"bad": {"total": 1}}}}, {}, {}, {}, TODAY,
                        problems=problems)
    assert state["towns"]["2507000"]["sources"] == {}
    assert len(problems) == 7
    assert any("Gone" in p and "dropped with 1 sources" in p for p in problems)


def test_the_public_view_of_a_merged_state_validates():
    state, _ = merge(observations=[obs("refused", code="browser_check", host="h"),
                                   obs("none", geoid="2508000", source="town/agendas/x", listing_read=True)],
                     holdings={"2507000": held()})
    doc = ac.public_view(state, TODAY)
    assert doc["counts"]["municipalities"] == 2


def test_the_command_writes_the_nights_files(tmp_path):
    import csv
    import json
    muni = tmp_path / "ma.csv"
    with muni.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(ROWS[0]))
        w.writeheader()
        w.writerows(ROWS)
    observations = tmp_path / "obs.jsonl"
    observations.write_text(json.dumps(obs("refused", code="browser_check", host="h")) + "\n")
    h = held()
    h["boards"] = [{"name": "City Council", "scope": "town", "agendas": 1, "minutes": 2, "first": "2025-01-07",
                    "last": "2026-12-01"}]
    (tmp_path / "holdings.json").write_text(json.dumps({"2508000": h}))
    (tmp_path / "sites.json").write_text(json.dumps({"2508000": {"site_town": "other-ma", "site": "https://o.org"}}))
    out = tmp_path / "out"
    assert cs.main(["ma", "--municipalities", str(muni), "--out", str(out), "--observations", str(observations),
                    "--holdings", str(tmp_path / "holdings.json"), "--sites", str(tmp_path / "sites.json"),
                    "--today", TODAY.isoformat()]) == 0
    state = json.loads((out / "state" / "ma.json").read_text())
    assert state["towns"]["2507000"]["sources"][SID]["status"] == "blocked_unconfirmed"
    public = json.loads((out / "coverage" / "ma.json").read_text())
    ac.validate_public(public)
    assert {t["geoid"]: t["status"] for t in public["towns"]} == {"2507000": "not_in_archive", "2508000": "held"}
    assert (out / "coverage" / "ma.csv").read_text().startswith("state,geoid")
    assert json.loads((out / "coverage" / "ma" / "2508000.json").read_text())["boards"][0]["minutes"] == 2
    events = [json.loads(line) for line in (out / "events" / "ma" / f"{TODAY.isoformat()}.jsonl").read_text().splitlines()]
    assert [e["event"] for e in events] == ["opened"]
    # The next night reads the last.
    assert cs.main(["ma", "--municipalities", str(muni), "--out", str(out), "--previous", str(out / "state" / "ma.json"),
                    "--holdings", str(tmp_path / "holdings.json"), "--sites", str(tmp_path / "sites.json"),
                    "--today", (TODAY + timedelta(days=1)).isoformat()]) == 0
    second = json.loads((out / "state" / "ma.json").read_text())
    assert second["towns"]["2508000"]["sources"][SID]["opened_at"] == TODAY.isoformat()
    assert (out / "events" / "ma" / f"{(TODAY + timedelta(days=1)).isoformat()}.jsonl").read_text() == ""


def test_the_command_stops_on_an_input_it_cant_read(tmp_path):
    import csv
    muni = tmp_path / "ma.csv"
    with muni.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(ROWS[0]))
        w.writeheader()
        w.writerows(ROWS)
    out = tmp_path / "out"
    for name in ("--switches", "--previous", "--holdings"):
        assert cs.main(["ma", "--municipalities", str(muni), "--out", str(out), name, str(tmp_path / "gone.json"),
                        "--today", TODAY.isoformat()]) == 1, name
    (tmp_path / "old.json").write_text('{"format": "something else"}')
    assert cs.main(["ma", "--municipalities", str(muni), "--out", str(out), "--previous", str(tmp_path / "old.json")]) == 1
    assert not out.exists()


def test_the_command_refuses_a_night_that_drops_towns(tmp_path):
    import csv
    import json
    muni = tmp_path / "ma.csv"
    with muni.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(ROWS[0]))
        w.writeheader()
        w.writerows(ROWS[:1])
    state, _ = merge()
    (tmp_path / "prev.json").write_text(json.dumps(state))
    many = dict(state, towns={**state["towns"], **{f"25{i:05d}": {"name": "x", "sources": {}} for i in range(10, 13)}})
    (tmp_path / "prev.json").write_text(json.dumps(many))
    assert cs.main(["ma", "--municipalities", str(muni), "--out", str(tmp_path / "o"), "--previous",
                    str(tmp_path / "prev.json")]) == 1
    assert cs.main(["ma", "--municipalities", str(muni), "--out", str(tmp_path / "o"), "--previous",
                    str(tmp_path / "prev.json"), "--allow-drop", "4"]) == 0


def test_a_source_first_seen_in_a_bare_observation_takes_its_scope_from_its_id():
    state, _ = merge(observations=[{"geoid": "2507000", "source": "school/agendas/boardbook", "at": day(0),
                                    "check": "archive", "result": "readable"}])
    s = source(state, sid="school/agendas/boardbook")
    assert (s["scope"], s["kind"], s["place"]) == ("school", "agendas", "boardbook")
    ac.public_view(state, TODAY)


def test_the_towns_website_is_the_latest_check_names_and_stays_private():
    state, _ = merge(observations=[obs("none", 1, website="https://old.example.gov"),
                                   obs("none", 0, source="town/agendas/civicclerk", website="https://www.example.gov"),
                                   obs("none", 0, source="town/agendas/other", website="  "),
                                   obs("none", 0, source="school/agendas/other", website="https://school.example.org")])
    assert state["towns"]["2507000"]["website"] == "https://www.example.gov"
    state, _ = merge(state, today=TODAY + timedelta(days=1))           # no check tonight: it stays
    assert state["towns"]["2507000"]["website"] == "https://www.example.gov"
    public = ac.public_view(state, TODAY)
    assert "website" not in public["towns"][0] and "www.example.gov" not in str(public)


def test_the_latest_website_by_its_time_not_its_text_nor_the_night_its_file_was_read():
    def check(at, website, source=SID):
        return {**obs("none", source=source, website=website), "at": at}
    state, _ = merge(observations=[check("2026-12-19T22:00:00-05:00", "https://a.example.gov"),     # 03:00Z the 20th
                                   check("2026-12-20T01:00:00Z", "https://b.example.gov", "town/agendas/x"),
                                   check("not a time", "https://c.example.gov", "town/agendas/y"),
                                   check("2026-12-25T00:00:00Z", "https://d.example.gov", "town/agendas/z")])
    assert state["towns"]["2507000"]["website"] == "https://a.example.gov"
    # A file read late, of an older check, doesn't replace it.
    state, _ = merge(state, [check("2026-12-15T03:00:00Z", "https://e.example.gov")], today=TODAY + timedelta(days=1))
    assert state["towns"]["2507000"]["website"] == "https://a.example.gov"
