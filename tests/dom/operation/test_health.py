import pytest
from sqlalchemy.exc import SQLAlchemyError
from app import db


def test_DOM_OPS_001__health_ok(client):
    resp = client.get('/health')
    assert resp.status_code == 200
    assert resp.data == b'ok'


def test_DOM_OPS_001__health_db_error(monkeypatch, client):
    def raise_error(*args, **kwargs):
        raise SQLAlchemyError("fail")
    # The /health probe issues db.session.scalar(text('SELECT 1')). Patch the
    # method production actually invokes; patching db.session.execute does not
    # intercept it (Session.scalar routes through _execute_internal on the real
    # Session, not the scoped_session proxy), so the probe would run for real.
    monkeypatch.setattr(db.session, 'scalar', raise_error)
    resp = client.get('/health')
    assert resp.status_code == 500
    assert resp.is_json
    assert resp.json['error'] == 'Database error'


def test_DOM_OPS_001__bounded_status_signals(client):
    resp = client.get('/health/status')
    assert resp.status_code == 200
    assert 'observed_at' in resp.json
    assert {signal['key'] for signal in resp.json['signals']} >= {
        'login', 'attendance', 'payroll', 'database', 'invariant_verification'
    }
    database = next(signal for signal in resp.json['signals'] if signal['key'] == 'database')
    assert database['checked_at'] is not None
    assert all(signal['checked_at'] is None for signal in resp.json['signals']
               if signal['diagnostic_code'] == 'CHECK_NOT_REGISTERED')
    assert all('class_id' not in signal for signal in resp.json['signals'])


def test_DOM_OPS_001__deep_health_surface_is_retired(client):
    assert client.get('/health/deep').status_code == 404


def test_scheduler_status_reads_no_class_data_and_never_renews_evidence(client, app, monkeypatch, tmp_path):
    from app.scheduler_health import record_execution
    path = tmp_path / 'heartbeat.json'
    app.config['SCHEDULER_HEALTH_PATH'] = str(path)
    statements = []
    def scalar(statement):
        statements.append(str(statement))
        return 1
    def forbidden(*args, **kwargs):
        raise AssertionError('Health must not query domain data or mutate')
    monkeypatch.setattr(db.session, 'scalar', scalar)
    for method in ('execute', 'query', 'commit', 'flush', 'add'):
        monkeypatch.setattr(db.session, method, forbidden)
    with app.app_context():
        record_execution()
    before = path.read_bytes()
    response = client.get('/health/status')
    assert response.status_code == 200
    assert statements == ['SELECT 1']
    assert path.read_bytes() == before
    signal = next(s for s in response.json['signals'] if s['key'] == 'background_jobs')
    assert signal['outcome'] == 'PASS'
    app.config.pop('SCHEDULER_HEALTH_PATH', None)
