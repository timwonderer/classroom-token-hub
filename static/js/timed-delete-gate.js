/**
 * Timed destruction gate.
 *
 * Resolves to a proof-of-intent payload, or to null if the teacher backs out.
 * The payload carries no deletion target: the server resolves what is being
 * destroyed from the canonical context, never from anything this dialog sends.
 */
function showTimedDeleteGate(options) {
    return new Promise((resolve) => {
        const feedbackEl = document.getElementById('delete-gate-feedback');
        const modalEl = document.getElementById('timedDeleteGateModal');
        if (!modalEl || !window.bootstrap) {
            if (feedbackEl) {
                feedbackEl.replaceChildren(window.AppCore.buildAlertCard({
                    level: 'danger',
                    title: 'Safety dialog unavailable',
                    icon: 'error',
                    body: 'The delete safety dialog is unavailable. Please refresh and try again.',
                    className: 'mb-3',
                }));
                feedbackEl.classList.remove('visually-hidden');
                feedbackEl.focus();
            }
            resolve(null);
            return;
        }

        const modal = bootstrap.Modal.getOrCreateInstance(modalEl);
        const titleEl = document.getElementById('timedDeleteGateModalLabel');
        const warningEl = document.getElementById('timed-delete-gate-warning');
        const bulletsEl = document.getElementById('timed-delete-gate-bullets');
        const countdownText = document.getElementById('timed-delete-countdown-text');
        const countdownBar = document.getElementById('timed-delete-countdown-bar');
        const phraseInput = document.getElementById('timed-delete-phrase');
        const totp = document.getElementById('timed-delete-totp');
        const needsCode = Boolean(options.destructionScope);
        document.getElementById('timed-delete-step-up').hidden = !needsCode;
        totp.disabled = true;
        totp.value = '';
        const phraseHint = document.getElementById('timed-delete-phrase-hint');
        const holdBtn = document.getElementById('timed-delete-hold-btn');
        const holdStatus = document.getElementById('timed-delete-hold-status');
        const holdTimerEl = document.getElementById('timed-delete-hold-timer');
        const cancelBtn = modalEl.querySelector('[data-bs-dismiss="modal"]');

        const expectedPhrase = String(options.expectedPhrase || '').toUpperCase();
        const title = options.title || 'Confirm Deletion';
        const warning = options.warning || 'You are about to permanently delete this record.';
        const countdownSeconds = 30;
        const holdMs = 10000;
        const holdSeconds = 10;
        // Owner wording, 2026-10-20. Spoken once on unlock; then silence until
        // COMPLETE, which is held on screen briefly so a screen reader can say
        // it before the dialog closes and the page moves on.
        const HOLD_INSTRUCTION = 'Hold the Space or Enter key for 10 seconds. You will hear "complete" when the timer is done.';
        const COMPLETE_ANNOUNCE_MS = 1000;

        let remaining = countdownSeconds;
        let countdownComplete = false;
        let resolved = false;
        let countdownTimer = null;
        let holdTimer = null;
        let holdTicker = null;
        let holdStartAt = null;
        let isHolding = false;
        let phraseUnlocked = false;
        let holdAvailable = false;

        titleEl.textContent = title;
        warningEl.textContent = warning;
        bulletsEl.replaceChildren(...(options.bullets || []).map(text => {
            const li = document.createElement('li');
            li.className = 'fw-bold text-danger mb-2';
            li.textContent = text;
            return li;
        }));
        phraseInput.value = '';
        phraseInput.disabled = true;
        phraseHint.textContent = `Required phrase: ${expectedPhrase}`;
        // The button's name never changes: it holds focus during the hold, and
        // renaming it every 100ms made VoiceOver restart it each time
        // ("hhhhho", 2026-10-20). The ticking countdown is a separate,
        // aria-hidden element; the live status speaks only on events.
        holdBtn.textContent = 'Hold to Confirm — click and hold, or hold Space or Enter';
        const lockedMessage = needsCode
            ? 'Hold button unlocks after the countdown, exact phrase and six-digit code.'
            : 'Hold button unlocks after countdown + exact phrase match.';
        holdStatus.textContent = lockedMessage;
        holdTimerEl.textContent = '';
        setHoldAvailable(false);

        const cleanup = () => {
            if (countdownTimer) clearInterval(countdownTimer);
            if (holdTimer) clearTimeout(holdTimer);
            if (holdTicker) clearInterval(holdTicker);
            totp.removeEventListener('input', onPhraseInput);
            totp.value = '';
            phraseInput.removeEventListener('input', onPhraseInput);
            phraseInput.removeEventListener('paste', preventPasteLikeInput);
            phraseInput.removeEventListener('drop', preventPasteLikeInput);
            phraseInput.removeEventListener('beforeinput', onBeforePhraseInput);
            phraseInput.removeEventListener('keydown', onPhraseKeydown);
            holdBtn.removeEventListener('pointerdown', startHold);
            holdBtn.removeEventListener('pointerup', cancelHold);
            holdBtn.removeEventListener('pointerleave', cancelHold);
            holdBtn.removeEventListener('pointercancel', cancelHold);
            holdBtn.removeEventListener('keydown', onHoldKeydown);
            holdBtn.removeEventListener('keyup', onHoldKeyup);
            holdBtn.removeEventListener('blur', cancelHold);
            cancelBtn.removeEventListener('click', onCancelClick);
            modalEl.removeEventListener('hidden.bs.modal', onHidden);
        };

        // The status line is a polite live region; it changes only when
        // availability flips, so a screen reader hears the unlock once.
        function setHoldAvailable(available) {
            holdBtn.setAttribute('aria-disabled', String(!available));
            holdBtn.classList.toggle('disabled', !available);
            if (available === holdAvailable) return;
            holdAvailable = available;
            holdStatus.textContent = available
                ? HOLD_INSTRUCTION
                : lockedMessage;
        }

        const updateHoldAvailability = () => {
            const phraseOk = phraseInput.value.trim().toUpperCase() === expectedPhrase;
            const ready = countdownComplete && phraseOk && (!needsCode || /^[0-9]{6}$/.test(totp.value));
            if (!ready && isHolding) resetHoldState();
            setHoldAvailable(ready);
        };

        const updateCountdownUi = () => {
            if (!countdownComplete) {
                countdownText.textContent = `Safety countdown: ${remaining}s remaining`;
                const pct = ((countdownSeconds - remaining) / countdownSeconds) * 100;
                countdownBar.style.width = `${pct}%`;
                countdownBar.parentElement.setAttribute('aria-valuenow', String(Math.round(pct)));
            } else {
                if (!phraseUnlocked) {
                    phraseUnlocked = true;
                    phraseInput.disabled = false;
                    totp.disabled = !needsCode;
                    setTimeout(() => phraseInput.focus(), 100);
                }
                countdownText.textContent = needsCode
                    ? 'Countdown complete. Enter the exact phrase and a fresh six-digit code, then hold the button for 10 seconds.'
                    : 'Countdown complete. Enter exact phrase and hold button for 10 seconds.';
                countdownBar.style.width = '100%';
                countdownBar.parentElement.setAttribute('aria-valuenow', '100');
            }
        };

        const resetHoldState = () => {
            if (holdTimer) clearTimeout(holdTimer);
            if (holdTicker) clearInterval(holdTicker);
            isHolding = false;
            holdTimerEl.textContent = '';
            holdStatus.textContent = 'Hold must be continuous for 10 seconds.';
        };

        const preventPasteLikeInput = (event) => event.preventDefault();

        const onBeforePhraseInput = (event) => {
            if (event.inputType === 'insertFromPaste' || event.inputType === 'insertFromDrop') {
                event.preventDefault();
            }
        };

        const onPhraseKeydown = (event) => {
            const key = (event.key || '').toLowerCase();
            const isPasteShortcut = ((event.ctrlKey || event.metaKey) && key === 'v')
                || (event.shiftKey && key === 'insert');
            if (isPasteShortcut) {
                event.preventDefault();
            }
        };

        const onPhraseInput = () => updateHoldAvailability();

        const startHold = (event) => {
            if (!holdAvailable || isHolding) return;
            event.preventDefault();
            isHolding = true;
            holdStartAt = Date.now();

            holdTicker = setInterval(() => {
                const elapsed = Date.now() - holdStartAt;
                const remainingMs = Math.max(0, holdMs - elapsed);
                holdTimerEl.textContent = `Keep holding… ${(remainingMs / 1000).toFixed(1)}s`;
            }, 100);

            holdTimer = setTimeout(() => {
                if (resolved) return;
                resolved = true;  // a late release or Cancel can no longer undo it
                if (holdTicker) clearInterval(holdTicker);
                holdTimerEl.textContent = '';
                holdStatus.textContent = 'Complete';
                const proof = needsCode
                    ? {totp_code: totp.value, destruction_scope: options.destructionScope}
                    : {};
                totp.disabled = true;
                setTimeout(() => {
                    cleanup();
                    modal.hide();
                    resolve({
                        ...proof,
                        gate_phrase: expectedPhrase,
                        gate_countdown_seconds: countdownSeconds,
                        gate_hold_seconds: holdSeconds,
                    });
                }, COMPLETE_ANNOUNCE_MS);
            }, holdMs);
        };

        // WCAG 2.1.1 Keyboard (Level A). The hold listened for pointer events only,
        // so a keyboard-only teacher could clear the countdown and type the phrase
        // and then had no way to finish the gate — no path to deleting their own
        // class or account at all. Space and Enter mirror press-and-hold: key
        // auto-repeat must not restart the timer, and losing focus counts as
        // releasing, so the hold stays genuinely continuous either way.
        const isHoldKey = (event) => event.key === ' ' || event.key === 'Spacebar' || event.key === 'Enter';

        const onHoldKeydown = (event) => {
            if (!isHoldKey(event)) return;
            if (event.repeat) {
                event.preventDefault();
                return;
            }
            startHold(event);
        };

        const onHoldKeyup = (event) => {
            if (!isHoldKey(event) || resolved) return;
            event.preventDefault();
            cancelHold();
        };

        const cancelHold = () => {
            // Once complete, a late release (pointer or key) changes nothing.
            if (!isHolding || resolved) return;
            resetHoldState();
            updateHoldAvailability();
        };

        const onCancelClick = () => {
            if (resolved) return;
            resolved = true;
            cleanup();
            resolve(null);
        };

        const onHidden = () => {
            if (resolved) return;
            resolved = true;
            cleanup();
            resolve(null);
        };

        totp.addEventListener('input', onPhraseInput);
        phraseInput.addEventListener('input', onPhraseInput);
        phraseInput.addEventListener('paste', preventPasteLikeInput);
        phraseInput.addEventListener('drop', preventPasteLikeInput);
        phraseInput.addEventListener('beforeinput', onBeforePhraseInput);
        phraseInput.addEventListener('keydown', onPhraseKeydown);
        holdBtn.addEventListener('pointerdown', startHold);
        holdBtn.addEventListener('pointerup', cancelHold);
        holdBtn.addEventListener('pointerleave', cancelHold);
        holdBtn.addEventListener('pointercancel', cancelHold);
        holdBtn.addEventListener('keydown', onHoldKeydown);
        holdBtn.addEventListener('keyup', onHoldKeyup);
        holdBtn.addEventListener('blur', cancelHold);
        cancelBtn.addEventListener('click', onCancelClick);
        modalEl.addEventListener('hidden.bs.modal', onHidden);

        updateCountdownUi();
        updateHoldAvailability();

        countdownTimer = setInterval(() => {
            remaining -= 1;
            if (remaining <= 0) {
                remaining = 0;
                countdownComplete = true;
                clearInterval(countdownTimer);
                countdownTimer = null;
            }
            updateCountdownUi();
            updateHoldAvailability();
        }, 1000);

        modal.show();
    });
}
