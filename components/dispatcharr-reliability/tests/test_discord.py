"""The report as Discord webhook messages: content, the quiet and partial weeks, Discord's size limits, and sending.

Through `python -m dispatcharr_reliability report`, which prints the messages as JSON (or sends them with --send),
from the series a stand-in Prometheus holds for the week.
"""

import json

import pytest

from dispatcharr_reliability.app import main

W = "channel:dispatcharr_watched:bool"
H = "channel:dispatcharr_healthy:bool"
B = "channel:dispatcharr_buffering:bool"
S = "channel:dispatcharr_slow:bool"
P = "dispatcharr_reliability_"
EVENTS = "dispatcharr:events:increase1m"


def messages(prom_url, capsys, **env):
    environ = {"DISPATCHARR_API_KEY": "key", "WEBHOOK_SECRET": "s", "PROMETHEUS_URL": prom_url, "TZ": "UTC"}
    environ.update(env)
    assert main(["report", "--week-ending", "2026-11-30"], environ) == 0
    return json.loads(capsys.readouterr().out)


def all_text(sent):
    return "\n".join(f"{e.get('title', '')}\n{e.get('description', '')}" for m in sent for e in m["embeds"])


def info(uuid, name, event=False):
    return {
        "channel_uuid": uuid,
        "channel_number": "1",
        "channel_name": name,
        "channel_group": "G",
        "event": "1" if event else "0",
    }


def event_labels(event, reason):
    return {
        "event": event,
        "provider": "prov-a",
        "channel_uuid": "u1",
        "channel_name": "Sports One",
        "reason": reason,
        "guide_source": "",
    }


@pytest.fixture
def week(rd):
    """A week with something in every section: two Providers, an Event, a Guide Source in error, a worklist."""
    seen = rd.END - 60
    full = rd.run(rd.START + rd.MIN, rd.WEEK)
    base = rd.START - 7 * 24 * 3600  # inside the 4 weeks before the reported week
    game, fight = rd.at(1, 20), rd.at(3, 20)  # Tuesday 20:00, Thursday 20:00
    a, b = rd.channel("u1", "Sports One", "prov-a"), rd.channel("u2", "Sports Two", "prov-b")
    ppv = rd.channel("u4", "PPV 01: Big Fight", "prov-a")
    return {
        "dispatcharr:reliability_coverage:bool": [({}, {**full, **rd.run(rd.at(4, 2), 120, 0)})],
        "dispatcharr:uptime:bool": [({}, {**full, **rd.run(rd.at(5, 3), 10, 0)})],
        "dispatcharr:memory_usage:ratio": [({}, {**rd.run(rd.START + rd.MIN, rd.WEEK, 0.4), rd.at(1, 21): 0.82})],
        "dispatcharr:start_time:seconds": [
            ({}, {**rd.run(rd.START, 3 * 1440, 1000.0), **rd.run(rd.at(3, 0), 4 * 1440, 2000.0)})
        ],
        # prov-a: 120 minutes this week, 104 healthy, 6 buffering, 10 slow; 600 in the 4 weeks before, 570 healthy,
        # 60 buffering, 30 slow. The PPV Event, 60 minutes of it, plays on prov-a too.
        W: [
            (a, {**rd.run(base, 600, step=300), **rd.run(game, 120)}),
            (b, rd.run(rd.at(2, 19), 60)),
            (ppv, rd.run(fight, 60)),
        ],
        H: [
            (a, {**rd.run(base, 570, step=300), **rd.run(game, 104)}),
            (b, rd.run(rd.at(2, 19), 60)),
            (ppv, rd.run(fight, 48)),
        ],
        B: [(a, {**rd.run(base, 60, step=300), **rd.run(game + 40 * 60, 6)}), (ppv, rd.run(fight + 48 * 60, 12))],
        S: [(a, {**rd.run(base, 30, step=300), **rd.run(game + 40 * 60, 10)})],
        EVENTS: [
            (
                event_labels("channel_failover", "buffering_timeout"),
                rd.increments([(game + 46 * 60, 1), (game + 70 * 60, 1)]),
            ),
            (event_labels("channel_error", "connection_failed"), rd.increments([(game, 1)])),
        ],
        "provider:dispatcharr_connection_usage:ratio": [
            ({"provider": "prov-a"}, {**rd.run(game, 120, 0.5), **rd.run(game + 10 * 60, 3, 1.0)})
        ],
        "provider:dispatcharr_streams:count": [
            ({"provider": "prov-a"}, {rd.START - 60: 100, seen: 90}),
            ({"provider": "prov-b"}, {rd.START - 60: 50, seen: 50}),
        ],
        "provider:dispatcharr_expiry_timestamp_seconds:min": [({"provider": "prov-a"}, {seen: rd.END + 10 * 86400})],
        P + "channel_info": [
            (info("u1", "Sports One"), {seen: 1}),
            (info("u2", "Sports Two"), {seen: 1}),
            (info("u4", "PPV 01: Big Fight", event=True), {fight: 1}),
        ],
        P + "channel_sources": [({"channel_uuid": u}, {seen: 2}) for u in ("u1", "u2")],
        P + "channel_providers": [({"channel_uuid": u}, {seen: 2}) for u in ("u1", "u2")],
        P + "channel_other_sources": [({"channel_uuid": u}, {seen: 0}) for u in ("u1", "u2")],
        P + "channel_guide_assigned": [({"channel_uuid": u}, {seen: 1}) for u in ("u1", "u2")],
        P + "channel_guide_reach_hours": [
            ({"channel_uuid": "u1", "guide_source": "prov-a"}, {seen: 96}),
            ({"channel_uuid": "u2", "guide_source": "free"}, {seen: 0}),
        ],
        # Guide Source "free" was in error for the last 30 hours of the week, its last update 72 hours before the end.
        "guide_source:dispatcharr_refresh_error:bool": [
            ({"guide_source": "prov-a", "status": "error"}, rd.run(rd.START + rd.MIN, rd.WEEK, 0)),
            (
                {"guide_source": "free", "status": "error"},
                {**rd.run(rd.START + rd.MIN, rd.WEEK, 0), **rd.run(rd.END - 30 * 3600 + 60, 30 * 60)},
            ),
        ],
        P + "guide_source_status": [
            ({"guide_source": "prov-a", "status": "success"}, {seen: 1}),
            ({"guide_source": "free", "status": "error"}, {seen: 1}),
        ],
        P + "guide_source_updated_timestamp_seconds": [
            ({"guide_source": "prov-a"}, {t: t - 3600 for t in range(rd.START + 300, rd.END + 1, 300)}),
            ({"guide_source": "free"}, {t: rd.END - 72 * 3600 for t in range(rd.END - 72 * 3600, rd.END + 1, 300)}),
        ],
    }


def test_sections_appear_in_order_with_headline_figures(fake_prometheus, week, capsys):
    sent = messages(fake_prometheus(week).url, capsys)
    titles = [e["title"] for m in sent for e in m["embeds"]]
    assert titles == ["Live TV reliability, 23–29 Nov 2026", "Providers", "Events", "Guide Sources", "Worklist"]
    text = all_text(sent)
    assert "Data covers 98.8% of the week" in text
    assert "Dispatcharr 99.9% available, 1 restart, peak memory 82%" in text


def test_provider_lines_carry_the_scorecard_against_its_norm_and_mark_too_little_viewing(fake_prometheus, week, capsys):
    text = all_text(messages(fake_prometheus(week).url, capsys))
    # prov-a with the PPV Event: 3 watched hours, 152 of 180 minutes healthy (84%), 28 unhealthy: 9.3 per hour.
    assert "**prov-a**: 3.0 h watched, 84% healthy (Norm 95%), 9.3 unhealthy min per hour" in text
    assert "buffering 18 min, 6.0/h (Norm 6.0/h)" in text
    assert "slow 10 min, 3.3/h (Norm 3.0/h)" in text
    assert "2 failovers away, 0.7/h (Norm 0.0/h)" in text
    assert "1 connect failure, 0.3/h (Norm 0.0/h)" in text
    assert "3 min at the connection limit" in text and "90 streams (-10)" in text and "expires in 10 days" in text
    assert "**prov-b**: 1.0 h watched, 100% healthy" in text and "too little viewing to judge" in text
    # Rates are left out where there is too little viewing to judge them.
    assert "buffering 0 min, slow 0 min, 0 failovers away, 0 connect failures, 50 streams" in text


def test_event_guide_and_worklist_lines(fake_prometheus, week, capsys):
    text = all_text(messages(fake_prometheus(week).url, capsys))
    assert "**PPV 01: Big Fight**, Thu 26 Nov 20:00–21:00: 60 min, 80% healthy, 12 min buffering, prov-a" in text
    assert "**free**: error, 30 h in error, up to 72 h stale, guide data for 0 of 1 Channels\n" in text
    assert "1. Renew prov-a: it expires in 10 days." in text


def test_a_guide_sources_typical_reach_shows_its_lowest_against_its_norm(fake_prometheus, week, rd, capsys):
    points = {t: 96.0 for t in range(rd.START - 4 * 7 * 86400 + 300, rd.END + 1, 300)}
    points.update({t: 30.0 for t in range(rd.at(3, 0), rd.at(4, 0), 300)})
    week["guide_source:dispatcharr_guide_reach_hours:median"] = [({"guide_source": "prov-a"}, points)]
    text = all_text(messages(fake_prometheus(week).url, capsys, WORKLIST_MAX="10"))
    assert "guide data for 1 of 1 Channels, reach 30 h at its lowest (Norm 96 h)" in text
    assert "Check Guide Source prov-a: its guide reached only 30 h ahead this week, against a Norm of 96 h." in text


def test_items_past_the_worklist_limit_are_counted_by_kind(fake_prometheus, week, capsys):
    text = all_text(messages(fake_prometheus(week).url, capsys, WORKLIST_MAX="1"))
    assert "1. Renew prov-a: it expires in 10 days." in text
    assert "\n2. " not in text
    assert (
        "Also: 1 Provider at its connection limit, 1 Event below its healthy threshold, 1 Guide Source in error, "
        "1 Channel without guide data"
    ) in text


def test_partial_coverage_is_flagged_before_anything_else_and_on_every_section(fake_prometheus, week, rd, capsys):
    week["dispatcharr:reliability_coverage:bool"] = [
        ({}, {**rd.run(rd.START + rd.MIN, rd.WEEK), **rd.run(rd.at(4, 0), 24 * 60, 0)})
    ]
    sent = messages(fake_prometheus(week).url, capsys)
    embeds = [e for m in sent for e in m["embeds"]]
    assert embeds[0]["description"].startswith("⚠️ Partial data: the figures cover only 85.7% of the week.")
    assert [e["title"] for e in embeds[1:]] == [
        "Providers (partial data)",
        "Events (partial data)",
        "Guide Sources (partial data)",
        "Worklist (partial data)",
    ]


def test_a_quiet_week_is_one_all_clear_line(fake_prometheus, rd, capsys):
    seen = rd.END - 60
    full = rd.run(rd.START + rd.MIN, rd.WEEK)
    one = rd.channel("u1", "One", "prov-a")
    quiet = {
        "dispatcharr:reliability_coverage:bool": [({}, full)],
        "dispatcharr:uptime:bool": [({}, full)],
        "provider:dispatcharr_streams:count": [({"provider": "prov-a"}, {seen: 10})],
        W: [(one, rd.run(rd.at(1, 20), 120))],
        H: [(one, rd.run(rd.at(1, 20), 120))],
    }
    sent = messages(fake_prometheus(quiet).url, capsys)
    assert len(sent) == 1 and len(sent[0]["embeds"]) == 1
    assert sent[0]["embeds"][0]["description"].startswith("All clear: 2.0 h watched, 100% healthy.")


def test_the_grafana_link_spans_the_reported_week(fake_prometheus, week, capsys):
    sent = messages(fake_prometheus(week).url, capsys, GRAFANA_URL="https://grafana.example.com/d/dispatcharr")
    head = sent[0]["embeds"][0]
    assert head["url"] == "https://grafana.example.com/d/dispatcharr?from=1795392000000&to=1795996800000"


def test_every_message_stays_inside_discords_limits(fake_prometheus, rd, capsys):
    seen = rd.END - 60
    full = rd.run(rd.START + rd.MIN, rd.WEEK)
    providers = [f"provider-with-a-rather-long-name-{i:02d}" for i in range(40)]
    events = [(f"u{i}", f"An Event Channel With A Rather Long Name Number {i}") for i in range(30)]
    many = {
        "dispatcharr:reliability_coverage:bool": [({}, full)],
        "dispatcharr:uptime:bool": [({}, full)],
        "provider:dispatcharr_streams:count": [({"provider": n}, {seen: 10}) for n in providers],
        "provider:dispatcharr_refresh_error:bool": [({"provider": n}, rd.run(rd.at(2, 3), 60)) for n in providers],
        P + "guide_source_status": [({"guide_source": n, "status": "success"}, {seen: 1}) for n in providers],
        P + "channel_info": [
            (info(u, name, event=True), {rd.at(1 + i // 10, i % 10 * 2): 1}) for i, (u, name) in enumerate(events)
        ],
        W: [
            (rd.channel(u, name, providers[0]), rd.run(rd.at(1 + i // 10, i % 10 * 2), 60))
            for i, (u, name) in enumerate(events)
        ],
    }
    sent = messages(fake_prometheus(many).url, capsys)
    assert len(sent) > 1
    for m in sent:
        assert len(m["embeds"]) <= 10
        assert sum(len(e.get("title", "")) + len(e.get("description", "")) for e in m["embeds"]) <= 6000
        assert all(len(e.get("description", "")) <= 4096 for e in m["embeds"])
    assert "… and 15 more Events" in all_text(sent)


def test_send_posts_every_message_to_the_webhook_and_fails_when_discord_refuses(
    http_server, fake_prometheus, tmp_path, capsys
):
    received = []

    def discord(method, path, headers, body):
        received.append(json.loads(body))
        return 204, b""

    hook = http_server(discord)
    url_file = tmp_path / "discord_webhook"
    url_file.write_text(hook.url + "/api/webhooks/1/token\n")
    environ = {
        "DISPATCHARR_API_KEY": "key",
        "WEBHOOK_SECRET": "s",
        "PROMETHEUS_URL": fake_prometheus({}).url,
        "TZ": "UTC",
        "DISCORD_WEBHOOK_FILE": str(url_file),
    }
    assert main(["report", "--send", "--week-ending", "2026-11-30"], environ) == 0
    assert received and received[0]["embeds"][0]["title"] == "Live TV reliability, 23–29 Nov 2026"

    refusing = http_server(lambda *a: (500, b""))
    url_file.write_text(refusing.url + "/api/webhooks/1/token")
    assert main(["report", "--send", "--week-ending", "2026-11-30"], environ) == 1


def buffering(rd, speed, repeat, steps):
    labels = event_labels("channel_buffering", "") | {"speed": speed, "repeat": repeat}
    return (labels, rd.increments(steps))


def test_provider_lines_show_repeat_buffering_speed_at_trip_and_buffering_before_failover(
    fake_prometheus, week, rd, capsys
):
    game, base = rd.at(1, 20), rd.START - 7 * 24 * 3600
    week[EVENTS] += [
        buffering(rd, "stalled", "0", [(game + 5 * 60, 1)]),
        buffering(rd, "slow", "1", [(game + 9 * 60, 2)]),
        buffering(rd, "marginal", "0", [(game + 30 * 60, 1)]),
        buffering(rd, "stalled", "0", [(base, 1)]),
        buffering(rd, "marginal", "0", [(base + 600, 9)]),
    ]
    week["dispatcharr:failover_buffering_seconds:increase1m"] = [
        ({"provider": "prov-a", "channel_uuid": "u1", "channel_name": "Sports One"}, {game + 46 * 60: 42.0})
    ]
    text = all_text(messages(fake_prometheus(week).url, capsys))
    assert "repeat buffering 2, 0.7/h (Norm 0.0/h)" in text
    assert "at trip 1 stalled, 2 slow, 1 marginal, stalled 25% (Norm 10%)" in text
    assert "42 s buffering before failover, 14 s/h (Norm 0 s/h)" in text


def test_within_four_weeks_of_a_measurement_break_the_headline_says_why_and_comparisons_say_no_norm(
    fake_prometheus, week, capsys
):
    sent = messages(fake_prometheus(week).url, capsys, MEASUREMENT_BREAKS="2026-11-09=Dispatcharr 0.35 stream analysis")
    text = all_text(sent)
    assert (
        "No Norms until the report of 14 Dec: figures are measured differently from 9 Nov "
        "(Dispatcharr 0.35 stream analysis)." in text
    )
    assert "84% healthy (no Norm)" in text
    assert "buffering 18 min, 6.0/h (no Norm)" in text
    assert "Norm 95%" not in text and "(Norm " not in text


def test_a_week_in_which_dispatcharrs_version_changed_says_so_in_the_headline(fake_prometheus, week, rd, capsys):
    week["dispatcharr_info"] = [
        ({"version": "0.34.1"}, {t: 1 for t in range(rd.START, rd.at(3, 0), 3600)}),
        ({"version": "0.35.1"}, {t: 1 for t in range(rd.at(3, 0), rd.END + 1, 3600)}),
    ]
    text = all_text(messages(fake_prometheus(week).url, capsys))
    assert "Dispatcharr changed version this week: 0.34.1 → 0.35.1." in text


def test_a_new_figure_at_zero_this_week_still_shows_against_a_norm_above_zero(fake_prometheus, week, rd, capsys):
    base = rd.START - 7 * 24 * 3600
    week[EVENTS] += [buffering(rd, "stalled", "1", [(base, 3)]), buffering(rd, "slow", "0", [(base + 600, 3)])]
    week["dispatcharr:failover_buffering_seconds:increase1m"] = [
        ({"provider": "prov-a", "channel_uuid": "u1", "channel_name": "Sports One"}, {base + 1200: 60.0})
    ]
    text = all_text(messages(fake_prometheus(week).url, capsys))
    assert "repeat buffering 0, 0.0/h (Norm 0.3/h)" in text
    assert "at trip none, stalled n/a (Norm 50%)" in text
    assert "0 s buffering before failover, 0 s/h (Norm 6 s/h)" in text
