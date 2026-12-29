"""Prometheus text exposition for the inventory, the event counters and the report status."""

from dispatcharr_reliability.inventory import ACCOUNT_STATUSES, GUIDE_STATUSES

P = "dispatcharr_reliability_"
PROC_STATUS = "/proc/self/status"
# Process metrics, named like the client libraries' process_* metrics rather than with this component's prefix.
UNPREFIXED = {"process_resident_memory_bytes", "process_resident_memory_max_bytes"}

HELP = {
    "up": ("gauge", "1 if the last read of Dispatcharr's API succeeded."),
    "last_refresh_timestamp_seconds": ("gauge", "When Dispatcharr's API was last read successfully."),
    "last_guide_refresh_timestamp_seconds": ("gauge", "When the guide data was last read successfully."),
    "channel_info": ("gauge", "Each Channel, with its group and whether it is an event Channel (auto-created)."),
    "channel_sources": ("gauge", "Sources on the Channel."),
    "channel_providers": ("gauge", "Distinct Providers among the Channel's Sources."),
    "channel_other_sources": ("gauge", "Sources on the Channel from accounts that are not Providers."),
    "channel_guide_assigned": ("gauge", "1 if the Channel has guide data assigned."),
    "channel_guide_reach_hours": (
        "gauge",
        "Guide Reach: hours ahead of now the Channel's guide data extends, up to GUIDE_REACH_DAYS.",
    ),
    "live_program": ("gauge", "The live program airing now on the Channel, by the guide."),
    "provider_status": ("gauge", "1 for the Provider's current M3U refresh status."),
    "provider_streams": ("gauge", "Streams the Provider currently lists."),
    "provider_expiry_timestamp_seconds": ("gauge", "When the Provider's earliest subscription expires."),
    "guide_source_status": ("gauge", "1 for the Guide Source's current refresh status."),
    "guide_source_updated_timestamp_seconds": ("gauge", "When the Guide Source last changed state."),
    "guide_source_channels": ("gauge", "Channels whose guide data comes from the Guide Source."),
    "events_total": ("counter", "Events Dispatcharr pushed, by type, blamed Provider, Channel and reason."),
    "events_dropped_total": ("counter", "Pushed events that were not counted, by reason."),
    "failover_buffering_seconds_total": (
        "counter",
        "Seconds spent buffering before a buffering_timeout failover, by the Provider switched away from.",
    ),
    "last_report_timestamp_seconds": ("gauge", "When the last Reliability Report was sent successfully."),
    "last_report_success": ("gauge", "1 if the last attempt to send the Reliability Report succeeded."),
    "process_resident_memory_bytes": ("gauge", "Resident memory size in bytes."),
    "process_resident_memory_max_bytes": ("gauge", "Highest resident memory size in bytes since the process started."),
}


def _escape(value):
    return str(value).replace("\\", "\\\\").replace("\n", " ").replace('"', '\\"')


class Exposition:
    def __init__(self):
        self.lines, self._declared = [], set()

    def add(self, name, value, **labels):
        full = name if name in UNPREFIXED else P + name
        if name not in self._declared:
            kind, text = HELP[name]
            self.lines += [f"# HELP {full} {text}", f"# TYPE {full} {kind}"]
            self._declared.add(name)
        rendered = ",".join(f'{k}="{_escape(v)}"' for k, v in labels.items())
        number = str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)
        self.lines.append(f"{full}{{{rendered}}} {number}" if labels else f"{full} {number}")

    def text(self):
        return "\n".join(self.lines) + "\n"


def render_inventory(inventory):
    """The /metrics lines for an Inventory, rendered once per refresh so the Inventory itself need not be kept."""
    out = Exposition()
    for c in inventory.channels:
        out.add(
            "channel_info",
            1,
            channel_uuid=c.uuid,
            channel_number=c.number,
            channel_name=c.name,
            channel_group=c.group,
            event="1" if c.event else "0",
        )
    for name, attr in (
        ("channel_sources", "sources"),
        ("channel_providers", "providers"),
        ("channel_other_sources", "other_sources"),
    ):
        for c in inventory.channels:
            out.add(name, getattr(c, attr), channel_uuid=c.uuid)
    for c in inventory.channels:
        out.add("channel_guide_assigned", 1 if c.guide_source else 0, channel_uuid=c.uuid)
    for c in inventory.channels:
        if c.guide_source:
            out.add("channel_guide_reach_hours", c.guide_reach, channel_uuid=c.uuid, guide_source=c.guide_source)
    for c in inventory.channels:
        if c.live_title is not None:
            out.add("live_program", 1, channel_uuid=c.uuid, title=c.live_title)
    for p in inventory.providers:
        for status in ACCOUNT_STATUSES:
            out.add("provider_status", 1 if p.status == status else 0, provider=p.name, status=status)
    for p in inventory.providers:
        out.add("provider_streams", p.streams, provider=p.name)
    for p in inventory.providers:
        if p.expiry is not None:
            out.add("provider_expiry_timestamp_seconds", float(p.expiry), provider=p.name)
    for g in inventory.guide_sources:
        for status in GUIDE_STATUSES:
            out.add("guide_source_status", 1 if g.status == status else 0, guide_source=g.name, status=status)
    for g in inventory.guide_sources:
        if g.updated is not None:
            out.add("guide_source_updated_timestamp_seconds", float(g.updated), guide_source=g.name)
    for g in inventory.guide_sources:
        out.add("guide_source_channels", g.channels, guide_source=g.name)
    return out.text() if out.lines else ""


def process_memory(path=PROC_STATUS):
    """(resident bytes, highest resident bytes) of this process from Linux's status file, or None without one."""
    fields = {}
    try:
        with open(path) as f:
            for line in f:
                name, _, rest = line.partition(":")
                if name in ("VmRSS", "VmHWM"):
                    fields[name] = int(rest.split()[0]) * 1024
    except OSError:
        return None
    return (fields["VmRSS"], fields["VmHWM"]) if len(fields) == 2 else None


def render(state, status_path=PROC_STATUS):
    """The /metrics body from the current State (see app.State)."""
    out = Exposition()
    out.add("up", 1 if state.api_up else 0)
    if state.last_refresh is not None:
        out.add("last_refresh_timestamp_seconds", float(state.last_refresh))
    if state.last_guide_refresh is not None:
        out.add("last_guide_refresh_timestamp_seconds", float(state.last_guide_refresh))
    inventory = state.inventory_text if state.api_up and state.inventory_text else ""
    tail = Exposition()
    for labels, count in sorted(state.events.counts().items()):
        tail.add("events_total", count, **dict(labels))
    for reason, count in sorted(state.events.dropped().items()):
        tail.add("events_dropped_total", count, reason=reason)
    for labels, seconds in sorted(state.events.failover_buffering_seconds().items()):
        tail.add("failover_buffering_seconds_total", round(seconds, 3), **dict(labels))
    if state.last_report is not None:
        tail.add("last_report_timestamp_seconds", float(state.last_report))
    if state.last_report_success is not None:
        tail.add("last_report_success", 1 if state.last_report_success else 0)
    memory = process_memory(status_path)
    if memory:
        tail.add("process_resident_memory_bytes", memory[0])
        tail.add("process_resident_memory_max_bytes", memory[1])
    return out.text() + inventory + (tail.text() if tail.lines else "")
