"""Contract Tests against a real Dispatcharr: the endpoints and fields the component reads, at standard level.

Seeds a fresh instance as its first admin: a standard-level user with an API key, a hand-added stream (it lands in
Dispatcharr's built-in account, which is never a Provider) and a Channel playing it. Then reads it the way the
component does, with that user's key.
"""

import json
import urllib.error
import urllib.request

import pytest

from dispatcharr_reliability.inventory import BUILTIN_ACCOUNT, DispatcharrApi, snapshot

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
    inventory = snapshot(DispatcharrApi(dispatcharr.url, seeded(dispatcharr), 30), set())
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
    assert "data" in call(dispatcharr.url, "/api/epg/grid/", key=key)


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
