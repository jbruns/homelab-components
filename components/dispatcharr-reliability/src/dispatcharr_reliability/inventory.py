"""Dispatcharr's configuration as the reliability metrics need it: Channels, Sources, Providers and guide data.

Read through Dispatcharr's REST API with a standard-level user's API key (`X-API-Key`). Every endpoint used here
answers at that level.
"""

import json
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime

# Dispatcharr's own catch-all account for hand-added streams; never a Provider.
BUILTIN_ACCOUNT = "custom"
ACCOUNT_STATUSES = ("idle", "fetching", "parsing", "error", "success", "pending_setup", "disabled")
GUIDE_STATUSES = ("idle", "fetching", "parsing", "error", "success", "disabled")


class DispatcharrApi:
    def __init__(self, url, api_key, timeout):
        self.url, self.api_key, self.timeout = url.rstrip("/"), api_key, timeout

    def get(self, path):
        request = urllib.request.Request(self.url + path, headers={"X-API-Key": self.api_key})
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return json.load(response)

    def paged(self, path):
        """Every row of a paged list endpoint, following `next`."""
        rows, page = [], 1
        while True:
            sep = "&" if "?" in path else "?"
            body = self.get(f"{path}{sep}page_size=1000&page={page}")
            rows += body["results"]
            if not body.get("next"):
                return rows
            page += 1


@dataclass
class Channel:
    uuid: str
    number: str
    name: str
    group: str
    event: bool
    sources: int
    providers: int
    other_sources: int
    guide_source: str | None
    guide_programs: int
    live_title: str | None


@dataclass
class Provider:
    name: str
    status: str
    streams: int
    expiry: float | None


@dataclass
class GuideSource:
    name: str
    status: str
    updated: float | None
    channels: int


@dataclass
class Inventory:
    channels: list = field(default_factory=list)
    providers: list = field(default_factory=list)
    guide_sources: list = field(default_factory=list)


def _timestamp(value):
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _number(value):
    if value is None:
        return ""
    return f"{value:g}" if isinstance(value, float) else str(value)


def provider_names(accounts, configured):
    """The accounts that count as Providers: the configured names, or every account but Dispatcharr's built-in."""
    if configured:
        return {a["name"] for a in accounts if a["name"] in configured}
    return {a["name"] for a in accounts if a["name"] != BUILTIN_ACCOUNT}


def snapshot(api, configured_providers, now=None, guide_days=3):
    """Read the API once and return the Inventory; guide coverage looks `guide_days` ahead."""
    now = now or datetime.now(UTC)
    accounts = api.get("/api/m3u/accounts/")
    groups = {g["id"]: g["name"] for g in api.get("/api/channels/groups/")}
    streams = api.paged("/api/channels/streams/")
    channels = api.get("/api/channels/channels/")
    guide_sources = api.get("/api/epg/sources/")
    guide_data = {d["id"]: d for d in api.get("/api/epg/epgdata/")}
    grid = api.get(f"/api/epg/grid/?days={guide_days}").get("data", [])

    account_names = {a["id"]: a["name"] for a in accounts}
    providers = provider_names(accounts, configured_providers)
    stream_account = {s["id"]: account_names.get(s["m3u_account"]) for s in streams}
    source_names = {s["id"]: s["name"] for s in guide_sources}

    upcoming, live = {}, {}
    for program in grid:
        start, end = _timestamp(program.get("start_time")), _timestamp(program.get("end_time"))
        if end is None or end <= now.timestamp():
            continue
        tvg = program.get("tvg_id")
        upcoming[tvg] = upcoming.get(tvg, 0) + 1
        if program.get("is_live") and start is not None and start <= now.timestamp():
            live[tvg] = program.get("title") or ""

    inventory = Inventory()
    guide_channels = {}
    for c in channels:
        accounts_of = [stream_account.get(s) for s in c.get("streams") or []]
        provider_set = {a for a in accounts_of if a in providers}
        others = sum(1 for a in accounts_of if a not in providers)
        epg = guide_data.get(c.get("effective_epg_data_id"))
        guide_source = source_names.get(epg["epg_source"]) if epg else None
        tvg = epg.get("tvg_id") if epg else None
        if guide_source:
            guide_channels[guide_source] = guide_channels.get(guide_source, 0) + 1
        inventory.channels.append(
            Channel(
                uuid=str(c["uuid"]),
                number=_number(c.get("effective_channel_number", c.get("channel_number"))),
                name=c.get("effective_name") or c.get("name") or "",
                group=groups.get(c.get("effective_channel_group_id"), ""),
                event=bool(c.get("auto_created")),
                sources=len(accounts_of),
                providers=len(provider_set),
                other_sources=others,
                guide_source=guide_source,
                guide_programs=upcoming.get(tvg, 0) if tvg else 0,
                live_title=live.get(tvg) if tvg else None,
            )
        )
    for a in accounts:
        if a["name"] in providers:
            inventory.providers.append(
                Provider(
                    name=a["name"],
                    status=a.get("status") or "",
                    streams=sum(1 for acct in stream_account.values() if acct == a["name"]),
                    expiry=_timestamp(a.get("earliest_expiration")),
                )
            )
    for s in guide_sources:
        inventory.guide_sources.append(
            GuideSource(
                name=s["name"],
                status=s.get("status") or "",
                updated=_timestamp(s.get("updated_at")),
                channels=guide_channels.get(s["name"], 0),
            )
        )
    return inventory
