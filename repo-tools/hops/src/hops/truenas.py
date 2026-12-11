"""TrueNAS middleware: JSON-RPC 2.0 over a WebSocket (`wss://<HOPS_<NAME>_TRUENAS_URL host>/api/current`).

The connection, login, errors and redaction live here; feature modules (e.g. hops/snapshots.py) call
methods through `Client`. Never use the REST API (`/api/v2.0`): it is deprecated and raises alerts
on the Host.

- `load_config(repo_root, host, env)` reads the Host's `HOPS_<NAME>_TRUENAS_URL` and
  `HOPS_<NAME>_TRUENAS_API_KEY`. A Host without the `truenas` capability has no TrueNAS for hops, and
  commands that need one fail with a ConfigError (Unavailable).
- `Client(cfg).call(method, *params)` returns the method's result; `Client(cfg).job(...)` calls a
  method that starts a job and waits for the job's result. The client connects and logs in on first
  use (or `open()`); `close()` ends the connection. TrueNAS rate-limits logins (EBUSY), so a refused login is
  retried on a new connection after each of LOGIN_BACKOFF's pauses before the error is raised.
- The API key travels only inside the login message: never in an argv or a log, and it is replaced
  by [REDACTED] in every error hops raises.
- `redact(data, method)` masks credential-looking fields in a method's result before it is printed.
"""

import hashlib
import itertools
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from homelab_hosts import Host, env_prefix

from hops import config
from hops.errors import CallError, ConfigError, HopsError, HostTimeout

REDACTED = "[REDACTED]"
TIMEOUT = 30.0
JOB_POLL = 1.0
JOB_DONE = {"SUCCESS", "FAILED", "ABORTED"}
LOGIN_BACKOFF = (2.0, 4.0, 8.0, 16.0, 30.0)  # seconds between logins refused with EBUSY: 60 s in all


@dataclass(frozen=True)
class TrueNASConfig:
    url: str  # the WebSocket endpoint
    api_key: str = field(repr=False)
    verify: bool = True  # TLS certificate and host name
    key_name: str = "the API key"  # the .env key it came from, for error messages


class Unavailable(ConfigError):
    """The Host has no TrueNAS: hosts.yaml does not give it the truenas capability."""


def load_config(repo_root: Path, host: Host, env=None) -> TrueNASConfig:
    """The Host's TrueNAS endpoint and API key; Unavailable when the Host lacks the `truenas` capability."""
    if not host.has("truenas"):
        raise Unavailable(f"Host {host.name!r} has no TrueNAS: hosts.yaml does not give it the truenas capability")
    settings = config.truenas_settings(repo_root, host, env)
    url_key = env_prefix(host) + "TRUENAS_URL"
    url = urlsplit(settings.url)
    if url.scheme != "https" or not url.netloc:
        raise ConfigError(f"{url_key} must be an https:// URL, e.g. https://truenas.example")
    if "@" in url.netloc:
        raise ConfigError(
            f"{url_key} must not contain a user name or password; hops logs in with {env_prefix(host)}TRUENAS_API_KEY"
        )
    return TrueNASConfig(
        url=f"wss://{url.netloc}/api/current",
        api_key=settings.api_key,
        verify=not settings.insecure,
        key_name=env_prefix(host) + "TRUENAS_API_KEY",
    )


class Transport(Protocol):
    def send(self, text: str) -> None: ...
    def recv(self) -> str: ...
    def close(self) -> None: ...


Connect = Callable[..., Transport]  # connect(url, *, verify: bool, timeout: float) -> Transport


class TrueNASError(CallError):
    """A TrueNAS method returned an error."""

    def __init__(self, message: str, errname: str | None = None, method: str | None = None):
        super().__init__(message)
        self.errname = errname  # e.g. EACCES, ENOENT
        self.method = method


class Client:
    def __init__(
        self,
        cfg: TrueNASConfig,
        *,
        connect: Connect | None = None,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = TIMEOUT,
    ):
        self.cfg = cfg
        self._connect = connect or websocket_connect
        self._sleep = sleep
        self._timeout = timeout
        self._ids = itertools.count(1)
        self._ws: Transport | None = None

    def close(self) -> None:
        if self._ws is not None:
            ws, self._ws = self._ws, None
            ws.close()

    def open(self) -> None:
        """Connect and log in, unless connected already."""
        if self._ws is None:
            self._open()

    def call(self, method: str, *params):
        self.open()
        return self._rpc(method, list(params))

    def job(self, method: str, *params, timeout: float | None = None):
        """Call a method that starts a job; wait for it and return the job's result."""
        job_id = self.call(method, *params)
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            job = self.call("core.get_jobs", [["id", "=", job_id]], {"get": True})
            if job.get("state") == "SUCCESS":
                return job.get("result")
            if job.get("state") in JOB_DONE:
                raise TrueNASError(
                    self._scrub(
                        f"{method}: job {job_id} {job['state'].lower()}: {job.get('error') or 'no error message'}"
                    )
                )
            if deadline is not None and time.monotonic() >= deadline:
                raise HostTimeout(f"{method}: job {job_id} still {job.get('state')} after {timeout:g}s")
            self._sleep(JOB_POLL)

    def _open(self) -> None:
        for pause in (*LOGIN_BACKOFF, None):
            try:
                self._ws = self._connect(self.cfg.url, verify=self.cfg.verify, timeout=self._timeout)
            except HopsError as exc:
                raise type(exc)(self._scrub(str(exc))) from None
            try:
                accepted = self._rpc("auth.login_with_api_key", [self.cfg.api_key])
                break
            except TrueNASError as exc:
                self.close()
                if exc.errname != "EBUSY" or pause is None:
                    raise
                self._sleep(pause)
        if accepted is not True:
            self.close()
            raise HopsError(self._scrub(f"TrueNAS at {self.cfg.url} rejected {self.cfg.key_name}"))

    def _rpc(self, method: str, params: list):
        rid = next(self._ids)
        try:
            self._ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}))
            while True:  # skip notifications and anything else not answering this request
                msg = json.loads(self._ws.recv())
                if isinstance(msg, dict) and msg.get("id") == rid:
                    break
        except HopsError as exc:
            self.close()
            raise type(exc)(self._scrub(f"{method}: {exc}")) from None
        except ValueError:
            self.close()
            raise HopsError(f"TrueNAS {method}: the answer is not JSON") from None
        if "error" in msg:
            raise self._error(method, msg["error"])
        return msg.get("result")

    def _error(self, method: str, error: dict) -> TrueNASError:
        data = error.get("data") if isinstance(error.get("data"), dict) else {}
        reason = data.get("reason") or error.get("message") or "unknown error"
        errname = data.get("errname")
        text = f"TrueNAS {method}: {errname + ': ' if errname else ''}{reason}".rstrip()
        return TrueNASError(self._scrub(text), errname, method)

    def _scrub(self, text: str) -> str:
        return text.replace(self.cfg.api_key, REDACTED) if self.cfg.api_key else text


def websocket_connect(url: str, *, verify: bool, timeout: float) -> Transport:
    """The real transport (websocket-client); its errors become HopsError or HostTimeout."""
    try:
        import websocket
    except ImportError:
        raise ConfigError(
            "hops needs websocket-client for TrueNAS: reinstall with "
            "`uv tool install` (see hops' README), or `uv pip install websocket-client`"
        ) from None
    import ssl

    class _WebSocket:
        def __init__(self):
            sslopt = {} if verify else {"cert_reqs": ssl.CERT_NONE, "check_hostname": False}
            self.ws = self._guard(lambda: websocket.create_connection(url, timeout=timeout, sslopt=sslopt))

        @staticmethod
        def _guard(fn):
            try:
                return fn()
            except websocket.WebSocketTimeoutException:
                raise HostTimeout(f"no answer from TrueNAS at {url} within {timeout:g}s") from None
            except (websocket.WebSocketException, OSError) as exc:
                raise HopsError(f"cannot reach TrueNAS at {url}: {exc}") from None

        def send(self, text: str) -> None:
            self._guard(lambda: self.ws.send(text))

        def recv(self) -> str:
            return self._guard(self.ws.recv)

        def close(self) -> None:
            try:
                self.ws.close()
            except (websocket.WebSocketException, OSError):
                pass

    return _WebSocket()


# A field is a credential when its name contains one of these (case-insensitive).
SECRET_NAMES = ("credential", "key", "pass", "pwd", "bindpw", "secret", "token", "salt", "hash", "community")
# Fields (exact names, from TrueNAS's API schema) holding user-written scripts, commands, command
# arguments or auxiliary config, which can hold a secret in any form. Masked when a string or list.
FREE_TEXT = {
    "command",
    "script",
    "pre_script",
    "post_script",  # cronjob, initshutdownscript, cloudsync, acme
    "args",
    "extra",  # cloudsync rclone arguments, rsynctask rsync arguments
    "shutdowncmd",
    "options",
    "optionsupsd",
    "extrausers",  # ups (also ssh, snmp, ftp `options`)
    "sudo_commands",
    "sudo_commands_nopasswd",  # user, group
    "smb_options",
    "auxsmbconf",
    "cmdline",  # smb, sharing.smb, process command lines
    "httpproxy",  # network.configuration: a proxy's credentials need no scheme to be there
}


def fingerprint(text: str) -> str:
    return f"[REDACTED sha256:{hashlib.sha256(text.encode()).hexdigest()[:12]}]"


# Reads whose `command` (a string) is masked with a fingerprint, so an audit can check it against the
# command a consuming repo declares without seeing it: [REDACTED sha256:<first 12 hex digits>].
FINGERPRINTED_COMMANDS = ("cronjob.", "initshutdownscript.")
# Reads whose sudo command lists are fingerprinted the same way, one fingerprint per command.
FINGERPRINTED_SUDO = ("user.", "group.")
SUDO_FIELDS = ("sudo_commands", "sudo_commands_nopasswd")
# ssh.config fields that a credential name matches but that hold group and user names.
SSH_NAMES = ("password_login_groups", "password_login_users")
# A UDEV tunable's value is a udev rule, free text; SYSCTL and ZFS values are plain settings.
TUNABLE_TEXT = ("value", "orig_value")

# A task's embedded `job` keeps only its status. Its logs, error, result and arguments can echo
# whatever a script printed, credentials included; the other keys are dropped.
JOB_FIELDS = ("id", "method", "state", "time_started", "time_finished")


def job_status(job: dict) -> dict:
    out = {k: job[k] for k in JOB_FIELDS if k in job}
    if isinstance(job.get("progress"), dict) and "percent" in job["progress"]:
        out["progress"] = {"percent": job["progress"]["percent"]}
    return out


# A URL's user name and password, e.g. http://user:pass@proxy:3128, in any string.
URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s?#]*@")
# Fields holding a cloud credential's settings (cloudsync.credentials.*): all but `type` may be secret.
PROVIDER_FIELDS = ("attributes", "provider")


def scrub_strings(data, keys: list[str]):
    """A copy of `data` with each of `keys` replaced by [REDACTED] in every string, object keys included."""

    def walk(x):
        if isinstance(x, str):
            for key in keys:
                x = x.replace(key, REDACTED)
            return x
        if isinstance(x, list):
            return [walk(v) for v in x]
        if isinstance(x, dict):
            return {walk(k): walk(v) for k, v in x.items()}
        return x

    return walk(data)


def redact_params(params: list) -> list:
    """A copy of a call's params for echoing: credential fields masked as in `redact`, at any depth, and the
    value of a query filter `[field, operator, value]` on such a field (e.g. `["password", "=", ...]`)."""

    def secret(field) -> bool:
        name = field.lower()
        return any(s in name for s in SECRET_NAMES) or name.rsplit(".", 1)[-1] in FREE_TEXT

    def walk(x):
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items()}
        if not isinstance(x, list):
            return x
        if len(x) == 3 and isinstance(x[0], str) and isinstance(x[1], str) and secret(x[0]):
            return [x[0], x[1], x[2] if x[2] is None or isinstance(x[2], bool) else REDACTED]
        return [walk(v) for v in x]

    return redact(walk(params))


def redact(data, method: str = ""):
    """A copy of `method`'s result with credential-looking values, user-written scripts and commands,
    and URL userinfo in any string, replaced by [REDACTED], and embedded jobs reduced to their status.
    A boolean is never masked: it holds no secret, and says whether e.g. password login is on."""
    provider = method.startswith("cloudsync.credentials.")
    tunable = method.startswith("tunable.")
    secret = SECRET_NAMES + (("file",) if method.startswith("kerberos.keytab.") else ())
    commands = method.startswith(FINGERPRINTED_COMMANDS)
    sudo = method.startswith(FINGERPRINTED_SUDO)
    shown = SSH_NAMES if method.startswith("ssh.") else ()

    def walk(x):
        if isinstance(x, str):
            return URL_USERINFO.sub(rf"\1{REDACTED}@", x)
        if isinstance(x, list):
            return [walk(v) for v in x]
        if not isinstance(x, dict):
            return x
        out = {}
        udev = tunable and x.get("type") == "UDEV"
        for k, v in x.items():
            name = str(k).lower()
            if name == "job" and isinstance(v, dict):
                out[k] = walk(job_status(v))
            elif name in shown:
                out[k] = walk(v)
            elif sudo and name in SUDO_FIELDS and isinstance(v, list) and all(isinstance(c, str) for c in v):
                out[k] = [fingerprint(c) for c in v]
            elif v is not None and not isinstance(v, bool) and any(s in name for s in secret):
                out[k] = REDACTED
            elif udev and name in TUNABLE_TEXT:
                out[k] = REDACTED
            elif commands and name == "command" and isinstance(v, str):
                out[k] = fingerprint(v)
            elif name in FREE_TEXT and isinstance(v, (str, list)):
                out[k] = REDACTED
            elif provider and name in PROVIDER_FIELDS and isinstance(v, dict):
                out[k] = {pk: pv if pk == "type" else REDACTED for pk, pv in v.items()}
            else:
                out[k] = walk(v)
        return out

    return walk(data)
