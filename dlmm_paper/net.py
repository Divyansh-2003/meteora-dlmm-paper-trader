"""The only network path in the package: rate-limited HTTP GET to an allowlist of public data hosts.

`get_json` is GET-only. `rpc_read` is the single exception: Solana JSON-RPC needs POST, so it is limited to
account-reading methods and cannot reach sendTransaction or any other method. There is no wallet, key or
signing library anywhere in the package.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ALLOWED_HOSTS = {
    "dlmm.datapi.meteora.ag": 0.3,       # seconds between calls (limit: 300/min)
    "api.geckoterminal.com": 2.2,        # free tier: ~30/min
    "lite-api.jup.ag": 1.1,              # quotes only
    "api.mainnet-beta.solana.com": 0.5,  # public RPC, account reads only
}
RPC_URL = "https://api.mainnet-beta.solana.com"
RPC_READ_METHODS = frozenset({"getAccountInfo", "getMultipleAccounts", "getSlot"})
_locks = {h: threading.Lock() for h in ALLOWED_HOSTS}
_next_at = {h: 0.0 for h in ALLOWED_HOSTS}


class FetchError(RuntimeError):
    pass


def get_json(url: str, params: dict | None = None, timeout: float = 20, retries: int = 4):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or host not in ALLOWED_HOSTS:
        raise FetchError(f"host not on the read-only allowlist: {host!r}")
    err: Exception | None = None
    for attempt in range(retries):
        with _locks[host]:
            wait = _next_at[host] - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            _next_at[host] = time.monotonic() + ALLOWED_HOSTS[host]
        try:
            req = urllib.request.Request(url, method="GET", headers={
                "accept": "application/json", "user-agent": "dlmm-paper/0.1 (read-only)"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            err = e
            if e.code in (400, 404, 422):
                raise FetchError(f"{e.code} for {url}: {e.read()[:200]!r}") from e
            time.sleep(min(30, (10 if e.code == 429 else 1.5) * (attempt + 1)))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            err = e
            time.sleep(1.5 * (attempt + 1))
    raise FetchError(f"GET failed after {retries} tries: {url}: {err}")


def rpc_read(method: str, params: list, timeout: float = 20, retries: int = 3):
    """Read-only Solana JSON-RPC call. Any method outside RPC_READ_METHODS is refused."""
    if method not in RPC_READ_METHODS:
        raise FetchError(f"RPC method not on the read-only allowlist: {method!r}")
    host = urllib.parse.urlsplit(RPC_URL).hostname
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    err: Exception | None = None
    for attempt in range(retries):
        with _locks[host]:
            wait = _next_at[host] - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            _next_at[host] = time.monotonic() + ALLOWED_HOSTS[host]
        try:
            req = urllib.request.Request(RPC_URL, data=body, method="POST", headers={
                "content-type": "application/json", "user-agent": "dlmm-paper/0.1 (read-only)"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read())
            if "error" in d:
                raise FetchError(f"RPC error for {method}: {d['error']}")
            return d["result"]
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            err = e
            time.sleep((8 if getattr(e, "code", 0) == 429 else 1.5) * (attempt + 1))
    raise FetchError(f"RPC {method} failed after {retries} tries: {err}")
