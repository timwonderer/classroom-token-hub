"""Identity binds browser WebAuthn proofs to the configured ceremony."""

import pytest

from app.services import passkey_service as service
from tests.helpers.passkey import TestAuthenticator


@pytest.mark.parametrize("field,value", [
    ("origin", "https://other.example.test"), ("crossOrigin", True), ("topOrigin", "https://cth.test"),
])
def test_registration_rejects_foreign_client_context(app, field, value):
    authenticator = TestAuthenticator("60bcf0ce-e79c-4509-b565-e926d54bd906")
    challenge = bytes(32)
    options = service.registration_options(
        user_id="60bcf0ce-e79c-4509-b565-e926d54bd906", username="test", display_name="Test",
        challenge=challenge, excluded_ids=[],
    )
    verified = service.verify_registration(authenticator.registration(options),
                                           challenge_hash=service.challenge_digest(challenge))
    assert verified.credential_public_key == authenticator.public_key
    with pytest.raises(service.PasskeyError):
        service.verify_registration(authenticator.registration(options, **{field: value}),
                                    challenge_hash=service.challenge_digest(challenge))


def test_canonical_origin_config():
    assert service.parse_expected_origin("https://App.example.test:443") == (
        "https://app.example.test", "app.example.test",
    )
    with pytest.raises(service.PasskeyOriginConfigError):
        service.parse_expected_origin("https://app.example.test/path")
