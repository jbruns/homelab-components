"""Prometheus text exposition for the inventory, the event counters and the report status."""

from dispatcharr_reliability.inventory import ACCOUNT_STATUSES, GUIDE_STATUSES

P = "dispatcharr_reliability_"

HELP = {
    "up": ("gauge", "1 if the last read of Dispatcharr's API succeeded."),
    "last_refresh_timestamp_seconds": ("gauge", "When Dispatcharr's API was last read successfully."),
    "channel_info": ("gauge", "Each Channel, with its group and whether it is an event Channel (auto-created)."),
    "channel_sources": ("gauge", "Sources on the Channel."),
    "channel_providers": ("gauge", "Distinct Providers among the Channel's Sources."),
    "channel_other_sources": ("gauge", "Sources on the Channel from accounts that are not Providers."),
    "channel_guide_assigned": ("gauge", "1 if the Channel has guide data assigned."),
    "channel_guide_programs": ("gauge", "Guide programs on the Channel that have not ended, within the next day."),
    "live_program": ("gauge", "The live program airing now on the Channel, by the guide."),
    "provider_status": ("gauge", "1 for the Provider's current M3U refresh status."),
    "provider_streams": ("gauge", "Streams the Provider currently lists."),
    "provider_expiry_timestamp_seconds": ("gauge", "When the Provider's earliest subscription expires."),
    "guide_source_status": ("gauge", "1 for the Guide Source's current refresh status."),
    "guide_source_updated_timestamp_seconds": ("gauge", "When the Guide Source last changed state."),
    "guide_source_channels": ("gauge", "Channels whose guide data comes from the Guide Source."),
    "events_total": ("counter", "Events Dispatcharr pushed, by type, blamed Provider, Channel and reason."),
    "events_dropped_total": ("counter", "Pushed events that were not counted, by reason."),
    "last_report_timestamp_seconds": ("gauge", "When the last Reliability Report was sent successfully."),
    "last_report_success": ("gauge", "1 if the last attempt to send the Reliability Report succeeded."),
}


def _escape(value):
    return str(value).replace("\\", "\\\\").replace("\n", " ").replace('"', '\\"')


class Exposition:
    def __init__(self):
        self.lines, self._declared = [], set()

    def add(self, name, value, **labels):
        if name not in self._declared:
            kind, text = HELP[name]
            self.lines += [f"# HELP {P}{name} {text}", f"# TYPE {P}{name} {kind}"]
            self._declared.add(name)
        rendered = ",".join(f'{k}="{_escape(v)}"' for k, v in labels.items())
        number = str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)
        self.lines.append(f"{P}{name}{{{rendered}}} {number}" if labels else f"{P}{name} {number}")

    def text(self):
        return "\n".join(self.lines) + "\n"


def render(state):
    """The /metrics body from the current State (see app.State)."""
    out = Exposition()
    inventory = state.inventory
    out.add("up", 1 if state.api_up else 0)
    if state.last_refresh is not None:
        out.add("last_refresh_timestamp_seconds", float(state.last_refresh))
    if state.api_up and inventory is not None:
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
                out.add("channel_guide_programs", c.guide_programs, channel_uuid=c.uuid, guide_source=c.guide_source)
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
    for labels, count in sorted(state.events.counts().items()):
        out.add("events_total", count, **dict(labels))
    for reason, count in sorted(state.events.dropped().items()):
        out.add("events_dropped_total", count, reason=reason)
    if state.last_report is not None:
        out.add("last_report_timestamp_seconds", float(state.last_report))
    if state.last_report_success is not None:
        out.add("last_report_success", 1 if state.last_report_success else 0)
    return out.text()
