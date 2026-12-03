"""Session-local safety and redacted evidence for opt-in live tests."""

import json
import os
import threading
import time
from contextlib import suppress
from email.utils import format_datetime

import pytest
from requests.adapters import HTTPAdapter

from comictagger_jp_talker import http_diagnostics
from comictagger_jp_talker.sources import madb_queries, ndl

ENDPOINTS = {
    ndl.ENDPOINT: ("NDL", "SRU"),
    ndl.DETAIL_ENDPOINT: ("NDL", "Summary"),
    madb_queries.ENDPOINT: ("MADB", "SPARQL"),
}


def require_serial(config, items):
    """Check the selected items before a fixture can open a client."""
    if not any(item.get_closest_marker("network") for item in items):
        return
    if (
        hasattr(config, "workerinput")
        or config.getoption("numprocesses", None)
        or config.getoption("dist", "no") != "no"
        or config.getoption("forked", False)
        or str(config.getoption("workers", 1)) not in {"None", "1"}
        or str(config.getoption("tests_per_worker", 1)) not in {"None", "1"}
        or any(item.get_closest_marker("forked") for item in items)
    ):
        raise pytest.UsageError("Live network tests require a single serial pytest process")


def retry_evidence(value):
    # Invalid text can contain credentials. Preserve only numbers and dates.
    if value is None or (len(value) <= 128 and value.isascii() and value.isdigit()):
        return value
    _, date = http_diagnostics.parse_date(value)
    return format_datetime(date, usegmt=True) if date else "<invalid or oversized>"


class NetworkGuard:
    def __init__(self, monotonic=time.monotonic, utc_now=http_diagnostics.utc_now):
        self.monotonic = monotonic
        self.utc_now = utc_now
        self.pid = os.getpid()
        self.events = []
        self.stopped = {}
        self.previous_start = None
        self.count = 0

    def install(self, monkeypatch, item):
        services = item.get_closest_marker("network").args
        if not services or set(services) - {"NDL", "MADB"}:
            raise pytest.UsageError("Live tests must declare their NDL / MADB dependencies")
        case = item.nodeid.partition("[")[0]
        if hasattr(item, "callspec"):
            # The parameter values themselves may contain private data.
            case += "[" + ",".join(map(str, item.callspec.indices.values())) + "]"
        for service in services:
            if service in self.stopped:
                reason = self.stopped[service]
                self.events.append(dict(case=case, outcome="NOT_RUN", reason=reason))
                pytest.skip(f"NOT_RUN: {reason}")

        original_send = HTTPAdapter.send
        cache_result = http_diagnostics.cache_result

        def guarded_send(adapter, request, **kwargs):
            return self.send(case, services, original_send, adapter, request, **kwargs)

        def observe_cache(source, api, cache, **kwargs):
            self.events.append(dict(case=case, service="NDL", endpoint=api, cache=cache))
            return cache_result(source, api, cache, **kwargs)

        monkeypatch.setattr(HTTPAdapter, "send", guarded_send)
        monkeypatch.setattr(http_diagnostics, "cache_result", observe_cache)

    def send(self, case, services, transport, adapter, request, **kwargs):
        if os.getpid() != self.pid or threading.current_thread() is not threading.main_thread():
            pytest.fail("Live HTTP requires the serial pytest process and thread", pytrace=False)
        target = ENDPOINTS.get(request.url.partition("?")[0])
        if target is None or target[0] not in services:
            pytest.fail("Undeclared live HTTP endpoint", pytrace=False)
        # Also covers a fresh client or a finally block in the failing case.
        for service in services:
            if service in self.stopped:
                pytest.fail(self.stopped[service], pytrace=False)
        service, endpoint = target
        self.count += 1
        start = self.monotonic()
        event = dict(
            case=case,
            request=self.count,
            service=service,
            endpoint=endpoint,
            start_utc=self.utc_now().isoformat(),
            start_monotonic=start,
            since_previous_start_s=None if self.previous_start is None else start - self.previous_start,
            cache="network",
            status=None,
            retry_after=None,
        )
        self.previous_start = start
        self.events.append(event)
        try:
            response = transport(adapter, request, **kwargs)
        finally:
            event.update(end_monotonic=self.monotonic(), end_utc=self.utc_now().isoformat())
        event.update(
            status=response.status_code, retry_after=retry_evidence(response.headers.get("Retry-After"))
        )
        if response.status_code == 429:
            reason = f"{service} {endpoint} HTTP 429 in {case} (request {self.count})"
            self.stopped[service] = reason
            event.update(outcome="FAIL", reason=reason)
            # Cleanup must not turn a latched 429 into a recoverable transport error.
            with suppress(Exception):
                response.close()
            pytest.fail(reason, pytrace=False)
        return response

    def report(self, terminalreporter):
        terminalreporter.section("Live network evidence")
        for event in self.events:
            terminalreporter.write_line(json.dumps(event, ensure_ascii=True))
