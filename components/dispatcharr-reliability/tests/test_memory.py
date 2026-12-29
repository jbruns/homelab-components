"""Peak memory of a refresh follows the number of Channels, not the size of the guide.

A stand-in for Dispatcharr's API serves pre-encoded bodies, so the only allocations traced are the component's own.
"""

import io
import json
import tracemalloc
import urllib.parse
from datetime import UTC, datetime, timedelta

from dispatcharr_reliability.inventory import DispatcharrApi, snapshot

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
CHANNELS = 150


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


class RecordedApi(DispatcharrApi):
    """Answers each request from bytes encoded the first time that path was asked for, outside any trace."""

    def __init__(self, routes, programs):
        super().__init__("http://dispatcharr.invalid", "key", 10)
        self.routes, self.programs, self.bodies = routes, programs, {}

    def open(self, path):
        if path not in self.bodies:
            self.bodies[path] = json.dumps(self._answer(path)).encode()
        return io.BytesIO(self.bodies[path])

    def _answer(self, path):
        parsed = urllib.parse.urlsplit(path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        if parsed.path == "/api/epg/grid/":
            lo, hi = (query[k] for k in ("start", "end"))
            return {"data": [p for p in self.programs if p["end_time"] > lo and p["start_time"] < hi]}
        if parsed.path == "/api/channels/streams/":
            size, page = int(query["page_size"]), int(query["page"])
            rows = self.routes[parsed.path]
            more = page * size < len(rows)
            return {"next": "more" if more else None, "results": rows[(page - 1) * size : page * size]}
        return self.routes[parsed.path]


def guide(days, minutes):
    """CHANNELS Channels, each with programs of `minutes` minutes from an hour ago to `days` ahead."""
    programs = []
    for c in range(CHANNELS):
        start = NOW - timedelta(hours=1)
        while start < NOW + timedelta(days=days):
            end = start + timedelta(minutes=minutes)
            programs.append(
                {
                    "id": len(programs),
                    "tvg_id": f"c{c}.tv",
                    "title": f"Program {len(programs)}",
                    "sub_title": "An episode",
                    "description": "A description of the program, about as long as a real one tends to be. " * 2,
                    "is_live": False,
                    "start_time": iso(start),
                    "end_time": iso(end),
                }
            )
            start = end
    # Guide data for many more tvg_ids than Channels use, as a real guide has.
    epgdata = [{"id": i, "epg_source": 1, "tvg_id": f"c{i}.tv", "name": f"C {i}"} for i in range(CHANNELS * days * 4)]
    return programs, epgdata


def routes(epgdata):
    return {
        "/api/m3u/accounts/": [{"id": 1, "name": "prov-a", "status": "success"}],
        "/api/channels/groups/": [{"id": 1, "name": "G"}],
        "/api/channels/streams/": [{"id": i, "m3u_account": 1, "name": f"S {i}"} for i in range(5000)],
        "/api/channels/channels/": [
            {"uuid": f"u{c}", "name": f"C {c}", "streams": [c], "effective_epg_data_id": c} for c in range(CHANNELS)
        ],
        "/api/epg/sources/": [{"id": 1, "name": "prov-a", "status": "success"}],
        "/api/epg/epgdata/": epgdata,
    }


def peak(days, minutes):
    programs, epgdata = guide(days, minutes)
    api = RecordedApi(routes(epgdata), programs)
    snapshot(api, set(), now=NOW)  # encode every body before tracing
    tracemalloc.start()
    try:
        inventory, _ = snapshot(api, set(), now=NOW)
        return tracemalloc.get_traced_memory()[1], inventory, sum(len(b) for b in api.bodies.values())
    finally:
        tracemalloc.stop()


def test_peak_memory_does_not_grow_with_the_number_of_programs():
    small, inventory, small_bytes = peak(days=4, minutes=60)
    large, _, large_bytes = peak(days=8, minutes=15)
    assert large_bytes > 3 * small_bytes  # the bodies read really are several times the size
    assert {c.guide_reach for c in inventory.channels} == {96}
    assert large < small * 1.25, f"peak {large / 1e6:.1f} MB against {small / 1e6:.1f} MB"
