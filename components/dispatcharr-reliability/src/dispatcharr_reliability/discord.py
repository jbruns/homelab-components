"""The report data as Discord webhook messages, within Discord's limits, and sending them."""

import json
import urllib.request
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from dispatcharr_reliability.events import SPEED_BAND_NAMES as SPEED_BANDS

DESCRIPTION_MAX = 4096
MESSAGE_MAX = 6000
EMBEDS_MAX = 10
EVENTS_MAX = 15
COLOR_OK, COLOR_INFO, COLOR_WARN = 0x2ECC71, 0x3498DB, 0xE67E22

MORE = {  # (one, several)
    "expiry": ("Provider expiring soon", "Providers expiring soon"),
    "connection_limit": ("Provider at its connection limit", "Providers at their connection limit"),
    "reorder_sources": ("Channel to reorder", "Channels to reorder"),
    "event": ("Event below its healthy threshold", "Events below their healthy threshold"),
    "single_provider": ("Single-Provider Channel", "Single-Provider Channels"),
    "unsourced": ("Unsourced Channel", "Unsourced Channels"),
    "no_guide": ("Channel without guide data", "Channels without guide data"),
    "guide_error": ("Guide Source in error", "Guide Sources in error"),
    "guide_reach": ("Guide Source publishing less far ahead", "Guide Sources publishing less far ahead"),
}
PARTIAL = " (partial data)"


def _pct(share):
    return "n/a" if share is None else f"{share * 100:.0f}%"


def _plural(n, word, plural=None):
    return f"{n} {word if n == 1 else plural or word + 's'}"


def _week_title(week):
    start, end = date.fromisoformat(week["start"]), date.fromisoformat(week["end"])
    if start.month == end.month:
        return f"{start.day}–{end.day} {end:%b %Y}"
    return f"{start.day} {start:%b}–{end.day} {end:%b %Y}"


def _day(iso):
    return f"{date.fromisoformat(iso):%-d %b}"


def _headline(data):
    d = data["dispatcharr"]
    memory = f", peak memory {_pct(d['peak_memory'])}" if d.get("peak_memory") is not None else ""
    text = (
        f"Data covers {data['coverage'] * 100:.1f}% of the week. "
        f"Dispatcharr {data['dispatcharr']['availability'] * 100:.1f}% available, "
        f"{_plural(d['restarts'], 'restart')}{memory}."
    )
    if len(d.get("versions") or []) > 1:
        text += f" Dispatcharr changed version this week: {' → '.join(d['versions'])}."
    if data.get("norm_break"):
        b = data["norm_break"]
        text += (
            f"\nNo Norms until the report of {_day(b['norms_from'])}: figures are measured differently from "
            f"{_day(b['date'])} "
            f"({b['reason']})."
        )
    return text


def _versus(norm, text, no_norm):
    """ " (Norm …)" for a figure, " (no Norm)" within four weeks of a Measurement Break, or nothing without one."""
    if no_norm:
        return " (no Norm)"
    return f" (Norm {text(norm)})" if norm is not None else ""


def _provider_line(p, no_norm=False):
    base = _versus(p.get("norm_healthy_share"), _pct, no_norm)
    rate = f", {p['unhealthy_per_hour']:.1f} unhealthy min per hour" if p.get("unhealthy_per_hour") is not None else ""
    head = f"**{p['name']}**: {p['watched_minutes'] / 60:.1f} h watched, {_pct(p['healthy_share'])} healthy{base}{rate}"
    now_rates, past_rates = p.get("per_hour"), p.get("norm_per_hour")

    def rate_norm(key):
        return past_rates[key] if past_rates and not no_norm else 0

    def vs(key, unit="/h", places=1):
        """This week's rate per watched hour against its Norm, when there is something to say."""
        if p["low_viewing"] or not now_rates or not (now_rates[key] or rate_norm(key)):
            return ""
        rate = lambda value: f"{value:.{places}f}{unit}"  # noqa: E731
        return f", {rate(now_rates[key])}" + _versus(past_rates[key] if past_rates else None, rate, no_norm)

    parts = [
        f"buffering {p['buffering_minutes']} min" + vs("buffering_minutes"),
        f"slow {p['slow_minutes']} min" + vs("slow_minutes"),
        _plural(p["failovers_away"], "failover") + " away" + vs("failovers_away"),
        _plural(p["connect_failures"], "connect failure") + vs("connect_failures"),
    ]
    # The newer figures show when there is something this week or in their Norm.
    if p.get("repeat_buffering") or rate_norm("repeat_buffering"):
        parts.append(f"repeat buffering {p['repeat_buffering']}" + vs("repeat_buffering"))
    trips = p.get("speed_at_trip") or {}
    norm_stalled = None if no_norm else p.get("norm_stalled_share")
    if any(trips.values()) or norm_stalled is not None:
        bands = ", ".join(f"{trips[band]} {band}" for band in SPEED_BANDS if trips.get(band)) or "none"
        share = f", stalled {_pct(p.get('stalled_share'))}" + _versus(p.get("norm_stalled_share"), _pct, no_norm)
        parts.append(
            f"at trip {bands}" + (share if p.get("stalled_share") is not None or norm_stalled is not None else "")
        )
    if p.get("failover_buffering_seconds") or rate_norm("failover_buffering_seconds"):
        parts.append(
            f"{p['failover_buffering_seconds']} s buffering before failover"
            + vs("failover_buffering_seconds", " s/h", places=0)
        )
    if p.get("peak_connection_usage") is not None:
        parts.append(f"peak {_pct(p['peak_connection_usage'])} of connections")
    if p["minutes_at_limit"]:
        parts.append(f"{p['minutes_at_limit']} min at the connection limit")
    if p["refresh_error_minutes"]:
        parts.append(f"{p['refresh_error_minutes']} min in refresh error")
    if p.get("streams") is not None:
        change = f" ({p['streams_change']:+d})" if p.get("streams_change") else ""
        parts.append(f"{p['streams']} streams{change}")
    if p.get("expires_in_days") is not None:
        parts.append(f"expires in {p['expires_in_days']:g} days")
    if p.get("guide"):
        g = p["guide"]
        parts.append("guide ok" if g["status"] == "success" and not g["error_minutes"] else f"guide {g['status']}")
    if p["low_viewing"]:
        parts.append("too little viewing to judge")
    return head + "\n" + ", ".join(parts)


def _event_line(e):
    start, end = datetime.fromisoformat(e["start"]), datetime.fromisoformat(e["end"])
    parts = [f"{e['watched_minutes']} min", f"{_pct(e['healthy_share'])} healthy"]
    if e["buffering_minutes"]:
        parts.append(f"{e['buffering_minutes']} min buffering")
    if e["failovers"]:
        parts.append(_plural(e["failovers"], "failover"))
    if e["manual_switches"]:
        parts.append(_plural(e["manual_switches"], "manual switch", "manual switches"))
    parts.append(", ".join(e["providers"]) or "no Provider")
    if e["single_provider"]:
        parts.append("single Provider")
    channels = ", ".join(c["name"] for c in e["channels"])
    return f"**{e['title']}**, {start:%a %-d %b %H:%M}–{end:%H:%M}: " + ", ".join(parts) + f"\non {channels}"


def _guide_line(g, no_norm=False):
    parts = [g["status"] or "unknown"]
    if g["error_minutes"]:
        parts.append(f"{g['error_minutes'] / 60:.0f} h in error")
    if g.get("max_staleness_hours") is not None:
        parts.append(f"up to {g['max_staleness_hours']:.0f} h stale")
    parts.append(f"guide data for {g['covered']} of {g['channels']} Channels")
    if g.get("reach_hours") is not None:
        norm = g.get("reach_norm_hours")
        parts.append(f"reach {g['reach_hours']:.0f} h at its lowest" + _versus(norm, lambda h: f"{h:.0f} h", no_norm))
    return f"**{g['name']}**: " + ", ".join(parts)


def _fit(lines, noun, limit=DESCRIPTION_MAX):
    """Join lines into a description no longer than `limit`, ending with a count of what did not fit."""
    out = []
    for i, line in enumerate(lines):
        tail = f"\n… and {len(lines) - i} more {noun}"
        if len("\n".join([*out, line])) + len(tail) > limit:
            return "\n".join([*out, tail.strip()])
        out.append(line)
    return "\n".join(out)


def _grafana_link(grafana_url, week, tz):
    start = datetime.combine(date.fromisoformat(week["start"]), time(0), tz)
    end = datetime.combine(date.fromisoformat(week["end"]) + timedelta(days=1), time(0), tz)
    sep = "&" if "?" in grafana_url else "?"
    return f"{grafana_url}{sep}from={int(start.timestamp() * 1000)}&to={int(end.timestamp() * 1000)}"


def render(data, grafana_url="", tz_name="UTC"):
    """The report as a list of Discord webhook payloads."""
    title = f"Live TV reliability, {_week_title(data['week'])}"
    head = {"title": title, "color": COLOR_INFO}
    if grafana_url:
        head["url"] = _grafana_link(grafana_url, data["week"], ZoneInfo(tz_name))
    if data.get("empty"):
        head.update(
            color=COLOR_WARN,
            description=f"No reliability data for {_week_title(data['week'])}: the figures cover only "
            f"{data['coverage'] * 100:.1f}% of the week.",
        )
        return [{"embeds": [head]}]
    if data["quiet"]:
        watched = sum(p["watched_minutes"] for p in data["providers"])
        healthy = sum(p["healthy_minutes"] for p in data["providers"])
        share = healthy / watched if watched else 1
        head.update(
            color=COLOR_OK,
            description=f"All clear: {watched / 60:.1f} h watched, {_pct(share)} healthy. " + _headline(data),
        )
        return [{"embeds": [head]}]
    lead = (
        f"⚠️ Partial data: the figures cover only {data['coverage'] * 100:.1f}% of the week.\n"
        if data["partial"]
        else ""
    )
    head.update(description=lead + _headline(data), color=COLOR_WARN if data["partial"] else COLOR_INFO)
    embeds = [head]
    no_norm = bool(data.get("norm_break"))
    if data["providers"]:
        embeds.append(
            {
                "title": "Providers",
                "description": _fit([_provider_line(p, no_norm) for p in data["providers"]], "Providers"),
            }
        )
    if data["events"]:
        lines = [_event_line(e) for e in data["events"][:EVENTS_MAX]]
        hidden = len(data["events"]) - len(lines)
        if hidden > 0:
            lines.append(f"… and {hidden} more Events")
        embeds.append({"title": "Events", "description": _fit(lines, "Events")})
    if data["guide_sources"]:
        embeds.append(
            {
                "title": "Guide Sources",
                "description": _fit([_guide_line(g, no_norm) for g in data["guide_sources"]], "Guide Sources"),
            }
        )
    work = [f"{i}. {item['text']}" for i, item in enumerate(data["worklist"]["items"], 1)]
    if data["worklist"]["more"]:
        work.append(
            "Also: "
            + ", ".join(f"{n} {MORE[rule][0 if n == 1 else 1]}" for rule, n in sorted(data["worklist"]["more"].items()))
        )
    if work:
        embeds.append({"title": "Worklist", "description": _fit(work, "actions")})
    if data["partial"]:  # every figure below the headline's warning is partial too
        for embed in embeds[1:]:
            embed["title"] += PARTIAL
    return _messages(embeds)


def _size(embed):
    return len(embed.get("title", "")) + len(embed.get("description", ""))


def _messages(embeds):
    messages, current = [], []
    for embed in embeds:
        if current and (len(current) == EMBEDS_MAX or sum(map(_size, current)) + _size(embed) > MESSAGE_MAX):
            messages.append({"embeds": current})
            current = []
        current.append(embed)
    if current:
        messages.append({"embeds": current})
    return messages


class SendError(Exception):
    """Discord refused or could not be reached after `sent` messages had been delivered."""

    def __init__(self, sent, cause):
        super().__init__(f"{type(cause).__name__} after {sent} delivered")
        self.sent, self.cause = sent, cause


def send(messages, webhook_url, timeout):
    """Post each message; on the first failure raises SendError saying how many were delivered."""
    for sent, message in enumerate(messages):
        request = urllib.request.Request(
            webhook_url,
            data=json.dumps(message).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "dispatcharr-reliability"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                if response.status >= 300:
                    raise RuntimeError(f"Discord answered {response.status}")
        except Exception as e:  # its message may carry the webhook URL; callers print only the type
            raise SendError(sent, e) from None
