"""Contract Tests against a real Dispatcharr: the endpoints and fields the component reads, at standard level.

Seeds a fresh instance as its first admin: a standard-level user with an API key, a hand-added stream (it lands in
Dispatcharr's built-in account, which is never a Provider) and a Channel playing it. Then reads it the way the
component does, with that user's key. Also installs the pinned exporter plugin, whose series the consuming repo's
recording rules read, and checks it serves them on this Dispatcharr.
"""

import json
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from dispatcharr_reliability.inventory import BUILTIN_ACCOUNT, DUMMY_PREFIX, DispatcharrApi, snapshot

ADMIN = {"username": "contract-admin", "password": "contract-admin-pass-1", "email": ""}
_seeded = {}


def call(base, path, body=None, token=None, key=None, method=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if key:
        headers["X-API-Key"] = key
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def seeded(dispatcharr):
    """Seed the instance once per session; returns the standard user's API key."""
    if "key" in _seeded:
        return _seeded["key"]
    base = dispatcharr.url
    call(base, "/api/accounts/initialize-superuser/", ADMIN)
    token = call(base, "/api/accounts/token/", {k: ADMIN[k] for k in ("username", "password")})["access"]
    user = call(
        base,
        "/api/accounts/users/",
        {"username": "reporter", "password": "reporter-pass-1", "user_level": 1},
        token=token,
    )
    key = call(base, "/api/accounts/api-keys/generate/", {"user_id": user["id"]}, token=token)["key"]
    stream = call(
        base, "/api/channels/streams/", {"name": "Contract Stream", "url": "http://127.0.0.1:1/a.ts"}, token=token
    )
    call(
        base,
        "/api/channels/channels/",
        {"name": "Contract One", "channel_number": 1, "streams": [stream["id"]]},
        token=token,
    )
    _seeded.update(key=key, token=token)
    return key


@pytest.mark.contract
def test_the_api_key_belongs_to_a_standard_user(upstream):
    dispatcharr = upstream("dispatcharr")
    me = call(dispatcharr.url, "/api/accounts/users/me/", key=seeded(dispatcharr))
    assert (me["username"], me["user_level"], me["is_superuser"]) == ("reporter", 1, False)


@pytest.mark.contract
def test_a_standard_user_reads_every_endpoint_the_inventory_needs(upstream):
    dispatcharr = upstream("dispatcharr")
    inventory, _ = snapshot(DispatcharrApi(dispatcharr.url, seeded(dispatcharr), 30), set())
    channels = {c.name: c for c in inventory.channels}
    one = channels["Contract One"]
    assert (one.sources, one.providers, one.other_sources, one.event) == (1, 0, 1, False)
    assert one.guide_source is None
    assert BUILTIN_ACCOUNT not in {p.name for p in inventory.providers}


@pytest.mark.contract
def test_streams_are_paged_and_name_their_account(upstream):
    dispatcharr = upstream("dispatcharr")
    page = call(dispatcharr.url, "/api/channels/streams/?page_size=1000&page=1", key=seeded(dispatcharr))
    assert {"count", "next", "results"} <= set(page)
    assert all("m3u_account" in row and "id" in row for row in page["results"])
    accounts = call(dispatcharr.url, "/api/m3u/accounts/", key=seeded(dispatcharr))
    assert all({"id", "name", "status", "earliest_expiration"} <= set(a) for a in accounts)


@pytest.mark.contract
def test_the_guide_endpoints_answer_with_the_fields_used(upstream):
    dispatcharr = upstream("dispatcharr")
    key = seeded(dispatcharr)
    assert isinstance(call(dispatcharr.url, "/api/epg/sources/", key=key), list)
    assert isinstance(call(dispatcharr.url, "/api/epg/epgdata/", key=key), list)
    with pytest.raises(urllib.error.HTTPError) as refused:  # it reads `start`: a bad one is refused, not ignored
        call(dispatcharr.url, "/api/epg/grid/?start=soon&end=2026-12-01T06:00:00Z", key=key)
    assert refused.value.code == 400


@pytest.mark.contract
def test_the_grid_answers_a_window_with_synthetic_programs_for_a_channel_without_a_guide(upstream):
    dispatcharr = upstream("dispatcharr")
    key = seeded(dispatcharr)
    start = datetime.now(UTC).replace(microsecond=0)
    window = f"start={start:%Y-%m-%dT%H:%M:%SZ}&end={start + timedelta(hours=6):%Y-%m-%dT%H:%M:%SZ}"
    programs = call(dispatcharr.url, f"/api/epg/grid/?{window}", key=key)["data"]
    # Contract One has no guide data, so all it gets are Dispatcharr's own, which Guide Reach must not count.
    assert programs and all(str(p["id"]).startswith(DUMMY_PREFIX) for p in programs)
    assert {"id", "tvg_id", "start_time", "end_time", "title", "is_live"} <= set(programs[0])
    for p in programs:
        ends = datetime.fromisoformat(p["end_time"].replace("Z", "+00:00"))
        begins = datetime.fromisoformat(p["start_time"].replace("Z", "+00:00"))
        assert ends > start and begins < start + timedelta(hours=6)  # those overlapping the window


@pytest.mark.contract
def test_system_events_are_admin_only_which_is_why_events_arrive_by_connect_push(upstream):
    dispatcharr = upstream("dispatcharr")
    with pytest.raises(urllib.error.HTTPError) as refused:
        call(dispatcharr.url, "/api/core/system-events/", key=seeded(dispatcharr))
    assert refused.value.code == 403


@pytest.mark.contract
def test_a_webhook_integration_with_a_secret_header_can_subscribe_to_each_counted_event(upstream):
    from dispatcharr_reliability.events import COUNTED

    dispatcharr = upstream("dispatcharr")
    seeded(dispatcharr)
    token = _seeded["token"]
    for event in sorted(COUNTED):
        integration = call(
            dispatcharr.url,
            "/api/connect/integrations/",
            {
                "name": f"reliability-{event}",
                "type": "webhook",
                "enabled": True,
                "config": {
                    "url": f"http://dispatcharr-reliability:9105/events/{event}",
                    "headers": {"X-Webhook-Secret": "secret"},
                },
            },
            token=token,
        )
        call(
            dispatcharr.url,
            "/api/connect/subscriptions/",
            {"integration": integration["id"], "event": event, "enabled": True},
            token=token,
        )
    subscribed = {s["event"] for s in call(dispatcharr.url, "/api/connect/subscriptions/", token=token)}
    assert COUNTED <= subscribed


def upload(base, path, filename, content, token):
    """POST one file as multipart/form-data field `file`."""
    boundary = uuid.uuid4().hex
    body = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            "Content-Type: application/zip\r\n\r\n"
        ).encode()
        + content
        + f"\r\n--{boundary}--\r\n".encode()
    )
    request = urllib.request.Request(
        base + path,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


def exporter_metrics(container, timeout=90):
    """The exporter plugin's /metrics, read inside the container (its port is not published)."""
    read = (
        "import urllib.request; "
        "print(urllib.request.urlopen('http://127.0.0.1:9192/metrics', timeout=5).read().decode())"
    )
    deadline = time.monotonic() + timeout
    while True:
        done = subprocess.run(["docker", "exec", container, "python3", "-c", read], capture_output=True, text=True)
        if done.returncode == 0 and "dispatcharr_" in done.stdout:
            return done.stdout
        if time.monotonic() > deadline:
            raise AssertionError(f"the exporter plugin never served /metrics: {done.stderr[-500:]}")
        time.sleep(3)


@pytest.mark.contract
def test_the_pinned_exporter_plugin_serves_the_series_the_recording_rules_read(upstream):
    dispatcharr = upstream("dispatcharr")
    seeded(dispatcharr)
    token, base = _seeded["token"], dispatcharr.url
    # A limited M3U account: the plugin reports each of its profiles' connections and limit.
    call(
        base,
        "/api/m3u/accounts/",
        {
            "name": "contract-provider",
            "server_url": "http://127.0.0.1:1/list.m3u",
            "account_type": "STD",
            "max_streams": 2,
        },
        token=token,
    )
    plugin = upload(
        base, "/api/plugins/plugins/import/", "dispatcharr-exporter.zip", dispatcharr.file("exporter-plugin"), token
    )
    key = plugin["plugin"]["key"]
    call(base, f"/api/plugins/plugins/{key}/settings/", {"settings": {"include_m3u_stats": True}}, token=token)
    call(
        base,
        f"/api/plugins/plugins/{key}/enabled/",
        {"enabled": True, "acknowledge_capabilities": plugin["plugin"].get("capabilities") or []},
        token=token,
    )
    call(base, f"/api/plugins/plugins/{key}/run/", {"action": "restart_server"}, token=token)

    text = exporter_metrics(dispatcharr.container)
    # The per-stream series exist only while a Channel plays; the plugin declares them regardless.
    for family in (
        "dispatcharr_stream_metadata",
        "dispatcharr_stream_index",
        "dispatcharr_stream_active_clients",
        "dispatcharr_stream_buffering_speed",
    ):
        assert f"# TYPE {family} gauge" in text, family
    limit = [line for line in text.splitlines() if line.startswith("dispatcharr_profile_max_connections{")]
    used = [line for line in text.splitlines() if line.startswith("dispatcharr_profile_connections{")]
    assert any('account_name="contract-provider"' in line and line.endswith(" 2") for line in limit), limit
    assert any('account_name="contract-provider"' in line for line in used), used
    # The report notes a week in which this version changes.
    version = call(dispatcharr.url, "/api/core/version/")["version"]
    assert f'dispatcharr_info{{version="{version}"}} 1' in text.splitlines(), version
