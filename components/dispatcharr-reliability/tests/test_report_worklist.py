"""The report's Guide section, worklist and quiet-week flag."""

import json

import pytest

from dispatcharr_reliability.app import main

W = "channel:dispatcharr_watched:bool"
H = "channel:dispatcharr_healthy:bool"
B = "channel:dispatcharr_buffering:bool"
OB = "channel:dispatcharr_on_backup:bool"
HOB = "channel:dispatcharr_healthy_on_backup:bool"
ON = "channel:dispatcharr_on_next:bool"
HON = "channel:dispatcharr_healthy_on_next:bool"
P = "dispatcharr_reliability_"


def report(prom_url, capsys, **env):
    environ = {"DISPATCHARR_API_KEY": "key", "WEBHOOK_SECRET": "s", "PROMETHEUS_URL": prom_url, "TZ": "UTC"}
    environ.update(env)
    assert main(["report", "--format", "data", "--week-ending", "2026-11-30"], environ) == 0
    return json.loads(capsys.readouterr().out)


def info(uuid, name, event=False):
    return {
        "channel_uuid": uuid,
        "channel_number": "1",
        "channel_name": name,
        "channel_group": "G",
        "event": "1" if event else "0",
    }


@pytest.fixture
def quiet(rd):
    """A week where everything worked: full coverage, one healthy Provider, guides fine."""
    seen = rd.END - 60
    full = rd.run(rd.START + rd.MIN, rd.WEEK)
    return {
        "dispatcharr:reliability_coverage:bool": [({}, full)],
        "dispatcharr:uptime:bool": [({}, full)],
        "provider:dispatcharr_streams:count": [({"provider": "prov-a"}, {seen: 10})],
        "provider:dispatcharr_expiry_timestamp_seconds:min": [({"provider": "prov-a"}, {seen: rd.END + 300 * 86400})],
        P + "channel_info": [(info("u1", "One"), {seen: 1})],
        P + "channel_sources": [({"channel_uuid": "u1"}, {seen: 2})],
        P + "channel_providers": [({"channel_uuid": "u1"}, {seen: 2})],
        P + "channel_other_sources": [({"channel_uuid": "u1"}, {seen: 0})],
        P + "channel_guide_assigned": [({"channel_uuid": "u1"}, {seen: 1})],
        P + "channel_guide_reach_hours": [({"channel_uuid": "u1", "guide_source": "prov-a"}, {seen: 96})],
        "guide_source:dispatcharr_refresh_error:bool": [
            ({"guide_source": "prov-a", "status": "error"}, rd.run(rd.START + rd.MIN, rd.WEEK, 0))
        ],
        P + "guide_source_status": [
            ({"guide_source": "prov-a", "status": "success"}, {seen: 1}),
            ({"guide_source": "prov-a", "status": "error"}, {seen: 0}),
        ],
        P + "guide_source_updated_timestamp_seconds": [
            ({"guide_source": "prov-a"}, {t: t - 3600 for t in range(rd.START + 300, rd.END + 1, 300)})
        ],
        W: [(rd.channel("u1", "One", "prov-a"), rd.run(rd.at(1, 20), 180))],
        H: [(rd.channel("u1", "One", "prov-a"), rd.run(rd.at(1, 20), 180))],
    }


def test_a_week_where_everything_worked_is_quiet_with_an_empty_worklist(fake_prometheus, quiet, capsys):
    data = report(fake_prometheus(quiet).url, capsys)
    assert data["quiet"] is True
    assert data["worklist"] == {"items": [], "more": {}}


def test_guide_section_reports_status_error_time_staleness_and_coverage(fake_prometheus, quiet, rd, capsys):
    seen = rd.END - 60
    quiet["guide_source:dispatcharr_refresh_error:bool"].append(
        (
            {"guide_source": "free", "status": "error"},
            {**rd.run(rd.START + rd.MIN, rd.WEEK, 0), **rd.run(rd.at(2, 0), 30 * 60)},
        )
    )
    quiet[P + "guide_source_status"] += [({"guide_source": "free", "status": "error"}, {seen: 1})]
    quiet[P + "guide_source_updated_timestamp_seconds"].append(
        ({"guide_source": "free"}, {t: rd.at(2, 0) for t in range(rd.at(2, 0), rd.END + 1, 300)})
    )
    quiet[P + "channel_info"].append((info("u2", "Two"), {seen: 1}))
    quiet[P + "channel_guide_assigned"].append(({"channel_uuid": "u2"}, {seen: 1}))
    quiet[P + "channel_guide_reach_hours"].append(({"channel_uuid": "u2", "guide_source": "free"}, {seen: 0}))
    data = report(fake_prometheus(quiet).url, capsys)
    guides = {g["name"]: g for g in data["guide_sources"]}
    assert guides["free"]["status"] == "error"
    assert guides["free"]["error_minutes"] == 30 * 60
    assert guides["free"]["max_staleness_hours"] == pytest.approx((rd.END - rd.at(2, 0)) / 3600, abs=0.1)
    assert (guides["free"]["channels"], guides["free"]["covered"]) == (1, 0)
    assert (guides["prov-a"]["status"], guides["prov-a"]["max_staleness_hours"]) == ("success", 1.0)
    assert (guides["prov-a"]["channels"], guides["prov-a"]["covered"]) == (1, 1)
    # A Provider's scorecard points to its own Guide Source, by name.
    assert data["providers"][0]["guide"] == {"status": "success", "error_minutes": 0, "coverage": 1.0}
    assert data["quiet"] is False


REACH = "guide_source:dispatcharr_guide_reach_hours:median"


def reach(rd, week, before=96.0):
    """The typical-reach rule every 5 minutes: `before` over the 4 weeks before, then `week` ({ts: value} overrides)."""
    span = 4 * 7 * 86400
    points = rd.run(rd.START - span + 300, 5 * rd.WEEK, before, step=300)
    points.update({t: 96.0 for t in points if t > rd.START})
    points.update(week)
    return points


def test_guide_section_shows_each_sources_lowest_typical_reach_against_its_norm(fake_prometheus, quiet, rd, capsys):
    quiet[REACH] = [({"guide_source": "prov-a"}, reach(rd, rd.run(rd.at(3, 0), 24 * 60, 30.0, step=300), before=90))]
    data = report(fake_prometheus(quiet).url, capsys)
    guides = {g["name"]: g for g in data["guide_sources"]}
    assert guides["prov-a"]["reach_hours"] == 30
    assert guides["prov-a"]["reach_norm_hours"] == 90


def test_a_source_publishing_a_day_or_more_less_far_ahead_than_its_norm_goes_on_the_worklist(
    fake_prometheus, quiet, rd, capsys
):
    quiet[REACH] = [
        ({"guide_source": "prov-a"}, reach(rd, rd.run(rd.at(3, 0), 6 * 60, 72.0, step=300))),
        ({"guide_source": "free"}, reach(rd, rd.run(rd.at(3, 0), 6 * 60, 73.0, step=300))),
    ]
    quiet[P + "channel_guide_reach_hours"].append(({"channel_uuid": "u2", "guide_source": "free"}, {rd.END - 60: 96}))
    data = report(fake_prometheus(quiet).url, capsys)
    assert ("guide_reach", "prov-a") in items(data)
    assert ("guide_reach", "free") not in items(data)  # 23 h below its Norm: not yet a day
    item = next(i for i in data["worklist"]["items"] if i["rule"] == "guide_reach")
    assert item["impact"] == 180  # the minutes watched on its Channels
    assert (
        item["text"]
        == "Check Guide Source prov-a: its guide reached only 72 h ahead this week, against a Norm of 96 h."
    )
    assert data["quiet"] is False


def test_a_source_without_a_typical_reach_has_none_and_no_worklist_action(fake_prometheus, quiet, capsys):
    data = report(fake_prometheus(quiet).url, capsys)
    guide = data["guide_sources"][0]
    assert (guide["reach_hours"], guide["reach_norm_hours"]) == (None, None)
    assert data["quiet"] is True


def items(data):
    return [(i["rule"], i["subject"]) for i in data["worklist"]["items"]]


def test_worklist_lists_expiry_capacity_unsourced_single_provider_and_guide_gaps(fake_prometheus, quiet, rd, capsys):
    seen = rd.END - 60
    quiet["provider:dispatcharr_expiry_timestamp_seconds:min"] = [({"provider": "prov-a"}, {seen: rd.END + 10 * 86400})]
    quiet["provider:dispatcharr_connection_usage:ratio"] = [({"provider": "prov-a"}, rd.run(rd.at(1, 20), 7, 1.0))]
    quiet[P + "channel_info"] += [
        (info("u3", "Empty"), {seen: 1}),
        (info("u4", "Solo"), {seen: 1}),
        (info("u5", "PPV 9", event=True), {seen: 1}),
    ]
    quiet[P + "channel_sources"] += [
        ({"channel_uuid": "u3"}, {seen: 0}),
        ({"channel_uuid": "u4"}, {seen: 1}),
        ({"channel_uuid": "u5"}, {seen: 0}),
    ]
    quiet[P + "channel_providers"] += [
        ({"channel_uuid": "u3"}, {seen: 0}),
        ({"channel_uuid": "u4"}, {seen: 1}),
        ({"channel_uuid": "u5"}, {seen: 0}),
    ]
    quiet[P + "channel_other_sources"] += [({"channel_uuid": u}, {seen: 0}) for u in ("u3", "u4", "u5")]
    quiet[P + "channel_guide_assigned"] += [({"channel_uuid": u}, {seen: 0}) for u in ("u3", "u4", "u5")]
    quiet[W].append((rd.channel("u4", "Solo", "prov-a"), rd.run(rd.at(3, 20), 45)))
    data = report(fake_prometheus(quiet).url, capsys)
    assert items(data) == [
        ("expiry", "prov-a"),  # impact: all 225 minutes prov-a carried
        ("unsourced", "Empty"),  # nothing can be watched on it: ranks as LOW_VIEWING_HOURS (2 h) of viewing
        ("single_provider", "Solo"),  # 45 watched minutes on one Provider
        ("no_guide", "Solo"),
        ("connection_limit", "prov-a"),  # 7 minutes at the limit
    ]
    # The event Channel PPV 9 has no Sources and no guide, and is exempt from both.
    assert data["worklist"]["more"] == {"no_guide": 1}
    assert data["quiet"] is False


def test_worklist_suggests_reordering_a_channel_that_played_its_backup_more_than_its_primary(
    fake_prometheus, quiet, rd, capsys
):
    two = rd.channel("u1", "One", "prov-b")
    base = rd.START - 14 * 86400
    quiet[W].append((two, rd.run(base, 300, step=300)))
    quiet[H].append((two, rd.run(base, 300, step=300)))
    quiet[OB] = [(two, rd.run(base, 300, step=300))]
    quiet[HOB] = [(two, rd.run(base, 300, step=300))]
    quiet[ON] = [(two, rd.run(base, 300, step=300))]
    quiet[HON] = [(two, rd.run(base, 300, step=300))]
    data = report(fake_prometheus(quiet).url, capsys)
    reorder = [i for i in data["worklist"]["items"] if i["rule"] == "reorder_sources"]
    assert [(i["subject"], i["impact"]) for i in reorder] == [("One", 75)]  # 300 minutes over 4 weeks, per week


def test_worklist_compares_the_primary_with_the_next_source_not_with_later_ones(fake_prometheus, quiet, rd, capsys):
    three = rd.channel("u1", "One", "prov-b")
    base = rd.START - 14 * 86400
    # Five hours on a backup, all of it on the third Source: the second Source never played.
    quiet[W].append((three, rd.run(base, 300, step=300)))
    quiet[H].append((three, rd.run(base, 300, step=300)))
    quiet[OB] = [(three, rd.run(base, 300, step=300))]
    quiet[HOB] = [(three, rd.run(base, 300, step=300))]
    data = report(fake_prometheus(quiet).url, capsys)
    assert ("reorder_sources", "One") not in items(data)


def test_a_guide_source_in_error_ranks_by_the_minutes_watched_on_its_channels(fake_prometheus, quiet, rd, capsys):
    quiet["guide_source:dispatcharr_refresh_error:bool"] = [
        ({"guide_source": "prov-a", "status": "error"}, rd.run(rd.START + rd.MIN, rd.WEEK))
    ]
    data = report(fake_prometheus(quiet).url, capsys)
    assert [(i["rule"], i["subject"], i["impact"]) for i in data["worklist"]["items"]] == [
        ("guide_error", "prov-a", 180)  # One, on prov-a's guide, was watched 180 minutes
    ]


def test_worklist_lists_an_event_below_its_healthy_threshold_with_the_source_that_failed(
    fake_prometheus, quiet, rd, capsys
):
    seen = rd.END - 60
    fight = rd.at(5, 21)
    ppv = rd.channel("u9", "PPV 01: Big Fight", "prov-b")
    quiet[P + "channel_info"].append((info("u9", "PPV 01: Big Fight", event=True), {fight: 1}))
    quiet[W].append((ppv, rd.run(fight, 60)))
    quiet[H].append((ppv, rd.run(fight, 48)))
    quiet[B] = [(ppv, rd.run(fight + 48 * 60, 12))]
    data = report(fake_prometheus(quiet).url, capsys)
    event_items = [i for i in data["worklist"]["items"] if i["rule"] == "event"]
    assert [(i["subject"], i["impact"]) for i in event_items] == [("PPV 01: Big Fight", 12)]
    assert "prov-b" in event_items[0]["text"]
    assert seen  # the event Channel is gone by the end of the week and still reported


def test_a_week_with_almost_no_data_is_one_no_data_line(fake_prometheus, quiet, rd, capsys):
    quiet["dispatcharr:reliability_coverage:bool"] = [({}, rd.run(rd.at(6, 20), 4 * 60))]  # 4 h of 168
    url = fake_prometheus(quiet).url
    data = report(url, capsys)
    assert data["empty"] is True
    environ = {"DISPATCHARR_API_KEY": "key", "WEBHOOK_SECRET": "s", "PROMETHEUS_URL": url, "TZ": "UTC"}
    assert main(["report", "--week-ending", "2026-11-30"], environ) == 0
    messages = json.loads(capsys.readouterr().out)
    assert len(messages) == 1 and len(messages[0]["embeds"]) == 1
    assert messages[0]["embeds"][0]["description"].startswith(
        "No reliability data for 23–29 Nov 2026: the figures cover only 2.4% of the week."
    )


def test_within_four_weeks_of_a_measurement_break_typical_reach_has_no_norm_and_no_worklist_action(
    fake_prometheus, quiet, rd, capsys
):
    quiet[REACH] = [({"guide_source": "prov-a"}, reach(rd, rd.run(rd.at(3, 0), 6 * 60, 30.0, step=300)))]
    data = report(fake_prometheus(quiet).url, capsys, MEASUREMENT_BREAKS="2026-11-16=Dispatcharr 0.35 stream analysis")
    guide = data["guide_sources"][0]
    assert (guide["reach_hours"], guide["reach_norm_hours"]) == (30, None)
    assert ("guide_reach", "prov-a") not in items(data)
