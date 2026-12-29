import base64
import json
import re
import threading
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class _Server:
    """A stand-in HTTP server on a free port: .url, .requests (method, path, headers, body)."""

    def __init__(self, respond):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                outer.requests.append((self.command, self.path, dict(self.headers), body))
                code, payload = respond(self.command, self.path, self.headers, body)
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _handle

            def log_message(self, *args):
                pass

        self.requests = []
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def http_server():
    """http_server(respond) -> server; respond(method, path, headers, body) -> (status, json-able or bytes)."""
    servers = []

    def start(respond):
        server = _Server(respond)
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.close()


@pytest.fixture
def fake_dispatcharr(http_server):
    """fake_dispatcharr(data, api_key) -> server serving `data` ({path: json}) to requests with that X-API-Key.

    A key with a query string matches only that exact request; other paths are matched without their query string,
    except `/api/channels/streams/`, which is paged by `page`, and `/api/epg/grid/?start=…&end=…`, which answers the
    programs overlapping that window, as Dispatcharr 0.35.1 does (`end_time > start` and `start_time < end`).
    """

    def start(data, api_key="key", page_size=2):
        def respond(method, path, headers, body):
            if headers.get("X-API-Key") != api_key:
                return 401, {"detail": "Invalid API key"}
            parsed = urllib.parse.urlsplit(path)
            query = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/api/epg/grid/" and path not in data and "start" in query and "end" in query:
                lo, hi = (datetime.fromisoformat(query[k][0].replace("Z", "+00:00")) for k in ("start", "end"))
                return 200, {
                    "data": [
                        p
                        for p in data[parsed.path]["data"]
                        if datetime.fromisoformat(p["end_time"].replace("Z", "+00:00")) > lo
                        and datetime.fromisoformat(p["start_time"].replace("Z", "+00:00")) < hi
                    ]
                }
            if parsed.path == "/api/channels/streams/":
                page = int(query.get("page", ["1"])[0])
                rows = data[parsed.path]
                chunk = rows[(page - 1) * page_size : page * page_size]
                more = page * page_size < len(rows)
                return 200, {
                    "count": len(rows),
                    "next": f"{parsed.path}?page={page + 1}" if more else None,
                    "previous": None,
                    "results": chunk,
                }
            if path in data:
                return 200, data[path]
            if parsed.path in data:
                return 200, data[parsed.path]
            return 404, {"detail": "Not found."}

        return http_server(respond)

    return start


_SAMPLE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})? (\S+)$")
_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


class Samples:
    """Parsed Prometheus text. Fails on a malformed sample line."""

    def __init__(self, text):
        self.text = text
        self._samples = {}
        for line in text.splitlines():
            if not line or line.startswith("#"):
                continue
            match = _SAMPLE.match(line)
            assert match, f"malformed sample line: {line!r}"
            name, labels, value = match.groups()
            pairs = frozenset((k, v.replace('\\"', '"').replace("\\\\", "\\")) for k, v in _LABEL.findall(labels or ""))
            self._samples[(name, pairs)] = float(value)

    def value(self, name, **labels):
        """The value of the sample with exactly these labels, or None."""
        return self._samples.get((name, frozenset(labels.items())))

    def series(self, name):
        """Every sample of `name` as [(labels dict, value)]."""
        return [(dict(labels), value) for (n, labels), value in self._samples.items() if n == name]


@pytest.fixture
def samples():
    """samples(text) -> Samples of a /metrics body."""
    return Samples


@pytest.fixture
def scrape():
    """scrape(url) -> Samples of GET url."""
    import urllib.request

    def get(url):
        with urllib.request.urlopen(url, timeout=10) as response:
            return Samples(response.read().decode())

    return get


_FUNC = re.compile(
    r"^(sum_over_time|max_over_time|min_over_time|avg_over_time|last_over_time)\((.+)\[(\d+)s(?::(\d+)s)?\]\)$"
)


@pytest.fixture
def fake_prometheus(http_server):
    """fake_prometheus(data) -> server answering /api/v1/query and /api/v1/query_range from `data`.

    `data` maps a series selector, exactly as the component writes it, to [(labels, {unix_ts: value})]. It evaluates
    the only query shapes the component sends: a bare selector, `sum_over_time(sel[Rs:Ss])`,
    `max_over_time`, `min_over_time` and `avg_over_time` of the same shape, and `last_over_time(sel[Rs])` as instant
    queries, and a bare selector as a range
    query. Samples sit on exact timestamps; a subquery or range point reads the sample at exactly its timestamp.
    """

    def vector(rows):
        return {
            "status": "success",
            "data": {
                "resultType": "vector",
                "result": [{"metric": labels, "value": [t, str(v)]} for labels, t, v in rows],
            },
        }

    def respond(method, path, headers, body):
        if auth is not None and headers.get("Authorization") != auth:
            return 401, {"status": "error", "error": "unauthorized"}
        parsed = urllib.parse.urlsplit(path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query or body.decode()).items()}
        expr = q["query"]
        if parsed.path == "/api/v1/query_range":
            start, end, step = float(q["start"]), float(q["end"]), float(q["step"])
            result = []
            for labels, points in data.get(expr, []):
                values = [[t, str(points[t])] for t in sorted(points) if start <= t <= end and (t - start) % step == 0]
                if values:
                    result.append({"metric": labels, "values": values})
            return 200, {"status": "success", "data": {"resultType": "matrix", "result": result}}
        at = float(q["time"])
        match = _FUNC.match(expr)
        if not match:
            rows = []
            for labels, points in data.get(expr, []):
                recent = [t for t in points if at - 300 < t <= at]
                if recent:
                    rows.append((labels, at, points[max(recent)]))
            return 200, vector(rows)
        func, selector, rng, step = match.group(1), match.group(2), int(match.group(3)), match.group(4)
        rows = []
        for labels, points in data.get(selector, []):
            inside = [t for t in points if at - rng < t <= at and (step is None or t % int(step) == 0)]
            if not inside:
                continue
            if func == "sum_over_time":
                value = sum(points[t] for t in inside)
            elif func == "max_over_time":
                value = max(points[t] for t in inside)
            elif func == "min_over_time":
                value = min(points[t] for t in inside)
            elif func == "avg_over_time":
                value = sum(points[t] for t in inside) / len(inside)
            else:
                value = points[max(inside)]
            rows.append((labels, at, value))
        return 200, vector(rows)

    def start(series, basic_auth=None):
        """basic_auth=(user, password) makes every request without those credentials fail with 401."""
        nonlocal data, auth
        data = series
        if basic_auth:
            auth = "Basic " + base64.b64encode(f"{basic_auth[0]}:{basic_auth[1]}".encode()).decode()
        return http_server(respond)

    data, auth = {}, None
    return start


def _load_reportdata():
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("reportdata", Path(__file__).with_name("reportdata.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def rd():
    """The series builders in reportdata.py."""
    return _load_reportdata()
