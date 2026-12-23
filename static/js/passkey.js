async function postPasskeyJson(url, body) {
    let response;
    try {
        response = await fetch(url, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getCsrfToken()
            },
            body: JSON.stringify(body || {})
        });
    } catch (e) {
        const error = new Error('The connection was lost. Reload the page to see where the change stands.');
        error.code = 'transport';
        throw error;
    }
    return readPasskeyResponse(response);
}

async function readPasskeyResponse(response) {
    let data = null;
    // A redirected or non-JSON answer (an expired sign-in lands on an HTML login page) is not
    // a result this page can act on: report it as unreadable, never as success.
    if (!response.redirected) {
        try { data = await response.json(); } catch (e) { data = null; }
    }
    if (data === null || typeof data !== 'object') {
        const error = new Error('The response could not be read. Reload the page to see where the change stands.');
        error.code = 'unreadable';
        throw error;
    }
    if (!response.ok) {
        // Prefer the human message (a session-ended answer carries a code in `error`).
        const error = new Error(data.message || data.error || 'The request failed.');
        error.status = response.status;
        error.code = data.code || (response.status === 401 ? 'authentication_required' : undefined);
        throw error;
    }
    return data;
}

const KEEP_PENDING_CODES = new Set(['unreadable', 'transport']);

async function browserPasskey(publicKey, registration = false) {
    if (!window.isSecureContext || !window.PublicKeyCredential || !navigator.credentials) {
        throw new Error('Passkeys are unavailable in this browser. Use your authenticator code to sign in.');
    }
    const parse = registration ? PublicKeyCredential.parseCreationOptionsFromJSON : PublicKeyCredential.parseRequestOptionsFromJSON;
    if (!parse || !PublicKeyCredential.prototype.toJSON) {
        throw new Error(registration
            ? 'Update your browser or switch browsers to register a passkey.'
            : 'Update your browser or switch browsers to use your passkey. You can use your authenticator code to sign in.');
    }
    try {
        const options = { publicKey: parse.call(PublicKeyCredential, publicKey) };
        const credential = registration ? await navigator.credentials.create(options) : await navigator.credentials.get(options);
        return credential.toJSON();
    } catch (error) {
        if (registration && error.name === 'InvalidStateError') {
            throw new Error('This authenticator already has a passkey for your account. Choose a different authenticator.');
        }
        throw new Error('The passkey ceremony could not be completed. Try again or use your authenticator code to sign in.');
    }
}

async function registerPasskey(config, authenticatorName, totpCode) {
    const { publicKey, binding } = await postPasskeyJson(config.startUrl, { totp_code: totpCode });
    let credential;
    try {
        credential = await browserPasskey(publicKey, true);
    } catch (error) {
        try {
            await postPasskeyJson(config.cancelUrl, { binding });
        } catch {
            error.pendingOperation = true;
        }
        throw error;
    }
    try {
        return await postPasskeyJson(config.finishUrl, { credential, binding, authenticatorName });
    } catch (error) {
        error.pendingOperation = true;
        throw error;
    }
}

async function signinWithPasskey(username, startUrl, finishUrl) {
    const { publicKey, binding } = await postPasskeyJson(startUrl, { username });
    const credential = await browserPasskey(publicKey);
    return postPasskeyJson(finishUrl, { credential, binding });
}

/**
 * Get CSRF token from meta tag
 */
function getCsrfToken() {
    const token = document.querySelector('meta[name="csrf-token"]');
    return token ? token.getAttribute('content') : '';
}

/**
 * Ask for a fresh authenticator code in a dialog. Resolves with the 6-digit code, or null if the
 * person cancels. Anything that is not exactly six digits is refused here, before any request.
 */
async function promptTotpCode() {
    const answer = await window.AppCore.prompt(
        'Enter the current 6-digit code from your authenticator app.',
        {
            title: 'Authenticator code', label: 'Authenticator code', confirmLabel: 'Continue',
            inputmode: 'numeric', autocomplete: 'one-time-code', requiredMessage: 'Enter the 6-digit code.',
            // A malformed code keeps the dialog open with the field marked invalid.
            pattern: /^[0-9]{6}$/,
            patternMessage: 'That was not a 6-digit code. Check your authenticator app and try again.',
        }
    );
    if (answer === null || answer === undefined || answer === false) { return null; }
    const code = String(answer).trim();
    // The dialog enforces the pattern; this keeps the guarantee local if a caller's dialog does not.
    return /^[0-9]{6}$/.test(code) ? code : null;
}

/**
 * Passkey settings page: register, delete and cancel.
 * Register and delete need a fresh authenticator code, asked for in a dialog once the person
 * has committed to the action. A completed change ends the sign-in; the server answers
 * with the sign-in page to go to.
 */
function setupPasskeyManager(config) {
    const feedback = document.getElementById(config.feedbackId);

    function show(level, title, message) {
        if (!feedback || !window.AppCore) { return; }
        feedback.replaceChildren(window.AppCore.buildAlertCard({
            level: level, title: title, icon: level === 'danger' ? 'error' : 'info', body: message, headingTag: 'h2',
        }));
        feedback.className = 'mb-4';
        feedback.focus();
    }

    function finished(data) {
        // Only a server answer that names the sign-in page is a completed change.
        if (data && data.redirect) { window.location.href = data.redirect; return; }
        window.location.reload();
    }

    function failed(title, error, button, restoreHTML) {
        if (error instanceof TypeError && !error.code) { error.code = 'transport'; error.message = 'The connection was lost. Reload the page to see where the change stands.'; }
        const pending = KEEP_PENDING_CODES.has(error.code) || error.pendingOperation === true;
        if (error.status === 401 || error.code === 'authentication_required') {
            show('danger', 'Sign in again', error.message);
            if (config.loginUrl) { window.setTimeout(() => { window.location.href = config.loginUrl; }, 4000); }
            return;
        }
        show('danger', title, error.message);
        if (pending) {
            window.setTimeout(() => window.location.reload(), 4000);
            return;
        }
        if (button) { button.disabled = false; button.innerHTML = restoreHTML; }
    }

    async function enroll(button) {
        const authenticatorName = await window.AppCore.prompt(
            'Give this passkey a name you will recognize, such as "YubiKey" or "Touch ID".',
            { title: 'Name this passkey', label: 'Passkey name', confirmLabel: 'Continue', requiredMessage: 'Enter a name.' }
        );
        if (!authenticatorName) { return; }
        const code = await promptTotpCode();
        if (!code) { return; }
        const originalHTML = button.innerHTML;
        try {
            button.disabled = true;
            button.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>Registering...';
            finished(await registerPasskey(config, authenticatorName, code));
        } catch (error) {
            failed('Could not register passkey', error, button, originalHTML);
        }
    }

    const registerButton = document.getElementById(config.registerButtonId);
    if (registerButton) {
        registerButton.addEventListener('click', () => enroll(registerButton));
    }

    document.querySelectorAll('.delete-passkey-btn').forEach(button => {
        button.addEventListener('click', async () => {
            const name = button.dataset.credentialName;
            if (!(await window.AppCore.confirm(`Delete "${name}"?`, { title: 'Delete passkey', confirmLabel: 'Delete', danger: true }))) {
                return;
            }
            const code = await promptTotpCode();
            if (!code) { return; }
            const originalHTML = button.innerHTML;
            try {
                button.disabled = true;
                button.innerHTML = '<span class="spinner-border spinner-border-sm"></span>';
                const response = await fetch(config.deleteUrl.replace('/0/', `/${button.dataset.credentialId}/`), {
                    method: 'DELETE',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': getCsrfToken()
                    },
                    body: JSON.stringify({ totp_code: code })
                });
                finished(await readPasskeyResponse(response));
            } catch (error) {
                failed('Could not delete passkey', error, button, originalHTML);
            }
        });
    });

    const cancel = document.getElementById(config.cancelButtonId);
    if (cancel) {
        cancel.addEventListener('click', async () => {
            const originalHTML = cancel.innerHTML;
            cancel.disabled = true;
            try {
                await postPasskeyJson(config.cancelUrl, { binding: cancel.dataset.binding });
                window.location.reload();
            } catch (error) {
                failed('Could not cancel the change', error, cancel, originalHTML);
            }
        });
    }
}

/**
 * Authenticator replacement (FEAT-IDEN-106) on the passkey settings pages.
 * A dedicated passkey assertion authorizes staging a new seed. The user then
 * confirms the replacement with a code from the new authenticator.
 * The old authenticator keeps working until confirm succeeds, which ends the sign-in.
 */
function setupTotpReplacement(config) {
    const byId = (id) => (id ? document.getElementById(id) : null);
    const feedback = byId(config.feedbackId);

    function show(title, message) {
        if (!feedback || !window.AppCore) { return; }
        feedback.replaceChildren(window.AppCore.buildAlertCard({ level: 'danger', title: title, icon: 'error', body: message }));
        feedback.className = 'mb-4';
        feedback.focus();
    }

    function failed(title, error) {
        if (error.status === 401 || error.code === 'authentication_required' || error.code === 'session_not_current') {
            show('Sign in again', error.message);
            if (config.loginUrl) { window.setTimeout(() => { window.location.href = config.loginUrl; }, 4000); }
            return;
        }
        show(title, error.message);
    }

    const replaceButton = byId(config.replaceButtonId);
    if (replaceButton) {
        replaceButton.addEventListener('click', async () => {
            const originalHTML = replaceButton.innerHTML;
            try {
                replaceButton.disabled = true;
                const { publicKey, binding } = await postPasskeyJson(config.challengeUrl, {});
                const credential = await browserPasskey(publicKey);
                const staged = await postPasskeyJson(config.startUrl, { credential, binding });
                byId(config.qrId).src = staged.qr;
                byId(config.secretId).textContent = staged.secret;
                const abandon = byId(config.abandonButtonId);
                if (abandon && staged.binding) { abandon.dataset.binding = staged.binding; }
                byId(config.setupId).hidden = false;
                const codeInput = byId(config.codeInputId);
                if (codeInput) { codeInput.focus(); }
            } catch (error) {
                replaceButton.disabled = false;
                replaceButton.innerHTML = originalHTML;
                // No cleanup request: an unbound cancel could cancel a newer attempt's replacement. An unconsumed
                // operation is reused by the next attempt of this session (with a new challenge); a failure while staging is
                // cancelled server-side, and an operation staged before a lost response ends by Cancel or expiry.
                failed('Could not start the replacement', error);
            }
        });
    }

    const confirmButton = byId(config.confirmButtonId);
    if (confirmButton) {
        confirmButton.addEventListener('click', async () => {
            const input = byId(config.codeInputId);
            const code = (input && input.value || '').trim();
            if (!/^[0-9]{6}$/.test(code)) {
                show('Authenticator code needed', 'Enter the 6-digit code from the new authenticator, then try again.');
                return;
            }
            try {
                confirmButton.disabled = true;
                const binding = byId(config.abandonButtonId).dataset.binding;
                const data = await postPasskeyJson(config.confirmUrl, { code, binding });
                if (data && data.redirect) { window.location.href = data.redirect; } else { window.location.reload(); }
            } catch (error) {
                confirmButton.disabled = false;
                failed('Could not replace the authenticator', error);
            }
        });
    }

    [config.cancelButtonId, config.abandonButtonId].forEach((id) => {
        const button = byId(id);
        if (!button) { return; }
        button.addEventListener('click', async () => {
            try {
                button.disabled = true;
                const body = button.dataset.binding ? { binding: button.dataset.binding } : {};
                await postPasskeyJson(config.cancelUrl, body);
                window.location.reload();
            } catch (error) {
                button.disabled = false;
                failed('Could not cancel the replacement', error);
            }
        });
    });
}

/**
 * Setup passkey signin button
 */
function setupPasskeySignin(config) {
    const button = document.getElementById(config.buttonId);
    const usernameField = document.getElementById(config.usernameFieldId);

    if (!button || !usernameField) return;

    button.addEventListener('click', async function() {
        const username = usernameField.value.trim();

        if (!username) {
            window.AppCore?.toast('Please enter your username.', 'error');
            return;
        }

        const originalHTML = this.innerHTML;

        try {
            this.disabled = true;
            this.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>Authenticating...';

            const result = await signinWithPasskey(username, config.startUrl, config.finishUrl);

            if (result.success && result.redirect) {
                window.location.href = result.redirect;
            }

        } catch (error) {
            window.AppCore?.toast('Error: ' + error.message, 'error');
            this.disabled = false;
            this.innerHTML = originalHTML;
        }
    });
}
