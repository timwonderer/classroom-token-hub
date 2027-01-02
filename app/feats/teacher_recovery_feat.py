"""User-owned recovery coordination and explicitly class-scoped challenges."""
from hashlib import sha256
import hmac
import secrets

import pyotp
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from app import db, rls
from app.feats.base import requires_feat_context
from app.hash_utils import _get_pepper, verify_password, hash_username_lookup
from app.models import User, Seat, ClassEconomy, PasskeyCredential
from app.services.credential_lifecycle import mint_totp_secret, supersede_for_recovery
from app.services.recovery_service import _tables
from app.utils.auth_username import build_hashed_username_fields, normalize_auth_username
from app.utils.canonical_temporal_resolver import SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver
from app.utils.encryption import encrypt_totp, decrypt_totp


def _in_recovery_scope(fn):
    """Teacher recovery reads across the teacher's classes before sign-in; it writes
    each class's challenge rows inside that class (app/rls.py, RLS plan 3.6)."""
    from functools import wraps

    @wraps(fn)
    def wrapper(*args, **kwargs):
        with rls.system_scope(db.session, rls.SystemOperation.TEACHER_RECOVERY):
            return fn(*args, **kwargs)
    return wrapper


def _challenges():
    return db.metadata.tables['recovery_class_challenges']


def code_digest(value, request_id, class_id):
    import json
    payload = json.dumps(['teacher-recovery-code:v2', request_id, class_id, value], separators=(',', ':')).encode()
    return hmac.new(_get_pepper(), payload, sha256).hexdigest()


def resume_digest(value):
    return hmac.new(_get_pepper(), ('teacher-recovery-resume:v1\0' + value).encode(), sha256).hexdigest()


def _nonce_digest(value):
    return sha256(('teacher-recovery-setup:v1\0' + value).encode()).hexdigest()


def _attempt_digest(value):
    return sha256(('teacher-recovery-attempt:v1\0' + value).encode()).hexdigest()


def _lock(request_id):
    requests, _ = _tables()
    owner = db.session.execute(sa.select(requests.c.user_id).where(requests.c.id == request_id)).scalar_one_or_none()
    user = User.query.filter_by(id=owner, user_role='teacher').populate_existing().with_for_update().one_or_none() if owner else None
    row = db.session.execute(sa.select(requests).where(requests.c.id == request_id).with_for_update()).first() if user else None
    return user, row


def _active(user, row):
    return bool(user and row and row.status == 'pending' and row.completed_at is None
                and canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=row.expires_at, reference=canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc).is_later)


def _access(row, nonce):
    return bool(row and row.attempt_nonce_hash and isinstance(nonce, str)
                and hmac.compare_digest(row.attempt_nonce_hash, _attempt_digest(nonce)))


def _clear(request_id, **extra):
    requests, _ = _tables()
    db.session.execute(sa.update(requests).where(requests.c.id == request_id).values(
        setup_nonce_hash=None, setup_totp_encrypted=None, setup_username=None,
        partial_codes=None, resume_pin_hash=None, resume_new_username=None, **extra))


def _coverage(user, row, *, confirmed=False):
    # Only principal ownership metadata and deposited proof results; never roster rows.
    owned = {c.class_id for c in ClassEconomy.query.filter_by(teacher_user_id=user.id).all()}
    required = set(row.required_class_ids or [])
    table = _challenges()
    proofs = db.session.execute(sa.select(table).where(table.c.recovery_request_id == row.id)).all()
    return bool(required and owned == required and {p.class_id for p in proofs} == required
                and (not confirmed or all(p.satisfied_at is not None and p.satisfied_round == row.submission_round for p in proofs)))


@_in_recovery_scope
def class_id_for_ref(*, request_id, class_ref):
    """The class a recovery page names by its public id, found only among this
    attempt's own classes (before sign-in no class is active, app/rls.py)."""
    if not request_id or not isinstance(class_ref, str) or not class_ref:
        return None
    requests, _ = _tables()
    required = db.session.execute(
        sa.select(requests.c.required_class_ids).where(requests.c.id == request_id)
    ).scalar_one_or_none() or []
    match = (ClassEconomy.query.with_entities(ClassEconomy.class_id)
             .filter(ClassEconomy.class_public_id == class_ref, ClassEconomy.class_id.in_(required))
             .first())
    return match.class_id if match else None


def _class_row(row, class_id):
    if class_id not in (row.required_class_ids or []):
        return None
    table = _challenges()
    return db.session.execute(sa.select(table).where(table.c.recovery_request_id == row.id,
        table.c.class_id == class_id).with_for_update()).first()


# Security posture (DOM-IDEN-003 §IX): recovery randomly picks 2 recipients per class.
# With fewer than 3 eligible students that pick is predictable, so the class cannot
# support student-assisted recovery at all.
MIN_CLAIMED_STUDENTS_PER_CLASS = 3


def usernames_required_per_class(class_count):
    """DOM-IDEN-003 §IX: fewer owned classes demand more student usernames per class."""
    return {1: 6, 2: 3, 3: 2}.get(class_count, 1)


def _proof_holds(owned_class_ids, usernames_by_class):
    """Ephemeral knowledge proof. Resolved students live only in this call's locals."""
    required_per_class = usernames_required_per_class(len(owned_class_ids))
    seen_user_ids = set()
    for class_id in owned_class_ids:
        usernames = usernames_by_class[class_id]
        claimed = Seat.query.join(User, User.id == Seat.user_id).filter(
            Seat.class_id == class_id, Seat.role == 'student', Seat.claimed_at.isnot(None))
        claimed_count = claimed.count()
        if claimed_count < MIN_CLAIMED_STUDENTS_PER_CLASS:
            return False
        matched_user_ids = []
        for username in usernames:
            match = claimed.filter(User.username_lookup_hash == hash_username_lookup(username)).with_entities(User.id).first()
            if match is None:
                continue
            # One student in several of this teacher's classes backs one pair only.
            if match.id in seen_user_ids:
                return False
            seen_user_ids.add(match.id)
            matched_user_ids.append(match.id)
        # A class with fewer claimed students than the requirement must prove all of them.
        if len(matched_user_ids) < min(required_per_class, claimed_count):
            return False
    return True


@requires_feat_context('FEAT-IDEN-103')
@_in_recovery_scope
def begin_attempt(*, pairs, current_request_id=None, attempt_nonce=None, correlation_id, idempotency_key):
    """Authorize a recovery attempt from one complete join-code/username proof set.

    Pass creates the attempt with its class proofs; fail creates nothing. The
    submitted usernames and resolved students are never persisted.
    """
    if (not isinstance(pairs, (list, tuple)) or not pairs
            or any(not isinstance(pair, (list, tuple)) or len(pair) != 2
                   or not all(isinstance(v, str) and v.strip() for v in pair) for pair in pairs)):
        return None
    usernames_by_join = {}
    for join_code, username in pairs:
        usernames_by_join.setdefault(join_code.strip().upper(), []).append(normalize_auth_username(username))
    classrooms = {join: ClassEconomy.query.filter_by(join_code=join).first() for join in usernames_by_join}
    teacher_ids = {c.teacher_user_id for c in classrooms.values() if c is not None}
    if None in classrooms.values() or len(teacher_ids) != 1:
        return None
    user = User.query.filter_by(id=teacher_ids.pop(), user_role='teacher').populate_existing().with_for_update().one_or_none()
    if not user:
        return None
    requests, _ = _tables()
    now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
    existing = db.session.execute(sa.select(requests).where(requests.c.user_id == user.id,
        requests.c.status == 'pending', requests.c.expires_at > now,
        requests.c.selection_started_at.isnot(None))).first()
    if existing:
        return dict(id=existing.id, nonce=attempt_nonce, existing=True) if existing.id == current_request_id and _access(existing, attempt_nonce) else None
    owned = sorted(c.class_id for c in ClassEconomy.query.filter_by(teacher_user_id=user.id).all())
    usernames_by_class = {classrooms[join].class_id: names for join, names in usernames_by_join.items()}
    if sorted(usernames_by_class) != owned or not _proof_holds(owned, usernames_by_class):
        return None
    nonce = secrets.token_urlsafe(32)
    request_id = db.session.execute(sa.insert(requests).values(user_id=user.id, status='pending',
        expires_at=canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="shift_timestamp",
            timestamp=now, elapsed_seconds=5 * 86400).shifted_timestamp_utc, required_class_ids=owned,
        attempt_nonce_hash=_attempt_digest(nonce)).returning(requests.c.id)).scalar_one()
    for class_id in owned:
        with rls.class_context(db.session, class_id):
            db.session.execute(sa.insert(_challenges()), [
                dict(recovery_request_id=request_id, class_id=class_id, proof_verified_at=now)])
    return dict(id=request_id, nonce=nonce, existing=False,
                class_refs=[c.class_public_id for c in classrooms.values()])


@requires_feat_context('FEAT-IDEN-103')
@_in_recovery_scope
def select_class_recipients(*, request_id, attempt_nonce, class_id, correlation_id, idempotency_key):
    user, row = _lock(request_id)
    if not _active(user, row) or not _access(row, attempt_nonce) or not _coverage(user, row):
        return False
    # Every row touched from here belongs to this one class (app/rls.py).
    with rls.class_context(db.session, class_id):
        challenge = _class_row(row, class_id)
        if not challenge:
            return False
        if challenge.selected_at:
            return True
        requests, codes = _tables()
        now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
        # Freeze one ceremony per principal; failed proof staging cannot reserve/reroll it.
        other = db.session.execute(sa.select(requests.c.id).where(requests.c.user_id == user.id,
            requests.c.id != row.id, requests.c.status == 'pending', requests.c.expires_at > now,
            requests.c.selection_started_at.isnot(None))).first()
        if other:
            return False
        eligible = [s.id for s in Seat.query.filter_by(class_id=class_id, role='student').filter(
            Seat.user_id.isnot(None), Seat.claimed_at.isnot(None)).order_by(Seat.id).all()]
        if len(eligible) < MIN_CLAIMED_STUDENTS_PER_CLASS:
            return False
        selected = secrets.SystemRandom().sample(eligible, 2)
        db.session.execute(sa.insert(codes), [dict(recovery_request_id=row.id, class_id=class_id, seat_id=s) for s in selected])
        table = _challenges()
        db.session.execute(sa.update(table).where(table.c.recovery_request_id == row.id, table.c.class_id == class_id).values(
            selected_at=now, selected_count=len(selected)))
        db.session.execute(sa.update(requests).where(requests.c.id == row.id).values(selection_started_at=row.selection_started_at or now))
        return True


@requires_feat_context('FEAT-IDEN-104')
@_in_recovery_scope
def issue_confirmation(*, request_id, class_id, code_id, seat_id, principal_id, passphrase, correlation_id, idempotency_key):
    user, row = _lock(request_id)
    if not _active(user, row):
        return None
    # Every row touched from here belongs to this one class (app/rls.py).
    with rls.class_context(db.session, class_id):
        challenge = _class_row(row, class_id)
        if not challenge or not challenge.selected_at or challenge.satisfied_round == row.submission_round:
            return None
        _, codes = _tables()
        selected = db.session.execute(sa.select(codes).where(codes.c.recovery_request_id == row.id,
            codes.c.class_id == class_id, codes.c.id == code_id, codes.c.seat_id == seat_id).with_for_update()).first()
        seat = Seat.query.filter_by(id=seat_id, class_id=class_id, user_id=principal_id, role='student').first()
        principal = User.query.filter_by(id=principal_id).populate_existing().with_for_update().one_or_none()
        if not selected or not seat or not seat.claimed_at or not principal or not verify_password(passphrase, principal.passphrase_hash):
            return None
        value = f'{secrets.randbelow(1000000):06d}'
        now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
        code_ttl_end = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="shift_timestamp",
            timestamp=now, elapsed_seconds=30 * 60).shifted_timestamp_utc
        db.session.execute(sa.update(codes).where(codes.c.id == code_id, codes.c.class_id == class_id).values(
            code_hash=code_digest(value, row.id, class_id), verified_at=now, issued_round=row.submission_round,
            code_expires_at=min(code_ttl_end, row.expires_at), dismissed=False))
        return value


@requires_feat_context('FEAT-IDEN-105')
@_in_recovery_scope
def confirm_class(*, request_id, attempt_nonce, class_id, code, correlation_id, idempotency_key):
    user, row = _lock(request_id)
    if not _active(user, row) or not _access(row, attempt_nonce):
        return False
    # Every row touched from here belongs to this one class (app/rls.py).
    with rls.class_context(db.session, class_id):
        challenge = _class_row(row, class_id)
        if not challenge or not challenge.selected_at:
            return False
        table = _challenges()
        db.session.execute(sa.update(table).where(table.c.recovery_request_id==row.id,
            table.c.class_id==class_id).values(received_round=row.submission_round))
        # Return the same receipt for every code. Validity remains server-private.
        if challenge.satisfied_round == row.submission_round:
            return True
        if not isinstance(code, str) or len(code) != 6 or not code.isascii() or not code.isdigit():
            return True
        _, codes = _tables()
        digest = code_digest(code, row.id, class_id)
        now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
        candidates = db.session.execute(sa.select(codes).where(codes.c.recovery_request_id == row.id,
            codes.c.class_id == class_id, codes.c.code_hash == digest, codes.c.issued_round==row.submission_round,
            codes.c.code_expires_at > now).with_for_update()).all()
        if any(Seat.query.filter_by(id=c.seat_id, class_id=class_id, role='student').filter(
            Seat.user_id.isnot(None), Seat.claimed_at.isnot(None)).first() for c in candidates):
            db.session.execute(sa.update(table).where(table.c.recovery_request_id == row.id, table.c.class_id == class_id).values(
                satisfied_at=now, satisfied_round=row.submission_round))
            db.session.execute(sa.update(codes).where(codes.c.recovery_request_id == row.id, codes.c.class_id == class_id).values(code_hash=None, code_expires_at=None))
        return True


@requires_feat_context('FEAT-IDEN-105')
@_in_recovery_scope
def authorize_setup(*, request_id, attempt_nonce, username, correlation_id, idempotency_key):
    user, row = _lock(request_id)
    if not _active(user, row) or not _access(row, attempt_nonce) or row.setup_nonce_hash:
        return None
    if not _coverage(user, row, confirmed=True):
        _clear(row.id, submission_round=row.submission_round + 1)
        return None
    username = normalize_auth_username(username)
    if not username or len(username)>100 or User.query.filter(User.username_lookup_hash==hash_username_lookup(username), User.id!=user.id).first():
        return None
    supersede_for_recovery(user)
    nonce, secret = secrets.token_urlsafe(32), mint_totp_secret()
    requests, _ = _tables()
    # Keep attempt resume authority; accepted class proofs outlive a browser session.
    db.session.execute(sa.update(requests).where(requests.c.id==row.id).values(setup_nonce_hash=_nonce_digest(nonce),
        setup_totp_encrypted=encrypt_totp(secret), setup_username=encrypt_totp(username)))
    return dict(nonce=nonce, secret=secret, username=username)


@requires_feat_context('FEAT-IDEN-106')
@_in_recovery_scope
def complete_setup(*, request_id, nonce, totp_code, correlation_id, idempotency_key):
    user, row = _lock(request_id)
    if (not _active(user, row) or not isinstance(nonce, str) or not row.setup_nonce_hash
            or not hmac.compare_digest(row.setup_nonce_hash, _nonce_digest(nonce))):
        return False
    if not _coverage(user, row, confirmed=True):
        return False
    try:
        secret = decrypt_totp(row.setup_totp_encrypted)
        username = decrypt_totp(row.setup_username)
    except ValueError:
        return False
    if not secret or not username or not pyotp.TOTP(secret).verify(totp_code):
        return False
    if User.query.filter(User.username_lookup_hash == hash_username_lookup(username), User.id != user.id).first():
        return False
    savepoint = db.session.begin_nested()
    try:
        _, user.username_hash, user.username_lookup_hash = build_hashed_username_fields(username)
        user.totp_secret_encrypted = row.setup_totp_encrypted
        user.current_session_nonce = secrets.token_hex(32)
        user.credential_generation = user.credential_generation + 1
        PasskeyCredential.query.filter_by(user_id=user.id).delete(synchronize_session=False)
        _clear(row.id, status='verified', completed_at=canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc, attempt_nonce_hash=None)
        db.session.flush()
        savepoint.commit()
    except IntegrityError:
        savepoint.rollback()
        return False
    return True



def read_setup(request_id, nonce):
    """Pure read for re-displaying an authorized enrollment form."""
    requests, _ = _tables()
    row = db.session.execute(sa.select(requests).where(requests.c.id == request_id)).first()
    if (not row or row.status != 'pending' or row.completed_at is not None
            or not canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=row.expires_at, reference=canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc).is_later
            or not isinstance(nonce, str) or not row.setup_nonce_hash
            or not hmac.compare_digest(row.setup_nonce_hash, _nonce_digest(nonce))):
        return None
    try:
        secret = decrypt_totp(row.setup_totp_encrypted)
        username = decrypt_totp(row.setup_username)
    except ValueError:
        return None
    return dict(secret=secret, username=username) if secret and username else None


@requires_feat_context('FEAT-IDEN-105')
@_in_recovery_scope
def save_progress(*, request_id, attempt_nonce, username='', correlation_id, idempotency_key):
    user, row = _lock(request_id)
    if not _active(user, row) or not _access(row, attempt_nonce):
        return None
    requests, _ = _tables()
    for _ in range(20):
        pin = f'{secrets.randbelow(1000000):06d}'
        digest = resume_digest(pin)
        if not db.session.execute(sa.select(requests.c.id).where(requests.c.resume_pin_hash==digest)).first():
            break
    else:
        return None
    db.session.execute(sa.update(requests).where(requests.c.id==row.id).values(resume_pin_hash=digest,
        partial_codes=None, resume_new_username=encrypt_totp(username) if username else None))
    return pin


@requires_feat_context('FEAT-IDEN-105')
@_in_recovery_scope
def resume_attempt(*, pin, correlation_id, idempotency_key):
    from app.services.recovery_service import find_recovery_request_by_resume_pin
    found = find_recovery_request_by_resume_pin(resume_digest(pin), canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc)
    if not found:
        return None
    user, row = _lock(found.id)
    if not _active(user, row) or row.resume_pin_hash != resume_digest(pin):
        return None
    nonce = secrets.token_urlsafe(32)
    requests, _ = _tables()
    db.session.execute(sa.update(requests).where(requests.c.id==row.id).values(attempt_nonce_hash=_attempt_digest(nonce),
        setup_nonce_hash=None, setup_totp_encrypted=None, setup_username=None))
    return dict(id=row.id, nonce=nonce)


@_in_recovery_scope
def attempt_status(request_id, nonce):
    requests, _ = _tables()
    row = db.session.execute(sa.select(requests).where(requests.c.id==request_id)).first()
    if (not row or not _access(row, nonce) or row.status!='pending'
            or not canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=row.expires_at, reference=canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc).is_later):
        return None
    table = _challenges()
    proofs = {p.class_id:p for p in db.session.execute(sa.select(table).where(table.c.recovery_request_id==row.id))}
    if set(proofs) != set(row.required_class_ids) or not all(p.selected_at for p in proofs.values()):
        return None
    classes = {c.class_id:c for c in ClassEconomy.query.filter_by(teacher_user_id=row.user_id).all()}
    if not set(row.required_class_ids).issubset(classes):
        return None
    # Received is solely an input receipt; no correctness, generation times or recipients.
    return dict(expires_at=row.expires_at, classes=[dict(class_ref=classes[c].class_public_id, number=i+1, label=classes[c].display_name or classes[c].section or classes[c].join_code,
        received=c in proofs and proofs[c].received_round==row.submission_round,
        selected=c in proofs and proofs[c].selected_at is not None) for i,c in enumerate(row.required_class_ids)])
