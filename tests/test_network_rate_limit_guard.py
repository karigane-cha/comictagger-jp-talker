"""Run the real opt-in pytest entry points against an in-memory HTTP adapter."""

import io
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import requests
from network_guard import NetworkGuard, require_serial

from comictagger_jp_talker.sources import madb_queries, ndl
from comictagger_jp_talker.talker import JapaneseBooksTalker

TESTS = Path(__file__).resolve().parent
CASES = [
    "tests/test_integration.py::test_real_reported_record_summary_boundary",
    "tests/test_integration.py::test_one_real_ndl_request",
    "tests/test_linkage_integration.py::test_live_direct_ndl_identity",
    "tests/test_madb_integration.py::test_live_isbn13_finds_isbn10_only_book",
]


def run_mock_session(scenario, temp):
    socket_events = []

    def deny_network(event, args):
        if event.startswith("socket.") and event not in {"socket.__new__", "socket.bind"}:
            socket_events.append(event)
            raise AssertionError("External networking forbidden")

    sys.addaudithook(deny_network)
    sent = []

    def send(adapter, request, **kwargs):
        endpoint = request.url.partition("?")[0]
        response = requests.Response()
        response.status_code = 200
        if endpoint == madb_queries.ENDPOINT:
            sent.append("MADB")
            body = (TESTS / "fixtures/madb/isbn10_only.json").read_bytes().replace(b"M1", b"M299519")
            response.headers["Content-Type"] = "application/sparql-results+json"
        elif endpoint == ndl.ENDPOINT:
            sent.append("SRU")
            body = (TESTS / "fixtures/ndl.xml").read_bytes().replace(b"Itest001", b"I025375656")
            if scenario == "Summary":
                body = body.replace(b"dcterms:abstract", b"dcterms:unused")
            if scenario == "SRU":
                response.status_code = 429
        else:
            assert endpoint == ndl.DETAIL_ENDPOINT
            sent.append("Summary")
            body = b""
            response.status_code = 429
        response.raw = io.BytesIO(body)
        response.url = request.url
        return response

    with (
        patch.object(requests.adapters.HTTPAdapter, "send", send),
        patch("requests.sessions.get_environ_proxies", return_value={}),
    ):
        os.environ["JPBOOKS_RUN_NETWORK_TESTS"] = "1"
        cases = [CASES[0], CASES[1], CASES[3]] if scenario == "OK" else CASES
        if scenario == "parallel_offline":
            cases = ["tests/test_isbn.py::test_conversion"]

        class DistributedHooks:
            @pytest.hookspec
            def pytest_xdist_setupnodes(self, config, specs):
                """Represent the controller hook without installing xdist."""

        class Worker:
            def pytest_addhooks(self, pluginmanager):
                if not hasattr(pluginmanager.hook, "pytest_xdist_setupnodes"):
                    pluginmanager.add_hookspecs(DistributedHooks)

            def pytest_configure(self, config):
                config.workerinput = {}

            def pytest_sessionstart(self, session):
                if scenario == "parallel_offline":
                    session.config.hook.pytest_xdist_setupnodes(config=session.config, specs=[])

        options = ["--noconftest"] if scenario == "no_guard" else []
        if scenario == "parallel_continue":
            options.append("--continue-on-collection-errors")
        code = pytest.main(
            ["-q", "-rs", "-p", "no:cacheprovider", "--basetemp", temp, *options, *cases],
            plugins=[Worker()] if scenario.startswith("parallel") else [],
        )
    print("Mock sends:", ",".join(sent))
    print("External DNS/socket events:", len(socket_events))
    return code


@pytest.mark.parametrize(
    "scenario,sends",
    [
        ("SRU", "SRU,MADB"),
        ("Summary", "SRU,Summary,MADB"),
        ("OK", "SRU,SRU,MADB"),
        ("parallel", ""),
        ("parallel_continue", ""),
        ("parallel_offline", ""),
        ("no_guard", ""),
    ],
)
def test_opt_in_session_results(tmp_path, scenario, sends):
    result = subprocess.run(
        [sys.executable, __file__, scenario, str(tmp_path / "child")],
        cwd=TESTS.parent,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONPATH": str(TESTS.parent), "PYTHONIOENCODING": "utf-8"},
        timeout=90,
    )
    output = result.stdout + result.stderr
    assert "External DNS/socket events: 0" in output, output
    assert f"Mock sends: {sends}\n" in output, output
    if scenario.startswith("parallel") and scenario != "parallel_offline":
        exit_code = pytest.ExitCode.INTERRUPTED if scenario == "parallel" else pytest.ExitCode.TESTS_FAILED
        assert result.returncode == exit_code and "single serial" in output, output
    elif scenario == "parallel_offline":
        assert result.returncode == pytest.ExitCode.OK and "1 passed" in output, output
    elif scenario == "no_guard":
        assert result.returncode == pytest.ExitCode.TESTS_FAILED, output
        assert "fixture 'network_access' not found" in output, output
    elif scenario == "OK":
        assert result.returncode == pytest.ExitCode.OK and "3 passed" in output, output
        assert '"cache": "HIT"' in output
    else:
        assert result.returncode == pytest.ExitCode.TESTS_FAILED, output
        assert "1 failed, 1 passed, 2 skipped" in output, output
        assert "NOT_RUN" in output and "HTTP 429" in output
        for node in CASES[1:3]:
            assert f'"case": "{node}", "outcome": "NOT_RUN"' in output


def item(*services, name="test_case"):
    return SimpleNamespace(nodeid=name, get_closest_marker=lambda _: pytest.mark.network(*services).mark)


def http_response(status, retry_after=None):
    response = requests.Response()
    response.status_code = status
    response.raw = io.BytesIO(b"private response text")
    response.headers["Set-Cookie"] = "private-cookie"
    if retry_after is not None:
        response.headers["Retry-After"] = retry_after
    return response


@pytest.mark.parametrize(
    "header,evidence",
    [
        (None, None),
        ("00120", "00120"),
        ("Fri, 04 Dec 2026 10:08:15 GMT", "Fri, 04 Dec 2026 10:08:15 GMT"),
        ("private@example.org", "<invalid or oversized>"),
    ],
)
def test_latched_429_after_successes(tmp_path, monkeypatch, header, evidence):
    limit = http_response(429, header)
    transport = Mock(side_effect=[http_response(200), http_response(200), limit])
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", transport)
    start = datetime(2026, 12, 3, tzinfo=timezone.utc)
    ticks = [0, 0.25, 2, 2.5, 6, 7]
    guard = NetworkGuard(iter(ticks).__next__, iter(start + timedelta(seconds=t) for t in ticks).__next__)
    node = item("NDL", name="test_cases.py::test_case[private@example.org]")
    node.callspec = SimpleNamespace(indices={"param": 1})
    guard.install(monkeypatch, node)
    request = requests.Request(
        "GET", ndl.ENDPOINT, params={"q": "private-query"}, headers={"Authorization": "private-token"}
    ).prepare()
    with requests.Session() as session:
        session.trust_env = False
        for _ in range(2):
            assert session.send(request).status_code == 200
        with pytest.raises(pytest.fail.Exception, match="NDL SRU HTTP 429"):
            session.send(request)
    assert limit.raw.closed
    # Even explicit follow-up work in the same case cannot send through a new Talker.
    source = JapaneseBooksTalker("1.6.0b9", tmp_path).source
    try:
        source.session.trust_env = False
        with pytest.raises(pytest.fail.Exception, match="request 3"):
            source.session.send(request)
    finally:
        source.session.close()
        source.cache.close()
    with pytest.raises(pytest.skip.Exception, match="NOT_RUN: NDL"):
        guard.install(monkeypatch, item("NDL", "MADB", name="test_link"))
    assert transport.call_count == 3
    assert [e["since_previous_start_s"] for e in guard.events[:3]] == [None, 2, 4]
    event = guard.events[2]
    assert (event["start_monotonic"], event["end_monotonic"]) == (6, 7)
    assert event["start_utc"] == (start + timedelta(seconds=6)).isoformat()
    assert event["end_utc"] == (start + timedelta(seconds=7)).isoformat()
    assert (event["status"], event["retry_after"], event["outcome"]) == (429, evidence, "FAIL")
    assert "private" not in str(guard.events)


def test_madb_stop_and_new_session(monkeypatch):
    transport = Mock(side_effect=[http_response(429), http_response(200), http_response(200)])
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", transport)
    guard = NetworkGuard()
    for session_guard, url, services, limited in [
        (guard, madb_queries.ENDPOINT, ("MADB",), True),
        (guard, ndl.ENDPOINT, ("NDL",), False),
        (NetworkGuard(), madb_queries.ENDPOINT, ("MADB",), False),
    ]:
        with monkeypatch.context() as case_patch, requests.Session() as session:
            session.trust_env = False
            session_guard.install(case_patch, item(*services))
            request = requests.Request("GET", url).prepare()
            if limited:
                with pytest.raises(pytest.fail.Exception, match="MADB SPARQL HTTP 429"):
                    session.send(request)
                with pytest.raises(pytest.skip.Exception, match="NOT_RUN: MADB"):
                    session_guard.install(case_patch, item("NDL", "MADB", name="test_link"))
            else:
                assert session.send(request).status_code == 200
    assert transport.call_count == 3


def test_response_close_failure_preserves_rate_limit_failure(monkeypatch):
    limited = http_response(429)
    with patch.object(limited, "close", side_effect=requests.ConnectionError("private cleanup failure")):
        transport = Mock(return_value=limited)
        monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", transport)
        guard = NetworkGuard()
        guard.install(monkeypatch, item("NDL"))
        request = requests.Request("GET", ndl.DETAIL_ENDPOINT).prepare()
        with requests.Session() as session:
            session.trust_env = False
            with pytest.raises(pytest.fail.Exception, match="NDL Summary HTTP 429"):
                session.send(request)
            with pytest.raises(pytest.fail.Exception, match="NDL Summary HTTP 429"):
                session.send(request)
    assert transport.call_count == 1
    assert "private cleanup failure" not in str(guard.events)


def test_transport_error_and_other_http_status_do_not_stop_service(monkeypatch):
    transport = Mock(
        side_effect=[
            requests.ConnectionError("private transport failure"),
            http_response(503),
            http_response(200),
        ]
    )
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", transport)
    guard = NetworkGuard()
    guard.install(monkeypatch, item("NDL"))
    request = requests.Request("GET", ndl.ENDPOINT).prepare()
    with requests.Session() as session:
        session.trust_env = False
        with pytest.raises(requests.ConnectionError):
            session.send(request)
        assert session.send(request).status_code == 503
        assert session.send(request).status_code == 200
    assert not guard.stopped
    assert [event["status"] for event in guard.events] == [None, 503, 200]
    assert "private transport failure" not in str(guard.events)


@pytest.mark.parametrize(
    "options,worker",
    [({"numprocesses": 2}, False), ({"dist": "each"}, False), ({}, True), ({"workers": "auto"}, False)],
)
def test_parallel_live_collection_is_rejected(options, worker):
    config = SimpleNamespace(getoption=options.get)
    if worker:
        config.workerinput = {}
    selected = SimpleNamespace(get_closest_marker=lambda name: name == "network")
    with pytest.raises(pytest.UsageError, match="single serial"):
        require_serial(config, [selected])
    require_serial(config, [])


if __name__ == "__main__":
    sys.exit(run_mock_session(*sys.argv[1:]))
