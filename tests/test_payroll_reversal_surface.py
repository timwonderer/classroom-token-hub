"""Reversing a teacher's manual payment (FEAT-PROD-003); automatic payroll is refused."""
from datetime import datetime,timezone
from decimal import Decimal
from app.extensions import db
from app.models import PayrollEvent,Transaction
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.dom.prod.test_attendance_invalidation_command import _paid_sources
from tests.helpers.payroll_fixture import allow_historical_payroll_recovery
from tests.helpers.class_request import class_request


def _payment(app,client):
    classroom=initialize_as_teacher('chemistry_p1',client,app)
    source,ctx,target,pairs,event=_paid_sources(app)
    return source,event


def _credit(app,client,mechanism='TEACHER'):
    from app.feats.base import FEATContext
    from app.feats.prod import record_payroll_event
    from app.services.context_resolver import CanonicalContext
    from app.services.ledger_settlement_service import settle_balances
    classroom=initialize_as_teacher('chemistry_p1',client,app)
    ctx=CanonicalContext(classroom.teacher_user.id,classroom.class_id,classroom.teacher_seat.id,'teacher')
    target=classroom.students[0].seat.id
    event=record_payroll_event(ctx=ctx,target_seat_id=target,payroll_event_type='manual_credit',
        correlation_id='corr_manual-credit',idempotency_key='manual-credit',mechanism=mechanism,
        reference_time_utc=datetime(2026,8,3,18,tzinfo=timezone.utc),amount=Decimal('5.00')).payroll_event
    with FEATContext('FEAT-LED-003',idempotency_key='manual-credit-settle'):
        settle_balances(target,ctx.class_id)
    return classroom,event


def _preview(client,event):return client.get(f'/admin/payroll/event/{event.id}/recovery-preview')

def _confirm(client,event,p,key='surface:recovery:1',page_class_id=None):
    client=class_request(client,page_class_id or event.class_id)
    return client.post(f'/admin/payroll/event/{event.id}/reverse',json={'idempotency_key':key,'expected_preview_identity':p['expected_preview_identity']})


def test_a_manual_payment_can_be_reversed_from_the_payroll_page(app,client):
    classroom,event=_credit(app,client); original_summary=event.summary_json.copy(); correlation=event.correlation_id
    p=_preview(client,event); assert p.status_code==200 and p.json['recovery_kind']=='EXACT_REVERSAL'
    response=_confirm(client,event,p.json); assert response.status_code==200,response.data
    reversal=PayrollEvent.query.filter_by(class_id=classroom.class_id,payroll_event_type='reversal').one()
    assert reversal.correlation_id==correlation and reversal.target_seat_id==event.target_seat_id
    assert PayrollEvent.query.filter_by(id=event.id).one().summary_json==original_summary
    credit=Transaction.query.filter_by(idempotency_key='manual-credit').one()
    counter=Transaction.query.filter_by(compensation_origin_locator=f'ledger-credit:v1:{credit.id}').one()
    assert counter.amount==-credit.amount and counter.compensation_amount_cents==credit.amount_cents


def test_an_entry_cannot_be_reversed_twice(app,client):
    _,event=_credit(app,client);p=_preview(client,event).json
    assert _confirm(client,event,p).status_code==200
    assert _confirm(client,event,p).json['replayed']
    assert _preview(client,event).json['code']=='ALREADY_RECOVERED'
    assert PayrollEvent.query.filter_by(payroll_event_type='reversal').count()==1


def test_a_reversal_cannot_itself_be_reversed(app,client):
    _,event=_credit(app,client);_confirm(client,event,_preview(client,event).json)
    reversal=PayrollEvent.query.filter_by(payroll_event_type='reversal').one()
    assert _preview(client,reversal).status_code==409


def test_reversal_is_scoped_to_the_active_class(app,client):
    _,event=_payment(app,client)
    other=initialize_as_teacher('biology_block_a',client,app)
    assert _preview(client,event).status_code==404
    assert _confirm(client,event,{'expected_preview_identity':'foreign'},page_class_id=other.class_id).status_code==404


def test_the_payroll_page_offers_the_control(app,client):
    _,event=_credit(app,client)
    html=client.get('/admin/payroll').get_data(as_text=True)
    assert '>Reverse</button>' in html and 'recovery-preview' in html
    assert 'onsubmit="return confirm(\'Reverse' not in html


def _refused(client,monkeypatch,event,code):
    with monkeypatch.context() as patch:  # a genuine signed preview, as one issued before the ruling
        allow_historical_payroll_recovery(patch)
        genuine=_preview(client,event).json
    assert 'expected_preview_identity' in genuine
    from app.services.ledger_balance_query_service import get_available_balance
    before=(Transaction.query.count(),PayrollEvent.query.count(),get_available_balance(event.target_seat_id,event.class_id,'checking'))
    for url in ('/admin/payroll','/admin/banking'):
        assert f'/admin/payroll/event/{event.id}/recovery-preview' not in client.get(url).get_data(as_text=True)
    assert _preview(client,event).json['code']==code
    response=_confirm(client,event,genuine,key='surface:refused')
    assert response.status_code==409 and response.json['code']==code
    tx=Transaction.query.filter_by(class_id=event.class_id,idempotency_key=event.idempotency_key).one()
    assert class_request(client,event.class_id).post(f'/admin/void-transaction/{tx.id}',headers={'X-Requested-With':'XMLHttpRequest'}).status_code==400
    assert (Transaction.query.count(),PayrollEvent.query.count(),get_available_balance(event.target_seat_id,event.class_id,'checking'))==before


def test_automatic_payroll_is_not_reversible_by_any_route(app,client,monkeypatch):
    """Corrected only by invalidating the interval, which keeps attendance and money in step."""
    _,event=_payment(app,client)
    _refused(client,monkeypatch,event,'AUTOMATIC_PAYROLL')


def test_a_platform_credit_sharing_the_manual_type_is_not_reversible(app,client,monkeypatch):
    """PROD-PAY-001 corrections differ from a teacher's own credit only by mechanism."""
    _,event=_credit(app,client,mechanism='SYSTEM')
    assert Transaction.query.filter_by(idempotency_key='manual-credit').one().type=='manual_payment'
    _refused(client,monkeypatch,event,'NOT_REVERSIBLE')


def test_a_partly_recovered_manual_payment_is_refused_by_page_and_command(app,client):
    """Only an exact reversal is authorized, and it cannot follow a partial one (FEAT-LED-002 VI.1.1)."""
    from app.feats.base import FEATContext
    from app.services.ledger_posting_service import create_pending_transaction
    from app.services.ledger_recovery_service import ledger_origin_locator
    classroom,event=_credit(app,client)
    credit=Transaction.query.filter_by(idempotency_key='manual-credit').one()
    with FEATContext('FEAT-LED-002',idempotency_key='partial-recovery'):
        create_pending_transaction(seat_id=credit.seat_id,class_id=credit.class_id,actor_seat_id=classroom.teacher_seat_id,
            target_seat_id=credit.seat_id,mechanism='teacher',amount=Decimal('-1.00'),account_type='checking',
            type='payroll_correction',description='Partial recovery',idempotency_key='partial-recovery',
            compensation_origin_locator=ledger_origin_locator(credit),correction_intent_locator='partial-recovery',
            compensation_amount_cents=100)
    db.session.commit()
    assert f'/admin/payroll/event/{event.id}/recovery-preview' not in client.get('/admin/payroll').get_data(as_text=True)
    response=_preview(client,event)
    assert response.status_code==409 and response.json['code']=='ALREADY_RECOVERED'


def test_a_manual_payment_is_not_reversed_by_the_generic_ledger_route(app,client):
    """It must reverse the payroll event with the money, so only FEAT-PROD-003 may do it."""
    _,event=_credit(app,client)
    tx=Transaction.query.filter_by(idempotency_key='manual-credit').one()
    assert class_request(client, _.class_id).post(f'/admin/void-transaction/{tx.id}',headers={'X-Requested-With':'XMLHttpRequest'}).status_code==400
    assert Transaction.query.filter(Transaction.compensation_amount_cents>0).count()==0

def test_an_entry_with_no_linked_transaction_is_refused_not_500(app,client,monkeypatch):
    _,event=_credit(app,client)
    import app.feats.attendance_interval_invalidation_feat as feat
    monkeypatch.setattr(feat,'resolve_payroll_credit_locator',lambda **kwargs:None)
    response=_preview(client,event)
    assert response.status_code==409 and response.json['code']=='PROVENANCE_UNAVAILABLE'
    assert PayrollEvent.query.filter_by(payroll_event_type='reversal').count()==0


def test_interval_and_residual_history_use_exact_signed_negative_effects(app,client,monkeypatch):
    allow_historical_payroll_recovery(monkeypatch)
    from app.feats.attendance_interval_invalidation_feat import preview_attendance_interval_invalidation,invalidate_attendance_interval
    initialize_as_teacher('chemistry_p1',client,app)
    classroom,ctx,target,pairs,event=_paid_sources(app)
    args=dict(ctx=ctx,target_seat_id=target,opening_event_id=pairs[0][0],closing_event_id=pairs[0][1],reason_code='INVALID_ATTENDANCE')
    p=preview_attendance_interval_invalidation(**args)
    invalidate_attendance_interval(**args,idempotency_key='history-interval',expected_preview_identity=p.identity)
    p=_preview(client,event).json;response=_confirm(client,event,p,key='history-residual')
    assert response.status_code==200
    from app.routes.admin import _build_payroll_event_display_rows
    corrections=PayrollEvent.query.filter_by(class_id=ctx.class_id,payroll_event_type='correction').all()
    rows=_build_payroll_event_display_rows(ctx=ctx,payroll_events=corrections)
    assert len(rows)==2 and all(row['display_amount']=='$-1.00' for row in rows)
    assert '$-1.00' in client.get('/admin/payroll-history').get_data(as_text=True)


def test_missing_correction_proof_is_unavailable_in_all_history_views(app,client,monkeypatch):
    allow_historical_payroll_recovery(monkeypatch)
    from tests.test_student_detail_attendance_intervals import _detail_url
    classroom,event=_payment(app,client);_confirm(client,event,_preview(client,event).json)
    import app.feats.attendance_interval_invalidation_feat as feat
    from app.utils.audit_verifier import CreationEvidenceBatch
    monkeypatch.setattr(feat,'verified_creation_evidences',lambda items,class_id,**kwargs:
        CreationEvidenceBatch(tuple(None for _ in items),'UNAVAILABLE','TEST_PROOF_REMOVED'))
    for url in ('/admin/payroll','/admin/payroll-history',_detail_url(client,classroom.students[0].seat.public_id)):
        response=client.get(url);assert response.status_code==200,response.data
        html=response.get_data(as_text=True)
        assert 'Contribution unavailable' in html
    html=client.get(_detail_url(client,classroom.students[0].seat.public_id)).get_data(as_text=True)
    assert 'Total unavailable' in html


def test_missing_and_malformed_correction_locators_never_fabricate_zero(app,client):
    from app.feats.base import FEATContext,audit_protected
    from app.utils.audit_verifier import PROTECTED_FIELDS_BY_TABLE
    from app.extensions import db
    from app.routes.admin import _build_payroll_event_display_rows
    from tests.test_student_detail_attendance_intervals import _detail_url
    from datetime import datetime,timezone
    classroom,event=_payment(app,client)
    from app.services.context_resolver import CanonicalContext
    ctx=CanonicalContext(classroom.teacher_user.id,event.class_id,classroom.teacher_seat.id,'teacher')
    cases=[('correction',{}),('correction',{'ledger_result_locator':'malformed'}),('reversal',{'command_receipt':{}})]
    records=[]
    for index,(kind,summary) in enumerate(cases):
        with FEATContext('FEAT-PROD-003',idempotency_key=f'unprovable-correction:{index}'):
            record=PayrollEvent(class_id=event.class_id,target_seat_id=event.target_seat_id,actor_seat_id=ctx.seat_id,
                correlation_id=f'corr_unprovable-correction:{index}',idempotency_key=f'unprovable-correction:{index}',
                policy_uuid=event.policy_uuid,mechanism='TEACHER',payroll_event_type=kind,recorded_at=datetime.now(timezone.utc),summary_json=summary)
            db.session.add(record);db.session.flush();audit_protected('payroll_event',record,'INSERT',PROTECTED_FIELDS_BY_TABLE['payroll_event'])
            records.append(record)
    rows=_build_payroll_event_display_rows(ctx=ctx,payroll_events=records)
    assert all(row['amount'] is None and row['display_amount']=='Contribution unavailable' for row in rows)
    for url in ('/admin/payroll','/admin/payroll-history',_detail_url(client,classroom.students[0].seat.public_id)):
        response=client.get(url);assert response.status_code==200,response.data
        assert 'Contribution unavailable' in response.get_data(as_text=True)
