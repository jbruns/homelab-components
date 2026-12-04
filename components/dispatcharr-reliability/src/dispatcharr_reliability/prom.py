"""A minimal client for Prometheus's HTTP query API."""

import base64
import json
import urllib.parse
import urllib.request


class Prometheus:
    def __init__(self, url, timeout, username=None, password=None):
        self.url, self.timeout = url.rstrip("/"), timeout
        self.headers = {}
        if username:
            token = base64.b64encode(f"{username}:{password or ''}".encode()).decode()
            self.headers["Authorization"] = f"Basic {token}"

    def _get(self, path, params):
        request = urllib.request.Request(f"{self.url}{path}?{urllib.parse.urlencode(params)}", headers=self.headers)
        with urllib.request.urlopen(request, timeout=self.timeout) as r:
            body = json.load(r)
        if body.get("status") != "success":
            raise RuntimeError(f"Prometheus query failed: {body.get('error', 'unknown error')}")
        return body["data"]["result"]

    def query(self, expr, at):
        """[(labels, value)] for an instant query at unix time `at`."""
        return [
            (_labels(r["metric"]), float(r["value"][1]))
            for r in self._get("/api/v1/query", {"query": expr, "time": at})
        ]

    def query_range(self, expr, start, end, step):
        """[(labels, [(t, value)])] for a range query."""
        rows = self._get("/api/v1/query_range", {"query": expr, "start": start, "end": end, "step": step})
        return [(_labels(r["metric"]), [(float(t), float(v)) for t, v in r["values"]]) for r in rows]


def _labels(metric):
    return {k: v for k, v in metric.items() if k != "__name__"}
