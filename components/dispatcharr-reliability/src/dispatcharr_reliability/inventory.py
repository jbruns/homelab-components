"""Dispatcharr's configuration as the reliability metrics need it: Channels, Sources, Providers and guide data.

Read through Dispatcharr's REST API with a standard-level user's API key (`X-API-Key`). Every endpoint used here
answers at that level. Each response is reduced to the few fields used as it is read, so memory follows the number
of Channels rather than the size of the guide or the catalogue.
"""

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from dispatcharr_reliability.jsonstream import json_items

# The guide is read in windows this long, each reduced before the next is fetched.
GUIDE_SLICE = timedelta(hours=6)
# Dispatcharr synthesizes these programs for a Channel with no guide, or a dummy Guide Source.
DUMMY_PREFIX = "dummy-"
# Dispatcharr's own catch-all account for hand-added streams; never a Provider.
BUILTIN_ACCOUNT = "custom"
ACCOUNT_STATUSES = ("idle", "fetching", "parsing", "error", "success", "pending_setup", "disabled")
GUIDE_STATUSES = ("idle", "fetching", "parsing", "error", "success", "disabled")


class DispatcharrApi:
    def __init__(self, url, api_key, timeout):
        self.url, self.api_key, self.timeout = url.rstrip("/"), api_key, timeout

    def open(self, path):
        """The response body as a binary stream."""
        request = urllib.request.Request(self.url + path, headers={"X-API-Key": self.api_key})
        return urllib.request.urlopen(request, timeout=self.timeout)

    def get(self, path):
        with self.open(path) as response:
            return json.load(response)

    def items(self, path, key=None):
        """Each item of the JSON array the endpoint answers, or of the array under `key` in the object it answers."""
        with self.open(path) as response:
            yield from json_items(response, key)

    def paged(self, path, reduce):
        """`reduce(row)` for every row of a paged list endpoint, following `next`; each page is dropped once reduced."""
        page = 1
        while True:
            sep = "&" if "?" in path else "?"
            body = self.get(f"{path}{sep}page_size=1000&page={page}")
            yield from (reduce(row) for row in body["results"])
            if not body.get("next"):
                return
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
    guide_reach: float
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
class Guide:
    """The guide data Channels use, read on its own interval and kept between reads."""

    asked: frozenset  # the guide data ids the read looked for; a Channel using another one means reading again
    data: dict  # guide data id -> (Guide Source id, tvg_id), only for ids Channels use
    ends: dict  # tvg_id -> when its last program ends, if after the read, as seen up to `horizon`
    horizon: float  # how far ahead the read looked
    reach_days: int

    def reach(self, tvg, now):
        """Guide Reach in hours at `now`: capped for a guide seen reaching the read's horizon, else to its last end."""
        ends = self.ends.get(tvg)
        if ends is None or ends <= now.timestamp():
            return 0.0
        if ends >= self.horizon:
            return float(self.reach_days * 24)
        return round((ends - now.timestamp()) / 3600, 2)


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


def _iso(moment):
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _grid(api, start, end):
    """The programs overlapping [start, end), Dispatcharr's synthetic ones included."""
    query = urllib.parse.urlencode({"start": _iso(start), "end": _iso(end)})
    return api.items(f"/api/epg/grid/?{query}", "data")


def read_guide(api, data_ids, now, reach_days):
    """The guide data for `data_ids` and each one's Guide Reach, looking `reach_days` ahead of `now`."""
    data = {}
    for row in api.items("/api/epg/epgdata/"):
        if row.get("id") in data_ids:
            data[row["id"]] = (row.get("epg_source"), row.get("tvg_id"))
    wanted = {tvg for _, tvg in data.values() if tvg}
    horizon = now + timedelta(days=reach_days)
    latest, start = {}, now
    while start < horizon:
        end = min(start + GUIDE_SLICE, horizon)
        for program in _grid(api, start, end):
            tvg = program.get("tvg_id")
            if tvg not in wanted or str(program.get("id", "")).startswith(DUMMY_PREFIX):
                continue
            ends = _timestamp(program.get("end_time"))
            if ends is not None and ends > latest.get(tvg, 0):
                latest[tvg] = ends
        start = end
    ends = {tvg: end for tvg, end in latest.items() if end > now.timestamp()}
    return Guide(frozenset(data_ids), data, ends, horizon.timestamp(), reach_days)


def _live_titles(api, now):
    """{tvg_id: title} of the live programs airing at `now`, from a one-hour window of the grid."""
    live = {}
    for program in _grid(api, now, now + timedelta(hours=1)):
        start = _timestamp(program.get("start_time"))
        if program.get("is_live") and start is not None and start <= now.timestamp():
            live[program.get("tvg_id")] = program.get("title") or ""
    return live


def snapshot(api, configured_providers, now=None, guide=None, reach_days=4):
    """Read the API once and return (Inventory, Guide).

    `guide` is the last Guide read, reused unless a Channel uses guide data it did not look for; pass None to read the
    guide again, looking `reach_days` ahead.
    """
    now = now or datetime.now(UTC)
    accounts = api.get("/api/m3u/accounts/")
    groups = {g["id"]: g["name"] for g in api.get("/api/channels/groups/")}
    account_names = {a["id"]: a["name"] for a in accounts}
    stream_account = dict(api.paged("/api/channels/streams/", lambda s: (s["id"], account_names.get(s["m3u_account"]))))
    channels = api.get("/api/channels/channels/")
    guide_sources = api.get("/api/epg/sources/")
    data_ids = {c.get("effective_epg_data_id") for c in channels} - {None}
    if guide is None or not data_ids <= guide.asked:
        guide = read_guide(api, data_ids, now, reach_days)
    live = _live_titles(api, now)

    providers = provider_names(accounts, configured_providers)
    source_names = {s["id"]: s["name"] for s in guide_sources}

    inventory = Inventory()
    guide_channels = {}
    for c in channels:
        accounts_of = [stream_account.get(s) for s in c.get("streams") or []]
        provider_set = {a for a in accounts_of if a in providers}
        others = sum(1 for a in accounts_of if a not in providers)
        source_id, tvg = guide.data.get(c.get("effective_epg_data_id"), (None, None))
        guide_source = source_names.get(source_id)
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
                guide_reach=guide.reach(tvg, now) if tvg else 0.0,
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
    return inventory, guide
