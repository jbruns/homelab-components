"""Builders for the series a stand-in Prometheus serves to the report (see conftest.fake_prometheus)."""

from datetime import UTC, datetime

START = int(datetime(2026, 11, 23, tzinfo=UTC).timestamp())  # Monday 00:00
END = int(datetime(2026, 11, 30, tzinfo=UTC).timestamp())  # the following Monday 00:00
MIN = 60
WEEK = 7 * 24 * 60


def at(day, hour, minute=0):
    """Unix time of a minute in the reported week; day 0 is the Monday."""
    return START + ((day * 24 + hour) * 60 + minute) * MIN


def run(first, minutes, value=1, step=MIN):
    """{ts: value} for `minutes` consecutive minutes from `first`, sampled every `step` seconds."""
    return {first + i * MIN: value for i in range(minutes) if (i * MIN) % step == 0}


def channel(uuid, name, provider, number="1"):
    return {"channel_uuid": uuid, "channel_name": name, "channel_number": number, "provider": provider}


def counter(first_value_at, increments):
    """A counter series: {ts: running total} for [(ts, increment)], sampled each minute until END."""
    points, total, changes = {}, 0, dict(increments)
    for t in range(first_value_at, END + 1, MIN):
        total += changes.get(t, 0)
        points[t] = total
    return points
