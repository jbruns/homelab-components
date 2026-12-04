"""What /metrics reports about Dispatcharr's configuration: Channels, their Sources and Providers, and guide data.

Through the public interface only: a stand-in Dispatcharr API in, the served /metrics out.
"""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from dispatcharr_reliability.app import Config, serve


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


NOW = datetime.now(UTC)

ACCOUNTS = [
    {
        "id": 1,
        "name": "prov-a",
        "account_type": "XC",
        "status": "success",
        "is_active": True,
        "earliest_expiration": "2027-01-01T00:00:00Z",
        "last_message": "ok",
    },
    {
        "id": 2,
        "name": "prov-b",
        "account_type": "XC",
        "status": "error",
        "is_active": True,
        "earliest_expiration": None,
        "last_message": "boom",
    },
    {
        "id": 3,
        "name": "custom",
        "account_type": "STD",
        "status": "error",
        "is_active": True,
        "earliest_expiration": None,
        "last_message": "",
    },
    {
        "id": 4,
        "name": "local",
        "account_type": "STD",
        "status": "success",
        "is_active": True,
        "earliest_expiration": None,
        "last_message": "",
    },
]
STREAMS = [
    {"id": 11, "m3u_account": 1, "name": "One A"},
    {"id": 12, "m3u_account": 2, "name": "One B"},
    {"id": 13, "m3u_account": 1, "name": "Two A"},
    {"id": 14, "m3u_account": 4, "name": "Local"},
    {"id": 15, "m3u_account": 2, "name": "Fight B"},
]


def channel(id, uuid, number, name, group, streams, epg=None, auto=False):
    return {
        "id": id,
        "uuid": uuid,
        "channel_number": number,
        "name": name,
        "effective_name": name,
        "effective_channel_number": number,
        "effective_channel_group_id": group,
        "streams": streams,
        "effective_epg_data_id": epg,
        "auto_created": auto,
    }


CHANNELS = [
    channel(1, "u1", 101.0, "Sports One", 1, [11, 12], epg=501),
    channel(2, "u2", 102.0, 'Sports "Two"', 1, [13], epg=502),
    channel(3, "u3", 103.0, "Empty", 1, []),
    channel(4, "u4", 2001.0, "PPV 01: Big Fight", 2, [15], auto=True),
    channel(5, "u5", 900.0, "Local", 3, [14]),
]
GROUPS = [{"id": 1, "name": "Sports"}, {"id": 2, "name": "PPV"}, {"id": 3, "name": "Locals"}]
GUIDE_SOURCES = [
    {
        "id": 1,
        "name": "prov-a",
        "source_type": "xmltv",
        "status": "success",
        "is_active": True,
        "updated_at": "2026-12-03T03:00:00Z",
        "last_message": "",
    },
    {
        "id": 2,
        "name": "free-guide",
        "source_type": "xmltv",
        "status": "error",
        "is_active": True,
        "updated_at": "2026-12-01T00:00:00Z",
        "last_message": "timeout",
    },
]
GUIDE_DATA = [
    {"id": 501, "epg_source": 1, "tvg_id": "one.tv", "name": "One"},
    {"id": 502, "epg_source": 2, "tvg_id": "two.tv", "name": "Two"},
]
GRID = {
    "data": [
        {
            "tvg_id": "one.tv",
            "title": "Big Game",
            "is_live": True,
            "start_time": iso(NOW - timedelta(minutes=30)),
            "end_time": iso(NOW + timedelta(minutes=30)),
        },
        {
            "tvg_id": "one.tv",
            "title": "Post-game",
            "is_live": False,
            "start_time": iso(NOW + timedelta(minutes=30)),
            "end_time": iso(NOW + timedelta(minutes=90)),
        },
        {
            "tvg_id": "two.tv",
            "title": "Ended Yesterday",
            "is_live": True,
            "start_time": iso(NOW - timedelta(hours=26)),
            "end_time": iso(NOW - timedelta(hours=25)),
        },
    ]
}

API = {
    "/api/channels/channels/": CHANNELS,
    "/api/channels/groups/": GROUPS,
    "/api/channels/streams/": STREAMS,
    "/api/m3u/accounts/": ACCOUNTS,
    "/api/epg/sources/": GUIDE_SOURCES,
    "/api/epg/epgdata/": GUIDE_DATA,
    "/api/epg/grid/": GRID,
}


def config(dispatcharr_url, **overrides):
    env = {
        "DISPATCHARR_URL": dispatcharr_url,
        "DISPATCHARR_API_KEY": "key",
        "WEBHOOK_SECRET": "s3cret",
        "PROVIDERS": "prov-a,prov-b",
        "PORT": "0",
        "REPORT_ENABLED": "false",
    }
    env.update(overrides)
    return Config.from_env(env)


@contextmanager
def running(cfg):
    import threading

    server = serve(cfg)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def test_reports_each_channel_with_its_group_and_whether_it_is_an_event_channel(fake_dispatcharr, scrape):
    with running(config(fake_dispatcharr(API).url)) as url:
        m = scrape(url + "/metrics")
    assert m.value("dispatcharr_reliability_up") == 1
    assert (
        m.value(
            "dispatcharr_reliability_channel_info",
            channel_uuid="u1",
            channel_number="101",
            channel_name="Sports One",
            channel_group="Sports",
            event="0",
        )
        == 1
    )
    assert (
        m.value(
            "dispatcharr_reliability_channel_info",
            channel_uuid="u2",
            channel_number="102",
            channel_name='Sports "Two"',
            channel_group="Sports",
            event="0",
        )
        == 1
    )
    assert (
        m.value(
            "dispatcharr_reliability_channel_info",
            channel_uuid="u4",
            channel_number="2001",
            channel_name="PPV 01: Big Fight",
            channel_group="PPV",
            event="1",
        )
        == 1
    )


def test_counts_each_channels_sources_providers_and_non_provider_sources(fake_dispatcharr, scrape):
    with running(config(fake_dispatcharr(API).url)) as url:
        m = scrape(url + "/metrics")
    sources = {lbl["channel_uuid"]: v for lbl, v in m.series("dispatcharr_reliability_channel_sources")}
    providers = {lbl["channel_uuid"]: v for lbl, v in m.series("dispatcharr_reliability_channel_providers")}
    others = {lbl["channel_uuid"]: v for lbl, v in m.series("dispatcharr_reliability_channel_other_sources")}
    # u1 has both Providers; u2 and u4 one each (Single-Provider); u3 is Unsourced; u5 only a non-Provider account.
    assert sources == {"u1": 2, "u2": 1, "u3": 0, "u4": 1, "u5": 1}
    assert providers == {"u1": 2, "u2": 1, "u3": 0, "u4": 1, "u5": 0}
    assert others == {"u1": 0, "u2": 0, "u3": 0, "u4": 0, "u5": 1}


def test_reports_guide_assignment_and_upcoming_programs_per_channel(fake_dispatcharr, scrape):
    with running(config(fake_dispatcharr(API).url)) as url:
        m = scrape(url + "/metrics")
    assigned = {lbl["channel_uuid"]: v for lbl, v in m.series("dispatcharr_reliability_channel_guide_assigned")}
    assert assigned == {"u1": 1, "u2": 1, "u3": 0, "u4": 0, "u5": 0}
    # Programs still to end: u1 has two; u2's only program ended yesterday.
    assert m.value("dispatcharr_reliability_channel_guide_programs", channel_uuid="u1", guide_source="prov-a") == 2
    assert m.value("dispatcharr_reliability_channel_guide_programs", channel_uuid="u2", guide_source="free-guide") == 0


def test_reports_the_live_program_airing_now(fake_dispatcharr, scrape):
    with running(config(fake_dispatcharr(API).url)) as url:
        m = scrape(url + "/metrics")
    assert m.series("dispatcharr_reliability_live_program") == [({"channel_uuid": "u1", "title": "Big Game"}, 1)]


def test_reports_provider_status_streams_and_expiry_for_configured_providers_only(fake_dispatcharr, scrape):
    with running(config(fake_dispatcharr(API).url)) as url:
        m = scrape(url + "/metrics")
    assert m.value("dispatcharr_reliability_provider_status", provider="prov-a", status="success") == 1
    assert m.value("dispatcharr_reliability_provider_status", provider="prov-a", status="error") == 0
    assert m.value("dispatcharr_reliability_provider_status", provider="prov-b", status="error") == 1
    assert {lbl["provider"] for lbl, _ in m.series("dispatcharr_reliability_provider_status")} == {"prov-a", "prov-b"}
    streams = {lbl["provider"]: v for lbl, v in m.series("dispatcharr_reliability_provider_streams")}
    assert streams == {"prov-a": 2, "prov-b": 2}
    expiry = {lbl["provider"]: v for lbl, v in m.series("dispatcharr_reliability_provider_expiry_timestamp_seconds")}
    assert expiry == {"prov-a": datetime(2027, 1, 1, tzinfo=UTC).timestamp()}


def test_without_a_provider_list_every_account_but_the_builtin_custom_one_is_a_provider(fake_dispatcharr, scrape):
    with running(config(fake_dispatcharr(API).url, PROVIDERS="")) as url:
        m = scrape(url + "/metrics")
    names = {lbl["provider"] for lbl, _ in m.series("dispatcharr_reliability_provider_streams")}
    assert names == {"prov-a", "prov-b", "local"}


def test_reports_each_guide_sources_status_last_update_and_channels(fake_dispatcharr, scrape):
    with running(config(fake_dispatcharr(API).url)) as url:
        m = scrape(url + "/metrics")
    assert m.value("dispatcharr_reliability_guide_source_status", guide_source="free-guide", status="error") == 1
    assert m.value("dispatcharr_reliability_guide_source_status", guide_source="free-guide", status="success") == 0
    assert m.value("dispatcharr_reliability_guide_source_updated_timestamp_seconds", guide_source="prov-a") == (
        datetime(2026, 12, 3, 3, tzinfo=UTC).timestamp()
    )
    channels = {lbl["guide_source"]: v for lbl, v in m.series("dispatcharr_reliability_guide_source_channels")}
    assert channels == {"prov-a": 1, "free-guide": 1}


def test_an_unreachable_or_refusing_api_is_reported_down_and_metrics_keep_serving(fake_dispatcharr, scrape):
    with running(config(fake_dispatcharr(API, api_key="other").url)) as url:
        m = scrape(url + "/metrics")
    assert m.value("dispatcharr_reliability_up") == 0
    assert m.series("dispatcharr_reliability_channel_info") == []


def test_healthz_answers_without_calling_dispatcharr(http_server):
    import urllib.request

    dead = http_server(lambda *a: (500, {}))
    with running(config(dead.url)) as url, urllib.request.urlopen(url + "/healthz", timeout=5) as r:
        assert r.status == 200


def test_guide_coverage_looks_ahead_the_configured_number_of_days(fake_dispatcharr, scrape):
    later = {
        "tvg_id": "one.tv",
        "title": "Two Days On",
        "is_live": False,
        "start_time": iso(NOW + timedelta(days=2)),
        "end_time": iso(NOW + timedelta(days=2, hours=1)),
    }
    api = API | {"/api/epg/grid/?days=3": {"data": GRID["data"] + [later]}}
    with running(config(fake_dispatcharr(api).url)) as url:  # GUIDE_DAYS defaults to 3
        m = scrape(url + "/metrics")
    assert m.value("dispatcharr_reliability_channel_guide_programs", channel_uuid="u1", guide_source="prov-a") == 3
    with running(config(fake_dispatcharr(api).url, GUIDE_DAYS="1")) as url:
        m = scrape(url + "/metrics")
    assert m.value("dispatcharr_reliability_channel_guide_programs", channel_uuid="u1", guide_source="prov-a") == 2
