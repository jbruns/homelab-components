"""Counters for the events Dispatcharr Connect pushes to the component.

Each event is counted against the party it blames: a failover or stream switch against the Provider switched away
from, any other channel event against the Provider playing, an M3U event against its account, and an EPG event
against its Guide Source. Credentials in stream URLs are never read.

From Dispatcharr 0.35, a channel_buffering event also carries `speed` (media time over wall time for the trailing
120 s when buffering started) and `since_last_buffering` (seconds since the last buffering event on the same Source),
and a channel_failover `duration` (seconds spent buffering before the switch). A buffering event is counted by its
speed band and by whether it repeats; `empty_for` is how long the buffer had been empty when it fired, not how long
buffering lasted, so it is not read. Events in the 0.34 shape count with speed "unknown" and as not repeating.
"""

import math
import threading

COUNTED = {
    "channel_start",
    "channel_stop",
    "channel_buffering",
    "channel_failover",
    "channel_reconnect",
    "channel_error",
    "stream_switch",
    "m3u_refresh",
    "m3u_error",
    "epg_refresh",
    "epg_error",
}
LABELS = ("event", "provider", "guide_source", "channel_uuid", "channel_name", "reason", "speed", "repeat")
SECONDS_LABELS = ("provider", "channel_uuid", "channel_name")
# Speed bands at the trip, by their lower bound: under 0.5 stalled, 0.5 to under 0.9 slow, 0.9 and above marginal.
SPEED_BANDS = ((0.9, "marginal"), (0.5, "slow"), (float("-inf"), "stalled"))
# Every value of the `speed` label, slowest first; "unknown" when the event carries no speed.
SPEED_BAND_NAMES = ("stalled", "slow", "marginal", "unknown")


def _number(value):
    """A finite number from an event field, or None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def speed_band(details):
    speed = _number(details.get("speed"))
    if speed is None:
        return "unknown"
    return next(band for floor, band in SPEED_BANDS if speed >= floor)


def labels_for(event, details, repeat_seconds):
    """The counter's labels for one event's details."""
    if event in ("channel_failover", "stream_switch"):
        provider = details.get("previous_provider_name") or ""
    elif event.startswith("m3u_"):
        provider = details.get("account_name") or ""
    elif event.startswith("epg_"):
        provider = ""
    else:
        provider = details.get("provider_name") or ""
    values = {
        "event": event,
        "provider": provider,
        "guide_source": (details.get("source_name") or "") if event.startswith("epg_") else "",
        "channel_uuid": details.get("channel_id") or "",
        "channel_name": details.get("channel_name") or "",
        "reason": details.get("error_type") or details.get("reason") or "",
        "speed": "",
        "repeat": "",
    }
    if event == "channel_buffering":
        since = _number(details.get("since_last_buffering"))
        values["speed"] = speed_band(details)
        values["repeat"] = "1" if since is not None and since < repeat_seconds else "0"
    return tuple((name, str(values[name])) for name in LABELS)


class EventCounts:
    def __init__(self, repeat_seconds=600):
        self._lock = threading.Lock()
        self._counts, self._dropped, self._seconds = {}, {}, {}
        self.repeat_seconds = repeat_seconds

    def record(self, event, details):
        labels = labels_for(event, details, self.repeat_seconds)
        duration = _number(details.get("duration"))
        buffered = event == "channel_failover" and details.get("reason") == "buffering_timeout" and duration
        with self._lock:
            self._counts[labels] = self._counts.get(labels, 0) + 1
            if buffered:
                key = tuple((name, value) for name, value in labels if name in SECONDS_LABELS)
                self._seconds[key] = self._seconds.get(key, 0) + duration

    def failover_buffering_seconds(self):
        """{labels: seconds spent buffering before buffering_timeout failovers}."""
        with self._lock:
            return dict(self._seconds)

    def drop(self, reason):
        with self._lock:
            self._dropped[reason] = self._dropped.get(reason, 0) + 1

    def counts(self):
        with self._lock:
            return dict(self._counts)

    def dropped(self):
        with self._lock:
            return dict(self._dropped)
