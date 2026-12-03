"""Events Dispatcharr Connect pushes to /events/<type>, as the counters /metrics serves.

Dispatcharr's webhook integration posts the event's details form-encoded when the subscription has no payload
template, and as JSON when its template renders JSON. The event type is not in the body, so each integration's
URL names it.
"""

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager

import pytest

from dispatcharr_reliability.app import Config, serve

SECRET = "s3cret"


def config():
    return Config.from_env(
        {
            "DISPATCHARR_URL": "http://127.0.0.1:9",
            "DISPATCHARR_API_KEY": "key",
            "WEBHOOK_SECRET": SECRET,
            "PORT": "0",
            "REFRESH_INTERVAL": "3600",
            "REPORT_ENABLED": "false",
            "TIMEOUT": "1",
        }
    )


@contextmanager
def running():
    server = serve(config())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def post(url, event, details, secret=SECRET, as_json=False):
    if as_json:
        body, content_type = json.dumps(details).encode(), "application/json"
    else:
        body, content_type = urllib.parse.urlencode(details).encode(), "application/x-www-form-urlencoded"
    headers = {"Content-Type": content_type}
    if secret is not None:
        headers["X-Webhook-Secret"] = secret
    request = urllib.request.Request(f"{url}/events/{event}", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as e:
        return e.code


def events(m):
    return {tuple(sorted(lbl.items())): v for lbl, v in m.series("dispatcharr_reliability_events_total")}


def key(**labels):
    full = {"event": "", "provider": "", "guide_source": "", "channel_uuid": "", "channel_name": "", "reason": ""}
    full.update(labels)
    return tuple(sorted(full.items()))


FAILOVER = {
    "channel_id": "u1",
    "channel_name": "Sports One",
    "reason": "buffering_timeout",
    "duration": "21.5",
    "previous_stream_id": "11",
    "previous_provider_name": "prov-a",
    "stream_id": "12",
    "provider_name": "prov-b",
    "stream_url": "http://provider.example.com/user/pass/12",
    "profile_used": "ffmpeg",
}


def test_a_failover_is_counted_against_the_provider_it_failed_away_from(scrape):
    with running() as url:
        assert post(url, "channel_failover", FAILOVER) == 200
        assert post(url, "channel_failover", FAILOVER, as_json=True) == 200
        m = scrape(url + "/metrics")
    assert events(m) == {
        key(
            event="channel_failover",
            provider="prov-a",
            channel_uuid="u1",
            channel_name="Sports One",
            reason="buffering_timeout",
        ): 2
    }


def test_a_stream_switch_is_counted_against_the_previous_provider_with_its_reason(scrape):
    with running() as url:
        post(
            url,
            "stream_switch",
            {
                "channel_id": "u1",
                "channel_name": "Sports One",
                "reason": "manual",
                "previous_provider_name": "prov-b",
                "provider_name": "prov-a",
            },
        )
        m = scrape(url + "/metrics")
    assert events(m) == {
        key(event="stream_switch", provider="prov-b", channel_uuid="u1", channel_name="Sports One", reason="manual"): 1
    }


def test_channel_errors_are_counted_against_the_playing_provider_by_error_type(scrape):
    with running() as url:
        post(
            url,
            "channel_error",
            {
                "channel_id": "u2",
                "channel_name": "Two",
                "error_type": "connection_failed",
                "stream_id": "13",
                "provider_name": "prov-a",
                "url": "http://x/y",
            },
        )
        post(
            url,
            "channel_buffering",
            {"channel_id": "u2", "channel_name": "Two", "speed": "0.71", "provider_name": "prov-a"},
        )
        m = scrape(url + "/metrics")
    assert events(m) == {
        key(
            event="channel_error", provider="prov-a", channel_uuid="u2", channel_name="Two", reason="connection_failed"
        ): 1,
        key(event="channel_buffering", provider="prov-a", channel_uuid="u2", channel_name="Two"): 1,
    }


def test_refresh_errors_name_the_provider_or_guide_source(scrape):
    with running() as url:
        post(url, "m3u_error", {"account_name": "prov-b", "message": "HTTP 503"})
        post(url, "epg_error", {"source_name": "free-guide", "message": "timeout"})
        post(url, "epg_refresh", {"source_name": "free-guide"})
        m = scrape(url + "/metrics")
    assert events(m) == {
        key(event="m3u_error", provider="prov-b"): 1,
        key(event="epg_error", guide_source="free-guide"): 1,
        key(event="epg_refresh", guide_source="free-guide"): 1,
    }


@pytest.mark.parametrize("secret", [None, "wrong"])
def test_an_event_without_the_shared_secret_is_refused_and_not_counted(scrape, secret):
    with running() as url:
        assert post(url, "channel_failover", FAILOVER, secret=secret) == 401
        m = scrape(url + "/metrics")
    assert events(m) == {}
    assert m.value("dispatcharr_reliability_events_dropped_total", reason="unauthorized") == 1


def test_unknown_event_types_and_malformed_bodies_are_dropped_and_counted(scrape):
    with running() as url:
        assert post(url, "client_connect", {"channel_id": "u1"}) == 400
        request = urllib.request.Request(
            f"{url}/events/channel_error",
            data=b"{not json",
            headers={"Content-Type": "application/json", "X-Webhook-Secret": SECRET},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(request, timeout=5)
        assert refused.value.code == 400
        m = scrape(url + "/metrics")
    assert events(m) == {}
    assert m.value("dispatcharr_reliability_events_dropped_total", reason="unknown_event") == 1
    assert m.value("dispatcharr_reliability_events_dropped_total", reason="malformed") == 1
