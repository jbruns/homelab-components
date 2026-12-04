"""When the running process sends the weekly report, and what /metrics says about the last attempt."""

import dataclasses
import json
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from dispatcharr_reliability.app import Config, serve

MONDAY_8 = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
LAST_REPORT = "dispatcharr_reliability_last_report_timestamp_seconds"


@contextmanager
def running(prom_url, webhook_file):
    cfg = Config.from_env(
        {
            "DISPATCHARR_URL": "http://127.0.0.1:9",
            "DISPATCHARR_API_KEY": "key",
            "WEBHOOK_SECRET": "s",
            "PORT": "0",
            "TIMEOUT": "2",
            "PROMETHEUS_URL": prom_url,
            "DISCORD_WEBHOOK_FILE": str(webhook_file),
            "TZ": "UTC",
            "REPORT_WEEKDAY": "0",
            "REPORT_HOUR": "8",
        }
    )
    server = serve(cfg, start_threads=False)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def discord(http_server, tmp_path, status=204):
    received = []

    def respond(method, path, headers, body):
        received.append(json.loads(body))
        return status, b""

    hook = http_server(respond)
    path = tmp_path / "webhook"
    path.write_text(hook.url + "/api/webhooks/1/t")
    return received, path


def prom_with_last_report(fake_prometheus, when):
    points = {int(when.timestamp()): when.timestamp()} if when else {}
    return fake_prometheus({LAST_REPORT: [({}, points)]} if when else {}).url


def test_sends_once_when_the_weekly_time_comes_and_reports_success(fake_prometheus, http_server, tmp_path, scrape):
    received, hook = discord(http_server, tmp_path)
    prom = prom_with_last_report(fake_prometheus, MONDAY_8 - timedelta(days=7))
    with running(prom, hook) as (server, url):
        server.reporter.start(now=MONDAY_8 - timedelta(minutes=1))
        server.reporter.tick(MONDAY_8 - timedelta(minutes=1))
        assert received == []
        server.reporter.tick(MONDAY_8 + timedelta(minutes=1))
        server.reporter.tick(MONDAY_8 + timedelta(hours=3))
        m = scrape(url + "/metrics")
    assert len(received) == 1
    assert received[0]["embeds"][0]["title"] == "Live TV reliability, 23–29 Nov 2026"
    assert m.value("dispatcharr_reliability_last_report_success") == 1
    assert m.value(LAST_REPORT) == (MONDAY_8 + timedelta(minutes=1)).timestamp()


def test_a_failed_send_is_reported_and_retried_after_a_pause_not_in_a_loop(
    fake_prometheus, http_server, tmp_path, scrape
):
    received, hook = discord(http_server, tmp_path, status=500)
    prom = prom_with_last_report(fake_prometheus, MONDAY_8 - timedelta(days=7))
    with running(prom, hook) as (server, url):
        server.reporter.start(now=MONDAY_8 - timedelta(minutes=1))
        server.reporter.tick(MONDAY_8)
        server.reporter.tick(MONDAY_8 + timedelta(minutes=5))
        assert len(received) == 1
        assert scrape(url + "/metrics").value("dispatcharr_reliability_last_report_success") == 0
        server.reporter.tick(MONDAY_8 + timedelta(minutes=15))
        assert len(received) == 2


def test_after_a_restart_a_report_already_sent_this_week_is_not_sent_again(
    fake_prometheus, http_server, tmp_path, scrape
):
    received, hook = discord(http_server, tmp_path)
    prom = prom_with_last_report(fake_prometheus, MONDAY_8 + timedelta(minutes=2))
    with running(prom, hook) as (server, url):
        server.reporter.start(now=MONDAY_8 + timedelta(hours=1))
        server.reporter.tick(MONDAY_8 + timedelta(hours=1))
        m = scrape(url + "/metrics")
    assert received == []
    assert m.value(LAST_REPORT) == (MONDAY_8 + timedelta(minutes=2)).timestamp()


def test_a_first_start_with_no_report_in_prometheus_waits_for_the_next_scheduled_send(
    fake_prometheus, http_server, tmp_path
):
    received, hook = discord(http_server, tmp_path)
    prom = prom_with_last_report(fake_prometheus, None)
    with running(prom, hook) as (server, url):
        server.reporter.start(now=MONDAY_8 + timedelta(days=2))
        server.reporter.tick(MONDAY_8 + timedelta(days=2))
        assert received == []  # no backfill of a week it has no data for
        server.reporter.tick(MONDAY_8 + timedelta(days=7, minutes=1))
    assert len(received) == 1


def busy_week(rd):
    """A full-coverage week with enough Providers and Guide Sources that the report spans two messages."""
    seen = rd.END - 60
    full = rd.run(rd.START + rd.MIN, rd.WEEK)
    names = [f"provider-with-a-long-name-{i:02d}" for i in range(40)]
    return {
        "dispatcharr:reliability_coverage:bool": [({}, full)],
        "dispatcharr:uptime:bool": [({}, full)],
        "provider:dispatcharr_streams:count": [({"provider": n}, {seen: 10}) for n in names],
        # One Provider's refresh failed for an hour, so the week is not quiet (a quiet week is one line).
        "provider:dispatcharr_refresh_error:bool": [({"provider": names[0]}, rd.run(rd.at(2, 3), 60))],
        "dispatcharr_reliability_guide_source_status": [
            ({"guide_source": n, "status": "success"}, {seen: 1}) for n in names
        ],
    }


def test_a_retry_after_discord_refuses_part_of_a_report_sends_only_the_rest(fake_prometheus, http_server, tmp_path, rd):
    received, calls = [], []

    def flaky(method, path, headers, body):
        calls.append(1)
        if len(calls) == 2:  # the first attempt's second message
            return 500, b""
        received.append(json.loads(body))
        return 204, b""

    hook = http_server(flaky)
    path = tmp_path / "webhook"
    path.write_text(hook.url + "/api/webhooks/1/t")
    data = busy_week(rd)
    data[LAST_REPORT] = [
        ({}, {int((MONDAY_8 - timedelta(days=7)).timestamp()): (MONDAY_8 - timedelta(days=7)).timestamp()})
    ]
    with running(fake_prometheus(data).url, path) as (server, url):
        server.reporter.start(now=MONDAY_8 - timedelta(minutes=1))
        server.reporter.tick(MONDAY_8)
        assert len(received) == 1
        server.reporter.tick(MONDAY_8 + timedelta(minutes=15))
    assert len(received) == 2
    assert received[0]["embeds"][0]["title"].startswith("Live TV reliability")
    assert not received[1]["embeds"][0]["title"].startswith("Live TV reliability")


def test_when_prometheus_is_down_at_start_it_waits_to_learn_whether_the_week_was_sent(
    fake_prometheus, http_server, tmp_path
):
    received, hook = discord(http_server, tmp_path)
    down = http_server(lambda *a: (503, b""))
    with running(down.url, hook) as (server, url):
        server.reporter.start(now=MONDAY_8 + timedelta(hours=1))
        server.reporter.tick(MONDAY_8 + timedelta(hours=1))
        assert received == []  # it cannot tell whether this week went out
        # Prometheus is back and says this week's report was sent already: nothing to resend.
        back = prom_with_last_report(fake_prometheus, MONDAY_8 + timedelta(minutes=2))
        server.reporter.config = dataclasses.replace(server.reporter.config, prometheus_url=back)
        server.reporter.tick(MONDAY_8 + timedelta(hours=2))
    assert received == []
