"""The report's headline and Provider scorecard, from the series Prometheus holds for the week.

Through `python -m dispatcharr_reliability report --format data`, which prints the report as JSON.
"""

import json

import pytest

from dispatcharr_reliability.app import main

W = "channel:dispatcharr_watched:bool"
H = "channel:dispatcharr_healthy:bool"
B = "channel:dispatcharr_buffering:bool"
S = "channel:dispatcharr_slow:bool"
OB = "channel:dispatcharr_on_backup:bool"
HOB = "channel:dispatcharr_healthy_on_backup:bool"


def report(prom_url, capsys, **env):
    environ = {"DISPATCHARR_API_KEY": "key", "WEBHOOK_SECRET": "s", "PROMETHEUS_URL": prom_url, "TZ": "UTC"}
    environ.update(env)
    assert main(["report", "--format", "data", "--week-ending", "2026-11-30"], environ) == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def week(rd):
    a = rd.channel("u1", "Sports One", "prov-a")
    b = rd.channel("u2", "Sports Two", "prov-b")
    game = rd.at(1, 20)
    base = rd.START - 7 * 24 * 3600  # inside the 4 weeks before the reported week
    return {
        # prov-a carried 120 minutes, 104 of them healthy, 6 buffering and 10 slow; its Norm was 95%.
        W: [(a, {**rd.run(base, 600, step=300), **rd.run(game, 120)}), (b, rd.run(rd.at(2, 19), 60))],
        H: [(a, {**rd.run(base, 570, step=300), **rd.run(game, 104)}), (b, rd.run(rd.at(2, 19), 60))],
        # In the 4 weeks before, prov-a buffered 60 and ran slow 30 of its 600 watched minutes.
        B: [(a, {**rd.run(base, 60, step=300), **rd.run(game + 40 * 60, 6)})],
        S: [(a, {**rd.run(base, 30, step=300), **rd.run(game + 40 * 60, 10)})],
        OB: [],
        HOB: [],
        "dispatcharr:events:increase1m": [
            (
                {
                    "event": "channel_failover",
                    "provider": "prov-a",
                    "channel_uuid": "u1",
                    "channel_name": "Sports One",
                    "reason": "buffering_timeout",
                    "guide_source": "",
                },
                rd.increments([(game + 46 * 60, 1), (game + 70 * 60, 1)]),
            ),
            (
                {
                    "event": "channel_error",
                    "provider": "prov-a",
                    "channel_uuid": "u1",
                    "channel_name": "Sports One",
                    "reason": "connection_failed",
                    "guide_source": "",
                },
                rd.increments([(rd.START - 3600, 4), (game, 1)]),
            ),
        ],
        "provider:dispatcharr_connection_usage:ratio": [
            ({"provider": "prov-a"}, {**rd.run(game, 120, 0.5), **rd.run(game + 10 * 60, 3, 1.0)}),
        ],
        "provider:dispatcharr_refresh_error:bool": [
            ({"provider": "prov-a", "status": "error"}, rd.run(rd.START + rd.MIN, rd.WEEK, 0)),
            (
                {"provider": "prov-b", "status": "error"},
                {**rd.run(rd.START + rd.MIN, rd.WEEK, 0), **rd.run(rd.at(3, 4), 30)},
            ),
        ],
        "provider:dispatcharr_streams:count": [
            ({"provider": "prov-a"}, {rd.START - 60: 100, rd.END - 60: 90}),
            ({"provider": "prov-b"}, {rd.START - 60: 50, rd.END - 60: 50}),
        ],
        "provider:dispatcharr_expiry_timestamp_seconds:min": [
            ({"provider": "prov-a"}, {rd.END - 60: rd.END + 10 * 86400}),
        ],
        "dispatcharr:reliability_coverage:bool": [
            ({}, {**rd.run(rd.START + rd.MIN, rd.WEEK), **rd.run(rd.at(4, 2), 120, 0)})
        ],
        "dispatcharr:uptime:bool": [({}, {**rd.run(rd.START + rd.MIN, rd.WEEK), **rd.run(rd.at(5, 3), 10, 0)})],
        "dispatcharr:memory_usage:ratio": [({}, {**rd.run(rd.START + rd.MIN, rd.WEEK, 0.4), rd.at(1, 21): 0.82})],
        "dispatcharr:start_time:seconds": [
            ({}, {**rd.run(rd.START, 3 * 1440, 1000.0), **rd.run(rd.at(3, 0), 4 * 1440, 2000.0)})
        ],
    }


def by_name(rows):
    return {row["name"]: row for row in rows}


def test_headline_reports_data_coverage_availability_restarts_and_peak_memory(fake_prometheus, week, capsys):
    data = report(fake_prometheus(week).url, capsys)
    assert data["week"] == {"start": "2026-11-23", "end": "2026-11-29"}
    assert data["coverage"] == pytest.approx((10080 - 120) / 10080, abs=1e-4)
    assert data["partial"] is False
    assert data["dispatcharr"]["availability"] == pytest.approx((10080 - 10) / 10080, abs=1e-4)
    assert data["dispatcharr"]["restarts"] == 1
    assert data["dispatcharr"]["peak_memory"] == pytest.approx(0.82)


def test_coverage_under_the_threshold_flags_the_report_partial(fake_prometheus, week, rd, capsys):
    week["dispatcharr:reliability_coverage:bool"] = [
        ({}, {**rd.run(rd.START + rd.MIN, rd.WEEK), **rd.run(rd.at(4, 0), 24 * 60, 0)})
    ]
    data = report(fake_prometheus(week).url, capsys)
    assert data["coverage"] == pytest.approx(6 / 7, abs=1e-4)
    assert data["partial"] is True


def test_scorecard_reports_each_providers_watched_healthy_buffering_and_slow_minutes(fake_prometheus, week, capsys):
    providers = by_name(report(fake_prometheus(week).url, capsys)["providers"])
    a = providers["prov-a"]
    assert (a["watched_minutes"], a["healthy_minutes"], a["buffering_minutes"], a["slow_minutes"]) == (120, 104, 6, 10)
    assert a["healthy_share"] == pytest.approx(104 / 120, abs=1e-4)
    assert a["unhealthy_per_hour"] == pytest.approx(16 / 2, abs=1e-4)
    assert a["norm_healthy_share"] == pytest.approx(0.95, abs=1e-4)
    assert providers["prov-b"]["healthy_share"] == 1


def test_scorecard_counts_failovers_away_and_connect_failures_from_pushed_events(fake_prometheus, week, capsys):
    a = by_name(report(fake_prometheus(week).url, capsys)["providers"])["prov-a"]
    # Both failovers happened in the week; four connect failures before the week do not count.
    assert (a["failovers_away"], a["connect_failures"]) == (2, 1)


def test_scorecard_reports_capacity_catalogue_and_expiry(fake_prometheus, week, capsys):
    providers = by_name(report(fake_prometheus(week).url, capsys)["providers"])
    a, b = providers["prov-a"], providers["prov-b"]
    assert (a["peak_connection_usage"], a["minutes_at_limit"]) == (1.0, 3)
    assert (b["refresh_error_minutes"], a["refresh_error_minutes"]) == (30, 0)
    assert (a["streams"], a["streams_change"]) == (90, -10)
    assert a["expires_in_days"] == pytest.approx(10.0)
    assert b["expires_in_days"] is None


def test_providers_rank_worst_first_per_watched_hour_and_too_little_viewing_is_marked(fake_prometheus, week, capsys):
    rows = report(fake_prometheus(week).url, capsys)["providers"]
    assert [r["name"] for r in rows] == ["prov-a", "prov-b"]
    assert [r["low_viewing"] for r in rows] == [False, True]


def test_prometheus_is_read_with_basic_auth_when_a_user_and_password_file_are_set(
    fake_prometheus, week, tmp_path, capsys
):
    secret = tmp_path / "prometheus_password"
    secret.write_text("hunter2\n")
    url = fake_prometheus(week, basic_auth=("reader", "hunter2")).url
    data = report(url, capsys, PROMETHEUS_USERNAME="reader", PROMETHEUS_PASSWORD_FILE=str(secret))
    assert by_name(data["providers"])["prov-a"]["watched_minutes"] == 120


def test_scorecard_compares_each_rate_per_watched_hour_with_its_norm(fake_prometheus, week, capsys):
    providers = by_name(report(fake_prometheus(week).url, capsys)["providers"])
    a = providers["prov-a"]
    # This week: 2 watched hours with 6 buffering and 10 slow minutes, 2 failovers away and 1 connect failure.
    assert a["per_hour"] == pytest.approx(
        {
            "buffering_minutes": 3.0,
            "slow_minutes": 5.0,
            "failovers_away": 1.0,
            "connect_failures": 0.5,
            "repeat_buffering": 0.0,
            "failover_buffering_seconds": 0.0,
        }
    )
    # The 4 weeks before: 10 watched hours with 60 buffering and 30 slow minutes, no failovers and the four
    # connect failures an hour before the week began.
    assert a["norm_per_hour"] == pytest.approx(
        {
            "buffering_minutes": 6.0,
            "slow_minutes": 3.0,
            "failovers_away": 0.0,
            "connect_failures": 0.4,
            "repeat_buffering": 0.0,
            "failover_buffering_seconds": 0.0,
        }
    )
    assert providers["prov-b"]["norm_per_hour"] is None  # nothing watched in the 4 weeks before


def buffering_events(rd, speed, repeat, steps):
    labels = {
        "event": "channel_buffering",
        "provider": "prov-a",
        "channel_uuid": "u1",
        "channel_name": "Sports One",
        "reason": "",
        "guide_source": "",
        "speed": speed,
        "repeat": repeat,
    }
    return (labels, rd.increments(steps))


def test_scorecard_reports_repeat_buffering_speed_at_trip_and_buffering_before_failover_with_norms(
    fake_prometheus, week, rd, capsys
):
    game, base = rd.at(1, 20), rd.START - 7 * 24 * 3600
    week["dispatcharr:events:increase1m"] += [
        # This week: 5 buffering events, one of them a repeat; one stalled of the 4 with a known speed.
        buffering_events(rd, "stalled", "0", [(game + 40 * 60, 1)]),
        buffering_events(rd, "slow", "0", [(game + 41 * 60, 1)]),
        buffering_events(rd, "slow", "1", [(game + 45 * 60, 1)]),
        buffering_events(rd, "marginal", "0", [(game + 60 * 60, 1)]),
        buffering_events(rd, "unknown", "0", [(game + 61 * 60, 1)]),
        # The 4 weeks before: 10 with a known speed, one stalled; 2 repeats over 10 watched hours.
        buffering_events(rd, "stalled", "0", [(base, 1)]),
        buffering_events(rd, "slow", "1", [(base + 600, 2)]),
        buffering_events(rd, "slow", "0", [(base + 1200, 2)]),
        buffering_events(rd, "marginal", "0", [(base + 1800, 5)]),
    ]
    week["dispatcharr:failover_buffering_seconds:increase1m"] = [
        (
            {"provider": "prov-a", "channel_uuid": "u1", "channel_name": "Sports One"},
            {game + 46 * 60: 21.5, game + 70 * 60: 30.25, base + 2400: 120.0},
        )
    ]
    a = by_name(report(fake_prometheus(week).url, capsys)["providers"])["prov-a"]
    assert a["repeat_buffering"] == 1
    assert a["speed_at_trip"] == {"stalled": 1, "slow": 2, "marginal": 1, "unknown": 1}
    assert a["stalled_share"] == pytest.approx(0.25)
    assert a["norm_stalled_share"] == pytest.approx(0.1)
    assert a["failover_buffering_seconds"] == 52  # 21.5 + 30.25, rounded
    assert a["per_hour"]["repeat_buffering"] == pytest.approx(0.5)
    assert a["norm_per_hour"]["repeat_buffering"] == pytest.approx(0.2)
    assert a["per_hour"]["failover_buffering_seconds"] == pytest.approx(25.875)
    assert a["norm_per_hour"]["failover_buffering_seconds"] == pytest.approx(12.0)


def norms(provider):
    return (provider["norm_healthy_share"], provider["norm_per_hour"], provider["norm_stalled_share"])


def test_within_four_weeks_of_a_measurement_break_there_are_no_norms_and_the_report_says_why(
    fake_prometheus, week, capsys
):
    # The reported week starts 23 Nov; the 4 weeks before it start 26 Oct. A break on 9 Nov falls inside them.
    breaks = "2026-10-01=An older break;2026-11-09=Dispatcharr 0.35 stream analysis;2026-12-14=Not yet"
    data = report(fake_prometheus(week).url, capsys, MEASUREMENT_BREAKS=breaks)
    assert data["norm_break"] == {
        "date": "2026-11-09",
        "reason": "Dispatcharr 0.35 stream analysis",
        "norms_from": "2026-12-14",  # the first report whose 4 weeks before all follow the break
    }
    a = by_name(data["providers"])["prov-a"]
    assert norms(a) == (None, None, None)
    assert a["per_hour"] is not None  # this week's own figures stay


def test_four_weeks_after_a_measurement_break_norms_come_only_from_the_weeks_after_it(fake_prometheus, week, capsys):
    data = report(fake_prometheus(week).url, capsys, MEASUREMENT_BREAKS="2026-10-26=Dispatcharr 0.35 stream analysis")
    assert data["norm_break"] is None
    a = by_name(data["providers"])["prov-a"]
    assert a["norm_healthy_share"] == pytest.approx(0.95, abs=1e-4)


def test_measurement_breaks_that_do_not_parse_are_refused(fake_prometheus, week):
    environ = {"DISPATCHARR_API_KEY": "key", "WEBHOOK_SECRET": "s", "PROMETHEUS_URL": "http://127.0.0.1:9"}
    with pytest.raises(SystemExit, match="MEASUREMENT_BREAKS"):
        main(["report"], environ | {"MEASUREMENT_BREAKS": "28 Dec=Dispatcharr 0.35"})
    with pytest.raises(SystemExit, match="MEASUREMENT_BREAKS"):
        main(["report"], environ | {"MEASUREMENT_BREAKS": "2026-12-28"})


def test_a_week_in_which_dispatcharrs_version_changed_is_noted_and_comparisons_are_unchanged(
    fake_prometheus, week, rd, capsys
):
    before = report(fake_prometheus(week).url, capsys)
    week["dispatcharr_info"] = [
        ({"version": "0.34.1"}, {t: 1 for t in range(rd.START, rd.at(3, 0), 3600)}),
        ({"version": "0.35.1"}, {t: 1 for t in range(rd.at(3, 0), rd.END + 1, 3600)}),
    ]
    data = report(fake_prometheus(week).url, capsys)
    assert data["dispatcharr"]["versions"] == ["0.34.1", "0.35.1"]
    assert norms(by_name(data["providers"])["prov-a"]) == norms(by_name(before["providers"])["prov-a"])
    assert before["dispatcharr"]["versions"] == []


def test_an_upgrade_just_before_the_week_began_is_noted(fake_prometheus, week, rd, capsys):
    week["dispatcharr_info"] = [
        ({"version": "0.34.1"}, {rd.START - 7200: 1, rd.START - 3600: 1}),
        ({"version": "0.35.1"}, {t: 1 for t in range(rd.START, rd.END + 1, 3600)}),  # upgraded just before
    ]
    data = report(fake_prometheus(week).url, capsys)
    assert data["dispatcharr"]["versions"] == ["0.34.1", "0.35.1"]
