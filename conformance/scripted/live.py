"""Live mode: a local proxy between the agents and an OpenAI-compatible provider.

Agents only know the proxy, so neither side ever holds the key, both use plain HTTP, and each request reserves the
most it could cost before it is sent: one token per byte of the request, plus the output limit the proxy sets. The
reservation is then replaced by the usage the provider reports. If the reported total passes a cap, the budget is
marked exhausted at once and no further request is sent; one response can still overshoot the cap by the usage it
reports, since that is known only after it arrives. Both `max_tokens` and `max_completion_tokens` are dropped before
the proxy sets its own output limit, and reported usage is clamped at zero.
"""

from __future__ import annotations

import dataclasses
import http.client
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any
from dataclasses import dataclass, field

from fake_model import server

FLAG = "--allow-spend"
OUTPUT_LIMIT = 4096
RATE_RETRIES, RATE_WAIT = 10, 90
TIMEOUT = 300


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the key to another host."""

    def redirect_request(self, *args: object) -> None:
        return None


@dataclass
class Budget:
    """Shared by every run of one command."""

    max_calls: int
    max_tokens: int
    calls: int = 0
    tokens: int = 0
    exhausted: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def reserve(self, tokens: int) -> bool:
        with self.lock:
            if self.exhausted or self.calls >= self.max_calls or self.tokens + tokens > self.max_tokens:
                self.exhausted = True
                return False
            self.calls += 1
            self.tokens += tokens
            return True

    def settle(self, reserved: int, used: int) -> None:
        with self.lock:
            self.tokens += used - reserved
            if self.tokens > self.max_tokens:
                self.exhausted = True


@dataclass
class Provider:
    url: str
    key: str = field(repr=False)
    model: str
    budget: Budget
    output_field: str


def from_env(allowed: bool) -> Provider:
    """The provider set in the environment. Exits unless spending was allowed and both caps are set."""
    if not allowed:
        sys.exit(f"live: this calls a real model and can cost money; pass {FLAG} to allow it")
    names = ("E2E_LIVE_URL", "E2E_LIVE_KEY", "E2E_LIVE_MODEL", "E2E_LIVE_MAX_CALLS", "E2E_LIVE_MAX_TOKENS")
    if missing := [name for name in names if not os.environ.get(name)]:
        sys.exit(f"live: set {', '.join(missing)}")
    url, key, model, calls, tokens = (os.environ[name] for name in names)
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost"):
        sys.exit("live: E2E_LIVE_URL must be https")
    if not (calls.isdecimal() and tokens.isdecimal()):
        sys.exit("live: the caps must be whole numbers")
    output_field = os.environ.get("E2E_LIVE_OUTPUT_FIELD", "max_completion_tokens")
    return Provider(url.rstrip("/"), key, model, Budget(int(calls), int(tokens)), output_field)


def refusal(message: str) -> dict:
    return {"error": {"message": message, "type": "e2e_proxy"}}


REDACTED = "[REDACTED]"


def redact(value: object, secret: str) -> object:
    """Every string in `value` with `secret` replaced, so a leaked key cannot reach anything written."""
    if not secret:
        return value
    if isinstance(value, str):
        return value.replace(secret, REDACTED)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.replace(
            value, **{field.name: redact(getattr(value, field.name), secret) for field in dataclasses.fields(value)}
        )
    if isinstance(value, dict):
        return {redact(key, secret): redact(item, secret) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, secret) for item in value]
    if isinstance(value, tuple):
        return tuple(redact(item, secret) for item in value)
    return value


def paced(opener: urllib.request.OpenerDirector, call: urllib.request.Request) -> Any:
    """Send, waiting out a per-minute rate limit as the provider asks. A refused request is not billed."""
    for _ in range(RATE_RETRIES):
        try:
            return opener.open(call, timeout=TIMEOUT)
        except urllib.error.HTTPError as error:
            wait = error.headers.get("retry-after", "")
            if error.code != 429 or not wait.replace(".", "", 1).isdigit() or float(wait) > RATE_WAIT:
                raise
            time.sleep(float(wait) + 1)
    return opener.open(call, timeout=TIMEOUT)


class Proxy(server.Model):
    def __init__(self, provider: Provider) -> None:
        super().__init__(0, "files", 0, 0.0)
        self.provider = provider

    def respond(self, request: dict) -> tuple[int, dict]:
        provider, budget = self.provider, self.provider.budget
        dropped = ("stream", "stream_options", "n", "max_tokens", "max_completion_tokens")
        sent = {key: value for key, value in request.items() if key not in dropped}
        sent |= {"model": provider.model, provider.output_field: OUTPUT_LIMIT}
        body = json.dumps(sent, ensure_ascii=False).encode()
        reserved = len(body) + OUTPUT_LIMIT
        if not budget.reserve(reserved):
            return 429, refusal("the call or token cap of this run is reached")
        headers = {"Authorization": f"Bearer {provider.key}", "Content-Type": "application/json", "User-Agent": "deepagents-e2e"}
        call = urllib.request.Request(f"{provider.url}/chat/completions", body, headers)
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
            with paced(opener, call) as reply:
                completion = json.load(reply)
            used = max(0, int(completion["usage"]["total_tokens"]))
        except urllib.error.HTTPError as error:
            budget.settle(reserved, 0)
            return error.code if error.code >= 400 else 502, refusal(f"the provider answered {error.code}")
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as error:
            # It may have been billed, so the reservation stays.
            return 502, refusal(f"no usable answer from the provider: {type(error).__name__}")
        budget.settle(reserved, used)
        return 200, completion


def start(provider: Provider) -> Proxy:
    proxy = Proxy(provider)
    threading.Thread(target=proxy.serve_forever, args=(0.02,), daemon=True).start()
    return proxy
