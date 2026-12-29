"""The weekly Reliability Report: figures for a week from Prometheus, as data the Discord rendering consumes.

The per-Channel series are recording rules the consuming repo defines (see the README); each is 1 or 0 while a
Channel is live with at least one viewer. Minutes are counted by summing them at a one-minute step, so the report
and a dashboard summing the same rules always agree.
"""

import difflib
import math
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from dispatcharr_reliability.events import SPEED_BAND_NAMES as SPEED_BANDS

WATCHED = "channel:dispatcharr_watched:bool"
HEALTHY = "channel:dispatcharr_healthy:bool"
BUFFERING = "channel:dispatcharr_buffering:bool"
SLOW = "channel:dispatcharr_slow:bool"
ON_BACKUP = "channel:dispatcharr_on_backup:bool"
HEALTHY_ON_BACKUP = "channel:dispatcharr_healthy_on_backup:bool"
ON_NEXT = "channel:dispatcharr_on_next:bool"
HEALTHY_ON_NEXT = "channel:dispatcharr_healthy_on_next:bool"
CONNECTION_USAGE = "provider:dispatcharr_connection_usage:ratio"
COVERAGE = "dispatcharr:reliability_coverage:bool"
UPTIME = "dispatcharr:uptime:bool"
MEMORY = "dispatcharr:memory_usage:ratio"
START_TIME = "dispatcharr:start_time:seconds"
# The exporter plugin's; its `version` label is Dispatcharr's version.
DISPATCHARR_INFO = "dispatcharr_info"
EVENTS = "dispatcharr:events:increase1m"
FAILOVER_SECONDS = "dispatcharr:failover_buffering_seconds:increase1m"
PROVIDER_ERROR = "provider:dispatcharr_refresh_error:bool"
PROVIDER_STREAMS = "provider:dispatcharr_streams:count"
PROVIDER_EXPIRY = "provider:dispatcharr_expiry_timestamp_seconds:min"
CHANNEL_INFO = "dispatcharr_reliability_channel_info"
CHANNEL_PROVIDERS = "dispatcharr_reliability_channel_providers"
CHANNEL_OTHER_SOURCES = "dispatcharr_reliability_channel_other_sources"
LIVE_PROGRAM = "dispatcharr_reliability_live_program"
CHANNEL_SOURCES = "dispatcharr_reliability_channel_sources"
CHANNEL_GUIDE_ASSIGNED = "dispatcharr_reliability_channel_guide_assigned"
CHANNEL_GUIDE_REACH = "dispatcharr_reliability_channel_guide_reach_hours"
GUIDE_STATUS = "dispatcharr_reliability_guide_source_status"
GUIDE_ERROR = "guide_source:dispatcharr_refresh_error:bool"
GUIDE_UPDATED = "dispatcharr_reliability_guide_source_updated_timestamp_seconds"
GUIDE_REACH = "guide_source:dispatcharr_guide_reach_hours:median"
DAY = 86400

MINUTE = 60
NORM_STEP = 300
NORM_WEEKS = 4
# A Guide Source whose typical reach fell this many hours below its Norm goes on the worklist.
GUIDE_REACH_DROP_HOURS = 24
CONNECT_FAILURES = ("connection_failed", "connection_exception")


@dataclass(frozen=True)
class Settings:
    low_viewing_hours: float = 2.0
    coverage_partial: float = 0.95
    # Below this share of the week covered, the report is one "no data" line instead of figures.
    coverage_empty: float = 0.1
    event_min_minutes: int = 20
    # A watched window continues across a gap this short; a viewer moving Channels within this gap is a switch.
    window_gap_minutes: int = 2
    switch_gap_minutes: int = 5
    worklist_max: int = 5
    expiry_warn_days: float = 14
    event_healthy_min: float = 0.95
    guide_error_hours: float = 24
    reorder_min_minutes: float = 60
    # ((date, reason), ...): from each date a figure is measured differently, so a Norm uses only the weeks after
    # the latest one.
    measurement_breaks: tuple = ()


def week_ending(day, tz):
    """(start, end) unix times of the 7 days ending at local midnight starting `day` (a date)."""
    end = datetime.combine(day, time(0), tz)
    return (end - timedelta(days=7)).timestamp(), end.timestamp()


def _sum_minutes(prom, expr, start, end, step=MINUTE):
    """{frozenset(labels): minutes} summing `expr` (0/1 per sample) over (start, end]."""
    rows = prom.query(f"sum_over_time({expr}[{int(end - start)}s:{step}s])", end)
    return {frozenset(labels.items()): value * step / MINUTE for labels, value in rows}


def _by(rows, label):
    out = {}
    for labels, value in rows.items():
        key = dict(labels).get(label, "")
        out[key] = out.get(key, 0) + value
    return out


def _total(rows):
    return sum(rows.values())


def counter_steps(prom, start, end):
    """[(labels, [(t, events)])] for each minute within (start, end] with events, from the per-minute events rule."""
    return [
        (labels, [(t, v) for t, v in points if v])
        for labels, points in prom.query_range(EVENTS, start + MINUTE, end, MINUTE)
    ]


def counter_increases(prom, start, end):
    """[(labels, increase)] of each events counter within (start, end]."""
    return [(labels, sum(inc for _, inc in steps)) for labels, steps in counter_steps(prom, start, end)]


def _share(part, whole):
    return round(part / whole, 4) if whole else None


def headline(prom, start, end, settings):
    minutes = (end - start) / MINUTE
    coverage = _total(_sum_minutes(prom, COVERAGE, start, end)) / minutes
    uptime = _total(_sum_minutes(prom, UPTIME, start, end)) / minutes
    memory = [v for _, v in prom.query(f"max_over_time({MEMORY}[{int(end - start)}s:{MINUTE}s])", end)]
    # From an hour before the week, so the version running as it began counts and an upgrade just before is seen.
    first_seen = {}
    for labels, points in prom.query_range(DISPATCHARR_INFO, start - 3600, end, 3600):
        if points and labels.get("version"):
            version = labels["version"]
            first_seen[version] = min(first_seen.get(version, points[0][0]), points[0][0])
    restarts = 0
    for _, points in prom.query_range(START_TIME, start, end, MINUTE):
        restarts += sum(1 for (_, a), (_, b) in zip(points, points[1:], strict=False) if b != a)
    return {
        "coverage": round(coverage, 6),
        "partial": coverage < settings.coverage_partial,
        "dispatcharr": {
            "availability": round(uptime, 6),
            "restarts": restarts,
            "peak_memory": max(memory) if memory else None,
            # Every version seen in the week, oldest first: more than one means it changed.
            "versions": sorted(first_seen, key=first_seen.get),
        },
    }


def providers(prom, start, end, settings):
    week = int(end - start)
    names = sorted(
        {labels.get("provider", "") for labels, _ in prom.query(f"last_over_time({PROVIDER_STREAMS}[86400s])", end)}
        - {""}
    )
    figures = {
        key: _by(_sum_minutes(prom, rule, start, end), "provider")
        for key, rule in (("watched", WATCHED), ("healthy", HEALTHY), ("buffering", BUFFERING), ("slow", SLOW))
    }
    norm_start = start - NORM_WEEKS * week
    norm = {
        key: _by(_sum_minutes(prom, rule, norm_start, start, NORM_STEP), "provider")
        for key, rule in (("watched", WATCHED), ("healthy", HEALTHY), ("buffering", BUFFERING), ("slow", SLOW))
    }
    events = _provider_events(counter_increases(prom, start, end))
    # The per-minute rules are recorded once a minute, so summing their samples over a span is its total.
    norm_events = _provider_events(prom.query(f"sum_over_time({EVENTS}[{NORM_WEEKS * week}s])", start))
    seconds = _by_provider(prom.query(f"sum_over_time({FAILOVER_SECONDS}[{week}s])", end))
    norm_seconds = _by_provider(prom.query(f"sum_over_time({FAILOVER_SECONDS}[{NORM_WEEKS * week}s])", start))
    peak = {
        lbl.get("provider"): v for lbl, v in prom.query(f"max_over_time({CONNECTION_USAGE}[{week}s:{MINUTE}s])", end)
    }
    at_limit = {
        lbl.get("provider"): sum(1 for _, v in pts if v >= 1)
        for lbl, pts in prom.query_range(CONNECTION_USAGE, start + MINUTE, end, MINUTE)
    }
    refresh_errors = _by(_sum_minutes(prom, PROVIDER_ERROR, start, end), "provider")
    streams_end = {lbl.get("provider"): v for lbl, v in prom.query(f"last_over_time({PROVIDER_STREAMS}[86400s])", end)}
    streams_start = {
        lbl.get("provider"): v for lbl, v in prom.query(f"last_over_time({PROVIDER_STREAMS}[86400s])", start)
    }
    expiry = {lbl.get("provider"): v for lbl, v in prom.query(f"last_over_time({PROVIDER_EXPIRY}[86400s])", end)}

    def per_hour(watched, buffering, slow, e, failover_seconds):
        if not watched:
            return None
        hours = watched / 60
        return {
            "buffering_minutes": round(buffering / hours, 4),
            "slow_minutes": round(slow / hours, 4),
            "failovers_away": round(e["failovers"] / hours, 4),
            "connect_failures": round(e["connect_failures"] / hours, 4),
            "repeat_buffering": round(e["repeat_buffering"] / hours, 4),
            "failover_buffering_seconds": round(failover_seconds / hours, 4),
        }

    rows = []
    for name in names:
        watched = figures["watched"].get(name, 0)
        healthy = figures["healthy"].get(name, 0)
        streams = streams_end.get(name)
        n = {key: values.get(name, 0) for key, values in norm.items()}
        week_events, norm_week_events = events.get(name, Counter()), norm_events.get(name, Counter())
        rows.append(
            {
                "name": name,
                "watched_minutes": round(watched),
                "healthy_minutes": round(healthy),
                "buffering_minutes": round(figures["buffering"].get(name, 0)),
                "slow_minutes": round(figures["slow"].get(name, 0)),
                "healthy_share": _share(healthy, watched),
                "unhealthy_per_hour": round((watched - healthy) / (watched / 60), 4) if watched else None,
                "norm_healthy_share": _share(n["healthy"], n["watched"]),
                "per_hour": per_hour(
                    watched,
                    figures["buffering"].get(name, 0),
                    figures["slow"].get(name, 0),
                    week_events,
                    seconds.get(name, 0),
                ),
                "norm_per_hour": per_hour(
                    n["watched"], n["buffering"], n["slow"], norm_week_events, norm_seconds.get(name, 0)
                ),
                "failovers_away": round(week_events["failovers"]),
                "connect_failures": round(week_events["connect_failures"]),
                "repeat_buffering": round(week_events["repeat_buffering"]),
                "speed_at_trip": {band: round(week_events[band]) for band in SPEED_BANDS},
                "stalled_share": _stalled_share(week_events),
                "norm_stalled_share": _stalled_share(norm_week_events),
                "failover_buffering_seconds": round(seconds.get(name, 0)),
                "peak_connection_usage": peak.get(name),
                "minutes_at_limit": at_limit.get(name, 0),
                "refresh_error_minutes": round(refresh_errors.get(name, 0)),
                "streams": round(streams) if streams is not None else None,
                "streams_change": round(streams - streams_start[name])
                if streams is not None and name in streams_start
                else None,
                "expires_in_days": round((expiry[name] - end) / 86400, 1) if name in expiry else None,
                "low_viewing": watched < settings.low_viewing_hours * 60,
            }
        )
    rows.sort(key=lambda r: (r["low_viewing"], -(r["unhealthy_per_hour"] or 0), r["name"]))
    return rows


def _provider_events(rows):
    """{provider: Counter of failovers, connect_failures, repeat_buffering and buffering by speed band at the trip}
    from [(labels, count)] of the events rule."""
    out = {}
    for labels, count in rows:
        figures = out.setdefault(labels.get("provider", ""), Counter())
        event = labels.get("event")
        if event == "channel_failover":
            figures["failovers"] += count
        elif event == "channel_error" and labels.get("reason") in CONNECT_FAILURES:
            figures["connect_failures"] += count
        elif event == "channel_buffering":
            figures[labels.get("speed") or "unknown"] += count
            figures["repeat_buffering"] += count if labels.get("repeat") == "1" else 0
    return out


def _stalled_share(figures):
    """Stalled buffering events among those whose speed is known, or None without any."""
    return _share(figures["stalled"], sum(figures[band] for band in SPEED_BANDS if band != "unknown"))


def _by_provider(rows):
    out = {}
    for labels, value in rows:
        out[labels.get("provider", "")] = out.get(labels.get("provider", ""), 0) + value
    return out


def _minutes_by_channel(prom, rule, start, end):
    """{channel_uuid: {minute_t: provider}} of minutes where the per-Channel rule was 1."""
    out = {}
    for labels, points in prom.query_range(rule, start + MINUTE, end, MINUTE):
        minutes = out.setdefault(labels.get("channel_uuid", ""), {})
        for t, value in points:
            if value >= 1:
                minutes[t] = labels.get("provider", "")
    return out


def _windows(minutes, gap):
    """Contiguous runs of sorted minute timestamps, joining runs separated by at most `gap` minutes."""
    runs = []
    for t in sorted(minutes):
        if runs and t - runs[-1][-1] <= (gap + 1) * MINUTE:
            runs[-1].append(t)
        else:
            runs.append([t])
    return runs


def _normal(title):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", title.lower()).split())


def titles_match(a, b):
    a, b = _normal(a), _normal(b)
    return bool(a and b) and (a == b or a in b or b in a or difflib.SequenceMatcher(None, a, b).ratio() >= 0.8)


def events(prom, start, end, tz, settings):
    week = int(end - start)
    watched = _minutes_by_channel(prom, WATCHED, start, end)
    healthy = _minutes_by_channel(prom, HEALTHY, start, end)
    buffering = _minutes_by_channel(prom, BUFFERING, start, end)
    info = {lbl.get("channel_uuid"): lbl for lbl, _ in prom.query(f"last_over_time({CHANNEL_INFO}[{week}s])", end)}
    providers_n = {
        lbl.get("channel_uuid"): v for lbl, v in prom.query(f"last_over_time({CHANNEL_PROVIDERS}[{week}s])", end)
    }
    others_n = {
        lbl.get("channel_uuid"): v for lbl, v in prom.query(f"last_over_time({CHANNEL_OTHER_SOURCES}[{week}s])", end)
    }
    live = {}
    for labels, points in prom.query_range(LIVE_PROGRAM, start + MINUTE, end, MINUTE):
        titles = live.setdefault(labels.get("channel_uuid", ""), {})
        for t, value in points:
            if value >= 1:
                titles[t] = labels.get("title", "")
    failovers = {}
    for labels, steps in counter_steps(prom, start, end):
        if labels.get("event") == "channel_failover":
            failovers.setdefault(labels.get("channel_uuid", ""), []).extend(steps)

    windows = []
    for uuid, minutes in watched.items():
        meta = info.get(uuid, {})
        is_event_channel = meta.get("event") == "1"
        name = meta.get("channel_name", uuid)
        for run in _windows(minutes, settings.window_gap_minutes):
            first, last = run[0], run[-1]
            if (last - first) / MINUTE + 1 < settings.event_min_minutes:
                continue
            airing = Counter(live.get(uuid, {}).get(t) for t in run if t in live.get(uuid, {}))
            if not (is_event_channel or airing):
                continue
            title = airing.most_common(1)[0][0] if airing else name
            span = set(run)
            windows.append(
                {
                    "uuid": uuid,
                    "name": name,
                    "title": title,
                    "first": first,
                    "last": last,
                    "watched": len(span),
                    "healthy": sum(1 for t in healthy.get(uuid, {}) if t in span),
                    "buffering": sum(1 for t in buffering.get(uuid, {}) if t in span),
                    "failovers": sum(inc for t, inc in failovers.get(uuid, []) if first <= t <= last + MINUTE),
                    "providers": {minutes[t] for t in run} - {""},
                    "single_provider": providers_n.get(uuid) == 1 and not others_n.get(uuid),
                }
            )

    windows.sort(key=lambda w: (w["first"], w["name"]))
    groups = []
    for w in windows:
        for g in groups:
            near = w["first"] - g["last"] <= (settings.switch_gap_minutes + 1) * MINUTE
            if near and titles_match(g["title"], w["title"]):
                g["windows"].append(w)
                g["last"] = max(g["last"], w["last"])
                break
        else:
            groups.append({"title": w["title"], "last": w["last"], "windows": [w]})

    out = []
    for g in groups:
        ws = g["windows"]
        switches = sum(
            1
            for a, b in zip(ws, ws[1:], strict=False)
            if a["uuid"] != b["uuid"] and 0 < b["first"] - a["last"] <= (settings.switch_gap_minutes + 1) * MINUTE
        )
        channels = {}
        for w in ws:
            c = channels.setdefault(
                w["uuid"],
                {
                    "name": w["name"],
                    "uuid": w["uuid"],
                    "watched_minutes": 0,
                    "healthy_minutes": 0,
                    "buffering_minutes": 0,
                    "failovers": 0,
                    "providers": set(),
                    "single_provider": w["single_provider"],
                },
            )
            c["watched_minutes"] += w["watched"]
            c["healthy_minutes"] += w["healthy"]
            c["buffering_minutes"] += w["buffering"]
            c["failovers"] += round(w["failovers"])
            c["providers"] |= w["providers"]
        for c in channels.values():
            c["providers"] = sorted(c["providers"])
        watched_total = sum(w["watched"] for w in ws)
        healthy_total = sum(w["healthy"] for w in ws)
        out.append(
            {
                "title": g["title"],
                "start": datetime.fromtimestamp(ws[0]["first"], tz).strftime("%Y-%m-%dT%H:%M"),
                "end": datetime.fromtimestamp(max(w["last"] for w in ws) + MINUTE, tz).strftime("%Y-%m-%dT%H:%M"),
                "channels": list(channels.values()),
                "watched_minutes": watched_total,
                "healthy_minutes": healthy_total,
                "healthy_share": _share(healthy_total, watched_total),
                "buffering_minutes": sum(w["buffering"] for w in ws),
                "failovers": round(sum(w["failovers"] for w in ws)),
                "manual_switches": switches,
                "providers": sorted(set().union(*(w["providers"] for w in ws))),
                "single_provider": any(w["single_provider"] for w in ws),
            }
        )
    return out


def _latest(prom, selector, at, window=DAY):
    return prom.query(f"last_over_time({selector}[{window}s])", at)


def _by_channel(prom, selector, at):
    return {lbl.get("channel_uuid"): v for lbl, v in _latest(prom, selector, at)}


def guide_sources(prom, start, end):
    week = int(end - start)
    status = {lbl.get("guide_source"): lbl.get("status") for lbl, v in _latest(prom, GUIDE_STATUS, end) if v >= 1}
    errors = _by(_sum_minutes(prom, GUIDE_ERROR, start, end), "guide_source")
    staleness = {}
    for lbl, points in prom.query_range(GUIDE_UPDATED, start + NORM_STEP, end, NORM_STEP):
        staleness[lbl.get("guide_source")] = max((t - v for t, v in points), default=0) / 3600
    events_now = {u for u, lbl in _channel_info(prom, end).items() if lbl.get("event") == "1"}
    channels, covered = {}, {}
    for lbl, reach in _latest(prom, CHANNEL_GUIDE_REACH, end):
        if lbl.get("channel_uuid") in events_now:
            continue
        name = lbl.get("guide_source", "")
        channels[name] = channels.get(name, 0) + 1
        covered[name] = covered.get(name, 0) + (1 if reach > 0 else 0)
    # The week's lowest typical reach, against its Norm: the mean over the 4 weeks before.
    low = _by_source(prom.query(f"min_over_time({GUIDE_REACH}[{week}s:{NORM_STEP}s])", end))
    norm = _by_source(prom.query(f"avg_over_time({GUIDE_REACH}[{NORM_WEEKS * week}s:{NORM_STEP}s])", start))
    names = sorted(set(status) | set(errors) | set(staleness) | set(channels) | set(low))
    return (
        [
            {
                "name": name,
                "status": status.get(name),
                "error_minutes": round(errors.get(name, 0)),
                "max_staleness_hours": round(staleness[name], 2) if name in staleness else None,
                "channels": channels.get(name, 0),
                "covered": covered.get(name, 0),
                "coverage": _share(covered.get(name, 0), channels.get(name, 0)),
                "reach_hours": round(low[name], 1) if name in low else None,
                "reach_norm_hours": round(norm[name], 1) if name in norm else None,
            }
            for name in names
        ]
        if week
        else []
    )


def _by_source(rows):
    return {labels.get("guide_source", ""): value for labels, value in rows}


def _channel_info(prom, at, window=DAY):
    return {lbl.get("channel_uuid"): lbl for lbl, _ in _latest(prom, CHANNEL_INFO, at, window)}


RULE_ORDER = (
    "expiry",
    "connection_limit",
    "reorder_sources",
    "event",
    "single_provider",
    "unsourced",
    "no_guide",
    "guide_error",
    "guide_reach",
)


def worklist(prom, start, end, data, settings):
    items = []

    def add(rule, subject, impact, text):
        items.append({"rule": rule, "subject": subject, "impact": round(impact), "text": text})

    for p in data["providers"]:
        if p["expires_in_days"] is not None and p["expires_in_days"] <= settings.expiry_warn_days:
            add(
                "expiry",
                p["name"],
                p["watched_minutes"],
                f"Renew {p['name']}: it expires in {p['expires_in_days']:g} days.",
            )
        if p["minutes_at_limit"]:
            add(
                "connection_limit",
                p["name"],
                p["minutes_at_limit"],
                f"{p['name']} was at its connection limit for {p['minutes_at_limit']} min: add a connection or a "
                "Provider.",
            )

    info = _channel_info(prom, end)
    regular = {u for u, lbl in info.items() if lbl.get("event") != "1"}
    name = {u: lbl.get("channel_name", u) for u, lbl in info.items()}
    sources = _by_channel(prom, CHANNEL_SOURCES, end)
    providers_n = _by_channel(prom, CHANNEL_PROVIDERS, end)
    others = _by_channel(prom, CHANNEL_OTHER_SOURCES, end)
    assigned = _by_channel(prom, CHANNEL_GUIDE_ASSIGNED, end)
    reach = _by_channel(prom, CHANNEL_GUIDE_REACH, end)
    watched = _by(_sum_minutes(prom, WATCHED, start, end), "channel_uuid")
    watched_provider = {}
    for labels, minutes in _sum_minutes(prom, WATCHED, start, end).items():
        labels = dict(labels)
        watched_provider.setdefault(labels.get("channel_uuid"), Counter())[labels.get("provider", "")] += minutes

    span = NORM_WEEKS * int(end - start)
    long = {
        key: _by(_sum_minutes(prom, rule, end - span, end, NORM_STEP), "channel_uuid")
        for key, rule in (
            ("watched", WATCHED),
            ("healthy", HEALTHY),
            ("backup", ON_BACKUP),
            ("healthy_backup", HEALTHY_ON_BACKUP),
            ("next", ON_NEXT),
            ("healthy_next", HEALTHY_ON_NEXT),
        )
    }
    for uuid in sorted(regular):
        total, backup, nxt = (long[k].get(uuid, 0) for k in ("watched", "backup", "next"))
        primary = total - backup
        primary_share = _share(long["healthy"].get(uuid, 0) - long["healthy_backup"].get(uuid, 0), primary)
        next_share = _share(long["healthy_next"].get(uuid, 0), nxt)
        worse = primary_share is not None and next_share is not None and primary_share < next_share - 0.05
        if total >= settings.reorder_min_minutes and nxt and (nxt > primary or worse):
            add(
                "reorder_sources",
                name[uuid],
                nxt / NORM_WEEKS,  # per week, like the other impacts
                f"Reorder the Sources on {name[uuid]}: it played its second Source for {round(nxt)} of "
                f"{round(total)} watched minutes over 4 weeks.",
            )

    for event in data["events"]:
        share = event["healthy_share"]
        if share is not None and share < settings.event_healthy_min:
            worst = max(
                event["channels"],
                key=lambda c: (c["buffering_minutes"] + c["failovers"], c["watched_minutes"] - c["healthy_minutes"]),
            )
            providers = ", ".join(worst["providers"]) or "an unknown Provider"
            add(
                "event",
                event["title"],
                event["watched_minutes"] - event["healthy_minutes"],
                f"{event['title']} was {share:.0%} healthy: {providers} on {worst['name']} buffered "
                f"{worst['buffering_minutes']} min and failed over {worst['failovers']} times.",
            )

    for uuid in sorted(regular, key=lambda u: name[u]):
        minutes = watched.get(uuid, 0)
        if providers_n.get(uuid) == 1 and not others.get(uuid) and minutes:
            only = watched_provider.get(uuid, Counter()).most_common(1)
            via = f" (only {only[0][0]})" if only and only[0][0] else ""
            add(
                "single_provider",
                name[uuid],
                minutes,
                f"Add a second Provider's Source to {name[uuid]}{via}: watched {round(minutes)} min.",
            )
        if uuid in sources and not sources[uuid]:
            # Nothing can be watched on it, so it has no watched minutes to rank by: it ranks as
            # LOW_VIEWING_HOURS of viewing, the least that judges a Provider.
            add(
                "unsourced", name[uuid], settings.low_viewing_hours * 60, f"Add a Source to {name[uuid]}, or delete it."
            )
        if not assigned.get(uuid) or not reach.get(uuid):
            add("no_guide", name[uuid], minutes, f"Fix the guide data for {name[uuid]}.")
    watched_by_guide = Counter()
    for labels, _ in _latest(prom, CHANNEL_GUIDE_REACH, end):
        watched_by_guide[labels.get("guide_source", "")] += watched.get(labels.get("channel_uuid"), 0)
    for g in data["guide_sources"]:
        if g["error_minutes"] > settings.guide_error_hours * 60:
            add(
                "guide_error",
                g["name"],
                watched_by_guide[g["name"]],
                f"Fix Guide Source {g['name']}: in error for {g['error_minutes'] / 60:.0f} h this week.",
            )
        low, norm = g["reach_hours"], g["reach_norm_hours"]
        if low is not None and norm is not None and norm - low >= GUIDE_REACH_DROP_HOURS:
            add(
                "guide_reach",
                g["name"],
                watched_by_guide[g["name"]],
                f"Check Guide Source {g['name']}: its guide reached only {low:.0f} h ahead this week, against a Norm "
                f"of {norm:.0f} h.",
            )

    items.sort(key=lambda i: (-i["impact"], RULE_ORDER.index(i["rule"]), i["subject"]))
    shown, rest = items[: settings.worklist_max], items[settings.worklist_max :]
    return {"items": shown, "more": dict(Counter(i["rule"] for i in rest))}


def is_quiet(data, settings):
    trouble = any(
        p["buffering_minutes"]
        or p["slow_minutes"]
        or p["failovers_away"]
        or p["connect_failures"]
        or p["refresh_error_minutes"]
        for p in data["providers"]
    )
    trouble = trouble or any(g["error_minutes"] for g in data["guide_sources"])
    trouble = trouble or any((e["healthy_share"] or 0) < settings.event_healthy_min for e in data["events"])
    return not (trouble or data["partial"] or data["worklist"]["items"] or data["worklist"]["more"])


def norm_break(start, end, tz, breaks):
    """The latest Measurement Break up to the week's end, if the Norm weeks before `start` reach back past it."""
    week = end - start
    dated = [(datetime.combine(day, time(0), tz).timestamp(), day, reason) for day, reason in breaks]
    past = [b for b in dated if b[0] < end]
    if not past:
        return None
    at, day, reason = max(past)
    if at <= start - NORM_WEEKS * week:
        return None
    # The first week whose Norm weeks all follow the break, and the day its report covers up to.
    weeks = math.ceil((at + NORM_WEEKS * week - start) / week)
    first_report = datetime.fromtimestamp(start + (weeks + 1) * week, tz).date()
    return {"date": day.isoformat(), "reason": reason, "norms_from": first_report.isoformat()}


def _withhold_norms(data):
    for p in data["providers"]:
        p["norm_healthy_share"] = p["norm_per_hour"] = p["norm_stalled_share"] = None
    for g in data["guide_sources"]:
        g["reach_norm_hours"] = None


def build(prom, start, end, tz, settings):
    """The report for (start, end] as plain data."""
    data = {
        "week": {
            "start": datetime.fromtimestamp(start, tz).date().isoformat(),
            "end": (datetime.fromtimestamp(end, tz) - timedelta(days=1)).date().isoformat(),
        }
    }
    data.update(headline(prom, start, end, settings))
    data["empty"] = data["coverage"] < settings.coverage_empty
    data["providers"] = providers(prom, start, end, settings)
    data["events"] = events(prom, start, end, tz, settings)
    data["guide_sources"] = guide_sources(prom, start, end)
    guides = {g["name"]: g for g in data["guide_sources"]}
    for p in data["providers"]:
        g = guides.get(p["name"])
        p["guide"] = (
            {"status": g["status"], "error_minutes": g["error_minutes"], "coverage": g["coverage"]} if g else None
        )
    data["norm_break"] = norm_break(start, end, tz, settings.measurement_breaks)
    if data["norm_break"]:
        _withhold_norms(data)
    data["worklist"] = worklist(prom, start, end, data, settings)
    data["quiet"] = is_quiet(data, settings)
    return data
