"""The process: serves /metrics and /healthz, receives Dispatcharr Connect events, and sends the weekly report.

`python -m dispatcharr_reliability` runs it; `python -m dispatcharr_reliability healthcheck` probes /healthz.
"""

import hmac
import json
import sys
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

from dispatcharr_reliability import discord
from dispatcharr_reliability.events import COUNTED, EventCounts
from dispatcharr_reliability.inventory import DispatcharrApi, Guide, snapshot
from dispatcharr_reliability.metrics import render, render_inventory
from dispatcharr_reliability.prom import Prometheus
from dispatcharr_reliability.report import Settings, build, week_ending

MAX_EVENT_BYTES = 65536


def parse_event_body(body, content_type):
    """An event's details from a JSON or form-encoded body, or None if it is neither."""
    text = body.decode("utf-8", "replace")
    if "json" in content_type or text.lstrip().startswith("{"):
        try:
            details = json.loads(text)
        except ValueError:
            return None
        return details if isinstance(details, dict) else None
    try:
        return dict(urllib.parse.parse_qsl(text, keep_blank_values=True, strict_parsing=bool(text)))
    except ValueError:
        return None


def measurement_breaks(value):
    """((date, reason), ...) from `YYYY-MM-DD=reason;YYYY-MM-DD=reason`."""
    breaks = []
    for item in (part.strip() for part in value.split(";")):
        if not item:
            continue
        day, _, reason = item.partition("=")
        try:
            when = date.fromisoformat(day.strip())
        except ValueError:
            raise SystemExit(f"MEASUREMENT_BREAKS: expected YYYY-MM-DD=reason, got {item!r}") from None
        if not reason.strip():
            raise SystemExit(f"MEASUREMENT_BREAKS: expected YYYY-MM-DD=reason, got {item!r}")
        breaks.append((when, reason.strip()))
    return tuple(breaks)


def _flag(value):
    return str(value).strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Config:
    dispatcharr_url: str
    api_key: str
    providers: frozenset
    webhook_secret: str
    port: int
    timeout: float
    refresh_interval: float
    guide_refresh_interval: float
    guide_reach_days: int
    buffering_repeat_minutes: float
    report_enabled: bool
    prometheus_url: str
    tz: ZoneInfo
    tz_name: str
    settings: Settings
    discord_webhook_file: str
    grafana_url: str
    prometheus_username: str
    prometheus_password_file: str
    report_weekday: int
    report_hour: int
    retry_minutes: float

    @classmethod
    def from_env(cls, environ):
        api_key, secret = environ.get("DISPATCHARR_API_KEY"), environ.get("WEBHOOK_SECRET")
        if not api_key or not secret:
            raise SystemExit("DISPATCHARR_API_KEY and WEBHOOK_SECRET are required")
        providers = environ.get("PROVIDERS", "")
        return cls(
            dispatcharr_url=environ.get("DISPATCHARR_URL", "http://dispatcharr:9191").rstrip("/"),
            api_key=api_key,
            providers=frozenset(p.strip() for p in providers.split(",") if p.strip()),
            webhook_secret=secret,
            port=int(environ.get("PORT", "9105")),
            timeout=float(environ.get("TIMEOUT", "10")),
            refresh_interval=float(environ.get("REFRESH_INTERVAL", "600")),
            guide_refresh_interval=float(environ.get("GUIDE_REFRESH_INTERVAL", "3600")),
            guide_reach_days=int(environ.get("GUIDE_REACH_DAYS", "4")),
            buffering_repeat_minutes=float(environ.get("BUFFERING_REPEAT_MINUTES", "10")),
            report_enabled=_flag(environ.get("REPORT_ENABLED", "true")),
            prometheus_url=environ.get("PROMETHEUS_URL", "http://prometheus:9090").rstrip("/"),
            tz=ZoneInfo(environ.get("TZ", "UTC")),
            tz_name=environ.get("TZ", "UTC"),
            discord_webhook_file=environ.get("DISCORD_WEBHOOK_FILE", "/run/secrets/discord_webhook"),
            grafana_url=environ.get("GRAFANA_URL", ""),
            prometheus_username=environ.get("PROMETHEUS_USERNAME", ""),
            prometheus_password_file=environ.get("PROMETHEUS_PASSWORD_FILE", ""),
            report_weekday=int(environ.get("REPORT_WEEKDAY", "0")),
            report_hour=int(environ.get("REPORT_HOUR", "8")),
            retry_minutes=float(environ.get("REPORT_RETRY_MINUTES", "15")),
            settings=Settings(
                low_viewing_hours=float(environ.get("LOW_VIEWING_HOURS", "2")),
                coverage_partial=float(environ.get("COVERAGE_PARTIAL", "0.95")),
                coverage_empty=float(environ.get("COVERAGE_EMPTY", "0.1")),
                event_min_minutes=int(environ.get("EVENT_MIN_MINUTES", "20")),
                worklist_max=int(environ.get("WORKLIST_MAX", "5")),
                expiry_warn_days=float(environ.get("EXPIRY_WARN_DAYS", "14")),
                event_healthy_min=float(environ.get("EVENT_HEALTHY_MIN", "0.95")),
                guide_error_hours=float(environ.get("GUIDE_ERROR_HOURS", "24")),
                measurement_breaks=measurement_breaks(environ.get("MEASUREMENT_BREAKS", "")),
            ),
        )


def prometheus(config):
    """A Prometheus client, with basic auth when a username is configured."""
    password = None
    if config.prometheus_username and config.prometheus_password_file:
        with open(config.prometheus_password_file) as f:
            password = f.read().strip()
    return Prometheus(config.prometheus_url, config.timeout, config.prometheus_username or None, password)


@dataclass
class State:
    # The inventory's /metrics lines, rendered at each refresh: the Inventory itself is not kept.
    inventory_text: str | None = None
    guide: Guide | None = None
    api_up: bool = False
    last_refresh: float | None = None
    last_guide_refresh: float | None = None
    events: EventCounts = field(default_factory=EventCounts)
    last_report: float | None = None
    last_report_success: bool | None = None
    first_refresh: threading.Event = field(default_factory=threading.Event)


def refresh(config, state, now=None):
    """Read Dispatcharr once, and its guide data when GUIDE_REFRESH_INTERVAL has passed; on failure keep serving, with
    up 0. A failed guide read is tried again at the next refresh."""
    api = DispatcharrApi(config.dispatcharr_url, config.api_key, config.timeout)
    now = time.time() if now is None else now
    if state.last_guide_refresh is None or now - state.last_guide_refresh >= config.guide_refresh_interval:
        state.guide = None  # read it again; drop the old one first
    try:
        inventory, guide = snapshot(
            api, config.providers, datetime.fromtimestamp(now, UTC), state.guide, config.guide_reach_days
        )
        if guide is not state.guide:
            state.last_guide_refresh = now
        state.guide, state.inventory_text = guide, render_inventory(inventory)
        state.api_up, state.last_refresh = True, now
    except Exception as e:  # report down, keep serving
        print(f"Dispatcharr API read failed: {type(e).__name__}", file=sys.stderr, flush=True)
        state.api_up = False
    finally:
        state.first_refresh.set()


def _refresh_loop(config, state, stop):
    while not stop.is_set():
        refresh(config, state)
        stop.wait(config.refresh_interval)


LAST_REPORT = "dispatcharr_reliability_last_report_timestamp_seconds"


class Reporter:
    """Sends the report once per week at the configured local weekday and hour, retrying after a pause on failure."""

    def __init__(self, config, state):
        self.config, self.state, self.retry_at = config, state, None
        # Slots at or before this time are not sent: on a first start, the week before has no data.
        self.not_before = None
        # (slot, messages not yet delivered, week) after Discord refused part of a report.
        self.pending = None
        # Whether the last report time has been read from Prometheus: until it has, nothing is sent.
        self.recovered = False

    def start(self, now=None):
        """Recover when the last report was sent from Prometheus, so a restart does not send it twice.

        With no report in Prometheus at all (a first start), wait for the next slot rather than report a week
        there is no data for. If Prometheus cannot be read, each tick tries again before sending anything.
        """
        now = now or datetime.now(self.config.tz)
        try:
            rows = prometheus(self.config).query(f"last_over_time({LAST_REPORT}[{8 * 86400}s])", now.timestamp())
        except Exception as e:
            print(f"reading the last report time failed: {type(e).__name__}", file=sys.stderr, flush=True)
            return
        if rows:
            self.state.last_report = max(v for _, v in rows)
        else:
            self.not_before = self.due(now).timestamp()
        self.recovered = True

    def due(self, now):
        """The most recent scheduled send time at or before `now`."""
        local = now.astimezone(self.config.tz)
        days_back = (local.weekday() - self.config.report_weekday) % 7
        slot = (local - timedelta(days=days_back)).replace(
            hour=self.config.report_hour, minute=0, second=0, microsecond=0
        )
        return slot if slot <= local else slot - timedelta(days=7)

    def tick(self, now):
        if not self.recovered:
            self.start(now)
            if not self.recovered:
                return
        due = self.due(now)
        slot = due.timestamp()
        if self.state.last_report is not None and self.state.last_report >= slot:
            return
        if self.not_before is not None and slot <= self.not_before:
            return
        if self.retry_at is not None and now < self.retry_at:
            return
        messages = week = None
        try:
            if self.pending and self.pending[0] == slot:
                _, messages, week = self.pending
            else:
                start, end = week_ending(due.date(), self.config.tz)
                data = build(prometheus(self.config), start, end, self.config.tz, self.config.settings)
                messages, week = discord.render(data, self.config.grafana_url, self.config.tz_name), data["week"]
            discord.send(messages, read_webhook(self.config), self.config.timeout)
        except Exception as e:  # never print the webhook URL: it is a credential
            if isinstance(e, discord.SendError):
                self.pending = (slot, messages[e.sent :], week)  # a retry resumes; Discord has the rest
                e = e.cause
            print(
                f"sending the report failed: {type(e).__name__}; retrying in {self.config.retry_minutes:g} min",
                file=sys.stderr,
                flush=True,
            )
            self.state.last_report_success = False
            self.retry_at = now + timedelta(minutes=self.config.retry_minutes)
            return
        print(f"sent the report for {week['start']} to {week['end']}", flush=True)
        self.state.last_report, self.state.last_report_success = now.timestamp(), True
        self.retry_at = self.pending = None


def _report_loop(reporter, stop):
    reporter.start()
    while not stop.is_set():
        reporter.tick(datetime.now(reporter.config.tz))
        stop.wait(60)


def serve(config, state=None, start_threads=True):
    """An HTTP server on the configured port; the caller runs serve_forever().

    It starts the API refresher and, if enabled, the weekly report loop, unless `start_threads` is false.
    """
    state = state or State()
    state.events.repeat_seconds = config.buffering_repeat_minutes * 60
    stop = threading.Event()
    reporter = Reporter(config, state)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/metrics":
                state.first_refresh.wait(config.timeout)
                self._reply(200, render(state), "text/plain; version=0.0.4")
            elif self.path == "/healthz":
                self._reply(200, "ok\n", "text/plain")
            else:
                self._reply(404, "not found\n", "text/plain")

        def do_POST(self):
            event = self.path.removeprefix("/events/").split("?")[0]
            if not self.path.startswith("/events/"):
                return self._reply(404, "not found\n", "text/plain")
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(min(length, MAX_EVENT_BYTES))
            secret = self.headers.get("X-Webhook-Secret") or ""
            if not hmac.compare_digest(secret.encode(), config.webhook_secret.encode()):
                state.events.drop("unauthorized")
                return self._reply(401, "unauthorized\n", "text/plain")
            if event not in COUNTED:
                state.events.drop("unknown_event")
                return self._reply(400, "unknown event\n", "text/plain")
            details = parse_event_body(body, self.headers.get("Content-Type") or "")
            if details is None:
                state.events.drop("malformed")
                return self._reply(400, "malformed\n", "text/plain")
            state.events.record(event, details)
            self._reply(200, "ok\n", "text/plain")

        def _reply(self, code, text, content_type):
            body = text.encode()
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def shutdown(self):
            stop.set()
            super().shutdown()

    server = Server(("", config.port), Handler)
    server.state, server.reporter = state, reporter
    if start_threads:
        threading.Thread(target=_refresh_loop, args=(config, state, stop), daemon=True).start()
        if config.report_enabled:
            threading.Thread(target=_report_loop, args=(reporter, stop), daemon=True).start()
    else:
        state.first_refresh.set()
    return server


def healthcheck(config):
    """0 if this process answers on /healthz, without touching any upstream."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{config.port}/healthz", timeout=3) as response:
            return 0 if response.status == 200 else 1
    except OSError:
        return 1


USAGE = (
    "usage: python -m dispatcharr_reliability [healthcheck | report [--format data|discord] [--send]"
    " [--week-ending YYYY-MM-DD]]"
)


def report_command(config, args):
    """Print (or send) the report for the week ending at local midnight on --week-ending (default: the last one)."""
    options = {"--format": "discord", "--week-ending": None}
    send, i = False, 0
    while i < len(args):
        if args[i] == "--send":
            send, i = True, i + 1
        elif args[i] in options and i + 1 < len(args):
            options[args[i]], i = args[i + 1], i + 2
        else:
            print(USAGE, file=sys.stderr)
            return 2
    day = date.fromisoformat(options["--week-ending"]) if options["--week-ending"] else last_week_end(config)
    start, end = week_ending(day, config.tz)
    data = build(prometheus(config), start, end, config.tz, config.settings)
    if options["--format"] == "data":
        print(json.dumps(data, indent=2))
        return 0
    if options["--format"] != "discord":
        print(USAGE, file=sys.stderr)
        return 2
    messages = discord.render(data, config.grafana_url, config.tz_name)
    if not send:
        print(json.dumps(messages, indent=2, ensure_ascii=False))
        return 0
    try:
        send_report(config, data)
    except Exception as e:  # never print the webhook URL: it is a credential
        print(f"sending the report failed: {type(e).__name__}", file=sys.stderr)
        return 1
    return 0


def send_report(config, data):
    """Post the report to Discord; raises if Discord refuses or is unreachable."""
    discord.send(discord.render(data, config.grafana_url, config.tz_name), read_webhook(config), config.timeout)
    print(f"sent the report for {data['week']['start']} to {data['week']['end']}", flush=True)


def read_webhook(config):
    with open(config.discord_webhook_file) as f:
        return f.read().strip()


def last_week_end(config):
    """The most recent report day (REPORT_WEEKDAY) on or before today, local time."""
    today = datetime.now(config.tz).date()
    return today - timedelta(days=(today.weekday() - config.report_weekday) % 7)


def main(argv, environ):
    if argv == ["healthcheck"]:
        return healthcheck(Config.from_env({**environ, "DISPATCHARR_API_KEY": "-", "WEBHOOK_SECRET": "-"}))
    config = Config.from_env(environ)
    if argv[:1] == ["report"]:
        return report_command(config, argv[1:])
    if argv:
        print(USAGE, file=sys.stderr)
        return 2
    server = serve(config)
    print(f"serving /metrics and /events on :{config.port} for {config.dispatcharr_url}", flush=True)
    server.serve_forever()
    return 0
