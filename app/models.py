"""
Database models for Classroom Token Hub.

All SQLAlchemy models are defined here with proper relationships and properties.
Times are stored as UTC in the database.
"""

from decimal import Decimal, InvalidOperation
import enum
import logging
import secrets
import uuid
from types import SimpleNamespace

import pytz
import sqlalchemy as sa
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Session, validates, synonym
from sqlalchemy import event
from sqlalchemy.dialects.postgresql import JSONB
from app.extensions import db
from app.utils.encryption import PIIEncryptedType, normalize_totp_for_storage
from app.utils.canonical_temporal_resolver import (
    CLASS_LEVEL_EVALUATION,
    SYSTEM_LEVEL_EVALUATION,
    canonical_temporal_resolver,
)

logger = logging.getLogger(__name__)


def _quantize_currency(value):
    """
    Convert a value to Decimal and quantize to 2 decimal places for currency.

    This ensures exact decimal representation and fixes floating-point errors
    like -0.00 overdraft fees and unpayable rent balances.

    Args:
        value: A Decimal, float, int, or numeric value

    Returns:
        Decimal: The value quantized to 2 decimal places (e.g., 123.45)
    """
    if value is None:
        return Decimal('0.00')
    try:
        if isinstance(value, Decimal):
            if not value.is_finite():
                return Decimal('0.00')
            return value.quantize(Decimal('0.01'))
        else:
            quantized = Decimal(str(value)).quantize(Decimal('0.01'))
            if not quantized.is_finite():
                return Decimal('0.00')
            return quantized
    except (InvalidOperation, ValueError, TypeError):
        # Handle NaN, Infinity, or unparseable values
        return Decimal('0.00')

def _resolver_now():
    """Column default/onupdate callable: SQLAlchemy needs a callable, so this is the
    one sanctioned indirection (SPEC-TIME-001 migration playbook). Platform stamps are SLE."""
    return canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc



# -------------------- MODELS --------------------


# -------------------- ENUMS --------------------

class AttendanceReasonCode(str, enum.Enum):
    """Reason codes for attendance session boundaries."""
    HALL_PASS = 'hall_pass'
    DONE_FOR_DAY = 'done_for_day'
    START_WORK = 'start_work'


# Legacy tap reason enum removed; attendance is expressed through attendance_sessions (DOM-PROD-001).




class TransactionStatus(str, enum.Enum):
    PENDING = 'pending'
    POSTED = 'posted'

class AccountType(str, enum.Enum):
    CHECKING = 'checking'
    SAVINGS = 'savings'


class LedgerMechanism(str, enum.Enum):
    SELF = 'self'
    TEACHER = 'teacher'
    SYSTEM = 'system'

class UserRole(str, enum.Enum):
    STUDENT = 'student'
    TEACHER = 'teacher'
    SYSADMIN = 'sysadmin'


class CredentialOperationPurpose(str, enum.Enum):
    """What a credential operation does (SPEC-IDEN-002 §V; immutable once opened)."""
    TOTP_REPLACE = 'totp_replace'
    PASSKEY_ENROLL = 'passkey_enroll'
    PASSKEY_REVOKE = 'passkey_revoke'
    SIGN_IN = 'sign_in'


# Alerting history is represented in alert_events (DOM-OPS-001)


class User(db.Model):
    """Global authentication, recovery, and session principal."""

    __tablename__ = 'users'
    # users.id is a random UUID (INV-ARC-019 §VI). The PK already implies
    # uniqueness; uq_users_id states it explicitly.
    __table_args__ = (
        db.UniqueConstraint('id', name='uq_users_id'),
    )

    id = db.Column(
        db.Uuid(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        server_default=db.text('gen_random_uuid()'),
    )
    user_role = db.Column(
        db.Enum(UserRole, values_callable=lambda x: [e.value for e in x], name='user_role_enum'),
        nullable=True,
        index=True,
    )
    username_hash = db.Column(db.String(64), unique=True, nullable=False, index=True)
    username_lookup_hash = db.Column(db.String(64), unique=True, nullable=True, index=True)
    totp_secret_encrypted = db.Column(db.String(200), nullable=True)
    pin_hash = db.Column(db.Text, nullable=True)
    passphrase_hash = db.Column(db.Text, nullable=True)
    last_signed_in_at = db.Column(db.DateTime(timezone=True), nullable=True, index=True)
    current_session_started_at = db.Column(db.DateTime(timezone=True), nullable=True)
    current_session_expires_at = db.Column(db.DateTime(timezone=True), nullable=True)
    current_session_nonce = db.Column(db.String(128), nullable=True, index=True)
    # Identity's monotonic credential generation (DOM-IDEN-003 §VII.A): advanced by
    # credential activation, replacement or removal; never reset or reused.
    credential_generation = db.Column(db.Integer, nullable=False, default=1, server_default='1')
    # Student recovery fields
    reset_code = db.Column(db.String(8), nullable=True)
    reset_code_generated_at = db.Column(db.DateTime(timezone=True), nullable=True)
    reset_code_expires_at = db.Column(db.DateTime(timezone=True), nullable=True)
    recovery_setup_nonce_hash = db.Column(db.String(64), nullable=True)
    recovery_setup_expires_at = db.Column(db.DateTime(timezone=True), nullable=True)
    last_active_seat_id = db.Column(
        db.Integer,
        db.ForeignKey('seats.id', ondelete='SET NULL', use_alter=True, name='fk_users_last_active_seat_id_seats'),
        nullable=True,
        index=True,
    )

    # Transitional pointer until session restoration is fully seat-based.
    last_active_class_id = db.Column(
        db.String(36),
        db.ForeignKey('classes.class_id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )
    provisioning_expires_at = db.Column(db.DateTime(timezone=True), nullable=True, index=True)

    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, onupdate=_resolver_now, nullable=False)

    configuration_export_verifier = db.Column(db.String(64), nullable=True)
    configuration_export_expires_at = db.Column(db.DateTime(timezone=True), nullable=True)

    # Hall pass public verification token (256-bit, capability-based, rotatable)
    # Used for /verify/hallpass/<token> and not derived from teacher authority
    hall_pass_verify_token = db.Column(db.String(64), unique=True, nullable=True, index=True)

    @staticmethod
    def generate_verify_token() -> str:
        """Generate a new 256-bit random hall pass verification token."""
        import secrets
        return secrets.token_hex(32)

    seats = db.relationship(
        'Seat',
        backref='user',
        lazy='dynamic',
        cascade='save-update, merge',
        passive_deletes='all',
        foreign_keys='Seat.user_id',
    )
    last_active_seat = db.relationship('Seat', foreign_keys=[last_active_seat_id], post_update=True)

    @validates('totp_secret_encrypted')
    def _validate_totp_secret_encrypted(self, _key, value):
        return normalize_totp_for_storage(value) if value else None

    def get_display_username(self):
        """Return the canonical public username for UI display."""
        if getattr(self.user_role, "value", self.user_role) == UserRole.SYSADMIN.value:
            return f"sysadmin_{self.id}"
        return f"user_{self.id}"


class IdentityProfile(db.Model):
    """Seat-bound display identity with no authentication or authority semantics."""

    __tablename__ = 'identity_profiles'

    id = db.Column(db.Integer, primary_key=True)
    seat_id = db.Column(
        db.Integer,
        db.ForeignKey('seats.id', ondelete='CASCADE'),
        nullable=True,
        unique=True,
        index=True,
    )
    class_id = db.Column(
        db.String(36),
        db.ForeignKey('classes.class_id', ondelete='CASCADE'),
        nullable=True,
        index=True,
    )
    # Transitional discriminator until every profile is bound to a seat.
    profile_type = db.Column(db.String(32), nullable=False, index=True)
    first_name = db.Column(PIIEncryptedType(key_env_var='ENCRYPTION_KEY'), nullable=False)
    last_name = db.Column(PIIEncryptedType(key_env_var='ENCRYPTION_KEY'), nullable=False)
    notes = db.Column(PIIEncryptedType(key_env_var='ENCRYPTION_KEY'), nullable=True)
    # No recovery artifacts on IdentityProfile
    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, onupdate=_resolver_now, nullable=False)

    __table_args__ = (
        db.Index('ix_identity_profiles_type_name', 'profile_type', 'last_name'),
    )

    @property
    def last_initial(self):
        """Backward-compatible accessor for display contexts needing just the initial."""
        return self.last_name[0] if self.last_name else ''

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}"


# Provisioning and recovery token tables are no longer part of the runtime schema


class Seat(db.Model):
    """Class-local participant identity for a user."""

    __tablename__ = 'seats'

    id = db.Column(db.Integer, primary_key=True)
    public_id = db.Column(db.String(36), unique=True, nullable=False, index=True, default=lambda: str(uuid.uuid4()))
    user_id = db.Column(db.Uuid(as_uuid=False), db.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True, index=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=True, index=True)
    role = db.Column(db.String(20), nullable=False, default='student')

    claim_generation = db.Column(db.Integer, nullable=False, default=0, server_default="0")

    # Canonical seat-local metadata for the identity overhaul target.
    roster_fingerprint = db.Column(db.String(128), nullable=True, index=True)
    dedupe_code = db.Column(db.String(8), nullable=True)
    claim_first_name_hash = db.Column(db.String(128), nullable=True, index=True)
    claim_last_name_hash = db.Column(db.String(128), nullable=True, index=True)
    claimed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    has_received_rent_exemption = db.Column(db.Boolean, nullable=False, default=False)

    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, onupdate=_resolver_now, nullable=False)

    identity_profile = db.relationship(
        'IdentityProfile',
        backref=db.backref('seat', uselist=False),
        uselist=False,
        foreign_keys='IdentityProfile.seat_id',
        cascade='all, delete-orphan',
        passive_deletes=True,
    )
    class_economy = db.relationship(
        'ClassEconomy',
        foreign_keys=[class_id],
        backref=db.backref('seats', lazy='dynamic', passive_deletes=True),
    )

    __table_args__ = (
        db.UniqueConstraint('user_id', 'class_id', name='uq_seats_user_class'),
    )

    @property
    def recent_deposits(self):
        if not hasattr(self, "transactions") or self.transactions is None:
            return []
        return (
            self.transactions.filter(Transaction.amount > 0)
            .order_by(Transaction.timestamp.desc())
            .all()
        )

    @property
    def block(self):
        """Compatibility view for legacy block-based admin rendering."""
        if self.class_economy is None:
            return None
        return self.class_economy.section

    @block.setter
    def block(self, value):
        if self.class_economy is not None:
            self.class_economy.section = value


# Sysadmin authority now lives on User.user_role=SYSADMIN
# Teacher invite-code support is handled outside the canonical runtime schema



class ClassEconomy(db.Model):
    """Canonical class anchor identified by a public join code and internal class_id."""
    __tablename__ = 'classes'

    class_id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    class_public_id = db.Column(db.String(36), unique=True, nullable=False, index=True, default=lambda: str(uuid.uuid4()))
    join_code = db.Column(db.String(20), unique=True, nullable=False, index=True)
    section = db.Column(db.String(50), nullable=True)
    teacher_user_id = db.Column(
        db.Uuid(as_uuid=False),
        db.ForeignKey('users.id', ondelete='CASCADE'),
        nullable=True,
        index=True,
    )
    display_name = db.Column(db.String(100), nullable=True)
    # A class is born with a confirmed IANA timezone (required at creation via
    # canonicalize_class_timezone in app/services/classroom_setup.py). It is
    # NOT NULL and immutable once set. Confirmed-UTC is persisted as 'Etc/UTC'.
    class_timezone = db.Column(db.String(64), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    # When the class's teacher dismissed the notice for work recorded before the
    # class's first payroll setting (DOM-PROD-001 §XV.6). NULL = not dismissed.
    # Write-once, only through FEAT-CLASS-008 (DOM-CLASS-001 §VII.1); who
    # dismissed is the class's single teacher seat, derivable, so not stored.
    unpaid_work_notice_acknowledged_at = db.Column(db.DateTime(timezone=True), nullable=True)

    features = db.relationship('ClassFeature', backref='class_economy', cascade='all, delete-orphan', lazy='dynamic')
    economic_versions = db.relationship('EconomicEngine', backref='class_economy', cascade='all, delete-orphan', lazy='dynamic')
    teacher = db.relationship(
        'User',
        foreign_keys=[teacher_user_id],
        backref=db.backref('classes', lazy='dynamic', passive_deletes=True),
    )

    @property
    def status(self):
        return "active"

    @status.setter
    def status(self, _value):
        return None

    @validates("class_timezone")
    def validate_class_timezone(self, _key, value):
        if value is None:
            raise ValueError("Class timezone is required.")
        normalized = value.strip()
        if normalized not in pytz.all_timezones_set:
            raise ValueError("Class timezone must be a valid IANA timezone.")
        return normalized


@event.listens_for(ClassEconomy, "before_update")
def prevent_class_timezone_mutation(_mapper, _connection, target):
    # The timezone is set once at creation and is immutable thereafter. Any
    # update that changes it is illegal. (The former None/'UTC' placeholder
    # transitions no longer exist — a class is born confirmed.)
    history = sa.inspect(target).attrs.class_timezone.history
    if history.has_changes():
        raise ValueError("Class timezone is immutable once set.")


# Derived interpretation cache is excluded from the canonical runtime schema


class EconomicEngine(db.Model):
    """Immutable, versioned class-level economic configuration snapshots.

    Append-only with an effective date, like ``payroll_settings``
    (DOM-CLASS-003 §VII): the version in force at an instant is the row with the
    greatest ``effective_at`` at or before it, the latest ``created_at`` breaking
    a tie. A row whose ``effective_at`` is still ahead is pending: visible,
    immutable, and in force once its date arrives. Resolve it through
    ``class_configuration_query_service.economic_engine_effective_at``.
    """

    __tablename__ = 'economic_engine'

    economic_version_id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    class_id = db.Column(
        db.String(36),
        db.ForeignKey('classes.class_id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    previous_version_id = db.Column(db.String(36), nullable=True, index=True)

    # Class capacity
    expected_weekly_hours = db.Column(db.Float, nullable=True)

    # Banking configuration (per SPEC-ECON-001 independent behavioral choices)
    interest_rate = db.Column(db.Numeric(precision=8, scale=6), nullable=True)
    interest_calculation_type = db.Column(db.String(20), nullable=True)
    compound_frequency = db.Column(db.String(20), nullable=True)
    interest_accrual_frequency = db.Column(db.String(20), nullable=True)
    interest_payout_frequency = db.Column(db.String(20), nullable=True)
    # Canonical internal fines per SPEC-ECON-003 §4.6.1. Exactly one form may
    # be configured for a policy: a flat amount or a tiered JSON schedule.
    # ``none_as_null=True`` is REQUIRED: without it SQLAlchemy persists Python
    # ``None`` as the JSON scalar ``'null'`` (a non-NULL value), which is
    # indistinguishable from a configured schedule to the mutual-exclusivity
    # CHECK (``ck_economic_engine_overdraft_fee_exclusive``) and would spuriously
    # collide with a flat fee. Mapping ``None`` → SQL NULL keeps "unset" unset.
    flat_overdraft_fee = db.Column(db.Numeric(precision=12, scale=2), nullable=True)
    progressive_overdraft_fee = db.Column(db.JSON(none_as_null=True), nullable=True)
    overdraft_protection_enabled = db.Column(db.Boolean, nullable=True)

    # Economic policy
    economy_policy_mode = db.Column(
        db.String(20),
        nullable=False,
        default='default',
        server_default='default',
    )

    # Jobs (DOM-CLASS-002 §V). NULL mode: the class has not chosen an allowance yet.
    # The rate is a fraction of CWI, so 1.5 is 150%. NULL limit: no maximum.
    jobs_allowance_mode = db.Column(db.String(20), nullable=True)
    jobs_allowance_rate = db.Column(db.Numeric(precision=8, scale=4), nullable=True)
    jobs_contract_limit = db.Column(db.Integer, nullable=True)

    # Audit
    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    # When this version governs from. Never earlier than ``created_at``; an
    # unspecified one is in force from the moment it is recorded.
    effective_at = db.Column(
        db.DateTime(timezone=True),
        default=lambda context: context.get_current_parameters().get('created_at') or _resolver_now(),
        nullable=False,
    )

    __table_args__ = (
        db.Index('ix_economic_engine_class_effective', 'class_id', 'effective_at'),
        db.CheckConstraint('effective_at >= created_at', name='ck_economic_engine_not_retroactive'),
        # Composite key enforcement: versions are scoped to their owning class
        db.UniqueConstraint('class_id', 'economic_version_id', name='uq_economic_engine_class_version'),
        # Composite foreign key: previous version must be in the same class
        db.ForeignKeyConstraint(
            ['class_id', 'previous_version_id'],
            ['economic_engine.class_id', 'economic_engine.economic_version_id'],
            ondelete='RESTRICT',
            name='fk_economic_engine_previous_version'
        ),
        # Check constraints
        db.CheckConstraint("economy_policy_mode IN ('tight', 'default', 'comfortable')", name='ck_economic_engine_mode'),
        db.CheckConstraint('expected_weekly_hours IS NULL OR expected_weekly_hours > 0', name='ck_economic_engine_hours'),
        db.CheckConstraint('interest_rate IS NULL OR (interest_rate >= 0 AND interest_rate <= 1.0)', name='ck_economic_engine_rate'),
        db.CheckConstraint('flat_overdraft_fee IS NULL OR flat_overdraft_fee >= 0', name='ck_economic_engine_flat_overdraft_fee'),
        db.CheckConstraint(
            'NOT (flat_overdraft_fee IS NOT NULL AND progressive_overdraft_fee IS NOT NULL)',
            name='ck_economic_engine_overdraft_fee_exclusive',
        ),
        db.CheckConstraint("interest_calculation_type IS NULL OR interest_calculation_type IN ('simple', 'compound')", name='ck_economic_engine_calc_type'),
        db.CheckConstraint("compound_frequency IS NULL OR compound_frequency IN ('never', 'daily', 'weekly', 'monthly')", name='ck_economic_engine_compound_freq'),
        db.CheckConstraint("interest_accrual_frequency IS NULL OR interest_accrual_frequency IN ('daily', 'weekly', 'monthly')", name='ck_economic_engine_accrual_freq'),
        db.CheckConstraint("interest_payout_frequency IS NULL OR interest_payout_frequency IN ('weekly', 'monthly')", name='ck_economic_engine_payout_freq'),
        db.CheckConstraint("jobs_allowance_mode IS NULL OR jobs_allowance_mode IN ('PERCENT', 'NO_LIMIT')", name='ck_economic_engine_jobs_allowance_mode'),
        db.CheckConstraint(
            "(jobs_allowance_mode IS NOT DISTINCT FROM 'PERCENT') = (jobs_allowance_rate IS NOT NULL)"
            " AND (jobs_allowance_rate IS NULL OR (jobs_allowance_rate > 0 AND jobs_allowance_rate < 'NaN'))",
            name='ck_economic_engine_jobs_allowance_rate',
        ),
        db.CheckConstraint('jobs_contract_limit IS NULL OR jobs_contract_limit >= 1', name='ck_economic_engine_jobs_contract_limit'),
    )


@event.listens_for(EconomicEngine, "before_update")
def prevent_economic_engine_update(_mapper, _connection, target):
    """Prevent updates to EconomicEngine versions (immutable)."""
    raise RuntimeError("EconomicEngine versions are immutable. Create a new version instead.")


class PasskeyCredential(db.Model):
    """Unified passkey credential metadata owned by users."""

    __tablename__ = 'passkey_credentials'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Uuid(as_uuid=False), db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    __table_args__ = (
        db.CheckConstraint("sign_count BETWEEN 0 AND 4294967295", name="ck_passkey_sign_count"),
        db.CheckConstraint("octet_length(public_key_cose) BETWEEN 1 AND 2048", name="ck_passkey_public_key_size"),
    )

    credential_id = db.Column(db.Text, unique=True, nullable=False)
    public_key_cose = db.Column(db.LargeBinary, nullable=False)
    sign_count = db.Column(db.BigInteger, nullable=False)
    authenticator_name = db.Column(db.String(100))
    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    last_used = db.Column(db.DateTime(timezone=True))

    user = db.relationship('User', backref=db.backref('passkey_credentials', lazy='dynamic', cascade='all, delete-orphan'))


class CredentialOperation(db.Model):
    """Short-lived Identity ceremony or encrypted pending TOTP candidate."""

    __tablename__ = 'credential_operations'
    __table_args__ = (
        db.Index(
            'uq_credential_operations_one_open_per_user', 'user_id', unique=True,
            postgresql_where=sa.text("purpose <> 'sign_in'"),
        ),
    )

    id = db.Column(
        db.Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid.uuid4()),
        server_default=db.text('gen_random_uuid()'),
    )
    user_id = db.Column(
        db.Uuid(as_uuid=False), db.ForeignKey('users.id', ondelete='CASCADE'), index=True,
    )
    purpose = db.Column(db.String(20), nullable=False)
    expected_role = db.Column(db.String(10), nullable=False)
    authorized_generation = db.Column(db.Integer)
    session_binding_hash = db.Column(db.String(64), nullable=False)
    challenge_hash = db.Column(db.String(64))
    challenge_expires_at = db.Column(db.DateTime(timezone=True))
    deadline_at = db.Column(db.DateTime(timezone=True), nullable=False, index=True)
    pending_totp_encrypted = db.Column(db.String(200))


class Transaction(db.Model):
    __tablename__ = 'ledger_transaction'
    id = db.Column(db.Integer, primary_key=True)
    # seat_id is the canonical ledger anchor.
    seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)
    target_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)
    actor_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)

    # CRITICAL: class_id is the canonical anchor for class isolation.
    # join_code is ingress/display metadata only and may resolve to class_id
    # at the boundary, but it is never the runtime authority.
    join_code = db.Column(db.String(20), nullable=True, index=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=True, index=True)

    mechanism = db.Column(
        db.Enum(LedgerMechanism, values_callable=lambda x: [e.value for e in x], name='ledger_mechanism_enum'),
        nullable=False,
        default=LedgerMechanism.SELF,
        server_default=LedgerMechanism.SELF.value,
    )

    # CRITICAL: Use Numeric for exact decimal representation to avoid floating-point errors
    # Float causes bugs: -0.00 overdraft fees, unpayable rent balances
    amount = db.Column(db.Numeric(precision=12, scale=2), nullable=False)
    # All times stored as UTC (see header note)
    timestamp = db.Column(db.DateTime(timezone=True), default=_resolver_now)
    account_type = db.Column(db.String(20), default='checking')

    # Ledger Fields
    amount_cents = db.Column(db.Integer, nullable=False)  # Signed integer (e.g. 100 = $1.00)
    posted_at = db.Column(db.DateTime(timezone=True), nullable=True)
    effective_at = db.Column(db.DateTime(timezone=True), default=_resolver_now)

    description = db.Column(db.String(255))
    correlation_id = db.Column(db.String(100), nullable=False, index=True)
    feat_code = db.Column(db.String(100), nullable=True, index=True)
    idempotency_key = db.Column(db.String(128), nullable=True, index=True)
    # References for compensating/reversal ledger entries.
    # Stored as IDs for backend portability.
    original_transaction_id = db.Column(db.Integer, nullable=True, index=True)
    reversal_transaction_id = db.Column(db.Integer, nullable=True, index=True)
    policy_id = db.Column(db.Integer, nullable=True, index=True)
    type = db.Column(db.String(50))  # optional field to describe the transaction type
    # A compensating transaction persists 'REVERSAL' in `type`, never the reason
    # it was raised for (FEAT-LED-002 §III.2.1). The reason still matters to
    # Operations — an issue reversal and an issue compensating entry are answered
    # differently — so it lives here rather than displacing the ledger vocabulary.
    compensation_subtype = db.Column(db.String(50), nullable=True, index=True)
    compensation_origin_locator = db.Column(db.String(128), nullable=True, index=True)
    compensation_amount_cents = db.Column(db.Integer, nullable=True)
    correction_intent_locator = db.Column(db.String(128), nullable=True)

    # All times stored as UTC
    date_funds_available = db.Column(db.DateTime(timezone=True), default=_resolver_now)

    # Audit lineage — proof that this row entered through a lawful CTH execution path.
    # lineage_token is a fast provenance pointer (copy of AuditEvent.hmac_signature).
    # Canonical proof requires: payload digest match + valid chain continuity via verifier.
    # NULL means the row predates lineage rollout (UNVERIFIED state, not INVALID).
    lineage_event_id = db.Column(db.Integer, db.ForeignKey('audit_events.id'), nullable=True, index=True)
    lineage_token    = db.Column(db.String(64), nullable=True)
    lineage_version  = db.Column(db.Integer, nullable=True)
    # Canonical posted-ledger order. Nullable only for historical/pre-rollout rows.
    posting_sequence = db.Column(db.BigInteger, nullable=True, index=True)
    command_reservation_id = db.Column(
        db.Integer,
        db.ForeignKey("ledger_command_reservation.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )

    @hybrid_property
    def posting_state(self):
        """Read-only scoped reconciliation classification (DOM-LED-001 VII.4)."""
        if self.posting_sequence is None:
            return TransactionStatus.PENDING
        cursor = db.session.query(LedgerBalanceSnapshot.reconciled_through_posting_sequence).filter_by(
            class_id=self.class_id, seat_id=self.seat_id, account_type=self.account_type).scalar()
        return TransactionStatus.POSTED if cursor is not None and self.posting_sequence <= cursor else TransactionStatus.PENDING

    @posting_state.expression
    def posting_state(cls):
        reconciled = sa.exists().where(sa.and_(
            LedgerBalanceSnapshot.class_id == cls.class_id,
            LedgerBalanceSnapshot.seat_id == cls.seat_id,
            LedgerBalanceSnapshot.account_type == cls.account_type,
            cls.posting_sequence.isnot(None),
            cls.posting_sequence <= LedgerBalanceSnapshot.reconciled_through_posting_sequence))
        return sa.case((reconciled, TransactionStatus.POSTED.value), else_=TransactionStatus.PENDING.value)

    # Seat destruction is handled by the database cascade. The ORM must never
    # null or rewrite immutable Ledger rows while deleting a Seat.
    seat = db.relationship(
        'Seat', backref=db.backref('transactions', lazy='dynamic', passive_deletes='all'),
        foreign_keys=[seat_id],
    )
    target_seat = db.relationship('Seat', foreign_keys=[target_seat_id], post_update=True)
    actor_seat = db.relationship('Seat', foreign_keys=[actor_seat_id], post_update=True)
    command_reservation = db.relationship("LedgerCommandReservation", back_populates="effects")

    __table_args__ = (
        db.Index('ix_transaction_seat_ledger', 'join_code', 'seat_id', 'account_type'),
        db.Index('ix_transaction_class_scope', 'class_id', 'target_seat_id', 'actor_seat_id', 'account_type'),
        db.Index(
            'ix_ledger_transaction_reconstruction_scope',
            'class_id', 'seat_id', 'account_type', 'posting_sequence',
        ),
        db.UniqueConstraint('class_id', 'posting_sequence', name='uq_ledger_transaction_class_posting_sequence'),
        db.CheckConstraint("compensation_amount_cents IS NULL OR (compensation_amount_cents >= 0 AND (compensation_amount_cents = 0 OR (amount_cents = -compensation_amount_cents AND compensation_origin_locator IS NOT NULL AND correction_intent_locator IS NOT NULL)))", name='ck_ledger_attributable_recovery'),
        # Closed Transaction.type vocabulary (DOM-LED-001 INV-LED-017). NULL is
        # still permitted. Legacy casings (REVERSAL/Interest/Withdrawal/Deposit)
        # remain lawful alongside their canonical lowercase_snake spelling until
        # the separate write-time casing validator (FEAT-LED-005 §IX) retires
        # them; this constraint only closes the vocabulary, it does not enforce
        # canonical spelling on new rows. Migration a4d7e9c2f1b6 adds this NOT
        # VALID, e3b7c1d9a2f4 re-creates it without bug_reward, a0faf8b2a35d
        # adds penalty and c3f8a1d6b920 adds the Jobs types, so it is documentation here, not itself re-applied by
        # Alembic.
        db.CheckConstraint(
            "type IS NULL OR type IN ("
            "'interest', 'Interest', "
            "'reversal', 'REVERSAL', "
            "'withdrawal', 'Withdrawal', "
            "'deposit', 'Deposit', "
            "'internal_transfer', "
            "'insurance_reimbursement', "
            "'insurance_premium', "
            "'purchase', "
            "'refund', "
            "'overdraft_fee', "
            "'payroll', "
            "'payroll_correction', "
            "'manual_payment', "
            "'penalty', "
            "'issue_reversal', "
            "'issue_compensation', "
            "'rent_payment', "
            "'void_item_removed', "
            "'job_deposit', "
            "'job_payout', "
            "'job_deposit_return'"
            ")",
            name='ck_ledger_transaction_type_closed_vocabulary',
        ),
        db.Index('uq_ledger_exact_reversal_origin', 'original_transaction_id', unique=True, postgresql_where=sa.text("type = 'REVERSAL'")),
        # A job deposit is returned at most once (DOM-LED-001 INV-LED-017).
        db.Index('uq_ledger_job_deposit_return_origin', 'original_transaction_id', unique=True, postgresql_where=sa.text("type = 'job_deposit_return'")),
        db.Index('uq_ledger_recovery_intent', 'class_id', 'target_seat_id', 'compensation_origin_locator', 'correction_intent_locator', unique=True, postgresql_where=sa.text('compensation_amount_cents > 0')),
    )


@sa.event.listens_for(Transaction, "before_insert")
@sa.event.listens_for(Transaction, "before_update")
def _enforce_transaction_integrity(_mapper, _connection, target):
    """
    Enforce FEAT Constitutional Invariants on every ledger write.
    1. Synchronize amount_cents.
    2. Auto-populate canonical target/actor seat fields and class_id if possible.
    3. Assert correlation_id in Tier 1 paths.
    4. Auto-populate feat_code from active context.
    """
    from app.feats.base import is_feat_active, get_correlation_id, get_active_feat_name, FEAT_REGISTRY, validate_id_format

    if (sa.inspect(target).transient or sa.inspect(target).pending) and target.posting_sequence is None:
        raise ValueError("New Ledger effects require an immutable posting sequence allocated by the Ledger command.")

    if (sa.inspect(target).transient or sa.inspect(target).pending):
        if type(target.compensation_amount_cents) is not int or target.compensation_amount_cents < 0:
            raise ValueError('New Ledger effects require explicit nonnegative attributable recovery.')
        if target.compensation_amount_cents == 0 and (target.compensation_origin_locator or target.correction_intent_locator):
            raise ValueError('Non-recovery effect cannot claim compensation lineage.')

    # 1. Sync amount_cents
    if target.amount is not None:
        target.amount_cents = int(_quantize_currency(target.amount) * 100)

    # A compensating Ledger effect carries the correlation of the transaction it
    # corrects (FEAT-LED-002 §II.2, SPEC-OPS-001 §3.1A): a new row in the current
    # FEAT whose provenance stays linked to the original. Decided once and applied
    # to both correlation checks below, which previously disagreed about it.
    is_compensating_effect = False

    # 2. FEAT Context Enforcement
    if is_feat_active():
        feat_name = get_active_feat_name()
        if sa.inspect(target).transient or sa.inspect(target).pending:
            target.feat_code = feat_name

        # Auto-propagate correlation_id if not explicitly set
        if not target.correlation_id:
            target.correlation_id = get_correlation_id()

        # Session Isolation: Prevent mixed correlations in one flush.
        # This only fires for INSERTs — for UPDATEs, target.correlation_id is
        # historical lineage data from the FEAT that ORIGINATED the row and is
        # legitimately different from the active FEAT's correlation_id. The
        # active FEAT's identity on UPDATE is captured by feat_code above; the
        # row's correlation_id is its provenance, not the current operation's
        # identity. (Prior to this split, the check fired on UPDATE as well,
        # which made cross-FEAT Transaction mutations — refunds, voids,
        # reversal_transaction_id linkage — impossible under FEAT enforcement.
        # The contradiction was hidden by FEATBypass wrapping every test.)
        _target_state = sa.inspect(target)
        _is_new_insert = _target_state.transient or _target_state.pending
        session = db.session.object_session(target)
        if _is_new_insert and target.original_transaction_id and target.correlation_id:
            linked_corr = _connection.execute(
                sa.text("SELECT correlation_id FROM ledger_transaction WHERE id = :id"),
                {"id": target.original_transaction_id},
            ).scalar()
            is_compensating_effect = linked_corr == target.correlation_id
        is_funding_effect = False
        if _is_new_insert and target.command_reservation_id and target.type in {"Withdrawal", "Deposit"}:
            import hashlib
            reservation = _connection.execute(sa.text(
                "SELECT class_id, feat_code, idempotency_key FROM ledger_command_reservation WHERE id = :id"
            ), {"id": target.command_reservation_id}).mappings().first()
            if (reservation and reservation["class_id"] == target.class_id
                    and reservation["feat_code"] == feat_name
                    and reservation["idempotency_key"] == target.idempotency_key):
                identity = f"{target.class_id}:{reservation['feat_code']}:{reservation['idempotency_key']}:funding"
                expected = "corr_funding_" + hashlib.sha256(identity.encode()).hexdigest()[:32]
                is_funding_effect = (target.correlation_id == expected
                    and ((target.account_type == "savings" and target.type == "Withdrawal" and target.amount < 0)
                         or (target.account_type == "checking" and target.type == "Deposit" and target.amount > 0))
                    and target.target_seat_id == target.seat_id
                    and target.compensation_amount_cents == 0)
        if session and _is_new_insert:
            active_corr = session.info.get("active_correlation_id")
            if active_corr and target.correlation_id != active_corr and not is_compensating_effect and not is_funding_effect:
                raise ValueError(f"FATAL: Mixed correlation in flush. Context={active_corr}, Object={target.correlation_id}")
            # The session tracks the active operation's correlation. A
            # compensating row carries historical provenance, so it must not
            # become the yardstick for the rows that follow it in this flush.
            if not is_compensating_effect and not is_funding_effect:
                session.info["active_correlation_id"] = target.correlation_id
    else:
        from app.feats.base import FEATContextError
        raise FEATContextError("MANDATORY FEAT CONSTITUTIONAL VIOLATION: Ledger mutation outside of FEAT context.")

    if not target.class_id:
        raise ValueError(
            "FATAL: Ledger transaction requires explicit class_id; "
            "scope must be supplied by the caller."
        )

    # Prove the actor seat is in this class; a seat not found (or invisible) is not proof.
    # Ledger rows have no actorless form (actor_seat_id is NOT NULL).
    if not target.actor_seat_id:
        raise ValueError("FATAL: Actor seat is required for a ledger transaction.")
    actor_in_class = _connection.execute(
        sa.text("SELECT 1 FROM seats WHERE id = :seat_id AND class_id = :class_id"),
        {"seat_id": target.actor_seat_id, "class_id": target.class_id},
    ).scalar()
    if not actor_in_class:
        raise ValueError("FATAL: Actor seat is not a seat of the transaction's class.")

    # 5. Global Format Validation
    state = sa.inspect(target)
    is_new = state.transient or state.pending

    is_bypass = False
    feat_name = "UNTRACKED"
    if is_feat_active():
        feat_name = get_active_feat_name()
        is_bypass = feat_name == "FEAT-BYPASS-LEGACY" or (
            bool(getattr(target, "correlation_id", None))
            and str(target.correlation_id).startswith("bypass_test_")
        )

    if is_bypass:
        if not target.correlation_id or not target.correlation_id.startswith("bypass_test_"):
            raise ValueError(f"FATAL: Bypass mode active but correlation_id does not start with 'bypass_test_': {target.correlation_id}")
    else:
        # 1. Mandatory Identity Alignment (V2 Law)
        # Tier-1 ledger FEATs require explicit class anchors; low-blast
        # admin/test flows can continue during routine validation.
        meta = FEAT_REGISTRY.get(feat_name, {})
        is_tier_1 = meta.get("blast_radius") == "HIGH" or (feat_name and feat_name.startswith("FEAT-LED"))
        if is_tier_1 and not target.class_id:
             raise ValueError(f"FATAL: Ledger mutation missing mandatory class_id in {feat_name}. Clean break V2 requires explicit class anchoring.")
        if not target.correlation_id or target.correlation_id == "NO-CORRELATION":
            raise ValueError(f"FATAL: Ledger mutation missing correlation_id in {feat_name}.")

        if is_new:
            if not validate_id_format(target.correlation_id, "corr_"):
                raise ValueError(f"FATAL: Invalid correlation_id format for new insert in {feat_name}: {target.correlation_id}. Must start with 'corr_' or 'bypass_test_'")
        else:
            if not (validate_id_format(target.correlation_id, "corr_") or 
                    target.correlation_id.startswith("bypass_test_")):
                raise ValueError(f"FATAL: Invalid correlation_id format for update in {feat_name}: {target.correlation_id}")

    # 4. Validation for Tier 1 / Ledger paths
    meta = FEAT_REGISTRY.get(feat_name, {})
    is_tier_1 = meta.get("blast_radius") == "HIGH" or (feat_name and feat_name.startswith("FEAT-LED"))
    bypass_correlation = bool(getattr(target, "correlation_id", None)) and str(target.correlation_id).startswith("bypass_test_")

    if is_tier_1 and not bypass_correlation:
         # Correlation enforcement is INSERT-only, mirroring the mixed-correlation
         # split above (see the rationale at "Session Isolation"). On UPDATE the
         # row's correlation_id is historical provenance from the FEAT that
         # ORIGINATED it and legitimately differs from the active Tier-1 FEAT's
         # correlation — the active operation's identity is captured by feat_code.
         # Firing this on UPDATE made every cross-FEAT ledger mutation (settlement
         # under FEAT-LED-003, void under FEAT-LED-002, reversal linkage)
         # impossible; that contradiction was previously masked by FEATBypass.
         if is_new and not is_compensating_effect and not is_funding_effect and target.correlation_id != get_correlation_id():
              raise ValueError(f"FATAL: Correlation mismatch in {feat_name}. Record={target.correlation_id}, Context={get_correlation_id()}")

         # 2. Assert Identity Anchors (seat_id + class_id are the clean-break authority)
         if not target.class_id:
              raise ValueError(f"FATAL: Ledger mutation in {feat_name} missing class_id. Must be provided by service.")

         if not target.seat_id:
              raise ValueError(f"FATAL: Ledger mutation in {feat_name} missing seat_id. Must be provided by service.")

    # 4. Identity synchronization (pure assignment only)
    # seat_id is the runtime anchor; student_id is only used for seat lookup.


# The monetary and identity facts a posted row asserts. INV-LED-002 forbids
# later lifecycle patching of these, and INV-LED-003 requires corrections to
# arrive as new linked rows rather than edits — so a reversal that rewrote
# `amount` in place would erase the very history the ledger exists to keep.
_LEDGER_IMMUTABLE_FIELDS = frozenset({
    'seat_id', 'target_seat_id', 'actor_seat_id', 'class_id',
    'join_code', 'mechanism', 'amount', 'amount_cents', 'timestamp',
    'account_type', 'effective_at', 'date_funds_available', 'description',
    'correlation_id', 'original_transaction_id',
    'policy_id', 'type', 'compensation_subtype', 'command_reservation_id',
    'posting_sequence', 'idempotency_key', 'feat_code', 'reversal_transaction_id',
    'compensation_origin_locator', 'compensation_amount_cents', 'correction_intent_locator',
})

# Fields the lawful post-insert paths populate exactly once: settlement records
# informational `posted_at`, and the audit emitter stamps lineage
# after the row has an id. Creation freezes reservation identity before INSERT. NULL -> value is the
# assignment; value -> value' is a rewrite of a settled fact and is rejected on
# the same grounds as the set above.
_LEDGER_WRITE_ONCE_FIELDS = frozenset({
    'posted_at',
    'lineage_event_id', 'lineage_token', 'lineage_version',
})


_LEDGER_GUARDED_FIELDS = tuple(sorted(_LEDGER_IMMUTABLE_FIELDS | _LEDGER_WRITE_ONCE_FIELDS))

def _ledger_comparable(value):
    """Flatten a value to something comparable across ORM and driver types."""
    if isinstance(value, enum.Enum):
        return value.value
    return value


@sa.event.listens_for(Transaction, "before_update")
def _guard_ledger_immutability(_mapper, connection, target):
    """Reject in-place edits to settled ledger facts (INV-LED-002).

    The comparison is against the stored row rather than SQLAlchemy attribute
    history, because history cannot distinguish the two UPDATEs that matter here.
    `Transaction.target_seat` and `actor_seat` are ``post_update`` relationships,
    so every INSERT is immediately followed by an UPDATE whose history still
    presents the freshly-set columns as changes — and after a commit the instance
    is expired, so a genuine rewrite presents no prior value at all. The row
    itself is unambiguous in both cases.

    Originating FEAT, command identity and posting sequence freeze at creation.
    Settlement advances only the scoped reconciliation cursor, plus informational
    write-once posted_at. Monetary facts never change.
    """
    if target.id is None:
        return

    stored = connection.execute(
        sa.text(
            f"SELECT {', '.join(_LEDGER_GUARDED_FIELDS)} "
            "FROM ledger_transaction WHERE id = :id"
        ),
        {"id": target.id},
    ).mappings().first()
    if stored is None:
        return

    violations = []
    for field in _LEDGER_GUARDED_FIELDS:
        previous = stored[field]
        if field in _LEDGER_WRITE_ONCE_FIELDS and previous is None:
            continue
        if _ledger_comparable(getattr(target, field, None)) != _ledger_comparable(previous):
            violations.append(field)

    if violations:
        raise ValueError(
            f"ledger_transaction fields are immutable: {sorted(violations)}. "
            "Record a linked correcting transaction instead of editing this row."
        )


class LedgerBalanceSnapshot(db.Model):
    """
    Authorized snapshot of posted balances (ledger_balance_snapshot — DOM-LED-001 §2).

    Available Balance = Posted Balance (Snapshot) + Sum(Pending Transactions from Ledger)

    Identity is ``(class_id, seat_id, account_type)`` — **one row per account**, not
    one row per seat holding both accounts. The pre-split shape
    (``posted_checking_balance_cents`` / ``posted_savings_balance_cents`` under
    ``uq_balance_cache_seat_universe``) was dropped by migration ``e6f7a8b9c0d1``;
    this model declared it for long enough that every read through
    ``get_posted_balance`` raised instead of returning a balance.

    The snapshot is a *projection*, never monetary authority: per INV-LED-006 it
    must always be rebuildable from ledger history, which is why a missing row is
    a normal state that falls back to recomputation rather than an error.
    """
    __tablename__ = 'ledger_balance_snapshot'

    id = db.Column(db.Integer, primary_key=True)
    seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    join_code = db.Column(db.String(20), nullable=True)

    # Canonical account target for this row ('checking' | 'savings').
    account_type = db.Column(db.String(20), nullable=False)

    # Balance stored in CENTS to avoid floating point issues.
    posted_balance_cents = db.Column(db.Integer, default=0, nullable=False)

    # INV-LED-008: this projection has considered every posted transaction in its
    # scope whose posting_sequence is <= this cursor.
    reconciled_through_posting_sequence = db.Column(db.BigInteger, nullable=True)
    reconciled_through_transaction_id = db.Column(
        db.Integer, db.ForeignKey('ledger_transaction.id'), nullable=True
    )

    last_settlement_at = db.Column(db.DateTime(timezone=True), nullable=True)
    updated_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, onupdate=_resolver_now)

    __table_args__ = (
        db.UniqueConstraint('class_id', 'seat_id', 'account_type', name='uq_balance_snapshot_scope'),
    )


class LedgerCommandReservation(db.Model):
    """Permanent command identity for canonical Ledger effects."""
    __tablename__ = "ledger_command_reservation"

    id = db.Column(db.Integer, primary_key=True)
    class_id = db.Column(db.String(36), db.ForeignKey("classes.class_id", ondelete="CASCADE"), nullable=False)
    feat_code = db.Column(db.String(100), nullable=False)
    idempotency_key = db.Column(db.String(128), nullable=False)
    replay_fingerprint = db.Column(db.String(128), nullable=False)
    fingerprint_version = db.Column(db.Integer, nullable=False)
    accepted_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)

    effects = db.relationship("Transaction", back_populates="command_reservation")
    __table_args__ = (
        db.UniqueConstraint("class_id", "feat_code", "idempotency_key", name="uq_ledger_command_reservation_identity"),
    )


class AttendanceSession(db.Model):
    """Canonical attendance session facts per seat/class."""
    __tablename__ = 'attendance_sessions'

    id = db.Column(db.Integer, primary_key=True)
    target_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    # CASCADE, not SET NULL: the column is NOT NULL and the row is append-only,
    # so SET NULL could never succeed, and on a `self` row (actor == target) it
    # aborted lawful seat removal. The delete guard still refuses the cascade
    # while the row's target seat survives (DOM-PROD-001 §VII.1.a).
    actor_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)
    mechanism = db.Column(db.String(20), nullable=False, default="self")
    status = db.Column(db.String(20), nullable=False, default="active")
    reason_code = db.Column(db.String(32), nullable=False, index=True)
    # Hall-pass rows carry the consumed entitlement instance id, not the log row id.
    hall_pass_id = db.Column(db.String(100), nullable=True, index=True)
    timestamp = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False, index=True)

    target_seat = db.relationship("Seat", foreign_keys=[target_seat_id], backref=db.backref("attendance_sessions", passive_deletes=True))
    actor_seat = db.relationship("Seat", foreign_keys=[actor_seat_id], post_update=True)



# Legacy tap table removed; canonical replacement: attendance_sessions (DOM-PROD-001).


# ---- Hall Pass Log Model ----
class HallPassLog(db.Model):
    __tablename__ = 'hall_pass_logs'
    id = db.Column(db.Integer, primary_key=True)
    # The requesting seat owns the row and its lifecycle (DOM-PROD-001 INV-PROD-007).
    requested_by_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)
    # hall_pass_logs.approved_by_seat_id (retired, issue #1886) is intentionally
    # unmapped: the column, its FK and index remain in the database until the
    # DATABASE-phase migration drops them (SOP-DB-001 §VIII Phase 2).
    correlation_id = db.Column(db.String(100), nullable=False, index=True)
    policy_uuid = db.Column(db.String(36), nullable=False, index=True)
    # FK-style reference to EntitlementEvent.entitlement_id for the consumed pass.
    # This row is the pass's only consumption record (FEAT-PROD-002 §III; owner
    # ruling 2026-10-09), so an entitlement_id may appear here at most once:
    # uq_hall_pass_logs_hall_pass_id enforces that where the column is set.
    # Non-consuming destinations have no entitlement lifecycle to reference;
    # the correlation_id remains the audit identity for those logs.
    hall_pass_id = db.Column(db.String(100), nullable=True, unique=False, index=True)
    destination = db.Column(db.String(255), nullable=True)

    # CRITICAL: class_id is the source of truth for class isolation
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    timestamp = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)

    requested_by_seat = db.relationship('Seat', foreign_keys=[requested_by_seat_id], post_update=True)

    __table_args__ = (
        db.Index(
            'uq_hall_pass_logs_hall_pass_id',
            'hall_pass_id',
            unique=True,
            postgresql_where=db.text('hall_pass_id IS NOT NULL'),
        ),
    )


class PayrollEvent(db.Model):
    __tablename__ = "payroll_event"

    id = db.Column(db.Integer, primary_key=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    target_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)
    # CASCADE, not SET NULL: the column is NOT NULL and the row is append-only,
    # so SET NULL could never succeed. The delete guard still refuses the cascade
    # while the event's target seat survives (DOM-PROD-001 §XI.3).
    actor_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)
    correlation_id = db.Column(db.String(100), nullable=False, index=True)
    idempotency_key = db.Column(db.String(255), nullable=False, index=True)
    # The payroll_settings.policy_uuid that priced the amount. Required for
    # attendance-derived payroll; a teacher's manual credit needs no payroll
    # setting (DOM-PROD-001 §VIII). Enforced by ck_payroll_event_payroll_policy.
    # A non-FK locator (INV-ARC-021 §V.7): payroll_settings is POL-owned.
    policy_uuid = db.Column(db.String(36), nullable=True, index=True)
    mechanism = db.Column(db.String(20), nullable=False, default="TEACHER")
    payroll_event_type = db.Column(db.String(20), nullable=False)
    recorded_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False, index=True)
    # Economic-cycle attribution (DOM-PROD-001 §XV). NULL for events recorded
    # outside a completed class-level cycle (e.g. ad-hoc per-seat runs, manual
    # credits, reversals); stamped by class-wide cycle settlement so every event
    # produced by one closed cycle shares its payroll_cycle_id. Not a foreign key
    # (INV-ARC-021 §V.7).
    payroll_cycle_id = db.Column(db.String(36), nullable=True, index=True)
    summary_json = db.Column(db.JSON, nullable=True)

    # Operations-owned opaque locators, initialized only before this row's
    # creating transaction commits. NULL remains lawful coverage history for
    # pre-rollout rows; it is not permission to attach lineage to them later.
    lineage_event_id = db.Column(db.Integer, nullable=True, index=True)
    lineage_token = db.Column(db.String(64), nullable=True)
    lineage_version = db.Column(db.Integer, nullable=True)

    __table_args__ = (
        db.UniqueConstraint('class_id', 'target_seat_id', 'correlation_id', 'idempotency_key', 'payroll_event_type', name='uq_payroll_event_replay_guard'),
        db.CheckConstraint(
            "payroll_event_type <> 'payroll' OR policy_uuid IS NOT NULL",
            name='ck_payroll_event_payroll_policy',
        ),
    )


_PAYROLL_LINEAGE_FIELDS = ('lineage_event_id', 'lineage_token', 'lineage_version')


def _validate_payroll_lineage(connection, stored):
    from app.services.audit_service import _compute_payload_digest
    from app.utils.audit_verifier import PROTECTED_FIELDS_BY_TABLE

    if any(stored[f] is None for f in _PAYROLL_LINEAGE_FIELDS):
        raise ValueError('New payroll_event requires complete audit lineage before commit.')
    linked = connection.execute(
        sa.select(AuditEvent.__table__).where(AuditEvent.id == stored['lineage_event_id'])
    ).mappings().first()
    expected = _compute_payload_digest(
        'payroll_event', str(stored['id']), 'INSERT', stored['class_id'],
        {f: stored[f] for f in PROTECTED_FIELDS_BY_TABLE['payroll_event']},
    )
    if linked is None or any((
        linked['table_name'] != 'payroll_event',
        linked['row_pk'] != str(stored['id']),
        linked['class_id'] != stored['class_id'],
        linked['chain_scope'] != f"class:{stored['class_id']}",
        linked['operation'] != 'INSERT',
        linked['hmac_signature'] != stored['lineage_token'],
        linked['signature_version'] != stored['lineage_version'],
        linked['payload_digest'] != expected,
        not (
            linked['feat_id'] in {'FEAT-PROD-003', 'FEAT-PROD-004', 'FEAT-PROD-005'}
            or (linked['feat_id'] == 'FEAT-STOR-003' and stored['payroll_event_type'] == 'manual_credit')
        ),
    )):
        raise ValueError('Payroll audit lineage must match the frozen payroll payload.')


@event.listens_for(PayrollEvent, 'before_insert')
def _begin_payroll_creation(_mapper, _connection, target):
    if any(getattr(target, f) is not None for f in _PAYROLL_LINEAGE_FIELDS):
        raise ValueError('Payroll lineage must be initialized after INSERT, before commit.')
    session = sa.orm.object_session(target)
    target._payroll_creating_transaction = session.get_transaction()


@event.listens_for(PayrollEvent, 'after_insert')
def _track_payroll_creation(_mapper, _connection, target):
    sa.orm.object_session(target).info.setdefault('_new_payroll_events', {})[target.id] = target


@event.listens_for(PayrollEvent, 'before_update')
def _guard_payroll_immutability(_mapper, connection, target):
    stored = connection.execute(
        sa.select(PayrollEvent.__table__).where(PayrollEvent.id == target.id)
    ).mappings().first()
    session = sa.orm.object_session(target)
    candidate = {c.name: getattr(target, c.name) for c in PayrollEvent.__table__.columns}
    business_fields = set(candidate) - set(_PAYROLL_LINEAGE_FIELDS)
    from app.services.audit_service import _compute_payload_digest
    original_digest = _compute_payload_digest(
        'payroll_event', str(target.id), 'INSERT', stored['class_id'],
        {f: stored[f] for f in business_fields},
    )
    candidate_digest = _compute_payload_digest(
        'payroll_event', str(target.id), 'INSERT', candidate['class_id'],
        {f: candidate[f] for f in business_fields},
    )
    if candidate_digest != original_digest:
        raise ValueError('payroll_event business fields are immutable.')
    if (
        getattr(target, '_payroll_creating_transaction', None) is not session.get_transaction()
        or any(stored[f] is not None for f in _PAYROLL_LINEAGE_FIELDS)
        or any(candidate[f] is None for f in _PAYROLL_LINEAGE_FIELDS)
    ):
        raise ValueError('payroll_event lineage initializes once in its creating transaction only.')
    _validate_payroll_lineage(connection, candidate)


@event.listens_for(Session, 'before_commit')
def _require_payroll_lineage_before_commit(session):
    if any(isinstance(row, PayrollEvent) for row in session.new):
        session.flush()
    created = session.info.get('_new_payroll_events', {})
    if not created:
        return
    session.flush()
    connection = session.connection()
    for row_id in created:
        stored = connection.execute(
            sa.select(PayrollEvent.__table__).where(PayrollEvent.id == row_id)
        ).mappings().first()
        # Seat/class destruction in this transaction lawfully removes the row.
        if stored is not None:
            _validate_payroll_lineage(connection, stored)


@event.listens_for(Session, 'after_transaction_end')
def _clear_payroll_creation_tracking(session, transaction):
    if transaction.parent is None:
        session.info.pop('_new_payroll_events', None)


class AttendanceIntervalInvalidation(db.Model):
    """Terminal PROD eligibility decision (DOM-PROD-001 XI.4)."""
    __tablename__ = 'attendance_interval_invalidation'
    id = db.Column(db.Integer, primary_key=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    target_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)
    actor_seat_id = db.Column(db.Integer, nullable=False, index=True)
    opening_event_id = db.Column(db.Integer, db.ForeignKey('attendance_sessions.id', ondelete='CASCADE'), nullable=False)
    closing_event_id = db.Column(db.Integer, db.ForeignKey('attendance_sessions.id', ondelete='CASCADE'), nullable=False)
    recorded_at = db.Column(db.DateTime(timezone=True), nullable=False)
    reason_code = db.Column(db.String(32), nullable=False)
    idempotency_key = db.Column(db.String(128), nullable=False)
    correlation_id = db.Column(db.String(100), nullable=False)
    receipt_json = db.Column(db.JSON, nullable=False)
    lineage_event_id = db.Column(db.Integer, nullable=True)
    lineage_token = db.Column(db.String(64), nullable=True)
    lineage_version = db.Column(db.Integer, nullable=True)
    __table_args__ = (
        db.UniqueConstraint('class_id', 'target_seat_id', 'opening_event_id', 'closing_event_id', name='uq_attendance_invalidation_interval'),
        db.UniqueConstraint('class_id', 'idempotency_key', name='uq_attendance_invalidation_command'),
        db.CheckConstraint("reason_code IN ('INVALID_ATTENDANCE','NON_WORK_ACTIVITY','DUPLICATE_PARTICIPATION')", name='ck_attendance_invalidation_reason'),
    )


def _validate_invalidation_lineage(connection, stored):
    from app.services.audit_service import _compute_payload_digest
    from app.utils.audit_verifier import PROTECTED_FIELDS_BY_TABLE
    if any(stored[f] is None for f in _PAYROLL_LINEAGE_FIELDS):
        raise ValueError('New attendance invalidation requires complete creation audit lineage.')
    linked = connection.execute(sa.select(AuditEvent.__table__).where(AuditEvent.id == stored['lineage_event_id'])).mappings().first()
    expected = _compute_payload_digest('attendance_interval_invalidation', str(stored['id']), 'INSERT', stored['class_id'],
        {f: stored[f] for f in PROTECTED_FIELDS_BY_TABLE['attendance_interval_invalidation']})
    if linked is None or any((linked['table_name'] != 'attendance_interval_invalidation',
        linked['row_pk'] != str(stored['id']), linked['class_id'] != stored['class_id'],
        linked['chain_scope'] != f"class:{stored['class_id']}", linked['operation'] != 'INSERT',
        linked['feat_id'] != 'FEAT-PROD-005', linked['hmac_signature'] != stored['lineage_token'],
        linked['signature_version'] != stored['lineage_version'], linked['payload_digest'] != expected)):
        raise ValueError('Attendance invalidation lineage must match its frozen receipt and business fields.')


@event.listens_for(AttendanceIntervalInvalidation, 'before_insert')
def _begin_invalidation_creation(_mapper, _connection, target):
    if any(getattr(target, f) is not None for f in _PAYROLL_LINEAGE_FIELDS):
        raise ValueError('Invalidation lineage initializes after INSERT only.')
    target._invalidation_creating_transaction = sa.orm.object_session(target).get_transaction()


@event.listens_for(AttendanceIntervalInvalidation, 'after_insert')
def _track_invalidation_creation(_mapper, _connection, target):
    sa.orm.object_session(target).info.setdefault('_new_attendance_invalidations', {})[target.id] = target


@event.listens_for(AttendanceIntervalInvalidation, 'before_update')
def _guard_invalidation_immutability(_mapper, connection, target):
    from app.services.audit_service import _compute_payload_digest
    stored = connection.execute(sa.select(AttendanceIntervalInvalidation.__table__).where(AttendanceIntervalInvalidation.id == target.id)).mappings().first()
    candidate = {c.name: getattr(target, c.name) for c in AttendanceIntervalInvalidation.__table__.columns}
    business = set(candidate) - set(_PAYROLL_LINEAGE_FIELDS)
    if _compute_payload_digest('attendance_interval_invalidation', str(target.id), 'INSERT', stored['class_id'], {f:stored[f] for f in business}) != _compute_payload_digest('attendance_interval_invalidation', str(target.id), 'INSERT', candidate['class_id'], {f:candidate[f] for f in business}):
        raise ValueError('Attendance invalidation business fields and receipt are immutable.')
    if (getattr(target, '_invalidation_creating_transaction', None) is not sa.orm.object_session(target).get_transaction()
        or any(stored[f] is not None for f in _PAYROLL_LINEAGE_FIELDS)
        or any(candidate[f] is None for f in _PAYROLL_LINEAGE_FIELDS)):
        raise ValueError('Invalidation lineage initializes once in its creating transaction only.')
    _validate_invalidation_lineage(connection, candidate)


@event.listens_for(Session, 'before_commit')
def _require_invalidation_lineage_before_commit(session):
    if any(isinstance(row, AttendanceIntervalInvalidation) for row in session.new):
        session.flush()
    created = session.info.get('_new_attendance_invalidations', {})
    if not created:
        return
    session.flush()
    connection = session.connection()
    for row_id in created:
        stored = connection.execute(sa.select(AttendanceIntervalInvalidation.__table__).where(AttendanceIntervalInvalidation.id == row_id)).mappings().first()
        if stored is not None:
            _validate_invalidation_lineage(connection, stored)


@event.listens_for(Session, 'after_transaction_end')
def _clear_invalidation_creation_tracking(session, transaction):
    if transaction.parent is None:
        session.info.pop('_new_attendance_invalidations', None)


class PayrollCycleCompletion(db.Model):
    """Persistent replay-identity for a completed class-level payroll run (DOM-PROD-001 §XV).

    The top-level idempotency anchor for the payroll-completion lifecycle. It
    records that a specific class-level run — identified by ``(class_id,
    idempotency_key)`` — completed, and which ``payroll_cycle_id`` that run
    allocated. It is written in the SAME atomic commit as the cycle's PROD
    settlement, ITR materialization, and CLASS policy activation, so a row exists
    iff the whole lifecycle committed.

    Its sole purpose is to make the cycle boundary replay-safe: on replay the
    completion is resolved BEFORE any domain command, configuration read,
    materialization, or policy activation is attempted, and the *original*
    ``payroll_cycle_id`` is returned. A replay therefore never allocates a second
    cycle id, never re-runs settlement, and never recaptures the (now-advanced)
    configuration as the closing cycle's reference. ``payroll_cycle_id`` is an
    economic-cycle identity, not a foreign key (INV-ARC-021 §V.7).
    """
    __tablename__ = 'payroll_cycle_completion'

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    idempotency_key = db.Column(db.String(255), nullable=False)
    payroll_cycle_id = db.Column(db.String(36), nullable=False, index=True)
    completed_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)

    __table_args__ = (
        db.UniqueConstraint('class_id', 'idempotency_key', name='uq_payroll_cycle_completion_class_key'),
    )

    def __repr__(self):
        return f'<PayrollCycleCompletion class={self.class_id} cycle={self.payroll_cycle_id}>'


class HallPassSettings(db.Model):
    """Immutable hall-pass policy definition — POL-governed, consumed by Productivity.

    Append-only (DOM-POL-001 §VI.0/§VI.1): ``policy_uuid`` *is* the version. The
    writer (``save_hall_pass_setup_config``) already inserted a new row per save,
    but nothing enforced it and nothing marked the predecessor superseded, so the
    "current" policy was whichever row happened to sort first. The
    ``availability_state`` projection and the ``before_update`` guard below close
    both gaps.

    Resolve the current policy through
    ``class_configuration_query_service.get_hall_pass_settings()``.
    """
    __tablename__ = 'hall_pass_settings'
    id = db.Column(db.Integer, primary_key=True)
    policy_uuid = db.Column(db.String(36), unique=True, nullable=False, index=True, default=lambda: str(uuid.uuid4()))
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)

    # Availability projection over the immutable row (DOM-POL-001 §IX).
    availability_state = db.Column(db.String(16), nullable=False, server_default='IN_USE', default='IN_USE')

    max_queue_limit = db.Column(db.Integer, nullable=False, default=10)
    pass_type_payload = db.Column(db.JSON, nullable=False, default=list)
    effective_date = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False, index=True)

    # Immutable definition payload (DOM-POL-001 §VI.1); see the guard below.
    _FROZEN_POLICY_FIELDS = ('max_queue_limit', 'pass_type_payload', 'effective_date')

    __table_args__ = (
        db.CheckConstraint(
            "availability_state IN ('IN_USE','HIDDEN','RETIRED')",
            name='ck_hall_pass_settings_availability',
        ),
        # Exactly one IN_USE hall-pass policy per class, so the reader's
        # "newest IN_USE row" resolves to a single row and two concurrent saves
        # cannot both believe they are current.
        db.Index(
            'uq_hall_pass_settings_active_scope',
            'class_id',
            unique=True,
            postgresql_where=sa.text("availability_state = 'IN_USE'"),
        ),
        db.Index('ix_hall_pass_settings_class_availability', 'class_id', 'availability_state'),
    )

    def get_pass_types(self):
        """The destinations the teacher saved. There is no built-in set to fall back on."""
        return self.pass_type_payload or []

    @property
    def effective_queue_limit(self):
        return min(self.max_queue_limit, sum(item.get("max_queue", 0) for item in self.get_pass_types()))


@event.listens_for(HallPassSettings, "before_update")
def _reject_hall_pass_policy_payload_mutation(mapper, connection, target):
    """Refuse any in-place edit of the immutable hall-pass definition payload.

    DOM-POL-001 §VI.1. Only ``availability_state`` may change on an existing row;
    a configuration change is a new row with a new ``policy_uuid``.
    """
    state = sa.inspect(target)
    mutated = [
        field
        for field in HallPassSettings._FROZEN_POLICY_FIELDS
        if state.attrs[field].history.has_changes()
    ]
    if mutated:
        raise ValueError(
            "hall_pass_settings definition payload is immutable "
            f"(DOM-POL-001 §VI.1); attempted in-place change to {sorted(mutated)} on "
            f"policy_uuid={getattr(target, 'policy_uuid', None)}. "
            "Insert a new HallPassSettings row instead."
        )


# Persisted compute-result caches are explicitly prohibited by DOM-CORE-002


# -------------------- STORE MODELS --------------------

class StoreProduct(db.Model):
    """Immutable, versioned store product definition — DOM-POL-001 / DOM-STORE-001.

    This is the *single* store product table. It replaces the former
    ``store_items`` (mutable, integer-keyed catalog row) / ``store_products``
    (JSON-payload policy row) split, in which one product was described by two
    records joined by nothing but ``payload["product_id"]`` and kept in step by a
    synchronization routine. That arrangement had no owner: teacher forms wrote
    one table, purchases resolved against the other, and nothing kept them
    honest.

    The shape here is the one every other policy family in this codebase already
    uses (``InsurancePolicy``, ``RentSettings``, ``PayrollSettings``,
    ``HallPassSettings``): a UUID-keyed, append-only definition row with a
    mutable availability projection.

    Two identifiers, deliberately distinct (DOM-POL-001 §VI.0):

    ``policy_uuid``
        The **version**. Primary key. Every create *and* every edit mints a
        fresh one; economic and identity fields are never rewritten in place.
        An entitlement freezes this value, so a student keeps the exact terms
        they bought under even after the teacher edits the product.

    ``product_lineage_uuid``
        The **product**. Stable across every version. Derived quantities
        (units sold, collective-goal progress, inventory remaining) and
        per-seat visibility hang off this, because they describe the product
        rather than any one version of it. Pointing them at ``policy_uuid``
        instead would silently reset goal progress and restore stock on every
        edit.

    Only ``availability_state`` (and its retirement metadata) may change on an
    existing row (DOM-POL-001 §IX). Students see ``IN_USE`` only.

    No mutable balance is stored. ``inventory_total`` is the ceiling the teacher
    configured — configuration, not a balance — and the remaining count is
    derived by counting ``GRANTED`` entitlement events for the lineage, the same
    way collective-goal progress has always been computed. DOM-STORE-001 §VII.A
    forbids persisting remaining balances.
    """
    __tablename__ = 'store_products'

    # The version. Immutable once written.
    policy_uuid = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))

    # The product. Shared by every version in the lineage; this is what
    # entitlement history and visibility rows point at.
    product_lineage_uuid = db.Column(
        db.String(36), nullable=False, index=True, default=lambda: str(uuid.uuid4())
    )

    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text, nullable=True)
    price = db.Column(db.Numeric(precision=12, scale=2), nullable=True)
    # Configuration guidance, not entitlement authority (DOM-STORE-001 §XII).
    # It selects which CWI reference band the Helper reports the price against;
    # it never authorizes a purchase. The overdue-obligation gate is carried by
    # available_with_overdue_obligations alone.
    economic_role = db.Column(db.String(20), nullable=False, default='necessity') # necessity, convenience, add_on
    item_type = db.Column(db.String(20), nullable=False, default='delayed') # immediate, delayed, collective
    # Configured ceiling, not a balance. NULL = unlimited. Units remaining are
    # derived from GRANTED entitlement events for the lineage; DOM-STORE-001
    # §VII.A forbids persisting the remainder.
    inventory_total = db.Column(db.Integer, nullable=True)
    holding_limit = db.Column(db.Integer, nullable=True) # absolute active-entitlement cap
    direct_purchase_allowed = db.Column(db.Boolean, default=True, nullable=False)
    available_with_overdue_obligations = db.Column(db.Boolean, default=False, nullable=False)
    activation_at = db.Column(db.DateTime(timezone=True), nullable=True)
    auto_delist_date = db.Column(db.DateTime(timezone=True), nullable=True)
    auto_expiry_days = db.Column(db.Integer, nullable=True) # days student has to use the item
    is_long_term_goal = db.Column(db.Boolean, default=False, nullable=False) # if true, exclude from CWI balance checks
    bypass_cwi_warnings = db.Column(db.Boolean, default=False, nullable=False)

    # Bundles are removed (SPEC-STORE-001): several units are a quantity at a
    # bulk price. The two bundle columns remain in the database until the
    # CONTRACT (DATABASE) migration drops them (SOP-DB-003). The flag column
    # defaults to false there, so inserts that omit it stay valid.

    # Bulk discount settings
    bulk_discount_enabled = db.Column(db.Boolean, default=False, nullable=False)
    bulk_discount_quantity = db.Column(db.Integer, nullable=True) # minimum quantity for discount
    bulk_discount_percentage = db.Column(db.Float, nullable=True) # discount percentage (e.g., 10 for 10%)

    # Collective goal settings (only for item_type='collective')
    collective_goal_type = db.Column(db.String(20), nullable=True)  # 'fixed' or 'whole_class'
    collective_goal_target = db.Column(db.Integer, nullable=True)  # Fixed number of purchases needed (used when type='fixed')
    collective_goal_expires_at = db.Column(db.DateTime(timezone=True), nullable=True)  # Optional deadline; unmet goals deactivate the item on expiration
    collective_goal_instance_code = db.Column(db.String(36), nullable=True, index=True)

    # Redemption prompt (for delayed use items)
    redemption_prompt = db.Column(db.Text, nullable=True)  # Optional prompt shown to students when redeeming delayed items

    # Availability projection (DOM-POL-001 §IX) — the ONLY mutable field on an
    # otherwise immutable row. Replaces the old `is_active` boolean, which could
    # not distinguish "teacher hid this" from "superseded by a newer version".
    #   IN_USE  — sellable; exactly one version per lineage may hold this
    #   HIDDEN  — withheld by the teacher, restorable
    #   RETIRED — superseded or withdrawn; never sellable again
    availability_state = db.Column(
        db.String(16), nullable=False, server_default='IN_USE', default='IN_USE'
    )

    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    created_by_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='SET NULL'), nullable=True)
    retired_at = db.Column(db.DateTime(timezone=True), nullable=True)

    # Relationships
    # Seat-level visibility keys off the LINEAGE, not this version, so a teacher
    # edit does not silently drop every per-seat visibility grant.
    visible_seats = db.relationship(
        'StoreItemVisibility',
        primaryjoin='foreign(StoreItemVisibility.product_lineage_uuid) == StoreProduct.product_lineage_uuid',
        back_populates='store_product',
        lazy='dynamic',
        # Read-only. The primaryjoin marks product_lineage_uuid as the foreign
        # side, so a writable relationship would let a caller de-associate a row
        # by NULLing a non-nullable column, failing the flush. Every visibility
        # writer uses explicit deletes and inserts, so nothing needs to write
        # through the relationship.
        viewonly=True,
    )

    __table_args__ = (
        db.CheckConstraint(
            "availability_state IN ('IN_USE','HIDDEN','RETIRED')",
            name='ck_store_products_availability_state',
        ),
        # The catalog vocabulary is closed: every read path projects item_type
        # through StorePolicyResolver._ITEM_TYPE_TO_ENTITLEMENT_TYPE, and an
        # unmapped value raises PolicyValidationError for the whole class rather
        # than for the one bad row. store_service._validate_definition refuses it
        # at the write seam; this is the same rule where it cannot be bypassed.
        db.CheckConstraint(
            "item_type IN ('immediate','delayed','collective','hall_pass','privilege')",
            name='ck_store_products_item_type',
        ),
        # SPEC-STORE-001 §V.C: the role vocabulary is closed. An unmapped role
        # would have no reference band, leaving the Helper unable to report a
        # position for the price.
        db.CheckConstraint(
            "economic_role IN ('necessity','convenience','add_on')",
            name='ck_store_products_economic_role',
        ),
        # At most one sellable version per product. This is the constraint that
        # makes "edit = supersede" safe: minting a new IN_USE version without
        # retiring the old one would put two prices on one product.
        db.Index(
            'uq_store_products_one_live_per_lineage',
            'product_lineage_uuid',
            unique=True,
            postgresql_where=db.text("availability_state = 'IN_USE'"),
            # Without the SQLite dialect variant this index is created
            # unconditionally there, so superseding a product — which mints a
            # second version carrying the same lineage — raises IntegrityError
            # even though the previous version is RETIRED.
            sqlite_where=db.text("availability_state = 'IN_USE'"),
        ),
        db.Index('ix_store_products_class_availability', 'class_id', 'availability_state'),
        db.Index('ix_store_products_class_created', 'class_id', 'created_at'),
    )


# Fields frozen once a version exists. An "edit" mints a new version instead of
# rewriting these, so a student's purchased terms cannot move underneath them
# (DOM-POL-001 §VI.0). Only the availability projection and its retirement
# metadata may change on a persisted row.
_STORE_PRODUCT_IMMUTABLE_FIELDS = frozenset({
    'policy_uuid', 'product_lineage_uuid', 'class_id', 'name',
    'description', 'price', 'economic_role', 'item_type', 'inventory_total',
    'holding_limit', 'direct_purchase_allowed', 'available_with_overdue_obligations', 'activation_at', 'auto_delist_date', 'auto_expiry_days',
    'is_long_term_goal', 'bypass_cwi_warnings',
    'bulk_discount_enabled', 'bulk_discount_quantity', 'bulk_discount_percentage',
    'collective_goal_type', 'collective_goal_target', 'collective_goal_expires_at',
    'collective_goal_instance_code', 'redemption_prompt', 'created_at',
    'created_by_seat_id',
})


@sa.event.listens_for(StoreProduct, "before_insert")
def _validate_store_product_scope(_mapper, connection, target):
    """A product definition is meaningless outside a class boundary."""
    if not getattr(target, "class_id", None):
        raise ValueError("store_products require canonical class_id")
    if not getattr(target, "product_lineage_uuid", None):
        raise ValueError("store_products require a product_lineage_uuid")


@sa.event.listens_for(StoreProduct, "before_update")
def _guard_store_product_immutability(_mapper, connection, target):
    """Reject in-place edits to frozen definition fields.

    This is the DB-adjacent backstop for supersession. Without it, a well-meaning
    ``item.price = new_price`` anywhere in the codebase would silently rewrite
    the terms of every entitlement already sold under this version — which is
    precisely the defect the two-table split used to hide.
    """
    state = sa.inspect(target)
    changed = [
        attr.key
        for attr in state.attrs
        if attr.key in _STORE_PRODUCT_IMMUTABLE_FIELDS and attr.history.has_changes()
    ]
    if changed:
        raise ValueError(
            f"store_products fields are immutable: {sorted(changed)}. "
            "Publish a new version instead of editing this one."
        )


# StoreItemBlock removed — store_item_blocks unauthorized; canonical replacement: store_item_visibility (DOM-STORE-001)


# StudentItem removed — student_items unauthorized; canonical replacement: store_purchases + redemption_events (DOM-STORE-001)
# RedemptionAuditAction / RedemptionAuditSource / RedemptionAuditLog removed — redemption_audit_logs unauthorized;
#   canonical replacement: redemption_events (DOM-STORE-001) + audit_events (DOM-OPS-001)


# -------------------- CANONICAL STORE MODELS (v2) --------------------


class StoreItemVisibility(db.Model):
    """Per-seat visibility grant for a store product.

    Keyed by ``product_lineage_uuid`` rather than a version, because visibility
    is a property of the product: a teacher who restricted an item to one class
    section expects that restriction to hold after they edit the price. There is
    deliberately no FK — the lineage is a locator shared by many rows, the same
    non-FK-UUID discipline ``policy_uuid`` follows (DOM-POL-001 §VI.0).
    """
    __tablename__ = 'store_item_visibility'
    id = db.Column(db.Integer, primary_key=True)
    product_lineage_uuid = db.Column(db.String(36), nullable=False, index=True)
    seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)

    __table_args__ = (
        db.UniqueConstraint(
            'product_lineage_uuid', 'seat_id', name='uq_store_item_visibility_lineage_seat'
        ),
    )

    store_product = db.relationship(
        'StoreProduct',
        primaryjoin='foreign(StoreItemVisibility.product_lineage_uuid) == StoreProduct.product_lineage_uuid',
        back_populates='visible_seats',
        viewonly=True,
    )
    seat = db.relationship('Seat', backref=db.backref('store_visibility_grants', lazy='dynamic'))

# DELETED per Phase 2 Migration: StorePurchaseStatus, StorePurchase, RedemptionEventAction, RedemptionEventSource, RedemptionEvent
# These tables/enums are forbidden per DOM-STORE-001 v3.0 §VI and §XIX
# StorePurchase: collapse into Entitlements + Ledger (no quantity persistence)
# RedemptionEvent: replace with EntitlementEvent.event_type workflow


# ================================================================================
# DELETED per Phase 2 Migration: Old Entitlement Models (v2.x schema)
# ================================================================================
# GrantType enum
# Entitlement model
# Disposition enum
# EntitlementConsumption model
# InsuranceClaim model
#
# These are replaced by new event-based model:
# - EntitlementEvent (one row per atomic event: GRANTED, CONSUMED, EXPIRED, REVOKED)
# - PendingAction (for unresolved entitlement actions)
# ================================================================================


# Closed set of entitlement types a rent satisfaction benefit may grant.
# DOM-STORE-001 defines the broader entitlement catalog; this tuple is the single
# gate that must widen to add more.
_SATISFACTION_BENEFIT_ENTITLEMENT_TYPES = (
    "HALL_PASS",
    "IMMEDIATE_USE",
    "DELAYED_USE",
    "PRIVILEGE",
)

_SATISFACTION_BENEFIT_KEYS = {
    "entitlement_type",
    "quantity",
    "product_lineage_uuid",
}


def validate_satisfaction_benefits(raw):
    """Validate and normalize a rent ``satisfaction_benefits`` payload.

    Contract (typed JSON, closed schema):
      - ``None`` -> ``[]`` (unset means no grants).
      - Must be a list; each entry a dict drawn from the keys
        ``entitlement_type``, ``quantity`` and ``product_lineage_uuid``.
      - ``entitlement_type`` must be in the closed set above.
      - ``quantity`` must be a positive ``int`` (bools are rejected).
      - ``product_lineage_uuid``, when present, must be a non-empty string
        naming a store product lineage.

    ``product_lineage_uuid`` is what makes a store item "rent linked". The
    linkage lives here rather than on ``store_products`` for two reasons.

    First, DOM-STORE-001 §VII.A requires a granted entitlement to name "a
    Policy-owned product definition"; without it, rent perks were granted with
    no product at all, so nothing downstream could say *which* hall pass a
    student had been given.

    Second, it is what makes the teacher-facing rule — that changing rent-linked
    items never disturbs the cycle already underway — true rather than merely
    intended. Rent policy is versioned and an assessment freezes the
    ``policy_uuid`` it was raised under, so a benefit list edited today is
    physically a different row from the one the current cycle resolves against.
    Storing the flag on the product instead would have made it a live read, and
    every edit would have reached backwards into open cycles.

    Returns a fresh list of normalized dicts. Raises ``ValueError`` on any
    violation.
    """
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise ValueError("satisfaction_benefits must be a list")

    normalized = []
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ValueError(f"satisfaction_benefits[{index}] must be an object")

        entitlement_type = entry.get("entitlement_type")
        if entitlement_type not in _SATISFACTION_BENEFIT_ENTITLEMENT_TYPES:
            raise ValueError(
                f"satisfaction_benefits[{index}].entitlement_type must be one of "
                f"{_SATISFACTION_BENEFIT_ENTITLEMENT_TYPES}"
            )

        quantity = entry.get("quantity")
        # bool is a subclass of int; reject it explicitly.
        if isinstance(quantity, bool) or not isinstance(quantity, int):
            raise ValueError(
                f"satisfaction_benefits[{index}].quantity must be an integer"
            )
        if quantity <= 0:
            raise ValueError(
                f"satisfaction_benefits[{index}].quantity must be positive"
            )

        extra_keys = set(entry.keys()) - _SATISFACTION_BENEFIT_KEYS
        if extra_keys:
            raise ValueError(
                f"satisfaction_benefits[{index}] has unexpected keys: {sorted(extra_keys)}"
            )

        benefit = {"entitlement_type": entitlement_type, "quantity": quantity}

        product_lineage_uuid = entry.get("product_lineage_uuid")
        if product_lineage_uuid is not None:
            if (
                not isinstance(product_lineage_uuid, str)
                or not product_lineage_uuid.strip()
            ):
                raise ValueError(
                    f"satisfaction_benefits[{index}].product_lineage_uuid must be "
                    "a non-empty string"
                )
            benefit["product_lineage_uuid"] = product_lineage_uuid.strip()
        elif entitlement_type != "HALL_PASS":
            # A generic hall pass is meaningful on its own; every other type is
            # only meaningful as a specific thing from the catalog.
            raise ValueError(
                f"satisfaction_benefits[{index}].product_lineage_uuid is required "
                f"for entitlement_type {entitlement_type}"
            )

        normalized.append(benefit)

    return normalized


# -------------------- RENT SETTINGS MODEL --------------------
class RentSettings(db.Model):
    """Immutable rent policy definition — POL-governed, consumed by Obligations.

    Append-only (DOM-POL-001 §VI.0/§VI.1): ``policy_uuid`` *is* the version. Every
    teacher submission inserts a NEW row with a NEW ``policy_uuid``; the payload
    columns are never rewritten in place. ``availability_state`` is a mutable
    projection *over* the immutable row, not a version pointer.

    This table was previously a mutable singleton (``class_id`` was ``unique=True``
    and the admin handler reassigned fields on the fetched row). Because obligation
    assessments resolve ``amount_due`` from this row via the ``policy_uuid`` they
    froze at assessment time, editing rent from 50 to 200 retroactively rewrote the
    amount owed on every already-assessed historical cycle. The freeze mechanism was
    fully wired; it was inert only because the referenced row kept changing
    underneath it.

    The "current" policy for a class is the newest ``IN_USE`` row — resolve it
    through ``class_configuration_query_service.get_rent_settings()``, never with a
    bare ``filter_by(class_id=...).first()``, which is now nondeterministic. A
    historical fact resolves its own row by ``policy_uuid`` and MUST NOT read the
    current row (DOM-POL-001 §VII: Policies is a reference library, not a runtime
    dependency for already-created facts).
    """
    __tablename__ = 'rent_settings'
    id = db.Column(db.Integer, primary_key=True)
    policy_uuid = db.Column(db.String(36), unique=True, nullable=False, index=True, default=lambda: str(uuid.uuid4()))
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)

    # Availability projection over the immutable row (DOM-POL-001 §IX).
    # IN_USE  - selectable for new work
    # HIDDEN  - not selectable, may return to IN_USE
    # RETIRED - permanently unselectable; stays readable while dependencies drain
    availability_state = db.Column(db.String(16), nullable=False, server_default='IN_USE', default='IN_USE')

    # Rent amount and frequency
    rent_amount = db.Column(db.Numeric(precision=12, scale=2), default=Decimal('50.00'))
    frequency_type = db.Column(db.String(20), default='monthly')  # 'daily', 'weekly', 'monthly', 'custom'
    custom_frequency_value = db.Column(db.Integer, nullable=True)  # For custom: x per time unit
    custom_frequency_unit = db.Column(db.String(20), nullable=True)  # 'days', 'weeks', 'months'

    # Due date settings
    first_rent_due_date = db.Column(db.DateTime(timezone=True), nullable=True)
    due_day_of_month = db.Column(db.Integer, default=1)  # For monthly frequency.

    # Grace period and late penalties
    grace_period_days = db.Column(db.Integer, default=3)
    late_penalty_amount = db.Column(db.Numeric(precision=12, scale=2), default=Decimal('10.00'))
    late_penalty_type = db.Column(db.String(20), default='once')  # 'once' or 'recurring'
    late_penalty_frequency_days = db.Column(db.Integer, nullable=True)  # For recurring type

    # Bill preview and payment options
    bill_preview_enabled = db.Column(db.Boolean, default=False)
    bill_preview_days = db.Column(db.Integer, default=7)
    allow_incremental_payment = db.Column(db.Boolean, default=False)
    prevent_purchase_when_late = db.Column(db.Boolean, default=False)
    bypass_cwi_warnings = db.Column(db.Boolean, default=False, nullable=False)

    # Option-C satisfaction benefits (DOM-STORE-001 PERK grants awarded on rent satisfaction).
    # Typed JSON: list of {entitlement_type, quantity}. Phase-1 closed schema: HALL_PASS only.
    # nullable with no mutable default; None is normalized to [] by the accessor.
    satisfaction_benefits = db.Column(db.JSON, nullable=True)

    # Metadata
    rent_configured_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=True, index=True)
    rent_effective_at = db.Column(db.DateTime(timezone=True), nullable=True, index=True)
    cycle_length_days = db.Column(db.Integer, nullable=False, default=30)
    updated_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, onupdate=_resolver_now)

    # Version tracking is modeled in canonical policy tables.

    # Keep old field names for accessors.
    @property
    def late_fee(self):
        return self.late_penalty_amount

    def get_satisfaction_benefit_grants(self):
        """Return the validated, normalized list of PERK grants awarded on rent satisfaction.

        None (unset) normalizes to an empty list. Each entry is a
        ``{"entitlement_type": str, "quantity": int}`` dict, optionally carrying
        ``"product_lineage_uuid"`` when the grant names a specific store product
        rather than a bare entitlement type. ``validate_satisfaction_benefits``
        preserves that key, and the student item card reads it to resolve the
        product the perk hands over.
        """
        return validate_satisfaction_benefits(self.satisfaction_benefits)

    def set_satisfaction_benefit_grants(self, benefits):
        """Validate and persist the satisfaction benefits list.

        An empty (or None) list is stored as NULL so the absence of any grant
        is represented uniformly.
        """
        normalized = validate_satisfaction_benefits(benefits)
        self.satisfaction_benefits = normalized if normalized else None
        return normalized

    # The immutable definition payload. These columns are frozen at insert: a
    # change to any of them is a NEW row with a NEW policy_uuid, never an update
    # (DOM-POL-001 §VI.1). Enforced by the before_update guard below.
    _FROZEN_POLICY_FIELDS = (
        'rent_amount', 'frequency_type', 'custom_frequency_value', 'custom_frequency_unit',
        'due_day_of_month', 'grace_period_days', 'late_penalty_amount', 'late_penalty_type',
        'late_penalty_frequency_days', 'bill_preview_enabled', 'bill_preview_days',
        'allow_incremental_payment', 'prevent_purchase_when_late', 'cycle_length_days',
        'satisfaction_benefits', 'first_rent_due_date', 'bypass_cwi_warnings',
    )

    __table_args__ = (
        db.CheckConstraint(
            "availability_state IN ('IN_USE','HIDDEN','RETIRED')",
            name='ck_rent_settings_availability',
        ),
        db.Index('ix_rent_settings_class_availability', 'class_id', 'availability_state'),
    )


@event.listens_for(RentSettings, "before_insert")
@event.listens_for(RentSettings, "before_update")
def _sync_rent_settings_scope(mapper, connection, target):
    """Canonical rent settings scope must already be class_id anchored."""
    if getattr(target, "class_id", None) is None:
        raise ValueError("rent_settings require canonical class_id")


@event.listens_for(RentSettings, "before_update")
def _reject_rent_policy_payload_mutation(mapper, connection, target):
    """Refuse any in-place edit of the immutable rent definition payload.

    DOM-POL-001 §VI.1: definition payload columns are immutable after insert;
    there is no "update in place". A rent change is a new row with a new
    ``policy_uuid``. Only ``availability_state`` (the mutable projection over the
    row) and bookkeeping columns may change on an existing row.

    This guard exists because the failure it prevents is silent and retroactive:
    an assessment froze a ``policy_uuid``, so rewriting the row it points at
    changes what a student owed on a cycle that closed weeks ago. A missed write
    path must fail loudly here rather than quietly corrupt financial history.
    """
    state = sa.inspect(target)
    mutated = [
        field
        for field in RentSettings._FROZEN_POLICY_FIELDS
        if state.attrs[field].history.has_changes()
    ]
    if mutated:
        raise ValueError(
            "rent_settings definition payload is immutable "
            f"(DOM-POL-001 §VI.1); attempted in-place change to {sorted(mutated)} on "
            f"policy_uuid={getattr(target, 'policy_uuid', None)}. "
            "Insert a new RentSettings row instead."
        )


# Rent policy state is now canonical


# Rent payment state is expressed through obligation satisfaction and ledger references


# Rent waiver state is expressed through obligation satisfaction

# Rent store state is now canonical




# Legacy insurance system entities are not part of the canonical runtime schema



# ---- Canonical Obligations Domain (DOM-OBL-001) ----

class ObligationAssessment(db.Model):
    """Immutable fact record for all obligation events (ASSESSMENT, PAYMENT, WAIVED) — DOM-OBL-001 §VII."""
    __tablename__ = 'assessment_events'

    id = db.Column(db.Integer, primary_key=True)
    seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)

    # Canonical identity fields — DOM-OBL-001 §VII.1
    internal_ref = db.Column(db.String(200), nullable=False)  # Stable lineage key for recurring relationship
    # Identity of the individual obligation/liability. SHARED by all satisfaction
    # events (PAYMENT/WAIVED) that resolve the same ASSESSMENT — one obligation →
    # one correlation → many events. NOT unique: the migration-built schema uses a
    # plain (non-unique) index, so this must not declare unique=True.
    correlation_id = db.Column(db.String(200), nullable=False, index=True)
    # Lawful lineage reference: when this obligation AROSE FROM another obligation
    # (e.g. a LATE_FEE assessed against a delinquent RENT), this points to the
    # source obligation's correlation_id. NULL for primary obligations. This is an
    # explicit persisted relationship — never inferred by parsing correlation strings.
    source_correlation_id = db.Column(db.String(200), nullable=True, index=True)
    event_type = db.Column(db.String(20), nullable=False, index=True)  # ASSESSMENT | PAYMENT | WAIVED | WITHDRAWN (per DOM-OBL-001)

    obligation_type = db.Column(db.String(30), nullable=False, index=True)  # RENT, INSURANCE_PREMIUM
    policy_uuid = db.Column(db.String(36), nullable=True, index=True)

    # Canonical timestamp — DOM-OBL-001 §VII.1
    # Single timestamp represents when the obligation event occurred (replaces created_at/assessed_at/viewable_at)
    # Per DOM-OBL-001 v2.5: no due_at here (on bill_cycles), no viewable_at (Class Configuration), no separate created_at/assessed_at
    timestamp = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)

    # Bill cycle linkage — DOM-OBL-001 §VII.3
    bill_cycle_id = db.Column(db.Integer, db.ForeignKey('bill_cycles.id', ondelete='SET NULL'), nullable=True, index=True)

    # Ledger linkage — required for PAYMENT events, NULL for others (per DOM-OBL-001 §VII.1)
    ledger_transaction_id = db.Column(db.Integer, db.ForeignKey('ledger_transaction.id', ondelete='SET NULL'), nullable=True, index=True)

    # Optional teacher-entered note — DOM-OBL-001 §VII.1 notes column contract.
    # Free-text metadata; immutable after insert; not consulted by any
    # legality check. Informational only, visible to the teacher and the
    # affected student.
    notes = db.Column(db.Text, nullable=True)

    seat = db.relationship('Seat', backref=db.backref('obligation_assessments', passive_deletes=True), foreign_keys=[seat_id])
    bill_cycle = db.relationship('BillCycle', backref=db.backref('assessments', passive_deletes=True))

    __table_args__ = (
        db.Index('ix_assessment_events_seat_class', 'seat_id', 'class_id'),
        db.Index('ix_assessment_events_internal_ref', 'internal_ref'),
    )


class BillCycle(db.Model):
    """Identity-blind recurring reminder state for obligation sources — DOM-OBL-001 Section VII.3.

    Records the next temporal reminder for a continuing internal reference.
    Does not encode business meaning, amount, seat, or product; identity-blind except for multi-tenancy scoping.
    Per INV-CORE-000, includes class_id for multi-tenancy enforcement at schema level.
    """
    __tablename__ = 'bill_cycles'

    id = db.Column(db.Integer, primary_key=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    internal_ref = db.Column(db.String(200), nullable=False)  # Stable lineage key
    cycle_number = db.Column(db.Integer, nullable=False)
    policy_uuid = db.Column(db.String(36), nullable=True, index=True)
    source_version_id = db.Column(db.String(200), nullable=True)  # Lawful version snapshot reference
    cycle_boundary_at = db.Column(db.DateTime(timezone=True), nullable=False)
    # NULL marks a TERMINAL cycle: the lineage produces no further recurrence
    # (DOM-OBL-001 §160/§241 — a terminal bill-cycle row with no next assessment
    # stops future recurring assessment). Insurance cancellation terminates a
    # recurring premium lineage this way; the coverage still runs to
    # ``cycle_boundary_at`` and then expires normally (FEAT-OBL-005, FEAT-STOR-002).
    next_assessment_at = db.Column(db.DateTime(timezone=True), nullable=True)
    # Resolved late-penalty boundary for THIS cycle, materialized once at cycle
    # creation from grace_period_days. Persisted (not re-derived) so a later
    # RentSettings change cannot retroactively move an already-materialized
    # cycle's grace boundary — INV-CORE-000 non-retroactivity.
    grace_boundary_at = db.Column(db.DateTime(timezone=True), nullable=True)

    # Per DOM-OBL-001 v2.5: no created_at on bill_cycles
    # Use assessment_event.timestamp as reference (timestamp on the ASSESSMENT event for this cycle)

    __table_args__ = (
        db.Index('ix_bill_cycles_internal_ref', 'internal_ref'),
        db.UniqueConstraint('internal_ref', 'cycle_number', name='uq_bill_cycles_ref_cycle'),
    )


class ObligationCommandReservation(db.Model):
    """Command identity for bill-cycle succession replay — DOM-OBL-001 §V.7.

    Execution/replay state, not domain state: it records that a succession command
    with this identity already ran, under which request fingerprint, and which
    ``bill_cycles`` row it produced. Owned solely by ``schedule_next_bill_cycle``.
    ``internal_ref`` is recorded for lookup and audit and participates in the
    fingerprint; it is not part of the identity scope.
    """
    __tablename__ = 'obligation_command_reservation'

    id = db.Column(db.Integer, primary_key=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    command_name = db.Column(db.String(100), nullable=False)
    idempotency_key = db.Column(db.String(255), nullable=False)
    internal_ref = db.Column(db.String(200), nullable=False)
    replay_fingerprint = db.Column(db.String(128), nullable=False)
    fingerprint_version = db.Column(db.Integer, nullable=False)
    bill_cycle_id = db.Column(db.Integer, db.ForeignKey('bill_cycles.id', ondelete='CASCADE'), nullable=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)

    __table_args__ = (
        db.UniqueConstraint(
            'class_id', 'command_name', 'idempotency_key',
            name='uq_obligation_command_reservation_identity',
        ),
    )




# ---- Store/Entitlements Domain Models (DOM-STORE-001 v3.0) ----

class EntitlementEvent(db.Model):
    """Event-based immutable entitlement history — DOM-STORE-001 v3.0 §VII.A.

    One row per atomic event: GRANTED, CONSUMED, EXPIRED, REVOKED.
    Replaces: old entitlements + entitlement_consumptions + hall-pass tracking.
    """
    __tablename__ = 'entitlement_events'

    event_id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    entitlement_id = db.Column(db.String(36), nullable=False, index=True)  # Stable lineage across lifecycle
    target_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)
    actor_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False)
    # Policy-owned product this event concerns (DOM-STORE-001 §VII.A). This is
    # the product LINEAGE, not the version: derived quantities (units sold,
    # collective-goal progress, inventory remaining) aggregate over it, and they
    # must not reset when a teacher edits the product. The exact version bought
    # is frozen separately as ``payload["policy_uuid"]``.
    product_id = db.Column(db.String(36), nullable=True, index=True)
    entitlement_type = db.Column(db.String(50), nullable=False)  # INSURANCE, PRIVILEGE, IMMEDIATE_USE, DELAYED_USE, COLLECTIVE_GOAL, HALL_PASS
    acquisition_type = db.Column(db.String(20), nullable=False)  # PURCHASE, GRANT, PERK
    event_type = db.Column(db.String(20), nullable=False, index=True)  # GRANTED, CONSUMED, EXPIRED, REVOKED
    correlation_id = db.Column(db.String(200), nullable=True, index=True)  # Cross-domain lineage
    payload = db.Column(db.JSON, nullable=True)  # Type-specific canonical facts
    timestamp = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)

    target_seat = db.relationship('Seat', foreign_keys=[target_seat_id], backref=db.backref('target_entitlement_events', passive_deletes=True))
    actor_seat = db.relationship('Seat', foreign_keys=[actor_seat_id], backref=db.backref('actor_entitlement_events', passive_deletes=True))

    __table_args__ = (
        db.Index('ix_entitlement_events_entitlement_id_class', 'entitlement_id', 'class_id'),
        db.Index('ix_entitlement_events_seat_class', 'target_seat_id', 'class_id'),
        # One terminal event per entitlement lineage per class (DOM-STORE-001 §VIII.6).
        db.Index(
            'ix_entitlement_events_one_terminal_per_lineage',
            'entitlement_id', 'class_id',
            unique=True,
            postgresql_where=db.text("event_type IN ('CONSUMED', 'EXPIRED', 'REVOKED')"),
        ),
    )


class CollectiveGoalEvent(db.Model):
    """Append-only class-level outcome of a collective goal (DOM-STORE-001 §VII.E).

    Names no seat, student or amount: each contributor's settlement stays on
    their own entitlement and Ledger rows, and destroying them cannot remove it.
    """
    __tablename__ = 'collective_goal_events'

    id = db.Column(db.Integer, primary_key=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    product_lineage_uuid = db.Column(db.String(36), nullable=False)
    event_type = db.Column(db.String(20), nullable=False)
    recorded_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    correlation_id = db.Column(db.String(200), nullable=False)

    __table_args__ = (
        db.CheckConstraint(
            "event_type IN ('MET','EXPIRED','REDEEMED','REVERSED')", name='ck_collective_goal_events_type'),
        # A goal is met or expires, once.
        db.Index('uq_collective_goal_events_completion', 'class_id', 'product_lineage_uuid', unique=True,
                 postgresql_where=db.text("event_type IN ('MET', 'EXPIRED')")),
        # A met goal is redeemed or reversed, once.
        db.Index('uq_collective_goal_events_resolution', 'class_id', 'product_lineage_uuid', unique=True,
                 postgresql_where=db.text("event_type IN ('REDEEMED', 'REVERSED')")),
    )


class JobPosting(db.Model):
    """Immutable job posting version — DOM-POL-001A §V.G, consumed by DOM-JOB-001.

    Only ``availability_state`` changes after the row is recorded; a trigger
    refuses any other update.
    """
    __tablename__ = 'job_postings'

    policy_uuid = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    posting_family_id = db.Column(db.String(36), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    expectation = db.Column(db.Text, nullable=False)
    job_type = db.Column(db.String(20), nullable=False)
    is_repeating = db.Column(db.Boolean, nullable=False)
    deadline_at = db.Column(db.DateTime(timezone=True), nullable=True)
    spots = db.Column(db.Integer, nullable=False)
    payout_cents = db.Column(db.Integer, nullable=False)
    deposit_cents = db.Column(db.Integer, nullable=False)
    release_cutoff_days = db.Column(db.Integer, nullable=True)
    acceptance_quota = db.Column(db.Integer, nullable=True)
    cooldown_cycles = db.Column(db.Integer, nullable=False)
    rejection_limit = db.Column(db.Integer, nullable=True)
    release_limit = db.Column(db.Integer, nullable=True)
    bypass_cwi_warnings = db.Column(db.Boolean, nullable=False)
    availability_state = db.Column(db.String(10), nullable=False)
    # DOM-JOB-001 §XII.3: signed with the text, and never shown, logged or copied.
    text_nonce = db.Column(db.LargeBinary, nullable=False, default=lambda: secrets.token_bytes(32))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False)
    lineage_event_id = db.Column(db.Integer, nullable=True)
    lineage_token = db.Column(db.String(64), nullable=True)
    lineage_version = db.Column(db.Integer, nullable=True)

    __table_args__ = (
        db.Index('ix_job_postings_family', 'class_id', 'posting_family_id', 'created_at'),
        db.CheckConstraint("job_type IN ('SIDE_GIG','PART_TIME','SPECIAL_PROJECT')", name='ck_job_postings_type'),
        db.CheckConstraint("availability_state IN ('IN_USE','HIDDEN','RETIRED')", name='ck_job_postings_availability'),
        db.CheckConstraint('is_repeating = (deadline_at IS NULL)', name='ck_job_postings_deadline'),
        db.CheckConstraint('payout_cents >= 100', name='ck_job_postings_payout'),
        db.CheckConstraint(
            'deposit_cents = 0 OR deposit_cents BETWEEN 100 AND payout_cents', name='ck_job_postings_deposit'),
        db.CheckConstraint(
            "(job_type = 'SIDE_GIG') = (release_cutoff_days IS NULL) AND (release_cutoff_days IS NULL OR release_cutoff_days >= 0)",
            name='ck_job_postings_release_cutoff'),
        db.CheckConstraint(
            'cooldown_cycles >= 0 AND (is_repeating OR cooldown_cycles = 0)', name='ck_job_postings_cooldown'),
        db.CheckConstraint(
            'spots >= 1 AND (acceptance_quota IS NULL OR acceptance_quota >= 1)'
            ' AND (rejection_limit IS NULL OR rejection_limit >= 1)'
            ' AND (release_limit IS NULL OR release_limit >= 1)',
            name='ck_job_postings_limits'),
        db.CheckConstraint('octet_length(text_nonce) = 32', name='ck_job_postings_nonce'),
    )


class JobContract(db.Model):
    """One accepted job — DOM-JOB-001 §V.1. State is derived; there is no status."""
    __tablename__ = 'job_contracts'

    id = db.Column(db.Integer, primary_key=True)
    public_id = db.Column(db.String(36), nullable=False, unique=True, default=lambda: str(uuid.uuid4()))
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False)
    posting_family_id = db.Column(db.String(36), nullable=False)
    # Policies owns the version: a plain locator, not a foreign key (INV-ARC-021 §V.7).
    policy_uuid = db.Column(db.String(36), nullable=False)
    cycle_start = db.Column(db.Date, nullable=False)
    deadline_at = db.Column(db.DateTime(timezone=True), nullable=False)
    accepted_at = db.Column(db.DateTime(timezone=True), nullable=False)
    no_release_acknowledged = db.Column(db.Boolean, nullable=False)
    # 64: audit_events.correlation_id holds the same value.
    correlation_id = db.Column(db.String(64), nullable=False, unique=True)
    idempotency_key = db.Column(db.String(128), nullable=False)
    lineage_event_id = db.Column(db.Integer, nullable=True)
    lineage_token = db.Column(db.String(64), nullable=True)
    lineage_version = db.Column(db.Integer, nullable=True)

    __table_args__ = (
        db.UniqueConstraint('seat_id', 'posting_family_id', 'cycle_start', name='uq_job_contracts_seat_family_cycle'),
        db.UniqueConstraint('class_id', 'idempotency_key', name='uq_job_contracts_command'),
        db.Index('ix_job_contracts_family_cycle', 'class_id', 'posting_family_id', 'cycle_start'),
        db.CheckConstraint('accepted_at < deadline_at', name='ck_job_contracts_deadline'),
    )


class JobContractEvent(db.Model):
    """One recorded action on a job contract — DOM-JOB-001 §V.2, §VI.2."""
    __tablename__ = 'job_contract_events'

    id = db.Column(db.Integer, primary_key=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    contract_id = db.Column(db.Integer, db.ForeignKey('job_contracts.id', ondelete='CASCADE'), nullable=False)
    event_number = db.Column(db.Integer, nullable=False)
    event_type = db.Column(db.String(24), nullable=False)
    # A locator, so removing one seat never rewrites or cascades another seat's history.
    actor_seat_id = db.Column(db.Integer, nullable=False)
    amount_cents = db.Column(db.Integer, nullable=True)
    # Encrypted because authors write freely; not thereby PII (DOM-JOB-001 §XI.1).
    body = db.Column(PIIEncryptedType(key_env_var='ENCRYPTION_KEY'), nullable=True)
    text_nonce = db.Column(db.LargeBinary, nullable=True)
    occurred_at = db.Column(db.DateTime(timezone=True), nullable=False)
    correlation_id = db.Column(db.String(64), nullable=False)
    idempotency_key = db.Column(db.String(128), nullable=False)
    lineage_event_id = db.Column(db.Integer, nullable=True)
    lineage_token = db.Column(db.String(64), nullable=True)
    lineage_version = db.Column(db.Integer, nullable=True)

    __table_args__ = (
        db.UniqueConstraint('contract_id', 'event_number', name='uq_job_contract_events_number'),
        db.UniqueConstraint('contract_id', 'idempotency_key', name='uq_job_contract_events_command'),
        db.Index('uq_job_contract_events_terminal', 'contract_id', unique=True, postgresql_where=db.text(
            "event_type IN ('ACCEPTED','REJECTED','RELEASE_ADJUDICATED','TEACHER_RELEASED')")),
        db.Index('uq_job_contract_events_refund', 'contract_id', unique=True,
                 postgresql_where=db.text("event_type = 'DEPOSIT_REFUNDED'")),
        db.CheckConstraint(
            "event_type IN ('SUBMITTED','RETURNED','ACCEPTED','REJECTED','RELEASE_REQUESTED','RELEASE_WITHDRAWN',"
            "'RELEASE_ADJUDICATED','TEACHER_RELEASED','DEPOSIT_REFUNDED')", name='ck_job_contract_events_type'),
        db.CheckConstraint('event_number >= 1', name='ck_job_contract_events_number'),
        db.CheckConstraint(
            "CASE WHEN event_type = 'ACCEPTED' THEN amount_cents IS NOT NULL AND amount_cents >= 100"
            " WHEN event_type IN ('RELEASE_ADJUDICATED','TEACHER_RELEASED','DEPOSIT_REFUNDED')"
            " THEN amount_cents IS NULL OR amount_cents >= 0"
            " ELSE amount_cents IS NULL END", name='ck_job_contract_events_amount'),
        db.CheckConstraint(
            "CASE WHEN event_type IN ('SUBMITTED','RETURNED','REJECTED') THEN body IS NOT NULL"
            " WHEN event_type IN ('RELEASE_REQUESTED','RELEASE_WITHDRAWN') THEN body IS NULL"
            " ELSE true END", name='ck_job_contract_events_body'),
        db.CheckConstraint(
            '(body IS NULL) = (text_nonce IS NULL) AND (text_nonce IS NULL OR octet_length(text_nonce) = 32)',
            name='ck_job_contract_events_nonce'),
    )


class JobPostingRelease(db.Model):
    """The decision to release a retired posting's contracts — DOM-JOB-001 §V.3, §IX."""
    __tablename__ = 'job_posting_releases'

    posting_family_id = db.Column(db.String(36), primary_key=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    released_at = db.Column(db.DateTime(timezone=True), nullable=False)
    actor_seat_id = db.Column(db.Integer, nullable=False)
    correlation_id = db.Column(db.String(64), nullable=False)
    idempotency_key = db.Column(db.String(128), nullable=False)
    lineage_event_id = db.Column(db.Integer, nullable=True)
    lineage_token = db.Column(db.String(64), nullable=True)
    lineage_version = db.Column(db.Integer, nullable=True)


class PendingAction(db.Model):
    """Unresolved entitlement action — DOM-STORE-001 v3.0 §VII.B.

    Holds pending insurance claims and other actions awaiting resolution.
    """
    __tablename__ = 'pending_actions'

    pending_action_id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)
    entitlement_id = db.Column(db.String(36), nullable=False, index=True)  # References entitlement_events
    correlation_id = db.Column(db.String(200), nullable=False, unique=True, index=True)  # Identifies the action lifecycle
    authoritative_feat = db.Column(db.String(100), nullable=False, index=True)  # FEAT-STOR-002, FEAT-STOR-003, etc.
    payload = db.Column(db.JSON, nullable=False)  # Typed request envelope validated by submitting FEAT
    submitted_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)

    seat = db.relationship('Seat', backref=db.backref('pending_actions', passive_deletes=True))

    __table_args__ = (
        db.Index('ix_pending_actions_class', 'class_id'),
    )


class InsuranceClaim(db.Model):
    """First-class insurance claim lifecycle — DOM-STORE-001 / FEAT-STOR-003.

    A claim is its own domain entity with an independent lifecycle
    (``SUBMITTED → APPROVED/REJECTED``), owned by Store & Entitlements. It is
    *correlated to* — but never *represented by* — the insurance entitlement
    lineage. Claim activity NEVER writes a ``CONSUMED`` EntitlementEvent: the
    entitlement stays ``GRANTED`` so multiple claims can be filed under one
    active policy (e.g. PRODUCTIVITY allows 1–3 claims per week-equivalent).

    The claim stores only *product-specific submitted facts* in ``claim_basis``.
    Frozen policy terms are NOT duplicated here — they are preserved by the
    entitlement/policy lineage (the GRANTED event's ``policy_uuid``) and resolved
    at decision time. Downstream lineage references (Payroll event, Ledger
    transaction) are nullable until an APPROVED decision materializes them.
    """
    __tablename__ = 'insurance_claims'

    claim_id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    # Soft correlation to the stable class-scoped entitlement lineage identifier.
    # NOT a hard FK: entitlements are event-sourced (there is no addressable
    # canonical entitlement row), so existence/validity is validated through the
    # owning Store & Entitlements domain rather than a database constraint.
    entitlement_id = db.Column(db.String(36), nullable=False, index=True)
    target_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False, index=True)
    actor_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False)

    # Lifecycle state: SUBMITTED (initial) → APPROVED | REJECTED (terminal, immutable).
    status = db.Column(db.String(20), nullable=False, default='SUBMITTED', index=True)

    # Idempotent submission: one claim per correlation lifecycle.
    correlation_id = db.Column(db.String(200), nullable=False, unique=True, index=True)

    # Product-specific submitted facts ONLY (e.g. {transaction_id} for TRANSACTION,
    # {claimed_dates: [...]} for PRODUCTIVITY). Never frozen policy terms.
    claim_basis = db.Column(db.JSON, nullable=False)

    submitted_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)

    # Decision fields — nullable until the claim reaches a terminal state.
    decided_by_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='SET NULL'), nullable=True)
    decided_at = db.Column(db.DateTime(timezone=True), nullable=True)
    # General decision annotation (approval or rejection). No distinct override
    # workflow exists, so this is a single free-text decision note.
    decision_note = db.Column(db.Text, nullable=True)
    # Required, permanently-recorded justification for approving a TRANSACTION
    # claim filed after the policy's filing window closed. Distinct from
    # decision_note: approval of a late claim must be blocked on this field's
    # absence specifically, so a generic note can't stand in for it.
    filing_window_override_reason = db.Column(db.Text, nullable=True)
    result_amount = db.Column(db.Numeric(precision=12, scale=2), nullable=True)

    # Downstream lineage references — populated only on APPROVED. Nullable until then.
    payroll_event_id = db.Column(db.Integer, nullable=True)
    ledger_transaction_id = db.Column(db.Integer, nullable=True)

    target_seat = db.relationship('Seat', foreign_keys=[target_seat_id], backref=db.backref('target_insurance_claims', passive_deletes=True))
    actor_seat = db.relationship('Seat', foreign_keys=[actor_seat_id], backref=db.backref('actor_insurance_claims', passive_deletes=True))

    __table_args__ = (
        db.Index('ix_insurance_claims_entitlement_class', 'entitlement_id', 'class_id'),
        db.Index('ix_insurance_claims_seat_class', 'target_seat_id', 'class_id'),
        db.Index('ix_insurance_claims_status_class', 'status', 'class_id'),
    )


class InsuranceClaimProductivityDate(db.Model):
    """One asserted productivity loss-date within a PRODUCTIVITY claim case.

    ``InsuranceClaim`` remains the product-agnostic case/lifecycle record. A
    PRODUCTIVITY claim additionally asserts one or more class-local dates, each of
    which is its own normalized row here rather than an opaque JSON list on the
    parent. Each date carries the student's immutable submitted hours, the
    teacher's adjudicated hours, an optional per-date adjustment note, and the
    immutable recognized economic result.

    Pending and approved claims reserve a date under the GRANTED entitlement
    row lock. Rejection releases it while retaining immutable date evidence.
    ``UNIQUE(claim_id, claim_date)`` forbids repeats within a single case.

    No mutable counters live here. Weekly claimed hours, weekly/period recognized
    payout consumption, and date-allowance-used are all re-derived by reading this
    date history. ``recognized_payout`` is persisted (not reconstructed) so
    historical weekly payout consumption stays stable even if payroll settings
    later change.
    """
    __tablename__ = 'insurance_claim_productivity_dates'

    id = db.Column(db.Integer, primary_key=True)
    claim_id = db.Column(
        db.String(36),
        db.ForeignKey('insurance_claims.claim_id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    # Soft lineage locator — same event-sourced rationale as InsuranceClaim.entitlement_id.
    entitlement_id = db.Column(db.String(36), nullable=False, index=True)
    class_id = db.Column(
        db.String(36),
        db.ForeignKey('classes.class_id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )

    # Class-local calendar date of the asserted loss (CLE-resolved at submission).
    claim_date = db.Column(db.Date, nullable=False)

    # Immutable submitted assertion.
    student_claimed_hours = db.Column(db.Numeric(precision=6, scale=2), nullable=False)
    # Required per-date evidentiary explanation authored by the student at
    # submission. This is student-submitted evidence, not derived state; it is
    # never fabricated or backfilled. NOT NULL is safe because PRODUCTIVITY dates
    # are only ever created through the submission path, which now requires it.
    student_explanation = db.Column(db.Text, nullable=False)
    # Adjudicated truth — NULL until the owning claim is decided; may differ from claimed.
    teacher_approved_hours = db.Column(db.Numeric(precision=6, scale=2), nullable=True)
    # Required per-row iff approved hours differ from claimed hours (including a
    # reject-to-zero of a single date).
    adjustment_note = db.Column(db.Text, nullable=True)
    # Immutable recognized economic result — persisted on approval, never later
    # reconstructed from mutable payroll inputs.
    recognized_payout = db.Column(db.Numeric(precision=12, scale=2), nullable=True)

    claim = db.relationship(
        'InsuranceClaim',
        backref=db.backref('productivity_dates', passive_deletes=True, cascade='all, delete-orphan'),
    )

    __table_args__ = (
        db.UniqueConstraint('claim_id', 'claim_date', name='uq_icpd_claim_date'),
        db.Index('ix_icpd_claim_id', 'claim_id'),
        db.Index('ix_icpd_entitlement_id', 'entitlement_id'),
        db.Index('ix_icpd_class_id', 'class_id'),
    )


# ---- Error Log Model ----
# Error logging state is represented in the canonical operations tables


class ActorRequestTrace(db.Model):
    """Short-lived request trace rows for ticket correlation."""

    __tablename__ = 'actor_request_trace'

    id = db.Column(db.Integer, primary_key=True)
    actor_type = db.Column(db.String(20), nullable=False, index=True)
    # Seat public ID only: no cross-domain FK (INV-ARC-021 §V.7). Seat deletion
    # deletes traces explicitly (DOM-SUP-001 §X); class deletion cascades via class_id.
    actor_public_id = db.Column(db.String(64), nullable=False, index=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    request_id = db.Column(db.String(128), nullable=False, index=True)
    method = db.Column(db.String(10), nullable=False)
    endpoint = db.Column(db.String(500), nullable=False)
    status_code = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False, index=True)

    __table_args__ = (
        db.Index('ix_actor_trace_actor_public_created', 'actor_type', 'actor_public_id', 'created_at'),
    )


# Error events are represented in operational_events


# ---- User Report Model (Bug Reports, Suggestions, Comments) ----
# Legacy support report rows removed; support issues are now canonical


# ---- Issue Resolution System Models ----

class IssueCategory(db.Model):
    """
    Predefined categories for student issue reports.
    Categories guide students to provide relevant context for their issue.
    """
    __tablename__ = 'issue_categories'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True)
    description = db.Column(db.Text, nullable=True)
    category_type = db.Column(db.String(50), nullable=False)  # 'transaction', 'general'
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    display_order = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now)

    # Relationships
    issues = db.relationship('Issue', backref='category', lazy='dynamic')

    def __repr__(self):
        return f'<IssueCategory {self.name} ({self.category_type})>'


class Issue(db.Model):
    """
    Core issue tracking model for the Issue Resolution & Escalation system.

    This system provides a safe, auditable, non-communicative mechanism for handling
    errors, disputes, and system issues. Students submit issues which are reviewed
    by teachers and potentially escalated to sysadmins.

    Key principles:
    - No direct student-to-sysadmin communication
    - Teachers are first and primary decision-makers
    - All issues tied to concrete system records when possible
    - Clear lifecycle, ownership, and audit trail
    - Non-identifying data for sysadmin review
    """
    __tablename__ = 'issues'

    id = db.Column(db.Integer, primary_key=True)

    # Public actor identifier (submitter) — resolves to seats.public_id for internal
    # lookups. Support holds only the public ID, with no FK into Identity
    # (INV-ARC-021 §V.7); seat deletion deletes its issues explicitly (DOM-SUP-001 §X).
    actor_public_id = db.Column(db.String(64), nullable=False, index=True)

    # Public reviewer identifier (teacher) — resolves to seats.public_id in the same class
    reviewer_public_id = db.Column(db.String(64), nullable=True, index=True)

    # External-facing class context — resolves to classes.class_public_id
    class_public_id = db.Column(db.String(36), nullable=False, index=True)

    # Class context cache (DOM-SUP-001 §VI). The class display name frozen at
    # submission time. It is deliberately NOT re-fetched live from ClassEconomy:
    # an escalation describes the context as it stood when the student submitted,
    # and a class that is later renamed or destroyed must not rewrite or erase
    # that context. Disclosure to sysadmin is gated on
    # `share_class_name_with_sysadmin`, which defaults to false.
    class_label = db.Column(db.String(255), nullable=True)

    # Issue categorization
    category_id = db.Column(db.Integer, db.ForeignKey('issue_categories.id'), nullable=False)
    issue_type = db.Column(db.String(50), nullable=False)  # 'transaction', 'general'
    title = db.Column(db.String(200), nullable=False, default='Support Ticket')

    # Student submission (immutable after submission)
    student_explanation = db.Column(db.Text, nullable=False)
    student_expected_outcome = db.Column(db.Text, nullable=True)
    submitted_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False, index=True)

    # Context attachment (transaction/record-specific issues)
    related_transaction_id = db.Column(db.Integer, db.ForeignKey('ledger_transaction.id'), nullable=True)
    related_record_type = db.Column(db.String(50), nullable=True)  # 'transaction', 'attendance_session', etc.
    related_record_id = db.Column(db.Integer, nullable=True)  # Generic ID for other record types

    # System context snapshot (automatic, immutable)
    context_snapshot = db.Column(db.JSON, nullable=True)  # Ledger state, amounts, timestamps, etc.
    page_url = db.Column(db.String(500), nullable=True)
    system_metadata = db.Column(db.JSON, nullable=True)  # Recent events, browser info, etc.

    # Status tracking
    status = db.Column(db.String(50), default='OPEN', nullable=False, index=True)
    # Canonical statuses follow FEAT-TICK-001; older rows may still use earlier values.

    # Review and resolution
    teacher_reviewed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    teacher_notes = db.Column(db.Text, nullable=True)  # Separate from student content
    teacher_resolution = db.Column(db.String(100), nullable=True)  # Type of resolution applied
    teacher_resolved_at = db.Column(db.DateTime(timezone=True), nullable=True)

    # Escalation to sysadmin
    escalated_at = db.Column(db.DateTime(timezone=True), nullable=True)
    escalation_reason = db.Column(db.String(200), nullable=True)
    teacher_diagnostic_note = db.Column(db.Text, nullable=True)  # Diagnostic note for sysadmin
    support_permissions = db.Column(db.JSON, nullable=False, default=dict, server_default='{}')
    share_class_name_with_sysadmin = db.Column(db.Boolean, default=False, nullable=False)  # Consent for class disclosure

    # Sysadmin review and resolution
    sysadmin_reviewed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    sysadmin_notes = db.Column(db.Text, nullable=True)  # Separate from student content, visible to teacher only
    sysadmin_resolved_at = db.Column(db.DateTime(timezone=True), nullable=True)

    developer_requester_resolution = db.Column(db.Text, nullable=True)
    student_facing_resolution = db.Column(db.Text, nullable=True)

    # Closure
    closed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    closed_by_type = db.Column(db.String(20), nullable=True)  # 'reviewer', 'sysadmin', 'system'

    # Timestamps
    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, onupdate=_resolver_now)

    # Relationships
    related_transaction = db.relationship('Transaction', backref='related_issues')
    status_history = db.relationship('IssueStatusHistory', backref='issue', lazy='dynamic', cascade='all, delete-orphan', order_by='IssueStatusHistory.changed_at.desc()')
    resolution_actions = db.relationship('IssueResolutionAction', backref='issue', lazy='dynamic', cascade='all, delete-orphan', order_by='IssueResolutionAction.created_at.desc()')
    correlation_pack = db.relationship(
        'TicketCorrelationPack',
        backref=db.backref('issue', uselist=False),
        uselist=False,
        cascade='all, delete-orphan',
    )

    # Indexes
    __table_args__ = (
        db.Index('ix_issues_actor_status', 'actor_public_id', 'status'),
        db.Index('ix_issues_class_status', 'class_public_id', 'status'),
    )

    # Canonical lifecycle statuses (SPEC-TICK-001).
    STATUS_OPEN = 'OPEN'
    STATUS_TEACHER_REVIEW = 'TEACHER_REVIEW'
    STATUS_ESCALATED_TO_DEV = 'ESCALATED_TO_DEV'
    STATUS_DEV_RESOLVED = 'DEV_RESOLVED'
    STATUS_TEACHER_FINAL_REVIEW = 'TEACHER_FINAL_REVIEW'
    STATUS_CLOSED = 'CLOSED'

    # Prior status values retained for reads.
    LEGACY_TO_CANONICAL_STATUS = {
        'submitted': STATUS_OPEN,
        'teacher_review': STATUS_TEACHER_REVIEW,
        'teacher_resolved': STATUS_TEACHER_FINAL_REVIEW,
        'elevated': STATUS_ESCALATED_TO_DEV,
        'developer_review': STATUS_ESCALATED_TO_DEV,
        'developer_resolved': STATUS_DEV_RESOLVED,
    }

    def get_student_visible_status(self):
        """Return simplified status badge for student view."""
        canonical_status = self.LEGACY_TO_CANONICAL_STATUS.get(self.status, self.status)
        status_map = {
            self.STATUS_OPEN: 'Submitted',
            self.STATUS_TEACHER_REVIEW: 'Teacher Review',
            self.STATUS_ESCALATED_TO_DEV: 'Escalated to Developer',
            self.STATUS_DEV_RESOLVED: 'Developer Fix Applied - Teacher Review Required',
            self.STATUS_TEACHER_FINAL_REVIEW: 'Teacher Final Review',
            self.STATUS_CLOSED: 'Closed',
        }
        return status_map.get(canonical_status, 'Unknown')

    def is_locked(self):
        """Check if issue is locked from further student edits (after escalation)."""
        canonical_status = self.LEGACY_TO_CANONICAL_STATUS.get(self.status, self.status)
        return canonical_status in [self.STATUS_ESCALATED_TO_DEV, self.STATUS_DEV_RESOLVED, self.STATUS_CLOSED]

    def __repr__(self):
        return f'<Issue #{self.id} ({self.status}) - actor={self.actor_public_id}>'


class TicketCorrelationPack(db.Model):
    """Immutable correlation snapshot attached to an issue at submission time."""

    __tablename__ = 'ticket_correlation_pack'

    issue_id = db.Column(db.Integer, db.ForeignKey('issues.id', ondelete='CASCADE'), primary_key=True)
    correlation_version = db.Column(db.Integer, nullable=False, default=1, server_default='1')
    actor_type = db.Column(db.String(20), nullable=False)
    actor_public_id = db.Column(db.String(64), nullable=False)
    class_public_id = db.Column(db.String(36), nullable=True)
    request_trace_json = db.Column(db.JSON, nullable=False, default=list)
    error_refs_json = db.Column(db.JSON, nullable=False, default=list)
    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)

    __table_args__ = (
        db.Index('ix_ticket_correlation_actor_public', 'actor_type', 'actor_public_id'),
    )


class IssueStatusHistory(db.Model):
    """
    Tracks all status changes for an issue.
    Provides complete audit trail for issue lifecycle.
    """
    __tablename__ = 'issue_status_history'

    id = db.Column(db.Integer, primary_key=True)
    issue_id = db.Column(db.Integer, db.ForeignKey('issues.id', ondelete='CASCADE'), nullable=False, index=True)
    class_public_id = db.Column(db.String(36), nullable=True, index=True)

    previous_status = db.Column(db.String(50), nullable=True)
    new_status = db.Column(db.String(50), nullable=False)
    changed_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    changed_by_type = db.Column(db.String(20), nullable=False)  # 'student', 'teacher', 'sysadmin', 'system'
    changed_by_public_id = db.Column(db.String(64), nullable=True)  # actor_public_id of who made the change
    notes = db.Column(db.Text, nullable=True)
    developer_proposal = db.Column(db.Text, nullable=True)

    def __repr__(self):
        return f'<IssueStatusHistory Issue#{self.issue_id}: {self.previous_status} → {self.new_status}>'


class IssueResolutionAction(db.Model):
    """
    Tracks resolution actions taken on an issue.
    Records what teachers did to resolve transaction/record disputes.
    """
    __tablename__ = 'issue_resolution_actions'

    id = db.Column(db.Integer, primary_key=True)
    issue_id = db.Column(db.Integer, db.ForeignKey('issues.id', ondelete='CASCADE'), nullable=False, index=True)
    class_public_id = db.Column(db.String(36), nullable=True, index=True)

    action_type = db.Column(db.String(100), nullable=False)
    # Action types: 'reverse_transaction', 'correct_amount', 'correct_time', 'waive_fee', 'deny_issue', 'manual_adjustment', etc.

    action_description = db.Column(db.Text, nullable=True)
    performed_by_type = db.Column(db.String(20), nullable=False)  # 'teacher', 'sysadmin'
    performed_by_public_id = db.Column(db.String(64), nullable=True)  # actor_public_id of performer

    # Related changes (for audit trail)
    related_transaction_id = db.Column(db.Integer, db.ForeignKey('ledger_transaction.id'), nullable=True)
    amount_changed = db.Column(db.Float, nullable=True)
    before_value = db.Column(db.Text, nullable=True)
    after_value = db.Column(db.Text, nullable=True)

    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)

    # Relationships
    related_transaction = db.relationship('Transaction')

    def __repr__(self):
        return f'<IssueResolutionAction Issue#{self.issue_id}: {self.action_type}>'


# Teacher identity lives in User (user_role=TEACHER)


# ---- Account Recovery Models ----
class RecoveryRequest(db.Model):
    """Teacher account recovery request - requires student verification"""
    __tablename__ = 'recovery_requests'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Uuid(as_uuid=False), db.ForeignKey('users.id'), nullable=False, index=True)

    # Status tracking
    status = db.Column(
        db.Enum('pending', 'verified', 'expired', 'cancelled', name='recovery_request_status_enum'),
        nullable=False,
        default='pending'
    )  # pending, verified, expired, cancelled
    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)  # Auto-expire after X days
    completed_at = db.Column(db.DateTime(timezone=True), nullable=True)

    # Partial progress - allows teacher to save progress and resume later
    partial_codes = db.Column(db.JSON, nullable=True)  # Array of entered codes (not yet validated)
    resume_pin_hash = db.Column(db.String(64), nullable=True)  # Hashed PIN to resume progress
    resume_new_username = db.Column(db.Text, nullable=True)  # Temporary storage for new username

    submission_round = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    required_class_ids = db.Column(db.JSON, nullable=False, default=list)
    attempt_nonce_hash = db.Column(db.String(64), nullable=True)
    selection_started_at = db.Column(db.DateTime(timezone=True), nullable=True)
    setup_nonce_hash = db.Column(db.String(64), nullable=True)
    setup_totp_encrypted = db.Column(db.Text, nullable=True)
    setup_username = db.Column(db.Text, nullable=True)

    # Relationships
    user = db.relationship('User', backref=db.backref('recovery_requests', lazy='dynamic'))
    verification_codes = db.relationship('StudentRecoveryCode', backref='recovery_request', lazy='dynamic', cascade='all, delete-orphan')


class RecoveryClassChallenge(db.Model):
    __tablename__ = 'recovery_class_challenges'
    recovery_request_id = db.Column(db.Integer, db.ForeignKey('recovery_requests.id', ondelete='CASCADE'), primary_key=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), primary_key=True)
    proof_verified_at = db.Column(db.DateTime(timezone=True), nullable=False)
    selected_at = db.Column(db.DateTime(timezone=True), nullable=True)
    selected_count = db.Column(db.Integer, nullable=True)
    satisfied_at = db.Column(db.DateTime(timezone=True), nullable=True)
    satisfied_round = db.Column(db.Integer, nullable=True)
    received_round = db.Column(db.Integer, nullable=True)


class StudentRecoveryCode(db.Model):
    """Student verification code for teacher account recovery"""
    __tablename__ = 'student_recovery_codes'

    id = db.Column(db.Integer, primary_key=True)
    recovery_request_id = db.Column(db.Integer, db.ForeignKey('recovery_requests.id'), nullable=False, index=True)
    seat_id = db.Column(db.Integer, db.ForeignKey('seats.id'), nullable=False, index=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)

    issued_round = db.Column(db.Integer, nullable=True)
    code_expires_at = db.Column(db.DateTime(timezone=True), nullable=True)
    code_hash = db.Column(db.String(64), nullable=True)
    verified_at = db.Column(db.DateTime(timezone=True), nullable=True)

    notified_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    dismissed = db.Column(db.Boolean, default=False, nullable=False)

    seat = db.relationship('Seat', backref=db.backref('recovery_codes', lazy='dynamic'))


# ---- Payroll Settings Model ----
class PayrollSettings(db.Model):
    """Effective-dated payroll setting — the sole payroll authority.

    Operator ruling 2026-09-30 (DOM-POL-001 §VI.2, DOM-POL-001A §V.F): payroll
    reads ``payroll_settings`` and nothing else, and the table is append-only
    with an effective date. Saving settings inserts a row; no row is updated or
    deleted (a database trigger refuses both, except that class-universe
    destruction may delete). ``policy_uuid`` is the primary key and the version.

    The row in force at an instant is the one with the greatest
    ``effective_date`` at or before it, the latest ``created_at`` breaking a tie.
    A change saved while a payroll cycle is open takes effect at the next payroll
    date, so it never reprices work already done (DOM-CLASS-003 §VII). Read it
    only through ``app.services.payroll.settings`` — the one resolver.

    The columns below are exactly the legal set. There is no stored next payroll
    date (it is derived, DOM-PROD-001 §XV.5), no availability state, no section
    label, and no form-presentation state. The overtime threshold is recorded but
    not applied to pay. ``rounding_mode`` is RETIRED (operator ruling 2026-09-30):
    never defined or applied, kept only as historical data, never read or written.
    """
    __tablename__ = 'payroll_settings'

    policy_uuid = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    pay_rate = db.Column(db.Numeric(precision=18, scale=8), nullable=False)  # $ per minute
    effective_date = db.Column(db.DateTime(timezone=True), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_resolver_now)
    overtime_threshold = db.Column(db.Float, nullable=True)
    overtime_threshold_unit = db.Column(db.String(20), nullable=True)  # seconds/minutes/hours
    max_time_per_day = db.Column(db.Float, nullable=True)
    max_time_per_day_unit = db.Column(db.String(20), nullable=True)  # seconds/minutes/hours
    # The payday cadence: weekly, biweekly or monthly, anchored on first_pay_date
    # (SPEC-TIME-001 §IX.12; DOM-PROD-001 §XV.5). No day count is involved.
    pay_schedule_type = db.Column(db.String(20), nullable=False)
    # RETIRED (operator ruling 2026-09-30): rounding was never defined or applied.
    # Historical values stay; nothing reads or writes it (structural guard).
    rounding_mode = db.Column(db.String(20), nullable=True)
    first_pay_date = db.Column(db.DateTime(timezone=True), nullable=False)  # the schedule's anchor

    # Everything but the key a submission supplies. Kept here so the writer and
    # the migration agree on what a complete row is.
    PAY_SCHEDULE_TYPES = ('weekly', 'biweekly', 'monthly')

    SETTING_FIELDS = (
        'pay_rate', 'overtime_threshold',
        'overtime_threshold_unit', 'max_time_per_day', 'max_time_per_day_unit',
        'pay_schedule_type', 'first_pay_date',
    )

    __table_args__ = (
        # A total order within a class, so "the row in force at t" is always
        # one row: greatest effective_date, then latest created_at.
        db.UniqueConstraint(
            'class_id', 'effective_date', 'created_at',
            name='uq_payroll_settings_class_effective_created',
        ),
        db.CheckConstraint(
            "pay_schedule_type IN ('weekly','biweekly','monthly')",
            name='ck_payroll_settings_schedule_type',
        ),
        db.CheckConstraint('effective_date >= created_at', name='ck_payroll_settings_not_retroactive'),
    )

    def __repr__(self):
        return f'<PayrollSettings class_id={self.class_id} effective={self.effective_date}>'


@event.listens_for(PayrollSettings, "before_update")
def _reject_payroll_settings_update(mapper, connection, target):
    """Refuse any in-place edit before it reaches the database trigger.

    A pay-rate change is a new row effective at the next payroll date
    (DOM-CLASS-003 §VII). An edit in place would reprice work already done:
    that was the failure this table's shape exists to prevent.
    """
    raise ValueError(
        "payroll_settings is append-only (DOM-POL-001 §VI.2); "
        f"attempted update of policy_uuid={getattr(target, 'policy_uuid', None)}. "
        "Record a new setting through app.services.payroll.settings instead."
    )


# Adjustment state overlaps payroll rewards and fines


# -------------------- FEATURE SETTINGS MODEL --------------------
class ClassFeature(db.Model):
    """Append-only timeline of feature enablement/disablement per class."""
    __tablename__ = 'class_features'

    class_id = db.Column(
        db.String(36),
        db.ForeignKey('classes.class_id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    feature = db.Column(db.String(32), nullable=False)
    economic_version_id = db.Column(db.String(36), nullable=True, index=True)
    effective_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_resolver_now)
    deleted_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)

    __table_args__ = (
        db.PrimaryKeyConstraint('class_id', 'feature', 'effective_at', name='pk_class_features'),
        # Composite foreign key: feature version must be in the same class
        db.ForeignKeyConstraint(
            ['class_id', 'economic_version_id'],
            ['economic_engine.class_id', 'economic_engine.economic_version_id'],
            ondelete='RESTRICT',
            name='fk_class_features_economic_version'
        ),
        db.CheckConstraint(
            "feature IN ('payroll', 'insurance', 'banking', 'rent', 'hall_pass', 'store')",
            name='ck_class_features_feature',
        ),
    )

    # No relationship to EconomicEngine: a feature row records whether the feature
    # is on and which version it was enabled under, never which version is in
    # force. That is answered only by economic_engine_effective_at (owner ruling
    # 2026-09-30; DOM-CLASS-003 §VII).

    @classmethod
    def feature_names(cls):
        return ('payroll', 'insurance', 'banking', 'rent', 'hall_pass', 'store')

    # Features enabled the moment a class is created (see _seed_default_class_features).
    # Payroll is the money source; banking is the accounts/ledger surface students need
    # to receive, save, and move money.
    DEFAULT_ENABLED_FEATURES = ('payroll', 'banking')

    @classmethod
    def defaults_dict(cls):
        return {
            f'{feature_name}_enabled': (feature_name in cls.DEFAULT_ENABLED_FEATURES)
            for feature_name in cls.feature_names()
        }

    @classmethod
    def enabled_names_for_class(cls, class_id):
        """Get currently enabled features for a class (latest effective_at per feature).

        Returns only features whose effective_at <= now (excludes future-dated features).
        """
        if not class_id:
            return set()

        from app.utils.canonical_temporal_resolver import canonical_temporal_resolver, SYSTEM_LEVEL_EVALUATION

        # Get current time (system level, UTC)
        current_time = canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION,
            primitive="current_time"
        ).canonical_now_utc

        # Subquery: get latest effective_at for each (class_id, feature) pair
        # Filter to only consider entries currently effective (effective_at <= now)
        latest_subquery = (
            db.session.query(
                cls.feature,
                sa.func.max(cls.effective_at).label('max_effective_at')
            )
            .filter(
                cls.class_id == class_id,
                cls.effective_at <= current_time  # Only current/past entries, exclude future
            )
            .group_by(cls.feature)
            .subquery()
        )
        # Query: get rows where economic_version_id IS NOT NULL (enabled)
        enabled_rows = (
            db.session.query(cls.feature)
            .join(latest_subquery,
                  sa.and_(
                      cls.feature == latest_subquery.c.feature,
                      cls.effective_at == latest_subquery.c.max_effective_at
                  ))
            .filter(cls.class_id == class_id, cls.economic_version_id.isnot(None))
            .all()
        )
        return {row[0] for row in enabled_rows}

    @classmethod
    def feature_map_for_class(cls, class_id):
        """Get current feature state map for a class."""
        enabled_names = cls.enabled_names_for_class(class_id)
        return {
            f'{feature_name}_enabled': feature_name in enabled_names
            for feature_name in cls.feature_names()
        }


class FeatureSettings(db.Model):
    """
    Per-class economy policy settings.

    Feature enablement lives in ``class_features``. This table only stores
    policy configuration that applies when a feature is enabled.
    """
    __tablename__ = 'feature_settings'
    id = db.Column(db.Integer, primary_key=True)
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, unique=True, index=True)

    # Economy policy and rebalance tracking
    economy_policy_mode = db.Column(db.String(20), default='default', nullable=False)
    economy_policy_updated_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    economy_policy_alignment_status = db.Column(db.String(32), nullable=True)
    economy_last_rebalanced_at = db.Column(db.DateTime(timezone=True), nullable=True)

    # Timestamps
    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now)
    updated_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, onupdate=_resolver_now)

    def __repr__(self):
        return f'<FeatureSettings class_id={self.class_id}>'

    def to_dict(self):
        """Return enabled class features as a dictionary."""
        return ClassFeature.feature_map_for_class(self.class_id)

    @classmethod
    def get_defaults(cls):
        """Return the default feature map for newly created classes."""
        return ClassFeature.defaults_dict()


# The class-wide economic policy-lineage tables were retired by operator ruling
# 2026-09-30: they were never an authorized authority. Each domain's own
# append-only, effective-dated table is its policy history (DOM-POL-001 §VI.0,
# DOM-CLASS-003 §V).


# -------------------- POLICIES DOMAIN: STORE PRODUCTS --------------------


# The JSON-payload ``StoreProduct`` that formerly lived here has been folded into
# the single typed ``StoreProduct`` definition above. It was one half of a
# two-table split (mutable ``store_items`` + immutable ``store_products`` joined
# only by ``payload["product_id"]``) in which no code path ever wrote the policy
# half, so no catalog item had a resolvable ``policy_uuid`` and every purchase
# was refused. Typed columns replace the JSON payload; ``availability_state``
# replaces ``is_retired``.


class InsuranceTierGroup(db.Model):
    """POL-owned identity; names never determine membership (INV-ARC-014)."""
    __tablename__ = 'insurance_tier_groups'
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), primary_key=True)
    group_id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name = db.Column(db.String(60), nullable=False)


class ConfigurationImportReceipt(db.Model):
    """Temporary class-owned request deduplication, never permanent audit history."""
    __tablename__ = 'configuration_import_receipts'
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), primary_key=True)
    operation_id = db.Column(db.String(36), primary_key=True)
    actor_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False)
    fingerprint = db.Column(db.String(64), nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False, index=True)
    accepted_at = db.Column(db.DateTime(timezone=True), nullable=False)
    result = db.Column(db.JSON, nullable=False)


class InsurancePolicy(db.Model):
    """Immutable insurance policy definition-of-record — STOR-owned, POL-managed.

    This is the canonical, immutable insurance product definition (DOM-POL-001:
    ``policy_uuid`` *is* the version). Store & Entitlements (STOR) owns the
    insurance-product truth; the Policies (POL) domain governs the storage /
    retrieval mechanism. Rows are append-only: a "change" is a new row with a new
    ``policy_uuid``; the definition payload is never rewritten in place.

    Economics conform to SPEC-ECON-003 (normative). This table records the
    class-lawful configured terms as *typed columns* (not JSON) so per-type
    structural CHECKs and hard-domain invariants act as DB integrity backstops.
    Economic-Engine *recommendation ranges* are advisory and are intentionally
    NOT encoded as DB constraints — only true invariants are.

    Insurance taxonomy (SPEC-ECON-003 §4.5): TRANSACTION | PRODUCTIVITY |
    NON_MONETARY. Type-specific economic fields are populated only for the types
    to which they apply (enforced by ``ck_insurance_policies_type_subset``).

    Downstream (StoreProduct publication, EntitlementEvent frozen_contract) stores
    ``policy_uuid`` as a non-FK locator and freezes the claim-time terms it needs,
    so historical entitlements survive later retirement/deletion of this row.
    """
    __tablename__ = 'insurance_policies'

    # policy_uuid IS the version (DOM-POL-001 §VI.0). Immutable primary key.
    policy_uuid = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))

    # Class scope: definition belongs to a specific class period.
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)

    # Discriminator: TRANSACTION | PRODUCTIVITY | NON_MONETARY.
    insurance_type = db.Column(db.String(20), nullable=False)

    # Optional tier ordinal (presentation/provenance; not a claim-time input).
    tier_level = db.Column(db.Integer, nullable=True)

    # Common economic terms (all types).
    premium = db.Column(db.Numeric(12, 2), nullable=False)
    charge_frequency = db.Column(db.String(20), nullable=False)  # WEEKLY | MONTHLY (monthly normalized by covered class-local days / 7)

    # Type-specific economic terms (nullability enforced per-type below).
    reimbursement_percentage = db.Column(db.Numeric(5, 2), nullable=True)             # TRANSACTION, PRODUCTIVITY
    payout_multiple = db.Column(db.Numeric(6, 2), nullable=True)                       # TRANSACTION, PRODUCTIVITY
    claims_per_week_equivalent = db.Column(db.Numeric(6, 3), nullable=True)            # TRANSACTION, NON_MONETARY
    claim_window_days = db.Column(db.Integer, nullable=True)                           # TRANSACTION
    claimable_dates_per_week_equivalent = db.Column(db.Numeric(6, 3), nullable=True)   # PRODUCTIVITY
    waiting_period_days = db.Column(db.Integer, nullable=True)                         # NON_MONETARY

    # Recurring billing terms (DOM-POL-001A §V.E), frozen with this version.
    # Nullable in the database; FEAT-CLASS-003 requires them on every new
    # definition and the purchase fails closed without them.
    bill_preview_days = db.Column(db.Integer, nullable=True)   # 0 < preview < minimum_period_duration(cadence)
    nonpayment_mode = db.Column(db.String(24), nullable=True)  # ACCUMULATE | CANCEL_AFTER_X_DAYS
    cancel_after_days = db.Column(db.Integer, nullable=True)   # > 0 iff CANCEL_AFTER_X_DAYS

    # Presentation metadata (never claim-time economic truth).
    title = db.Column(db.String(120), nullable=True)
    description = db.Column(db.Text, nullable=True)
    tier_name = db.Column(db.String(60), nullable=True)
    tier_group = db.Column(db.String(60), nullable=True)
    tier_group_id = db.Column(db.String(36), nullable=True)
    marketing_badge = db.Column(db.String(40), nullable=True)  # key into insurance_policy_service.MARKETING_BADGES
    # The version this row replaces (edit or reactivation), same class; NULL = replaces nothing.
    # Set at creation, never changed (DOM-POL-001A §D). Decides where holders continue.
    supersedes_policy_uuid = db.Column(db.String(36), nullable=True, index=True)

    # Availability projection over the immutable row (DOM-POL-001 §IX).
    availability_state = db.Column(db.String(16), nullable=False, server_default='IN_USE')

    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    created_by_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='SET NULL'), nullable=True)
    retired_at = db.Column(db.DateTime(timezone=True), nullable=True)

    __table_args__ = (
        # --- Enum backstops -------------------------------------------------
        db.CheckConstraint(
            "insurance_type IN ('TRANSACTION','PRODUCTIVITY','NON_MONETARY')",
            name='ck_insurance_policies_type',
        ),
        db.CheckConstraint(
            "availability_state IN ('IN_USE','HIDDEN','RETIRED')",
            name='ck_insurance_policies_availability',
        ),
        db.CheckConstraint(
            "charge_frequency IN ('WEEKLY','MONTHLY')",
            name='ck_insurance_policies_frequency',
        ),
        # --- Hard-domain invariants (NOT recommendation ranges) -------------
        db.CheckConstraint('premium >= 0', name='ck_insurance_policies_premium_nonneg'),
        db.CheckConstraint(
            'reimbursement_percentage IS NULL OR '
            '(reimbursement_percentage >= 0 AND reimbursement_percentage <= 100)',
            name='ck_insurance_policies_reimbursement_range',
        ),
        db.CheckConstraint(
            'payout_multiple IS NULL OR payout_multiple >= 0',
            name='ck_insurance_policies_payout_multiple_nonneg',
        ),
        db.CheckConstraint(
            'claims_per_week_equivalent IS NULL OR claims_per_week_equivalent >= 0',
            name='ck_insurance_policies_claims_per_week_nonneg',
        ),
        db.CheckConstraint(
            'claim_window_days IS NULL OR claim_window_days >= 0',
            name='ck_insurance_policies_claim_window_nonneg',
        ),
        db.CheckConstraint(
            'claimable_dates_per_week_equivalent IS NULL OR '
            'claimable_dates_per_week_equivalent >= 0',
            name='ck_insurance_policies_claimable_dates_nonneg',
        ),
        db.CheckConstraint(
            'waiting_period_days IS NULL OR waiting_period_days >= 0',
            name='ck_insurance_policies_waiting_period_nonneg',
        ),
        db.CheckConstraint(
            'tier_level IS NULL OR tier_level >= 0',
            name='ck_insurance_policies_tier_level_nonneg',
        ),
        # --- Per-type structural subset (required present / forbidden null) --
        # waiting_period_days is deliberately absent from every branch's
        # exclusion list below except where a type's own presence requirement
        # already covers it (NON_MONETARY). It was previously forbidden outside
        # NON_MONETARY, citing "SPEC §4.5.3-§4.5.5" -- a section that exists in
        # no document under docs/. Operator decision 2026-09-21: settable on
        # every type, not necessarily enforced on every type.
        db.CheckConstraint(
            "("
            "  insurance_type = 'TRANSACTION' AND"
            "  reimbursement_percentage IS NOT NULL AND payout_multiple IS NOT NULL AND"
            "  claims_per_week_equivalent IS NOT NULL AND claim_window_days IS NOT NULL AND"
            "  claimable_dates_per_week_equivalent IS NULL"
            ") OR ("
            "  insurance_type = 'PRODUCTIVITY' AND"
            "  reimbursement_percentage IS NOT NULL AND payout_multiple IS NOT NULL AND"
            "  claimable_dates_per_week_equivalent IS NOT NULL AND"
            "  claims_per_week_equivalent IS NULL AND claim_window_days IS NULL"
            ") OR ("
            "  insurance_type = 'NON_MONETARY' AND"
            "  claims_per_week_equivalent IS NOT NULL AND waiting_period_days IS NOT NULL AND"
            "  reimbursement_percentage IS NULL AND payout_multiple IS NULL AND"
            "  claim_window_days IS NULL AND claimable_dates_per_week_equivalent IS NULL"
            ")",
            name='ck_insurance_policies_type_subset',
        ),
        db.ForeignKeyConstraint(['class_id', 'tier_group_id'], ['insurance_tier_groups.class_id', 'insurance_tier_groups.group_id'], name='fk_insurance_policy_group'),
        db.Index('ix_insurance_policies_class_avail', 'class_id', 'availability_state'),
        # Tier-group backstop: at most one IN_USE policy per (class, group, rank),
        # so a group holds at most three active tiers (basic/mid/premium). Primary
        # enforcement is the FEAT-CLASS-003 guard; this partial unique index guards
        # against concurrent creates racing to a duplicate rank. Immutable retired/
        # hidden versions are excluded, so editing (mint new + retire old) is free.
        db.Index(
            'uq_insurance_policies_group_rank_in_use',
            'class_id', 'tier_group_id', 'tier_level',
            unique=True,
            postgresql_where=sa.text(
                "availability_state = 'IN_USE' AND tier_group_id IS NOT NULL"
            ),
        ),
    )


@event.listens_for(ClassEconomy, 'after_insert')
def _seed_default_class_features(mapper, connection, target):
    """New classes start with payroll and banking enabled; other features disabled.

    Payroll is the money source and banking is the account/ledger surface (checking &
    savings, transfers, interest, transaction history). Banking is enabled by default so
    students have working accounts to receive and move money the moment the class exists;
    a teacher who wants to withhold savings/interest can still disable it.

    Per SPEC-TIME-001, temporal logic must use canonical resolver.
    The SLE ``current_time`` primitive needs no session or class context, so it
    is safe at the connection level.
    """
    now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
    economic_version_id = str(uuid.uuid4())

    connection.execute(
        sa.insert(EconomicEngine.__table__),
        {
            'economic_version_id': economic_version_id,
            'class_id': target.class_id,
            'previous_version_id': None,
            'expected_weekly_hours': None,
            'interest_rate': None,
            'interest_calculation_type': None,
            'compound_frequency': None,
            'interest_accrual_frequency': None,
            'interest_payout_frequency': None,
            'economy_policy_mode': 'default',
            'created_at': now,
            'effective_at': now,
        },
    )
    connection.execute(
        sa.insert(ClassFeature.__table__),
        [
            {
                'class_id': target.class_id,
                'feature': feature_name,  # Phase 2: renamed from feature_name
                'created_at': now,
                'effective_at': now,  # Phase 2: added for append-only timeline
                'economic_version_id': economic_version_id,
            }
            # Payroll (money source) and banking (accounts/ledger surface) are on by
            # default so a new class can pay students and let them save/transfer at once.
            for feature_name in ClassFeature.DEFAULT_ENABLED_FEATURES
        ],
    )


# Teacher onboarding state is derived from class_features and feature_settings


# -------------------- ANNOUNCEMENT MODEL --------------------
class Announcement(db.Model):
    """
    Class-scoped announcements created by teachers.

    - Teachers post to specific class periods (scoped by class_id)
    - Only visible to students in that class period
    """
    __tablename__ = 'announcements'

    id = db.Column(db.Integer, primary_key=True)

    # Author
    created_by_seat_id = db.Column(db.Integer, db.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False)

    # Class scope
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)

    # Announcement content
    title = db.Column(db.String(200), nullable=False)
    message = db.Column(db.Text, nullable=False)

    # Display settings
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    priority = db.Column(db.String(20), default='normal', nullable=False)

    # Timestamps
    created_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, onupdate=_resolver_now, nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=True)

    # Relationships
    author_seat = db.relationship('Seat', foreign_keys=[created_by_seat_id])

    def __repr__(self):
        return f'<Announcement {self.id} - {self.title[:30]} (Seat {self.created_by_seat_id}, class {self.class_id})>'

    def is_expired(self):
        if self.expires_at is None:
            return False
        ctx = SimpleNamespace(class_id=self.class_id)
        now = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=ctx, primitive="current_time"
        ).canonical_now_utc
        return canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=ctx, primitive="earlier_than",
            candidate=self.expires_at, reference=now,
        ).is_earlier

    def should_display(self):
        return self.is_active and not self.is_expired()

    def get_priority_level(self):
        """Semantic alert-card level (success/warning/danger/info) for this priority."""
        priority_levels = {
            'low': 'info',
            'normal': 'info',
            'high': 'warning',
            'urgent': 'danger'
        }
        return priority_levels.get(self.priority, 'info')

    def get_priority_icon(self):
        priority_icons = {
            'low': 'push_pin',
            'normal': 'campaign',
            'high': 'warning',
            'urgent': 'error'
        }
        return priority_icons.get(self.priority, 'campaign')


# Analytics state is represented by interpretation and audit tables


# -------------------- AUDIT LINEAGE MODELS --------------------


class AuditEvent(db.Model):
    """Append-only tamper-evident chain entry for all protected writes.

    Each row proves a specific mutation occurred through a lawful CTH execution
    path. Rows must never be updated or deleted by application code.

    Chain scope: "class:<class_id>" for class-scoped entities, "system" for
    platform/sysadmin events.
    """
    __tablename__ = "audit_events"

    id               = db.Column(db.Integer, primary_key=True)
    chain_scope      = db.Column(db.String(64), nullable=False)
    sequence_number  = db.Column(db.Integer, nullable=False)
    previous_hash    = db.Column(db.String(64), nullable=False)
    event_hash       = db.Column(db.String(64), nullable=False, unique=True)

    table_name       = db.Column(db.String(64), nullable=False)
    row_pk           = db.Column(db.String(64), nullable=False)
    operation        = db.Column(db.String(16), nullable=False)

    actor_type       = db.Column(db.String(32), nullable=True)
    actor_id_hash    = db.Column(db.String(64), nullable=True)
    class_id         = db.Column(db.String(36), nullable=True)
    seat_id          = db.Column(db.Integer, nullable=True)
    feat_id          = db.Column(db.String(32), nullable=True)
    idempotency_key  = db.Column(db.String(128), nullable=True)
    correlation_id   = db.Column(db.String(64), nullable=True)
    request_id       = db.Column(db.String(64), nullable=True)

    payload_digest   = db.Column(db.String(64), nullable=False)
    context_digest   = db.Column(db.String(64), nullable=False)
    created_at_utc   = db.Column(db.DateTime(timezone=True), nullable=False)
    signer_key_id    = db.Column(db.String(16), nullable=False, default="v1")
    signature_version = db.Column(db.Integer, nullable=False, default=1)
    hmac_signature   = db.Column(db.String(64), nullable=False)

    __table_args__ = (
        db.UniqueConstraint("chain_scope", "sequence_number", name="uq_audit_chain_position"),
        db.Index("ix_audit_events_chain_scope", "chain_scope"),
        db.Index("ix_audit_events_class_id", "class_id"),
        db.Index("ix_audit_events_correlation_id", "correlation_id"),
        db.Index("ix_audit_events_table_row", "table_name", "row_pk"),
    )

    def __repr__(self):
        return f'<AuditEvent {self.chain_scope}#{self.sequence_number} {self.operation} {self.table_name}:{self.row_pk}>'


class ChainHead(db.Model):
    """One row per chain scope — tracks the latest hash and sequence number.

    Updated atomically (SELECT FOR UPDATE) with each AuditEvent insert so the
    chain never forks. Genesis rows use hash="genesis" and sequence=0.
    """
    __tablename__ = "chain_heads"

    chain_scope      = db.Column(db.String(64), primary_key=True)
    latest_hash      = db.Column(db.String(64), nullable=False)
    latest_sequence  = db.Column(db.Integer, nullable=False, default=0)
    event_count      = db.Column(db.Integer, nullable=False, default=0)
    last_updated_utc = db.Column(db.DateTime(timezone=True), nullable=False)

    def __repr__(self):
        return f'<ChainHead {self.chain_scope} seq={self.latest_sequence}>'


# Integrity status is recomputable from chain_heads and audit_events


# -------------------- INTERPRETATION MODELS (DOM-ITR-001) --------------------

class InterpretationCycleRecord(db.Model):
    """Durable, immutable per-cycle materialization of Interpretation output.

    DOM-ITR-001 §IX. Written exactly once per completed economic cycle as a
    declared side effect of FEAT-PROD-004 at payroll completion; append-only and
    never recomputed or invalidated. Not a cache — it is authoritative for "what
    this cycle meant, evaluated against the configuration that governed it."

    reference_configuration is a versioned, immutable informational projection of
    the economic configuration consumed while interpreting the cycle (not
    executable CLASS state, not a cross-domain FK; policy lineage is informational
    only). payroll_cycle_id is the economic-cycle identity supplied by
    FEAT-PROD-004 and is not a foreign key (INV-ARC-021 §V.7).
    """
    __tablename__ = "interpretation_cycle_record"

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    class_id = db.Column(db.String(36), db.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False, index=True)
    payroll_cycle_id = db.Column(db.String(36), nullable=False, index=True)
    cycle_started_at = db.Column(db.DateTime(timezone=True), nullable=False)
    cycle_completed_at = db.Column(db.DateTime(timezone=True), nullable=False)
    computed_at = db.Column(db.DateTime(timezone=True), default=_resolver_now, nullable=False)
    reference_configuration = db.Column(JSONB(none_as_null=True), nullable=False)
    observations_json = db.Column(JSONB(none_as_null=True), nullable=False)

    __table_args__ = (
        db.UniqueConstraint('class_id', 'payroll_cycle_id', name='uq_interpretation_cycle_record_class_cycle'),
    )

    def __repr__(self):
        return f'<InterpretationCycleRecord class={self.class_id} cycle={self.payroll_cycle_id}>'


class TeacherSignupAttempt(db.Model):
    """Temporary encrypted initial provisioning, owned by FEAT-IDEN-101."""
    __tablename__ = 'teacher_signup_attempts'
    nonce_hash = db.Column(db.String(64), primary_key=True)
    payload_encrypted = db.Column(db.Text, nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False, index=True)
