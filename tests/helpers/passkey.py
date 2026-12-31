"""Local passkey fixtures for the canonical test initializer and ceremony tests."""

import json
import secrets
import uuid
from hashlib import sha256

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from app.services.passkey_service import encode_id


class TestAuthenticator:
    """A disposable ES256 credential that emits real WebAuthn test assertions."""

    __test__ = False

    def __init__(self, user_id):
        self.handle = uuid.UUID(user_id).bytes
        self.raw_id = secrets.token_bytes(32)
        self.id = encode_id(self.raw_id)
        self._private = ec.generate_private_key(ec.SECP256R1())
        point = self._private.public_key().public_numbers()
        self.public_key = cbor2.dumps({
            1: 2, 3: -7, -1: 1, -2: point.x.to_bytes(32, "big"), -3: point.y.to_bytes(32, "big"),
        })

    def _client_data(self, options, ceremony_type, **fields):
        from flask import current_app

        data = json.dumps({
            "type": ceremony_type, "challenge": options["challenge"],
            "origin": current_app.config["PASSKEY_EXPECTED_ORIGIN"], **fields,
        }).encode()
        return data, encode_id(data)

    def _response(self, **fields):
        return {"id": self.id, "rawId": self.id, "type": "public-key", "response": fields}

    def registration(self, options, **fields):
        _, client_data = self._client_data(options, "webauthn.create", **fields)
        rp_hash = sha256(options["rp"]["id"].encode()).digest()
        data = rp_hash + b"\x45" + bytes(4) + bytes(16) + len(self.raw_id).to_bytes(2, "big")
        data += self.raw_id + self.public_key
        object_bytes = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": data})
        return self._response(clientDataJSON=client_data, attestationObject=encode_id(object_bytes))

    def assertion(self, options, *, count=1, flags=0x05, handle=None, **fields):
        raw, client_data = self._client_data(options, "webauthn.get", **fields)
        data = sha256(options["rpId"].encode()).digest() + bytes([flags]) + count.to_bytes(4, "big")
        signature = self._private.sign(data + sha256(raw).digest(), ec.ECDSA(hashes.SHA256()))
        return self._response(
            clientDataJSON=client_data, authenticatorData=encode_id(data),
            signature=encode_id(signature), userHandle=encode_id(self.handle if handle is None else handle),
        )


def record_passkey(user_id, *, name="Key", sign_count=0):
    """Persist an activated local binding and return its disposable authenticator."""
    from app import db
    from app.feats.base import FEATContext
    from app.models import PasskeyCredential

    authenticator = TestAuthenticator(user_id)
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"test:passkey:{uuid.uuid4().hex}"):
        db.session.add(PasskeyCredential(
            user_id=user_id, credential_id=authenticator.id, public_key_cose=authenticator.public_key,
            sign_count=sign_count, authenticator_name=name,
        ))
    return authenticator


def start_registration(client, *, prefix="/admin", code=None):
    return client.post(f"{prefix}/passkey/register/start", json={"totp_code": totp_code() if code is None else code})


def finish_registration(client, authenticator, started, *, prefix="/admin", name="Key"):
    options = started.get_json()
    return client.post(f"{prefix}/passkey/register/finish", json={
        "credential": authenticator.registration(options["publicKey"]), "binding": options["binding"],
        "authenticatorName": name,
    })


def start_sign_in(client, username, *, prefix="/admin"):
    return client.post(f"{prefix}/passkey/auth/start", json={"username": username})


def finish_sign_in(client, authenticator, started, *, prefix="/admin", count=1):
    options = started.get_json()
    return client.post(f"{prefix}/passkey/auth/finish", json={
        "credential": authenticator.assertion(options["publicKey"], count=count), "binding": options["binding"],
    })


HELD_SEED = "KRSXG5CTMVRXEZLUKN2XAZLSMRSXGZLT"


#: The seed in the authenticator app the test is holding: the canonical teacher's signup seed once
#: one has signed up or signed in, ``HELD_SEED`` after ``give_totp_seed``.
_AUTHENTICATOR = {"seed": HELD_SEED}


#: user id -> the key in that principal's authenticator, for the life of the pytest process.
_ENROLLED: dict = {}


def remember_seed(user_id, seed):
    """Record the key in ``user_id``'s authenticator. One per principal.

    Canonical teachers' keys are read from the enrollment page and carried in the preset record,
    never read back from the database. A test that changes a teacher's key by any other means than
    give_totp_seed() must call this before the teacher signs in again.
    """
    _ENROLLED[user_id] = seed


def enrolled_seed(user_id):
    """The key in ``user_id``'s authenticator; KeyError if none was ever enrolled."""
    return _ENROLLED[user_id]


def hold_seed(seed):
    """Put ``seed`` in the test's authenticator app, so ``totp_code()`` reads from it."""
    _AUTHENTICATOR["seed"] = seed


def held_seed():
    """The seed in the test's authenticator app."""
    return _AUTHENTICATOR["seed"]


def totp_code(seed=None):
    """The current code for ``seed`` (default: the held seed) at the resolver's instant, never the wall clock."""
    import pyotp
    from tests.helpers import temporal
    return pyotp.TOTP(seed or _AUTHENTICATOR["seed"]).at(temporal.now())


def give_totp_seed(user_id, seed=HELD_SEED):
    from app import db
    from app.feats.base import FEATContext
    from app.models import User
    from app.utils.encryption import encrypt_totp
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"test:seed:{uuid.uuid4().hex}"):
        db.session.get(User, user_id).totp_secret_encrypted = encrypt_totp(seed)
    remember_seed(user_id, seed)
    hold_seed(seed)


# ---- credential compliance (DOM-IDEN-003 §VII.A; SPEC-TEST-001 / SPEC-TEST-002) --------------

#: A 80-bit seed (the length ``pyotp.random_base32()`` yields by default), below the 112-bit floor.
SHORT_SEED = "JBSWY3DPEHPK3PXP"


def ensure_credential_compliance(user_id):
    """Make ``user_id`` pass the credential compliance gate without disturbing what it already holds.

    A principal with no authenticator seed gets the 160-bit ``HELD_SEED``; one with no passkey gets an
    activated binding. A seed or passkey the test already set up is left alone, so a deliberately short
    seed stays short. Canonical classroom and sysadmin provisioning call this, which is why a canonical
    teacher or sysadmin reaches the dashboard.
    """
    from app import db
    from app.models import User
    from app.services.credential_lifecycle import has_activated_passkey

    user = db.session.get(User, user_id)
    if user.totp_secret_encrypted is None:
        give_totp_seed(user_id)
    elif user_id in _ENROLLED:
        hold_seed(_ENROLLED[user_id])
    else:  # a principal the test built some other way: only the database has its key
        from app.utils.encryption import decrypt_totp
        hold_seed(decrypt_totp(user.totp_secret_encrypted))
    if not has_activated_passkey(user):
        record_passkey(user_id, name="Fixture key")


def make_passkey_missing(user_id):
    """The PASSKEY_MISSING scenario: the principal keeps its seed and loses every passkey."""
    from app import db
    from app.feats.base import FEATContext
    from app.models import PasskeyCredential
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"test:no-passkey:{uuid.uuid4().hex}"):
        PasskeyCredential.query.filter_by(user_id=user_id).delete()


def make_totp_noncompliant(user_id, seed=SHORT_SEED):
    """The TOTP_NONCOMPLIANT scenario: an activated passkey and an authenticator seed under the floor."""
    ensure_credential_compliance(user_id)
    give_totp_seed(user_id, seed)
