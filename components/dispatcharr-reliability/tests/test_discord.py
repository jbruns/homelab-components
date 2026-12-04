"""The report as Discord webhook messages: content, the quiet week, Discord's size limits, and sending."""

import json

from dispatcharr_reliability.app import main
from dispatcharr_reliability.discord import render


def provider(name, **overrides):
    row = {
        "name": name,
        "watched_minutes": 120,
        "healthy_minutes": 104,
        "buffering_minutes": 6,
        "slow_minutes": 10,
        "healthy_share": 104 / 120,
        "unhealthy_per_hour": 8.0,
        "baseline_healthy_share": 0.95,
        "failovers_away": 2,
        "connect_failures": 1,
        "peak_connection_usage": 1.0,
        "minutes_at_limit": 3,
        "refresh_error_minutes": 0,
        "streams": 90,
        "streams_change": -10,
        "expires_in_days": 10.0,
        "low_viewing": False,
        "guide": {"status": "success", "error_minutes": 0, "coverage": 1.0},
    }
    row.update(overrides)
    return row


def event(title, **overrides):
    row = {
        "title": title,
        "start": "2026-11-26T20:00",
        "end": "2026-11-26T23:00",
        "channels": [
            {
                "name": "NFL Team A",
                "uuid": "u10",
                "watched_minutes": 40,
                "healthy_minutes": 36,
                "buffering_minutes": 4,
                "failovers": 0,
                "providers": ["prov-a"],
                "single_provider": False,
            }
        ],
        "watched_minutes": 179,
        "healthy_minutes": 175,
        "healthy_share": 175 / 179,
        "buffering_minutes": 4,
        "failovers": 1,
        "manual_switches": 1,
        "providers": ["prov-a", "prov-b"],
        "single_provider": False,
    }
    row.update(overrides)
    return row


DATA = {
    "week": {"start": "2026-11-23", "end": "2026-11-29"},
    "coverage": 0.988,
    "partial": False,
    "dispatcharr": {"availability": 0.999, "restarts": 1, "peak_memory": 0.82},
    "providers": [provider("prov-a"), provider("prov-b", watched_minutes=60, low_viewing=True, expires_in_days=None)],
    "events": [event("Thursday Night Football")],
    "guide_sources": [
        {
            "name": "free",
            "status": "error",
            "error_minutes": 1800,
            "max_staleness_hours": 72.0,
            "channels": 1,
            "covered": 0,
            "coverage": 0.0,
        }
    ],
    "worklist": {
        "items": [
            {"rule": "expiry", "subject": "prov-a", "impact": 120, "text": "Renew prov-a: it expires in 10 days."}
        ],
        "more": {"no_guide": 3},
    },
    "quiet": False,
}


def text_of(messages):
    return "\n".join(json.dumps(m) for m in messages)


def all_text(messages):
    out = []
    for m in messages:
        for e in m["embeds"]:
            out += [e.get("title", ""), e.get("description", ""), e.get("url", "")]
            out += [f"{f['name']} {f['value']}" for f in e.get("fields", [])]
    return "\n".join(out)


def test_sections_appear_in_order_with_headline_figures(capsys):
    messages = render(DATA, grafana_url="")
    titles = [e["title"] for m in messages for e in m["embeds"]]
    assert titles == ["Live TV reliability, 23–29 Nov 2026", "Providers", "Events", "Guide Sources", "Worklist"]
    text = all_text(messages)
    assert "Data covers 98.8% of the week" in text
    assert "Dispatcharr 99.9% available, 1 restart, peak memory 82%" in text


def test_provider_lines_carry_the_scorecard_and_mark_too_little_viewing():
    text = all_text(render(DATA, grafana_url=""))
    assert "**prov-a**: 2.0 h watched, 87% healthy (4-week 95%), 8.0 unhealthy min per hour" in text
    assert "2 failovers away" in text and "1 connect failure" in text and "expires in 10 days" in text
    assert "3 min at the connection limit" in text and "90 streams (-10)" in text
    assert "**prov-b**: 1.0 h watched" in text and "too little viewing to judge" in text


def test_event_guide_and_worklist_lines():
    text = all_text(render(DATA, grafana_url=""))
    assert "**Thursday Night Football**, Thu 26 Nov 20:00–23:00: 179 min, 98% healthy" in text
    assert "1 manual switch" in text
    assert "**free**: error, 30 h in error, up to 72 h stale, guide data for 0 of 1 Channels" in text
    assert "1. Renew prov-a: it expires in 10 days." in text
    assert "Also: 3 Channels without guide data" in text


def test_partial_coverage_is_flagged_before_anything_else():
    data = {**DATA, "coverage": 0.857, "partial": True}
    first = render(data, grafana_url="")[0]["embeds"][0]["description"]
    assert first.startswith("⚠️ Partial data: the figures cover only 85.7% of the week.")


def test_a_quiet_week_is_one_all_clear_line():
    data = {
        **DATA,
        "events": [],
        "worklist": {"items": [], "more": {}},
        "quiet": True,
        "providers": [
            provider(
                "prov-a",
                buffering_minutes=0,
                slow_minutes=0,
                failovers_away=0,
                connect_failures=0,
                minutes_at_limit=0,
                healthy_minutes=120,
                healthy_share=1.0,
            )
        ],
    }
    messages = render(data, grafana_url="")
    assert len(messages) == 1 and len(messages[0]["embeds"]) == 1
    assert messages[0]["embeds"][0]["description"].startswith("All clear: 2.0 h watched, 100% healthy.")


def test_the_grafana_link_spans_the_reported_week():
    messages = render(DATA, grafana_url="https://grafana.example.com/d/dispatcharr", tz_name="UTC")
    head = messages[0]["embeds"][0]
    assert head["url"] == "https://grafana.example.com/d/dispatcharr?from=1795392000000&to=1795996800000"


def test_every_message_stays_inside_discords_limits():
    many = {
        **DATA,
        "providers": [provider(f"provider-{i:02d}") for i in range(40)],
        "events": [event(f"An Event With A Rather Long Title Number {i}") for i in range(80)],
        "worklist": {
            "items": [{"rule": "no_guide", "subject": f"C{i}", "impact": 1, "text": "x" * 300} for i in range(5)],
            "more": {"no_guide": 400, "unsourced": 3},
        },
    }
    messages = render(many, grafana_url="")
    for m in messages:
        assert len(m["embeds"]) <= 10
        total = sum(len(e.get("title", "")) + len(e.get("description", "")) for e in m["embeds"])
        assert total <= 6000
        assert all(len(e.get("description", "")) <= 4096 for e in m["embeds"])
    assert "more Events" in all_text(messages)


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
