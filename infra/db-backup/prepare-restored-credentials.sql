-- SOP-DB-005 §X. Execute as the restore operator on the isolated, verified
-- restore target, before admitting application connections. This is not a
-- migration or a service startup step. Requires DELETE/SELECT on the two
-- credential tables and UPDATE/SELECT on staff session columns in users.
DO $restore_admission$
BEGIN
    IF to_regclass('public.credential_operations') IS NOT NULL THEN
        DELETE FROM public.credential_operations;
        IF EXISTS (SELECT 1 FROM public.credential_operations) THEN
            RAISE EXCEPTION 'restore still contains credential operations';
        END IF;
    END IF;
    IF to_regclass('public.passkey_credentials') IS NOT NULL THEN
        DELETE FROM public.passkey_credentials;
        IF EXISTS (SELECT 1 FROM public.passkey_credentials) THEN
            RAISE EXCEPTION 'restore still contains passkey authority';
        END IF;
    END IF;
    UPDATE public.users
       SET current_session_nonce = NULL,
           current_session_started_at = NULL,
           current_session_expires_at = NULL
     WHERE user_role IN ('teacher', 'sysadmin')
       AND (current_session_nonce IS NOT NULL OR current_session_started_at IS NOT NULL
            OR current_session_expires_at IS NOT NULL);
    IF EXISTS (
        SELECT 1 FROM public.users WHERE user_role IN ('teacher', 'sysadmin')
          AND (current_session_nonce IS NOT NULL OR current_session_started_at IS NOT NULL
               OR current_session_expires_at IS NOT NULL)
    ) THEN
        RAISE EXCEPTION 'restore still contains staff sessions';
    END IF;
END;
$restore_admission$;
