"""Actual endpoint/database checks stay distinct from request-family proxies."""
from datetime import timedelta
from tests.helpers import temporal
import json
from urllib.error import HTTPError

import pytest

from status.platform import platform_rows, validate_platform
from status_service.collector import collect, collect_platform
from status_service.presentation import overall_observation
from tests.test_status_measurements import NOW, snapshot


def OPEN():
    return 200, None


class Store:
    def append_platform(self, record):
        self.platform = record
    def append_snapshot(self, snapshot, received_at, diagnostic=None):
        self.telemetry = snapshot


def source(*, failed=False, checked_at=NOW):
    return {"observed_at": NOW.isoformat(), "signals": [
        {"key": "database", "layer": "platform", "outcome": "FAIL" if failed else "PASS",
         "epistemic_state": "UNAVAILABLE" if failed else "KNOWN",
         "diagnostic_code": "DATABASE_UNAVAILABLE" if failed else "DATABASE_REACHABLE",
         "checked_at": checked_at.isoformat()},
        {"key": "background_jobs", "layer": "platform", "outcome": "PASS", "epistemic_state": "KNOWN",
         "diagnostic_code": "SCHEDULER_EXECUTING", "checked_at": checked_at.isoformat()},
        {"key": "attendance", "layer": "capability", "outcome": "UNKNOWN", "epistemic_state": "UNAVAILABLE", "diagnostic_code": "CHECK_NOT_REGISTERED", "checked_at": None},
    ]}


@pytest.mark.parametrize("failed,expected", [(False, "PASS"), (True, "FAIL")])
def test_only_real_database_evidence_is_persisted(failed, expected):
    store = Store()
    result = collect_platform(store, now=NOW, fetch_gate=OPEN,
                              fetch=lambda *_: json.dumps(source(failed=failed)).encode())
    assert result["checks"][0]["outcome"] == "PASS"
    assert result["checks"][1]["outcome"] == expected
    assert result["checks"][1]["checked_at"] == NOW.isoformat()
    assert "attendance" not in json.dumps(result) and "CHECK_NOT_REGISTERED" not in json.dumps(result)
    assert store.platform == result


@pytest.mark.parametrize("code,endpoint", [(302, "UNKNOWN"), (401, "UNKNOWN"), (403, "UNKNOWN"), (500, "FAIL")])
def test_http_failure_never_invents_database_failure(code, endpoint):
    def fetch(*_):
        raise HTTPError("private", code, "private", {}, None)
    result = collect_platform(Store(), now=NOW, fetch_gate=OPEN, fetch=fetch)
    assert result["checks"][0]["outcome"] == endpoint
    assert result["checks"][1]["outcome"] == "UNKNOWN"
    assert result["checks"][1]["checked_at"] is None


@pytest.mark.parametrize("code", [500, 502, 503])
def test_server_error_is_an_endpoint_failure(code):
    def fetch(*_):
        raise HTTPError("private", code, "private", {}, None)
    result = collect_platform(Store(), now=NOW, fetch_gate=OPEN, fetch=fetch)
    assert result["checks"][0] == {"key": "endpoint", "outcome": "FAIL", "checked_at": NOW.isoformat(), "diagnostic": "HTTP_UNAVAILABLE"}


@pytest.mark.parametrize("code", [429, 404])
def test_refused_request_is_unknown_never_failure(code):
    """SPEC-OPS-006 1.5: a refusal observed no health, so it is UNKNOWN, not FAIL."""
    def fetch(*_):
        raise HTTPError("private", code, "private", {}, None)
    result = collect_platform(Store(), now=NOW, fetch_gate=OPEN, fetch=fetch)
    endpoint, database = result["checks"][:2]
    assert endpoint == {"key": "endpoint", "outcome": "UNKNOWN", "checked_at": None, "diagnostic": "HTTP_REFUSED"}
    assert database == {"key": "database", "outcome": "UNKNOWN", "checked_at": None, "diagnostic": "HTTP_REFUSED"}
    rows = platform_rows(result, now=NOW)
    hero = overall_observation(rows, [], [], now=NOW)
    assert hero["state"] == "unknown"


def test_platform_outage_does_not_discard_request_telemetry():
    store = Store()
    collect(store, now=NOW, fetch=lambda *_: json.dumps(snapshot()).encode())
    def fetch(*_):
        raise OSError("private")
    collect_platform(store, now=NOW, fetch_gate=OPEN, fetch=fetch)
    assert store.telemetry == snapshot()
    assert all(check["outcome"] == "UNKNOWN" for check in store.platform["checks"] if check["key"] != "gate")


@pytest.mark.parametrize("change", [
    lambda data: data["signals"].clear(),
    lambda data: data["signals"].append(data["signals"][0]),
    lambda data: data["signals"][0].update(outcome="PASS", diagnostic_code="DATABASE_UNAVAILABLE"),
    lambda data: data["signals"][0].update(checked_at=None),
    lambda data: data["signals"][0].update(checked_at=(temporal.shifted(NOW, seconds=1)).isoformat()),
    lambda data: data["signals"][0].update(raw_error="private"),
    lambda data: data.update(raw_error="private"),
])
def test_invalid_database_payload_preserves_http_response_only(change):
    data = source()
    change(data)
    result = collect_platform(Store(), now=NOW, fetch_gate=OPEN, fetch=lambda *_: json.dumps(data).encode())
    assert result["checks"][0]["outcome"] == "PASS"
    assert result["checks"][1]["diagnostic"] == "INVALID_RESPONSE"
    assert "private" not in json.dumps(result)


def test_stale_check_cannot_become_fresh_at_receipt_and_later_render():
    result = collect_platform(Store(), now=NOW, fetch_gate=OPEN,
                              fetch=lambda *_: json.dumps(source(checked_at=NOW - timedelta(seconds=301))).encode())
    assert result["checks"][1]["diagnostic"] == "STALE_SOURCE"
    fresh = collect_platform(Store(), now=NOW, fetch_gate=OPEN,
                             fetch=lambda *_: json.dumps(source()).encode())
    assert all(row["state"] == "STALE" for row in platform_rows(fresh, now=NOW + timedelta(seconds=301)))
    assert all(row["state"] == "UNKNOWN" for row in platform_rows(None, now=NOW))
    fresh["checks"][1]["class_id"] = "private"
    with pytest.raises(ValueError):
        validate_platform(fresh)
    assert all(row["state"] == "UNKNOWN" for row in platform_rows(fresh, now=NOW))


# ─── Application Availability Gate (SPEC-OPS-006 §Independent platform checks) ───

ACCESS_LOGIN = "https://cth.cloudflareaccess.com/cdn-cgi/access/login/app.classroomtokenhub.com"


def gate_result(fetch_gate, fetch=lambda *_: json.dumps(source()).encode()):
    record = collect_platform(Store(), now=NOW,
                              fetch=fetch, fetch_gate=fetch_gate)
    assert record["schema_version"] == "platform-check-v3"
    return next(check for check in record["checks"] if check["key"] == "gate"), record


@pytest.mark.parametrize("code", [302, 303, 307])
def test_access_login_redirect_is_a_closed_gate(code):
    gate, record = gate_result(lambda: (code, ACCESS_LOGIN))
    assert (gate["outcome"], gate["diagnostic"]) == ("FAIL", "GATE_CLOSED")
    assert gate["checked_at"] == NOW.isoformat()
    # An access restriction never becomes an application or database failure, and
    # nothing is read from the application behind it (SPEC-OPS-006 1.6).
    assert [(c["outcome"], c["diagnostic"], c["checked_at"]) for c in record["checks"] if c["key"] != "gate"] == [
        ("UNKNOWN", "NOT_COLLECTED", None)] * 3


def test_closed_gate_reads_nothing_from_the_application():
    def must_not_fetch(*_):
        raise AssertionError("the collector read the application while the gate was closed")
    gate, _ = gate_result(lambda: (302, ACCESS_LOGIN), fetch=must_not_fetch)
    assert gate["diagnostic"] == "GATE_CLOSED"


def test_closed_gate_collects_no_request_telemetry(monkeypatch):
    import status_service.collector as module
    store = Store()
    monkeypatch.setattr(module, "fetch_gate", lambda: (302, ACCESS_LOGIN))
    monkeypatch.setattr(module, "collect_platform",
                        lambda store: collect_platform(store, now=NOW, fetch_gate=lambda: (302, ACCESS_LOGIN)))
    monkeypatch.setattr(module, "collect", lambda store: pytest.fail("telemetry collected while the gate was closed"))
    assert module.run(store) == "Gate closed for maintenance: stored the gate check only"
    assert store.platform["checks"][2]["diagnostic"] == "GATE_CLOSED"


def test_open_gate_collects_platform_then_telemetry(monkeypatch):
    import status_service.collector as module
    calls = []
    monkeypatch.setattr(module, "collect_platform", lambda store: calls.append("platform") or
                        {"checks": [{"diagnostic": "HTTP_OK"}, {"diagnostic": "DATABASE_REACHABLE"}, {"diagnostic": "GATE_OPEN"}]})
    monkeypatch.setattr(module, "collect", lambda store: calls.append("telemetry") or {})
    module.run(Store())
    assert calls == ["platform", "telemetry"]


def test_health_reads_send_no_credential(monkeypatch):
    import status_service.collector as module
    seen = []

    class Opener:
        def open(self, request, timeout):
            seen.append({key.lower() for key in request.headers})
            raise OSError("stop")

    monkeypatch.setattr(module, "build_opener", lambda *handlers: Opener())
    for fetch in (module.fetch_platform, module.fetch_telemetry):
        with pytest.raises(OSError):
            fetch()
    assert seen and not any(h.startswith("cf-access") or h == "authorization" for headers in seen for h in headers)


@pytest.mark.parametrize("code,location", [
    (200, None),
    (500, None),  # the app is down, but nothing stands in front of it
    (302, "/student/login"),  # the application's own redirect stays on its host
    (302, "https://cloudflareaccess.com.attacker.example/login"),  # a near miss on the host
    (302, "https://notcloudflareaccess.com/login"),
])
def test_anything_but_an_access_redirect_is_an_open_gate(code, location):
    gate, _ = gate_result(lambda: (code, location))
    assert (gate["outcome"], gate["diagnostic"]) == ("PASS", "GATE_OPEN")


@pytest.mark.parametrize("code", [401, 403])
def test_bare_denial_does_not_establish_a_closed_gate(code):
    gate, _ = gate_result(lambda: (code, None))
    assert (gate["outcome"], gate["diagnostic"], gate["checked_at"]) == ("UNKNOWN", "UNEXPECTED_DENIAL", None)


def test_gate_transport_failure_is_unknown():
    def fail():
        raise OSError("private network details")
    gate, record = gate_result(fail)
    assert (gate["outcome"], gate["diagnostic"]) == ("UNKNOWN", "TRANSPORT_UNAVAILABLE")
    assert "private" not in json.dumps(record)


def test_redirected_health_read_never_reads_as_a_closed_gate():
    def denied(*_):
        raise HTTPError("private", 302, "private", {"Location": ACCESS_LOGIN}, None)
    gate, record = gate_result(lambda: (200, None), fetch=denied)
    assert record["checks"][0]["diagnostic"] == "ACCESS_DENIED"
    assert (gate["outcome"], gate["diagnostic"]) == ("PASS", "GATE_OPEN")


def test_gate_probe_sends_no_credential(monkeypatch):
    import status_service.collector as module
    seen = {}

    class Opener:
        def open(self, request, timeout):
            seen["headers"] = {key.lower() for key in request.headers}
            seen["url"] = request.full_url
            raise HTTPError(request.full_url, 302, "Found", {"Location": ACCESS_LOGIN}, None)

    monkeypatch.setattr(module, "build_opener", lambda *handlers: Opener())
    assert module.fetch_gate() == (302, ACCESS_LOGIN)
    assert not any(header.startswith("cf-access") or header == "authorization" for header in seen["headers"])
    assert seen["url"] == module.GATE_URL


def test_v1_records_stay_readable_and_carry_no_gate():
    from tests.test_status_store import platform_record
    record = platform_record(NOW)
    record.update(schema_version="platform-check-v1", checks=record["checks"][:2])
    validate_platform(record)
    rows = platform_rows(record, now=NOW)
    assert [row["key"] for row in rows] == ["endpoint", "database", "background_jobs"]
    assert overall_observation(rows, [], [], now=NOW)["state"] == "unknown"


@pytest.mark.parametrize("change", [
    lambda r: r["checks"].pop(),  # v2 without its gate
    lambda r: r["checks"][2].update(outcome="PASS", diagnostic="GATE_CLOSED"),
    lambda r: r["checks"][2].update(outcome="FAIL", diagnostic="ACCESS_DENIED"),
    lambda r: r.update(schema_version="platform-check-v4"),
])
def test_invalid_gate_records_are_rejected(change):
    _, record = gate_result(lambda: (302, ACCESS_LOGIN))
    change(record)
    with pytest.raises(ValueError):
        validate_platform(record)


def test_malformed_gate_response_keeps_the_minute_of_platform_evidence():
    """http.client.HTTPException is not an OSError; it must not abort the record."""
    from http.client import BadStatusLine
    store = Store()

    def broken():
        raise BadStatusLine("private proxy garbage")
    record = collect_platform(store, now=NOW,
                              fetch=lambda *_: json.dumps(source()).encode(), fetch_gate=broken)
    gate = record["checks"][2]
    assert (gate["outcome"], gate["diagnostic"]) == ("UNKNOWN", "TRANSPORT_UNAVAILABLE")
    assert [c["outcome"] for c in record["checks"][:2]] == ["PASS", "PASS"]
    assert store.platform == record and "private" not in json.dumps(record)


def test_malformed_health_response_is_transport_failure_not_a_lost_record():
    from http.client import IncompleteRead
    store = Store()

    def broken(*_):
        raise IncompleteRead(b"partial")
    record = collect_platform(store, now=NOW, fetch=broken, fetch_gate=OPEN)
    assert [c["diagnostic"] for c in record["checks"][:2]] == ["TRANSPORT_UNAVAILABLE", "TRANSPORT_UNAVAILABLE"]
    assert store.platform == record

@pytest.mark.parametrize('diagnostic,outcome', [('SCHEDULER_EXECUTION_OVERDUE', 'FAIL'), ('SCHEDULER_EXECUTION_MISSING', 'FAIL'), ('SCHEDULER_EVIDENCE_UNAVAILABLE', 'UNKNOWN')])
def test_scheduler_failure_prevents_green_with_healthy_http_and_database(diagnostic, outcome):
    payload = source()
    signal = payload['signals'][1]
    signal.update(outcome=outcome, epistemic_state='KNOWN' if outcome == 'FAIL' else 'UNAVAILABLE',
                  diagnostic_code=diagnostic, checked_at=NOW.isoformat() if outcome == 'FAIL' else None)
    record = collect_platform(Store(), now=NOW, fetch_gate=OPEN, fetch=lambda: json.dumps(payload).encode())
    assert record['checks'][3]['outcome'] == outcome
    assert overall_observation(platform_rows(record, now=NOW), [], [], now=NOW)['state'] == ('degraded' if outcome == 'FAIL' else 'unknown')


def test_scheduler_execution_expires_without_receipt_renewal():
    record = collect_platform(Store(), now=NOW, fetch_gate=OPEN, fetch=lambda: json.dumps(source()).encode())
    assert overall_observation(platform_rows(record, now=NOW), [], [], now=NOW)['state'] == 'available'
    later = temporal.shifted(NOW, seconds=121)
    assert overall_observation(platform_rows(record, now=later), [], [], now=later)['state'] == 'unknown'
    payload = source()
    payload['observed_at'] = later.isoformat()
    payload['signals'][0]['checked_at'] = later.isoformat()
    record = collect_platform(Store(), now=later, fetch_gate=OPEN, fetch=lambda: json.dumps(payload).encode())
    assert record['checks'][3]['diagnostic'] == 'STALE_SOURCE'

@pytest.mark.parametrize('mutation', [
    lambda s: s.pop(1),
    lambda s: s.append(dict(s[1])),
    lambda s: s[1].update(class_id='PRIVATE'),
    lambda s: s[1].update(checked_at=(temporal.shifted(NOW, seconds=1)).isoformat()),
])
def test_untrusted_scheduler_signal_never_becomes_success(mutation):
    payload = source()
    mutation(payload['signals'])
    record = collect_platform(Store(), now=NOW, fetch_gate=OPEN, fetch=lambda: json.dumps(payload).encode())
    assert record['checks'][3]['outcome'] == 'UNKNOWN'
    assert 'PRIVATE' not in json.dumps(record)
