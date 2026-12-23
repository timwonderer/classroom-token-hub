"""TOTP seed length, credential compliance and TOTP-replacement operations.

SPEC-SEC-001 §V.1 item 7: a stored seed below 112 bits is noncompliant and every
new seed is 160 bits from one generator. SPEC-IDEN-002 / FEAT-IDEN-106: a TOTP is
replaced only through an operation proven by a fresh passkey assertion, and the
old secret survives everything short of a verified activation.

CTH has minted 160-bit seeds since it first pinned pyotp 2.9.0, so no enrolled seed
is expected to be short. The 16-character seed ``SHORT_SEED`` below is a synthetic
fixture for the noncompliant branch only. The tests classify it by length and
exercise CTH's own compliance contract independently of PyOTP's behavior. Every
test that needs a working authenticator holds a 160-bit seed.
"""

from __future__ import annotations

import ast
import base64
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pyotp
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from app import db
from app.feats.base import FEATContext
from app.models import User
from app.services import credential_lifecycle as lifecycle
from app.services.credential_lifecycle import (
    CredentialCompliance,
    CredentialOperationRefused,
    TotpCode,
    credential_compliance,
    decoded_secret_bits,
    mint_totp_secret,
)
from app.services.passkey_service import PasskeyError
from app.utils.encryption import decrypt_totp, encrypt_totp
from tests.dom.identity.test_teacher_recovery_completion import (  # noqa: F401
    finish as recovery_finish, recovery, setup as recovery_setup,
)
from tests.helpers import temporal
from tests.helpers.canonical_classroom import _teacher_key_for
from tests.helpers.canonical_identities import TEACHERS
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher
from tests.helpers.passkey import make_passkey_missing, record_passkey

# Sixteen base32 characters: 80 bits. Synthetic and below the SPEC-SEC-001 §V.1
# item 7 floor; it is used only for noncompliant credential state.
SHORT_SEED = "JBSWY3DPEHPK3PXP"
SEED_20 = "JBSWY3DPEHPK3PXPJBSQ"
SEED_32 = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
# The seed a signed-in teacher holds in these tests: 160 bits, distinct from SEED_32.
HELD_SEED = "KRSXG5CTMVRXEZLUKN2XAZLSMRSXGZLT"

REPO = Path(__file__).resolve().parents[3]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _code(secret, instant=None):
    """The code for ``secret`` at the resolver's instant (never the wall clock)."""
    return pyotp.TOTP(secret).at(instant or temporal.now())


def _accepted(secret, instant=None):
    """Every code the verifier accepts at ``instant``: previous, current and next step."""
    instant = instant or temporal.now()
    return {pyotp.TOTP(secret).at(instant, counter_offset=k) for k in (-1, 0, 1)}


def _wrong_code(*secrets):
    """A six-digit code outside all three accepted steps of every given seed."""
    taken = set().union(*(_accepted(secret) for secret in secrets))
    return next(f"{n:06d}" for n in range(1000000) if f"{n:06d}" not in taken)


# A fixed instant at which the legacy and candidate seeds below share no accepted code.
FIXED_INSTANT = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)


def _set_seed(user_id, secret):
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"test:seed:{uuid.uuid4().hex}"):
        db.session.get(User, user_id).totp_secret_encrypted = encrypt_totp(secret)


def _add_passkey(user_id, credential_id):
    record_passkey(user_id, name=credential_id)


def _user(user_id):
    return db.session.query(User).filter_by(id=user_id).populate_existing().one()


# ---------------------------------------------------------------------------
# compliance is derived from live state, independently of PyOTP
# ---------------------------------------------------------------------------

def test_a_160_bit_seed_signs_in(client, app):
    classroom = initialize("chemistry_p1", app)
    user_id = classroom.teacher_user.id
    _set_seed(user_id, HELD_SEED)
    assert len(HELD_SEED) == 32
    username = TEACHERS[_teacher_key_for(classroom)]["username"]

    response = client.post(
        "/admin/login", data={"username": username, "totp_code": _code(HELD_SEED)},
    )

    assert response.status_code == 302
    with client.session_transaction() as sess:
        assert sess["user_id"] == user_id


@pytest.mark.parametrize("byte_count, expected", [
    (13, CredentialCompliance.TOTP_NONCOMPLIANT),
    (14, CredentialCompliance.COMPLIANT),
    (20, CredentialCompliance.COMPLIANT),
])
def test_SPEC_SEC_001__stored_seed_compliance_uses_the_112_bit_floor(app, byte_count, expected):
    """Test CTH's classification on either side of the normative floor, not PyOTP's constructor."""
    classroom = initialize("chemistry_p1", app)
    user_id = classroom.teacher_user.id
    make_passkey_missing(user_id)
    _add_passkey(user_id, "cred-seed-floor")
    seed = base64.b32encode(bytes(range(byte_count))).decode("ascii").rstrip("=")
    assert len(base64.b32decode(seed + "=" * (-len(seed) % 8))) == byte_count
    _set_seed(user_id, seed)
    assert credential_compliance(_user(user_id)) is expected


def test_short_seed_is_reported_noncompliant(client, app):
    classroom = initialize("chemistry_p1", app)
    user_id = classroom.teacher_user.id
    make_passkey_missing(user_id)  # the fixture's compliance passkey: this test adds its own
    _set_seed(user_id, SHORT_SEED)

    assert decoded_secret_bits(_user(user_id)) == 80
    # Order proof: the passkey is reported before the seed.
    assert credential_compliance(_user(user_id)) is CredentialCompliance.PASSKEY_MISSING
    _add_passkey(user_id, "cred-1")
    assert credential_compliance(_user(user_id)) is CredentialCompliance.TOTP_NONCOMPLIANT
    _set_seed(user_id, mint_totp_secret())
    assert credential_compliance(_user(user_id)) is CredentialCompliance.COMPLIANT


def test_a_compliant_seed_without_a_passkey_is_passkey_missing(client, app):
    classroom = initialize("chemistry_p1", app)
    user_id = classroom.teacher_user.id
    make_passkey_missing(user_id)
    _set_seed(user_id, mint_totp_secret())

    assert credential_compliance(_user(user_id)) is CredentialCompliance.PASSKEY_MISSING


def test_compliance_is_not_stored(client, app):
    """No completion flag: the only inputs are the passkey table and the seed."""
    columns = {c.name for c in User.__table__.columns}
    assert not {c for c in columns if "compliance" in c or "compliant" in c}


@pytest.mark.parametrize("seed, bits", [(SHORT_SEED, 80), (SEED_20, 100), (SEED_32, 160)])
def test_decoded_secret_bits_by_seed_length(seed, bits):
    """Mutation proof: the measure tracks length, so a floor change cannot hide."""
    assert decoded_secret_bits(SimpleNamespace(totp_secret_encrypted=encrypt_totp(seed))) == bits


@pytest.mark.parametrize("stored", [None, "", "not-an-encrypted-seed"])
def test_decoded_secret_bits_fails_closed_on_missing_or_unreadable_seed(stored):
    assert decoded_secret_bits(SimpleNamespace(totp_secret_encrypted=stored)) == 0


def test_decoded_secret_bits_rejects_a_non_base32_seed():
    assert decoded_secret_bits(SimpleNamespace(totp_secret_encrypted=encrypt_totp("!!!!!!!!!!!!!!!!"))) == 0


def test_the_floor_sits_between_the_short_and_generated_lengths():
    assert lifecycle.TOTP_MIN_SEED_BITS == 112
    assert lifecycle.TOTP_GENERATED_SEED_BITS == 160
    assert 80 < lifecycle.TOTP_MIN_SEED_BITS <= lifecycle.TOTP_GENERATED_SEED_BITS


# ---------------------------------------------------------------------------
# fresh seeds are 160 bits, from one generator
# ---------------------------------------------------------------------------

def _is_160_bit_base32(secret):
    return len(secret) == 32 and len(base64.b32decode(secret)) * 8 == 160


def test_mint_asks_for_its_length_rather_than_trusting_the_library_default(monkeypatch):
    """Mutation proof: a library whose default length is 80 bits must still yield 160.

    pyotp's default has changed between releases (16 characters before 2.4.0, 32
    since), so the generator states the length itself.
    """
    monkeypatch.setattr(lifecycle.pyotp, "random_base32", lambda length=16, chars=None: "A" * length)

    assert len(mint_totp_secret()) == 32


def test_fresh_seed_is_160_bits(app, recovery):  # noqa: F811
    from app.feats.teacher_signup_feat import prepare_totp, stage_signup
    from app.services.identity_service import create_system_principal

    assert _is_160_bit_base32(mint_totp_secret())

    metadata = dict(class_display_name="Physics", section="A", class_timezone="America/Los_Angeles",
                    teacher_first_name="First", teacher_last_name="Last")
    nonce = stage_signup(previous_nonce=None, metadata=metadata, correlation_id="seed-test",
                         idempotency_key="seed-test:stage")
    signup_secret = prepare_totp(nonce=nonce, username="seed_signup", correlation_id="seed-test",
                                 idempotency_key="seed-test:prepare")
    assert _is_160_bit_base32(signup_secret)

    recovery_secret = recovery_setup(recovery)["secret"]
    assert _is_160_bit_base32(recovery_secret)

    with FEATContext("FEAT-IDEN-008", idempotency_key="seed-test:sysadmin"):
        sysadmin_secret = create_system_principal("seed_sysadmin")
    assert _is_160_bit_base32(sysadmin_secret)


def test_create_teacher_stores_the_seed_it_is_given_and_mints_none(app):
    """classroom_setup.create_teacher is not a mint site: it only stores."""
    from app.services.classroom_setup import create_teacher

    with FEATContext("FEAT-TEST-SETUP", idempotency_key="seed-test:create-teacher"):
        stored = create_teacher("seed_teacher_given", totp_secret=SHORT_SEED)
        absent = create_teacher("seed_teacher_none")
    assert decrypt_totp(stored.totp_secret_encrypted) == SHORT_SEED
    assert absent.totp_secret_encrypted is None


def unmanaged_seed_generation(source: str, exempt_function: str | None = None) -> list[int]:
    """Lines that name pyotp's ``random_base32`` in any way (call, alias or import).

    ``exempt_function`` excuses exactly one such reference, inside that function; a
    second one there, or any elsewhere in the file, is reported.
    """
    tree = ast.parse(source)
    exempt_nodes = set()
    for node in ast.walk(tree):
        if exempt_function and isinstance(node, ast.FunctionDef) and node.name == exempt_function:
            inside = [n for n in ast.walk(node) if _names_generator(n)]
            exempt_nodes.update(id(n) for n in inside[:1])
    return sorted(n.lineno for n in ast.walk(tree) if _names_generator(n) and id(n) not in exempt_nodes)


def _names_generator(node) -> bool:
    return (
        (isinstance(node, ast.Attribute) and node.attr == "random_base32")
        or (isinstance(node, ast.Name) and node.id == "random_base32")
        or (isinstance(node, ast.ImportFrom) and any(a.name == "random_base32" for a in node.names))
    )


def test_only_the_single_generator_names_random_base32():
    offenders = {}
    for path in sorted((REPO / "app").rglob("*.py")):
        exempt = "mint_totp_secret" if path == REPO / "app" / "services" / "credential_lifecycle.py" else None
        found = unmanaged_seed_generation(path.read_text(encoding="utf-8"), exempt)
        if found:
            offenders[str(path.relative_to(REPO))] = found
    assert offenders == {}


@pytest.mark.parametrize("mutation", [
    "import pyotp\nsecret = pyotp.random_base32()\n",
    "import pyotp\nsecret = pyotp.random_base32(length=16)\n",
    "import pyotp as p\nsecret = p.random_base32(16)\n",
    "from pyotp import random_base32 as rb\nsecret = rb()\n",
    "import pyotp\ngenerate = pyotp.random_base32\n",
])
def test_seed_generation_guard_detects_near_misses(mutation):
    """Mutation proof (SOP-TEST-003 §IX.A): the detector reports the spellings a change would use."""
    assert unmanaged_seed_generation(mutation)


_MINT = "import pyotp\ndef mint_totp_secret():\n    return pyotp.random_base32(32)\n"


def test_the_exemption_covers_only_the_one_call_in_mint_totp_secret():
    assert unmanaged_seed_generation(_MINT, "mint_totp_secret") == []
    # A second generator in the same file, in another function or in the exempt one.
    other = _MINT + "def other():\n    return pyotp.random_base32(16)\n"
    assert unmanaged_seed_generation(other, "mint_totp_secret") == [5]
    twice = _MINT.replace("return pyotp.random_base32(32)", "pyotp.random_base32(16)\n    return pyotp.random_base32(32)")
    assert len(unmanaged_seed_generation(twice, "mint_totp_secret")) == 1


def test_seed_generation_guard_ignores_the_single_generator_call():
    assert unmanaged_seed_generation("from app.services.credential_lifecycle import mint_totp_secret\nx = mint_totp_secret()\n") == []
