"""Exercise production HTTP and JavaScript with Chromium's WebAuthn authenticator."""
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app import db
from app.models import PasskeyCredential, User, UserRole
from app.utils.encryption import decrypt_totp
from tests.helpers.browser import launch_chromium
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.passkey import make_passkey_missing, totp_code
from tests.helpers.canonical_session import signed_in_user_id

playwright_api = pytest.importorskip("playwright.sync_api")
ORIGIN = "https://cth.test"
SCRIPT = Path(__file__).resolve().parents[3] / "static" / "js" / "passkey.js"


@pytest.fixture
def browser_page(client):
    with playwright_api.sync_playwright() as playwright:
        try:
            chromium = launch_chromium(playwright)
        except playwright_api.Error as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        with chromium:
            page = chromium.new_page()

            def dispatch(route):
                request = route.request
                path = urlsplit(request.url).path
                if path == "/rehearsal":
                    route.fulfill(content_type="text/html", body="<title>Passkey rehearsal</title>")
                    return
                if path == "/passkey.js":
                    route.fulfill(content_type="application/javascript", body=SCRIPT.read_text())
                    return
                response = client.open(path, method=request.method, data=request.post_data,
                                       content_type=request.headers.get("content-type"))
                route.fulfill(status=response.status_code, content_type=response.content_type,
                              body=response.get_data())

            page.route(ORIGIN + "/**", dispatch)
            page.goto(ORIGIN + "/rehearsal")
            page.add_script_tag(url=ORIGIN + "/passkey.js")
            cdp = page.context.new_cdp_session(page)
            cdp.send("WebAuthn.enable")
            cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
                "protocol": "ctap2", "transport": "internal", "hasResidentKey": True,
                "hasUserVerification": True, "automaticPresenceSimulation": True, "isUserVerified": True,
            }})
            yield page


@pytest.mark.parametrize("role", ["teacher", "sysadmin"])
def test_local_passkey_enrollment_sign_in_and_totp_replacement(client, app, browser_page, role):
    if role == "teacher":
        classroom = initialize_as_teacher("chemistry_p1", client, app)
        user = classroom.teacher_user
        username = "teacher.alice"
        make_passkey_missing(user.id)
        prefix = "/admin"
    else:
        username = "replacement-operator"
        result = app.test_cli_runner().invoke(args=["create-sysadmin", "--username", username])
        assert result.exit_code == 0
        user = User.query.filter_by(user_role=UserRole.SYSADMIN).one()
        response = client.post("/sysadmin/login", data={
            "username": username, "totp_code": totp_code(decrypt_totp(user.totp_secret_encrypted)),
        })
        assert response.status_code == 302
        prefix = "/sysadmin"
    user_id = user.id
    code = totp_code(decrypt_totp(user.totp_secret_encrypted))

    enrolled = browser_page.evaluate(
        """([prefix, code]) => registerPasskey({
            startUrl: prefix + '/passkey/register/start',
            finishUrl: prefix + '/passkey/register/finish',
            cancelUrl: prefix + '/passkey/cancel',
        }, 'Test device', code)""",
        [prefix, code],
    )
    assert enrolled["success"]
    assert PasskeyCredential.query.filter_by(user_id=user_id).count() == 1

    known = client.post(prefix + "/passkey/auth/start", json={"username": username}).json
    unknown = client.post(prefix + "/passkey/auth/start", json={"username": "unregistered.account"}).json
    assert known.keys() == unknown.keys() == {"binding", "publicKey"}
    assert {k: v for k, v in known["publicKey"].items() if k != "challenge"} == {
        k: v for k, v in unknown["publicKey"].items() if k != "challenge"
    }

    result = browser_page.evaluate(
        """async (prefix) => {
            const {publicKey, binding} = await postPasskeyJson(prefix + '/passkey/auth/start',
                {username: 'unregistered.account'});
            const credential = await browserPasskey(publicKey);
            try {
                await postPasskeyJson(prefix + '/passkey/auth/finish', {credential, binding});
            } catch (error) {
                return [error.status, error.message];
            }
        }""",
        prefix,
    )
    assert result == [401, "Authentication failed"]

    signed_in = browser_page.evaluate(
        "([username, prefix]) => signinWithPasskey(username, prefix + '/passkey/auth/start', prefix + '/passkey/auth/finish')",
        [username, prefix],
    )
    assert signed_in["success"]
    assert signed_in["redirect"] == ("/admin/" if role == "teacher" else "/sysadmin/dashboard")
    with client.session_transaction() as signed_session:
        assert signed_in_user_id(signed_session) == user_id
    db.session.expire_all()
    assert PasskeyCredential.query.filter_by(user_id=user_id).one().sign_count > 0

    staged = browser_page.evaluate(
        """async (prefix) => {
            const {publicKey, binding} = await postPasskeyJson(prefix + '/totp/replace/challenge', {});
            const credential = await browserPasskey(publicKey);
            return postPasskeyJson(prefix + '/totp/replace/start', {credential, binding});
        }""",
        prefix,
    )
    new_code = totp_code(staged["secret"])
    confirmed = client.post(prefix + "/totp/replace/confirm", json={"code": new_code, "binding": staged["binding"]})
    assert confirmed.status_code == 200
    assert confirmed.json["success"]
    assert PasskeyCredential.query.filter_by(user_id=user_id).count() == 1
