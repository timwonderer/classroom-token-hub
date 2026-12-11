"""DOM-OPS-001: shared executor evidence without tenant reads or GET writes."""
from datetime import datetime, timezone
import json

import pytest
from flask import Flask
from app import scheduler_health
from tests.helpers import temporal

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)

@pytest.fixture
def evidence(tmp_path):
    app = Flask(__name__)
    path = tmp_path / 'heartbeat.json'
    app.config['SCHEDULER_HEALTH_PATH'] = str(path)
    with app.app_context():
        yield path

@pytest.mark.parametrize('age,outcome', [(0, 'PASS'), (120, 'PASS'), (121, 'FAIL'), (-1, 'UNKNOWN')])
def test_execution_freshness_preserves_source_timestamp(evidence, age, outcome):
    executed = temporal.shifted(NOW, seconds=-age)
    evidence.write_text(json.dumps({'schema_version': 'scheduler-heartbeat-v1', 'executed_at': executed.isoformat()}))
    before = evidence.read_bytes()
    signal = scheduler_health.execution_signal(scheduler_health.read_execution_evidence(), now=NOW)
    assert signal['outcome'] == outcome
    if outcome == 'PASS':
        assert signal['checked_at'] == executed.isoformat()
    assert evidence.read_bytes() == before

# SPEC-OPS-006: fractional seconds must not round a boundary in the heartbeat's favour.
@pytest.mark.parametrize('executed_at,outcome', [
    ('2026-12-09T12:00:00.500000+00:00', 'UNKNOWN'),  # 0.5 s in the future
    ('2026-12-09T11:58:00+00:00', 'PASS'),            # exactly 120 s old
    ('2026-12-09T11:57:59.500000+00:00', 'FAIL'),     # 120.5 s old
])
def test_execution_freshness_boundaries_are_exact(evidence, executed_at, outcome):
    evidence.write_text(json.dumps({'schema_version': 'scheduler-heartbeat-v1', 'executed_at': executed_at}))
    signal = scheduler_health.execution_signal(scheduler_health.read_execution_evidence(), now=NOW)
    assert signal['outcome'] == outcome

@pytest.mark.parametrize('body', ['not json', '{}', 'x' * 257, '{"schema_version":"scheduler-heartbeat-v1","executed_at":null}'])
def test_malformed_evidence_is_unknown_without_payload_disclosure(evidence, body):
    evidence.write_text(body)
    signal = scheduler_health.execution_signal(scheduler_health.read_execution_evidence(), now=NOW)
    assert signal['outcome'] == 'UNKNOWN'
    assert signal['checked_at'] is None
    assert set(signal) == {'key', 'layer', 'outcome', 'epistemic_state', 'diagnostic_code', 'checked_at'}

def test_missing_is_failed_execution_not_a_successful_http_check(evidence):
    assert scheduler_health.execution_signal(scheduler_health.read_execution_evidence(), now=NOW)['diagnostic_code'] == 'SCHEDULER_EXECUTION_MISSING'
    assert not evidence.exists()

def test_writer_and_independent_worker_share_only_execution_time(evidence):
    with temporal.pinned_clock(NOW):
        scheduler_health.record_execution()
    data = json.loads(evidence.read_text())
    assert set(data) == {'schema_version', 'executed_at'}
    assert evidence.stat().st_mode & 0o777 == 0o600
    other = Flask('other-worker')
    other.config['SCHEDULER_HEALTH_PATH'] = str(evidence)
    with other.app_context(), temporal.pinned_clock(NOW):
        assert scheduler_health.execution_signal(scheduler_health.read_execution_evidence(), now=temporal.now())['outcome'] == 'PASS'

def test_failed_write_is_bounded_and_does_not_raise(evidence, monkeypatch, caplog):
    def fail(*args):
        raise OSError('PRIVATE DETAILS')
    monkeypatch.setattr(scheduler_health.os, 'replace', fail)
    scheduler_health.record_execution()
    assert 'PRIVATE DETAILS' not in caplog.text
    assert not evidence.exists()
    assert list(evidence.parent.iterdir()) == []
