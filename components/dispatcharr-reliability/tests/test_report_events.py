"""The report's Events: one-off broadcasts that were watched, judged as watched, from the week's series."""

import json

import pytest

from dispatcharr_reliability.app import main

W = "channel:dispatcharr_watched:bool"
H = "channel:dispatcharr_healthy:bool"
B = "channel:dispatcharr_buffering:bool"
INFO = "dispatcharr_reliability_channel_info"
LIVE = "dispatcharr_reliability_live_program"
PROVIDERS = "dispatcharr_reliability_channel_providers"
OTHERS = "dispatcharr_reliability_channel_other_sources"
EVENTS = "dispatcharr_reliability_events_total"


def report(prom_url, capsys):
    environ = {"DISPATCHARR_API_KEY": "key", "WEBHOOK_SECRET": "s", "PROMETHEUS_URL": prom_url, "TZ": "UTC"}
    assert main(["report", "--format", "data", "--week-ending", "2026-11-30"], environ) == 0
    return json.loads(capsys.readouterr().out)["events"]


def info(uuid, name, event, group="Sports"):
    return {
        "channel_uuid": uuid,
        "channel_number": "1",
        "channel_name": name,
        "channel_group": group,
        "event": "1" if event else "0",
    }


@pytest.fixture
def week(rd):
    fight, game, soccer = rd.at(5, 21), rd.at(3, 20), rd.at(6, 12)
    ppv = rd.channel("u4", "PPV 01: Big Fight", "prov-b")
    team_a, team_b = rd.channel("u10", "NFL Team A", "prov-a"), rd.channel("u11", "NFL Team B", "prov-a")
    team_b_backup = rd.channel("u11", "NFL Team B", "prov-b")
    news, golf = rd.channel("u12", "News", "prov-a"), rd.channel("u13", "Golf", "prov-a")
    soccer_a, hockey = rd.channel("u14", "Soccer A", "prov-a"), rd.channel("u15", "Hockey", "prov-b")
    seen = rd.END - 3600
    return {
        INFO: [
            (info("u4", "PPV 01: Big Fight", True, "PPV"), {fight + 60: 1}),
            (info("u10", "NFL Team A", False), {seen: 1}),
            (info("u11", "NFL Team B", False), {seen: 1}),
            (info("u12", "News", False, "News"), {seen: 1}),
            (info("u13", "Golf", False), {seen: 1}),
            (info("u14", "Soccer A", False), {seen: 1}),
            (info("u15", "Hockey", False), {seen: 1}),
        ],
        PROVIDERS: [
            ({"channel_uuid": u}, {seen: n})
            for u, n in (("u4", 1), ("u10", 2), ("u11", 2), ("u12", 1), ("u13", 1), ("u14", 2), ("u15", 2))
        ],
        OTHERS: [({"channel_uuid": u}, {seen: 0}) for u in ("u4", "u10", "u11", "u12", "u13", "u14", "u15")],
        LIVE: [
            ({"channel_uuid": "u10", "title": "Thursday Night Football"}, rd.run(game - 1800, 240)),
            ({"channel_uuid": "u11", "title": "NFL: Thursday Night Football"}, rd.run(game - 1800, 240)),
            ({"channel_uuid": "u13", "title": "Live Golf"}, rd.run(rd.at(4, 15), 120)),
            ({"channel_uuid": "u14", "title": "Arsenal v Spurs"}, rd.run(soccer, 120)),
            ({"channel_uuid": "u15", "title": "Ice Hockey Night"}, rd.run(soccer, 120)),
        ],
        W: [
            (ppv, rd.run(fight, 90)),
            # The viewer watched Team A for 40 minutes, then switched to Team B; Team B failed over to prov-b.
            (team_a, rd.run(game, 40)),
            (team_b, rd.run(game + 41 * 60, 100)),
            (team_b_backup, rd.run(game + 141 * 60, 39)),
            (news, rd.run(rd.at(2, 8), 60)),  # no live program: ordinary viewing, not an Event
            (golf, rd.run(rd.at(4, 15), 10)),  # too short to be an Event
            (soccer_a, rd.run(soccer, 110)),
            (hockey, rd.run(soccer + 600, 60)),
        ],
        H: [
            (ppv, rd.run(fight, 85)),
            (team_a, rd.run(game, 36)),
            (team_b, rd.run(game + 41 * 60, 100)),
            (team_b_backup, rd.run(game + 141 * 60, 39)),
            (soccer_a, rd.run(soccer, 110)),
            (hockey, rd.run(soccer + 600, 60)),
        ],
        B: [(ppv, rd.run(fight + 3000, 5)), (team_a, rd.run(game + 36 * 60, 4))],
        EVENTS: [
            (
                {
                    "event": "channel_failover",
                    "provider": "prov-b",
                    "channel_uuid": "u4",
                    "channel_name": "PPV 01",
                    "reason": "buffering_timeout",
                    "guide_source": "",
                },
                rd.counter(fight + 3300, [(fight + 3300, 1)]),
            ),
            (
                {
                    "event": "channel_failover",
                    "provider": "prov-a",
                    "channel_uuid": "u11",
                    "channel_name": "NFL Team B",
                    "reason": "buffering_timeout",
                    "guide_source": "",
                },
                rd.counter(game + 141 * 60, [(game + 141 * 60, 1)]),
            ),
        ],
    }


def titles(events):
    return [e["title"] for e in events]


def test_watched_event_channels_and_live_programs_are_events_and_other_viewing_is_not(fake_prometheus, week, capsys):
    events = report(fake_prometheus(week).url, capsys)
    assert titles(events) == ["Thursday Night Football", "PPV 01: Big Fight", "Arsenal v Spurs", "Ice Hockey Night"]


def test_an_event_channel_is_judged_on_its_minutes_failovers_and_single_provider(fake_prometheus, week, capsys):
    fight = report(fake_prometheus(week).url, capsys)[1]
    assert (fight["watched_minutes"], fight["buffering_minutes"]) == (90, 5)
    assert fight["healthy_share"] == pytest.approx(85 / 90, abs=1e-4)
    assert (fight["failovers"], fight["manual_switches"]) == (1, 0)
    assert fight["providers"] == ["prov-b"]
    assert fight["single_provider"] is True
    assert (fight["start"], fight["end"]) == ("2026-11-28T21:00", "2026-11-28T22:30")


def test_an_event_on_two_channels_is_one_line_judged_as_watched_with_a_manual_switch(fake_prometheus, week, capsys):
    game = report(fake_prometheus(week).url, capsys)[0]
    assert [c["name"] for c in game["channels"]] == ["NFL Team A", "NFL Team B"]
    assert (game["watched_minutes"], game["buffering_minutes"]) == (179, 4)
    assert game["healthy_share"] == pytest.approx(175 / 179, abs=1e-4)
    assert (game["failovers"], game["manual_switches"]) == (1, 1)
    assert game["providers"] == ["prov-a", "prov-b"]
    assert game["single_provider"] is False
    by_channel = {c["name"]: c for c in game["channels"]}
    assert (by_channel["NFL Team A"]["watched_minutes"], by_channel["NFL Team A"]["buffering_minutes"]) == (40, 4)
    assert by_channel["NFL Team B"]["failovers"] == 1


def test_overlapping_broadcasts_with_different_titles_stay_separate_events(fake_prometheus, week, capsys):
    events = report(fake_prometheus(week).url, capsys)
    soccer, hockey = events[2], events[3]
    assert [c["name"] for c in soccer["channels"]] == ["Soccer A"]
    assert [c["name"] for c in hockey["channels"]] == ["Hockey"]
    assert soccer["manual_switches"] == hockey["manual_switches"] == 0
