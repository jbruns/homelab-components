"""Counters for the events Dispatcharr Connect pushes to the component.

Each event is counted against the party it blames: a failover or stream switch against the Provider switched away
from, any other channel event against the Provider playing, an M3U event against its account, and an EPG event
against its Guide Source. Credentials in stream URLs are never read.
"""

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
LABELS = ("event", "provider", "guide_source", "channel_uuid", "channel_name", "reason")


def labels_for(event, details):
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
    }
    return tuple((name, str(values[name])) for name in LABELS)


class EventCounts:
    def __init__(self):
        self._lock = threading.Lock()
        self._counts, self._dropped = {}, {}

    def record(self, event, details):
        labels = labels_for(event, details)
        with self._lock:
            self._counts[labels] = self._counts.get(labels, 0) + 1

    def drop(self, reason):
        with self._lock:
            self._dropped[reason] = self._dropped.get(reason, 0) + 1

    def counts(self):
        with self._lock:
            return dict(self._counts)

    def dropped(self):
        with self._lock:
            return dict(self._dropped)
