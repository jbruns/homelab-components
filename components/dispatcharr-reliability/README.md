# dispatcharr-reliability

Reliability data for [Dispatcharr](https://github.com/Dispatcharr/Dispatcharr) and the Providers behind it, plus a
weekly Reliability Report posted to Discord. One process does three jobs:

1. **Exporter.** It reads Dispatcharr's API every `REFRESH_INTERVAL`, and its guide data every
   `GUIDE_REFRESH_INTERVAL`, and serves `/metrics` with what Prometheus cannot otherwise see:
   - Channels with their Sources, Providers and Guide Reach
   - event Channels (the ones Dispatcharr creates automatically)
   - each Provider's catalogue status and expiry
   - each Guide Source's status
2. **Event receiver.** Dispatcharr Connect posts each channel, M3U and EPG event to `/events/<type>`. The component
   counts these events by Provider and Channel.
3. **Reporter.** Every week at `REPORT_WEEKDAY`/`REPORT_HOUR` local time, it reads the past week from Prometheus and
   posts the report to a Discord webhook.

A **Provider** is an M3U account that supplies live TV under a subscription. A **Source** is one stream on a Channel,
and a Channel plays its Sources in rank order. A Channel's **Guide Reach** is how far ahead of now its guide data
extends. A figure's **Norm** is its usual value over the four weeks before the reported one. A **Measurement Break**
is a date from which a figure is measured differently, so periods on either side of it cannot be compared. An
upgrade is not one unless it changes what a figure means.

## Why

Dispatcharr's community exporter plugin publishes only current state. It has no counters for failovers, buffering
or connection errors, and nothing for a Channel nobody is watching. It does not say which Provider each Source
belongs to, or which Channels have no Sources or no guide data. Dispatcharr records failovers, buffering and errors
as System Events, but keeps only the last 100 (by default) and shows them only to admins. Its Connect integrations
can push each event as it happens. No upstream or community tool turns these into per-Provider reliability over a
week, or reports it.

## Retire when

Dispatcharr or its exporter plugin ships Provider-level reliability history (counters of failovers, buffering and
connection errors by Provider) or scheduled reliability reports.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `DISPATCHARR_URL` | `http://dispatcharr:9191` | Base URL of Dispatcharr. |
| `DISPATCHARR_API_KEY` | `required` | API key of a standard-level Dispatcharr user (`X-API-Key`). |
| `PROVIDERS` | (empty) | Comma-separated M3U account names that are Providers. Empty: every account except Dispatcharr's built-in `custom`. |
| `WEBHOOK_SECRET` | `required` | Value every Connect delivery must send in its `X-Webhook-Secret` header. |
| `PORT` | `9105` | Port serving `/metrics`, `/healthz` and `/events/<type>`. |
| `TIMEOUT` | `10` | Seconds to wait for Dispatcharr, Prometheus and Discord. |
| `REFRESH_INTERVAL` | `600` | Seconds between reads of Dispatcharr's Channels, Sources, Providers and live programs. |
| `GUIDE_REFRESH_INTERVAL` | `3600` | Seconds between reads of its guide data, for Guide Reach. A failed read is retried at the next `REFRESH_INTERVAL`. |
| `GUIDE_REACH_DAYS` | `4` | Days ahead Guide Reach looks, and its cap. |
| `REPORT_ENABLED` | `true` | Send the weekly report from the running process. |
| `PROMETHEUS_URL` | `http://prometheus:9090` | Prometheus holding the recording rules below and this component's metrics. |
| `PROMETHEUS_USERNAME` | (empty) | Basic auth user for Prometheus. Empty: no auth. |
| `PROMETHEUS_PASSWORD_FILE` | (empty) | File holding that user's password. |
| `TZ` | `UTC` | Time zone for the report's week, its schedule and its times. |
| `REPORT_WEEKDAY` | `0` | Day to send the report, 0 = Monday. The week reported ends at local midnight starting that day. |
| `REPORT_HOUR` | `8` | Local hour to send the report. |
| `REPORT_RETRY_MINUTES` | `15` | Minutes to wait before retrying a failed send. |
| `DISCORD_WEBHOOK_FILE` | `/run/secrets/discord_webhook` | File holding the Discord webhook URL. |
| `GRAFANA_URL` | (empty) | Dashboard URL the report links to, with the week's `from`/`to` added. Empty: no link. |
| `LOW_VIEWING_HOURS` | `2` | Below this many watched hours a Provider is marked "too little viewing to judge". |
| `COVERAGE_PARTIAL` | `0.95` | Below this share of the week covered by data, the report is flagged partial. |
| `COVERAGE_EMPTY` | `0.1` | Below this share, the report is one "No reliability data" line instead of figures. |
| `EVENT_MIN_MINUTES` | `20` | Shortest watched window that counts as an Event. |
| `EVENT_HEALTHY_MIN` | `0.95` | An Event less healthy than this goes on the worklist. |
| `EXPIRY_WARN_DAYS` | `14` | A Provider expiring within this many days goes on the worklist. |
| `GUIDE_ERROR_HOURS` | `24` | A Guide Source in error longer than this in the week goes on the worklist. |
| `WORKLIST_MAX` | `5` | Most actions listed. The rest are counted by kind. |
| `BUFFERING_REPEAT_MINUTES` | `10` | A buffering event less than this long after the last one on the same Source counts as repeat buffering. |
| `MEASUREMENT_BREAKS` | (empty) | Measurement Breaks, `;`-separated, each `YYYY-MM-DD=reason` (`2026-12-28=Dispatcharr 0.35 stream analysis`). A Norm uses only the weeks after the latest one; a malformed entry stops the process. |

## Metrics

| Metric | Description |
|---|---|
| `dispatcharr_reliability_up` | 1 if the last API read succeeded. |
| `dispatcharr_reliability_last_refresh_timestamp_seconds` | When the API was last read successfully. |
| `dispatcharr_reliability_last_guide_refresh_timestamp_seconds` | When the guide data was last read successfully. |
| `dispatcharr_reliability_channel_info{channel_uuid,channel_number,channel_name,channel_group,event}` | Each Channel. `event="1"` for an auto-created event Channel. |
| `dispatcharr_reliability_channel_sources{channel_uuid}` | Sources on the Channel. 0 = Unsourced. |
| `dispatcharr_reliability_channel_providers{channel_uuid}` | Distinct Providers among its Sources. |
| `dispatcharr_reliability_channel_other_sources{channel_uuid}` | Sources from accounts that are not Providers. Single-Provider: providers 1, other 0. |
| `dispatcharr_reliability_channel_guide_assigned{channel_uuid}` | 1 if guide data is assigned. |
| `dispatcharr_reliability_channel_guide_reach_hours{channel_uuid,guide_source}` | Guide Reach: hours from now to the end of the Channel's last program, up to `GUIDE_REACH_DAYS` × 24. 0 for a Channel whose Guide Source has nothing still to come. Dispatcharr's synthetic programs (`id` starting `dummy-`) do not count. Only Channels with guide data. |
| `dispatcharr_reliability_live_program{channel_uuid,title}` | The live program airing now, by the guide. |
| `dispatcharr_reliability_provider_status{provider,status}` | 1 for the Provider's current M3U refresh status. |
| `dispatcharr_reliability_provider_streams{provider}` | Streams the Provider lists. |
| `dispatcharr_reliability_provider_expiry_timestamp_seconds{provider}` | Earliest subscription expiry. |
| `dispatcharr_reliability_guide_source_status{guide_source,status}` | 1 for the Guide Source's current status. |
| `dispatcharr_reliability_guide_source_updated_timestamp_seconds{guide_source}` | When it last changed state. |
| `dispatcharr_reliability_guide_source_channels{guide_source}` | Channels whose guide data comes from it. |
| `dispatcharr_reliability_events_total{event,provider,guide_source,channel_uuid,channel_name,reason,speed,repeat}` | Pushed events, counted against the party they blame (below). |
| `dispatcharr_reliability_failover_buffering_seconds_total{provider,channel_uuid,channel_name}` | Seconds spent buffering before each `buffering_timeout` failover (its `duration`), against the Provider switched away from. |
| `dispatcharr_reliability_events_dropped_total{reason}` | Deliveries not counted: `unauthorized`, `unknown_event`, `malformed`. |
| `dispatcharr_reliability_last_report_timestamp_seconds` | When the last report was sent. |
| `dispatcharr_reliability_last_report_success` | 1 if the last attempt succeeded. |
| `process_resident_memory_bytes` | The process's resident memory (Linux only). |
| `process_resident_memory_max_bytes` | Its highest resident memory since it started (Linux only). A refresh is shorter than a scrape interval, so size the memory limit from this one. |

Each event counts against the party it blames:
- `channel_failover` and `stream_switch`: the Provider switched *away from* (`previous_provider_name`).
- Any other channel event: the Provider playing (`provider_name`).
- `m3u_*`: its account. `epg_*`: its Guide Source.

`reason` is the event's `error_type` or `reason`. Stream URLs carry Provider credentials and are never read or logged.

`channel_buffering` events also carry, from Dispatcharr 0.35:
- `speed`: its band at the trip, from the event's `speed` (media time over wall time for the trailing 120 s).
  `stalled` is under 0.5, `slow` is 0.5 to under 0.9, `marginal` is 0.9 and above, and `unknown` means the field
  was absent.
- `repeat`: `1` when the event's `since_last_buffering` (seconds since the last buffering event on the same Source)
  is under `BUFFERING_REPEAT_MINUTES`, else `0`.

Events in the 0.34 shape count as `unknown` and `0`. The event's `empty_for` is how long the buffer had been empty
when it fired (about a second), not how long buffering lasted, so it is not read. Dispatcharr has no "buffering
ended" event.

## Events from Dispatcharr Connect

Dispatcharr's webhook integration posts an event's details without its type. Form-encoded is the default; JSON is
used when a payload template renders JSON. So each event type needs its own integration whose URL names the type.
For each of `channel_start`, `channel_stop`, `channel_buffering`, `channel_failover`, `channel_reconnect`,
`channel_error`, `stream_switch`, `m3u_refresh`, `m3u_error`, `epg_refresh` and `epg_error`:

1. Create a `webhook` integration (needs a Dispatcharr admin) with URL
   `http://<this component>:9105/events/<event>` and header `X-Webhook-Secret: <WEBHOOK_SECRET>`.
2. Subscribe it to that event, with no payload template.

Dispatcharr makes one POST per event, with a 10-second timeout and no retry. An event sent while this component is
down is lost, so count this component's uptime in the data coverage rule below.

## Recording rules the report reads

The consuming Prometheus defines these from the exporter plugin's metrics, this component's metrics, and its own
container and Probe metrics. Each per-Channel rule carries `channel_uuid`, `channel_number`, `channel_name` and `provider` (the exporter's
M3U account label). Each is 1 or 0 while the Channel is live with at least one viewer, and absent otherwise. The
report counts minutes by summing a rule at a one-minute step (`sum_over_time(rule[<range>:60s])`), so a dashboard
that sums the same rules shows the same figures.

| Rule | Meaning |
|---|---|
| `channel:dispatcharr_watched:bool` | The Channel is live with at least one viewer. |
| `channel:dispatcharr_buffering:bool` | Watched and in the `buffering` state. |
| `channel:dispatcharr_slow:bool` | Watched and below 0.95x real time: from Dispatcharr 0.35, media time received over wall time for the trailing 120 s, for every stream profile. |
| `channel:dispatcharr_healthy:bool` | Watched, not buffering and not slow. |
| `channel:dispatcharr_on_backup:bool` | Watched and playing a Source other than its first (`stream_index > 0`). |
| `channel:dispatcharr_healthy_on_backup:bool` | Healthy and on a backup. |
| `channel:dispatcharr_on_next:bool` | Watched and playing its second Source (`stream_index == 1`). |
| `channel:dispatcharr_healthy_on_next:bool` | Healthy and on its second Source. |
| `provider:dispatcharr_connection_usage:ratio{provider}` | Connections in use over the Provider's limit (Providers with a limit). |
| `dispatcharr:reliability_coverage:bool` | 1 while both the exporter plugin's scrape and this component are up. |
| `dispatcharr:uptime:bool` | Dispatcharr's Uptime. |
| `dispatcharr:memory_usage:ratio` | Dispatcharr's memory working set over its limit. |
| `dispatcharr:start_time:seconds` | Dispatcharr's container start time. A change is a restart. |
| `dispatcharr:events:increase1m` | Each `dispatcharr_reliability_events_total` series' increase in the minute, counting a reset or a new series from zero. Absent in minutes without events. |
| `dispatcharr:failover_buffering_seconds:increase1m` | The same for `dispatcharr_reliability_failover_buffering_seconds_total`. |
| `provider:dispatcharr_refresh_error:bool{provider}` | 1 while the Provider's M3U refresh is in error. |
| `provider:dispatcharr_streams:count{provider}` | Streams the Provider lists. |
| `provider:dispatcharr_expiry_timestamp_seconds:min{provider}` | The Provider's earliest subscription expiry. |
| `guide_source:dispatcharr_refresh_error:bool{guide_source}` | 1 while the Guide Source is in error. |
| `guide_source:dispatcharr_guide_reach_hours:median{guide_source}` | The Guide Source's typical reach: the median Guide Reach of its Channels, event Channels aside, that have a reach above zero. |

## The report

Sections, in order:

1. **Headline:** data coverage; Dispatcharr's Availability, restarts and peak memory. Below `COVERAGE_PARTIAL` the
   headline warns and every section's title says "partial data". Below `COVERAGE_EMPTY` the whole report is one
   "No reliability data" line.
   - A week in which Dispatcharr's version changed (the exporter plugin's `dispatcharr_info{version}`) is noted,
     so an undeclared Measurement Break is at least visible. The note changes no comparison.
   - Until the four weeks before the reported week all follow the latest Measurement Break, the headline gives
     its date and reason, and the date of the first report with Norms again. Every comparison then reads "no
     Norm".
2. **Providers:** one line per Provider, ranked worst first by unhealthy minutes per watched hour. Each line shows:
   - watched hours and healthy share, with its Norm
   - buffering and slow minutes, failovers away and connect failures, each also per watched hour against its Norm
   - the figures below show when this week or its Norm has any:
   - repeat buffering, per watched hour against its Norm
   - buffering events by speed band at the trip, with the share stalled (among those with a known speed) against
     its Norm
   - seconds spent buffering before failovers, per watched hour against its Norm
   - peak connection use and minutes at the limit
   - refresh-error minutes, and the stream count with its change over the week
   - expiry, and its Guide Source (the one with the Provider's name)
3. **Events:** each watched window of at least `EVENT_MIN_MINUTES` on an event Channel, or during a live program.
   - Windows on several Channels whose times touch (within 5 minutes) and whose titles match are one Event, judged
     as watched.
   - Moving between those Channels counts as a manual switch.
   - Titles that don't match stay separate Events.
4. **Guide Sources:** status, hours in error, worst staleness, how many of its Channels have a Guide Reach above
   zero, and its lowest typical reach in the week against its Norm (the mean over the 4 weeks before).
5. **Worklist:** at most `WORKLIST_MAX` actions, ranked by the watched minutes they affect:
   - expiry, and minutes at the connection limit
   - reordering the Sources of a Channel that played its second Source more, or more healthily, than its first
     over 4 weeks
   - Events below `EVENT_HEALTHY_MIN`
   - watched Single-Provider Channels, Unsourced Channels, and Channels without guide data
   - Guide Sources in error
   - Guide Sources whose lowest typical reach in the week was a day or more below its Norm

   A Guide Source's impact is the minutes watched on its Channels. An Unsourced Channel cannot be watched, so it
   ranks as `LOW_VIEWING_HOURS` of viewing. Event Channels are exempt from the Unsourced, Single-Provider and guide
   rules.

A week where nothing went wrong posts one all-clear line. A report spans as many messages as Discord's limits need:
10 embeds and 6,000 characters per message, and 4,096 per description.

On start, the process reads `dispatcharr_reliability_last_report_timestamp_seconds` back from Prometheus, so a
restart does not send the same week twice. With none there (a first start, or none in 8 days), it waits for the
next scheduled send rather than report a week it has no data for. If Discord refuses one message of several, the
retry sends only the messages not yet delivered. Alert on that timestamp growing older than 8 days once the
component has run that long, or on `dispatcharr_reliability_last_report_success == 0`.

## Commands

```sh
python -m dispatcharr_reliability                     # serve, refresh, receive events, send weekly
python -m dispatcharr_reliability healthcheck         # exit 0 if /healthz answers
python -m dispatcharr_reliability report              # print last week's Discord messages
python -m dispatcharr_reliability report --format data --week-ending 2026-11-30   # the figures as JSON
python -m dispatcharr_reliability report --send       # send last week's report now
```

## Memory

A refresh holds one window of the guide, one chunk of a response and the figures it keeps per Channel, so its memory
follows the number of Channels rather than the size of the guide. The guide is read in 6-hour windows of
`/api/epg/grid/`, and the guide-data list is read one row at a time. Each window and each page of streams is reduced
before the next is read. Between refreshes it keeps only the rendered metrics and, for each guide data a Channel
uses, its Guide Source and when its last program ends.

Measured from `process_resident_memory_max_bytes`, the image peaked under 40 MB over repeated guide reads against a
stand-in API with a large guide: 800 Channels, a program every 15 minutes (9 MB per window), 200,000 guide-data rows and
20,000 streams. A memory limit of `64M` holds for a guide of that size.

## Healthcheck

`healthcheck` exits 0 when the process answers on its own `/healthz`, which never calls an upstream. The image
declares it as its `HEALTHCHECK`; Compose should declare the same one (the Baseline):

```yaml
healthcheck:
  test: ["CMD", "/usr/bin/python3", "-m", "dispatcharr_reliability", "healthcheck"]
```

## Upstreams

| Upstream | Pinned in | Contract |
|---|---|---|
| Dispatcharr | [`upstreams.yaml`](upstreams.yaml) | Every endpoint below answers a standard-level API key, with the fields used. System Events are admin-only. A webhook integration with a header can subscribe to each counted event. |

The component reads these endpoints, all at standard level, as verified against Dispatcharr 0.35.1:
- `/api/channels/channels/`: `uuid`, `streams`, `auto_created`, `effective_*`
- `/api/channels/groups/`
- `/api/channels/streams/?page_size=1000&page=N`: `id`, `m3u_account`
- `/api/m3u/accounts/`: `status`, `earliest_expiration`
- `/api/epg/sources/`: `status`, `updated_at`
- `/api/epg/epgdata/`: `epg_source`, `tvg_id`
- `/api/epg/grid/?start=…&end=…`: the programs overlapping that window, keyed by `tvg_id`, with `id`, `end_time` and
  `is_live`; synthetic ones have an `id` starting `dummy-`

The event fields used are read from 0.35.1's source, since a Contract Test cannot make a stream buffer:
- `channel_buffering`: `speed`, `since_last_buffering` and `provider_name`. Connect adds `provider_name` from the
  event's stream and leaves out empty fields.
- `channel_failover`: `reason`, `duration` and `previous_provider_name`.

Dispatcharr deletes an auto-created Channel once its Provider drops the Source. Prometheus keeps the Channel's series
from while it existed, which is how the report still names it.
