# Issue #1972 · Implementation and verification

2026-12-16 Pacific · codex/teacher-destruction · local worktree changes over 7dcc339461bbc4b4e9d81f735a2ce72e3d6bccb5 · PostgreSQL 14.25 on loopback

The [ratification record and acceptance plan](TEACHER_DESTRUCTION_1972_REVIEW.md) links the 18 normative revisions. The [independent findings](TEACHER_DESTRUCTION_1972_FINDINGS.md) include 1972-BIND and 1972-RESET. This record is descriptive. No migration, deployed change, remote deletion or scheduler activation.

The starting evidence was the prior 17-pass teacher lifecycle report at 31e1e0725 in pytest_result/20261123_pytest_test_teacher_lifecycle_summary_2.md. That run predated these changes. Current evidence comes from targeted runs below. Repository test artifacts use the next UTC date. The results overlap and must not be added together.

## Decisions and observed behavior

- FEAT-IDEN-007 owns one commit. Manual authorization is recalculated from current locked state and the authenticated confirmation scope. The local TOTP verifier, session expiration and seed floor are reused. A successful commit removes the principal. A rollback gives no permission to any waiter. Volatile student setup erasure is intentionally irreversible under SPEC-IDEN-001.
- Class teardown first failed on PostgreSQL with SQLSTATE 23503. One SET NULL action on the active Class could recheck a Seat already removed by a cascade. Under the locked membership plan, clear both references together before deleting the parent. Sweep candidate students once after every owned Class is removed. Keep survivors and their other memberships intact.
- The main race harness pauses one command at a locking statement and observes the second backend via pg_blocking_pids. A missing wait or a captured database error fails the test. The provider comparison instead holds a second writer open and controls its commit relative to discovery and dispatch. No provider I/O is made under a database transaction. Neither harness proves every possible interleaving.
- Target-free system-chain audit is mandatory. An injected failure after the event write tests rollback of both teardown and audit. The unrelated reset probe generated a reset successfully and inspected all new AuditEvent fields. There were zero new events, so the absence of matches supplies no evidence of proper emission.
- FEAT-IDEN-108 is exercised only in an isolated test worker. One simulated snapshot represents one complete inventory call. The exclusive tenant and writer lease, issuance exclusion and complete enumeration are simulated assumptions. No live adapter or numerical operating defaults were supplied. The legacy script now prints aggregate observations only and accepts no delete option.

## Coverage by acceptance row

The names below refer to test_teacher_destruction_races.py in tests/dom/identity unless specified. The order follows the [16-row matrix](TEACHER_DESTRUCTION_1972_REVIEW.md).

| Row | Exercise | Evidence boundary |
|---|---|---|
| 1 | login_and_cutoff | TOTP and passkey at 30 and 180 days, both winners |
| 2 | old_manual_proof_and_totp_activation | TOTP replacement against old authorization. Pending provider registration is outside this race |
| 3 | confirmed_scope_and_creation | Direct account and final-class preview against creation |
| 4 | two_surviving_class_commands_cannot_orphan_the_teacher and final-class creation | Competing sibling removals and creation changing the terminal consequence |
| 5 | terminal_roster_revalidates_bindings | Add, import, claim, unclaim. Claim generation checked separately in manual tests |
| 6 | later_seat_before_class | Settlement on a later Seat. Losing settlement raises NoResultFound. No scheduler claim |
| 7 | cross_teacher_last_seats_and_binding | Different teachers deleting last two Seats or racing a new binding |
| 8 | duplicate_submission_has_one_success and waiter_independently_authorizes_after_first_audit_failure | One success or rollback and independent recheck, including expiry. Session expiry during a wait and CSRF in test_teacher_destruction_dependents.py |
| 9 | test_orphan_reconciliation.py | Real second PostgreSQL writer commits before comparison or before dispatch. Fake inventory, late arrival, lost response, authority loss, invalid evidence, protected sysadmin, attempt failure and capacity |
| 10 | student_pointer_and_unclaim | Restored selection on login and explicit switch. Nonce refresh separately in test_session_serialization.py |
| 11 | terminal roster claim and cross-teacher binding | Initial claim and authenticated binding race removal. Post-bind route composition remains 1972-BIND |
| 12 | reset_issuance_loses_authority_after_unclaim | Surviving student, stale teacher permission |
| 13 | redeem_under_user_lock_and_removal | Redemption for last and surviving Seat. No general proof of staging failure or ambiguous-code races |
| 14 | teacher_recovery_code_and_unclaim | Same-owner unclaim, whole-account deletion and other teacher removing another Seat of the recipient |
| 15 | later_seat_before_class and test_teacher_destruction_dependents.py | Attendance, support FOR SHARE with correlation pack and configuration confirmation, both orders |
| 16 | expiry_does_not_reenter_principal and independent_teardowns_serialize_only_at_audit_head | Operation expiry, system-chain contention, chain verification and injected audit rollback |

## Execution ledger

The shell blocks preserve the command arguments including brace expansions. Output redirection is omitted. The test harness clones fresh local databases under its maintenance advisory lock. Each result applies to its run, including intermediate failures.


### Local checks

```zsh
# first — Startup stopped on circular db import. Switched to app.extensions.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short --disable-warnings tests/dom/identity/test_teacher_lifecycle.py tests/dom/identity/test_teacher_destruction_races.py -x

# audit — 35 passed, 2 failed. Two unscoped queries and a stale guard entry.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short --disable-warnings tests/dom/identity/test_student_recovery.py::test_reset_audit_contains_no_raw_principal_identifiers tests/test_class_scope_reads_guard.py tests/test_credential_operations_deletes_guard.py tests/dom/docs/test_documentation_index_complete.py -s

# guards — 4 passed, 1 failed. Removed the stale baseline entry.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short --disable-warnings tests/dom/identity/test_student_recovery.py::test_reset_audit_contains_no_raw_principal_identifiers tests/test_class_scope_reads_guard.py tests/test_credential_operations_deletes_guard.py tests/dom/docs/test_documentation_index_complete.py -s tests/dom/identity/test_teacher_lifecycle.py -x

# local — 77 passed. No guard baseline increased.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short --disable-warnings tests/dom/identity/test_student_recovery.py::test_reset_audit_contains_no_raw_principal_identifiers tests/test_class_scope_reads_guard.py tests/test_credential_operations_deletes_guard.py tests/dom/docs/test_documentation_index_complete.py -s tests/dom/identity/test_teacher_lifecycle.py tests/test_user_ids.py tests/dom/identity/test_credential_reconciliation.py

# provider — 1 failed. Synthetic pytest-flask request rejected by worker guard.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short --disable-warnings tests/dom/identity/test_orphan_reconciliation.py --show-capture=no -x

# provider2 — 1 failed. Confirmed interactive-context denial. Moved worker to separate app context.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short --disable-warnings tests/dom/identity/test_orphan_reconciliation.py --show-capture=no -x

# provider3 — 4 passed.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short --disable-warnings tests/dom/identity/test_orphan_reconciliation.py --show-capture=no

# deps — 4 passed.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short --disable-warnings tests/dom/identity/test_teacher_destruction_dependents.py --show-capture=no

# classfinal — 44 passed after pointer and selected-class revalidation changes.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short --disable-warnings tests/dom/class/test_class_destruction_feat_identity.py tests/dom/identity/test_teacher_last_class_deletion.py tests/dom/identity/test_teacher_lifecycle.py tests/test_class_scope_reads_guard.py tests/dom/identity/test_roster_deletion_feat_attribution.py --show-capture=no

# more — 12 passed. Six simulated reconciliation tests and six dependent/authorization cases.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short --disable-warnings tests/dom/identity/test_orphan_reconciliation.py tests/dom/identity/test_teacher_destruction_dependents.py --show-capture=no

# racefinal — 55 passed in 181.16 seconds, both orders where actions differ.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short --disable-warnings tests/dom/identity/test_teacher_destruction_races.py --show-capture=no -r fE

# static — 66 passed. Schedule spacing, temporal, execution, credential and registration guards.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short --disable-warnings tests/test_temporal_authority_guardrail.py tests/test_scheduled_job_stagger.py tests/test_feat_no_nested_execution.py tests/dom/docs/test_documentation_index_complete.py tests/test_credential_operations_deletes_guard.py tests/test_user_ids.py --show-capture=no

# extras — 2 passed, 6 deselected. Equal-count Seat replacement and setup erasure failure.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short --disable-warnings tests/dom/identity/test_teacher_destruction_dependents.py --show-capture=no -k 'replaced_seat or erasure_failure'
```

### Race development

```zsh
# initial — 14 passed, 36 failed. FK and fixture failures.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_races_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short tests/dom/identity/test_teacher_destruction_races.py

# probe — 1 failed at first case. SQLSTATE 23503 on the active Seat FK.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_races_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short tests/dom/identity/test_teacher_destruction_races.py -x -k 'login_and_cutoff and right'

# rerun — 33 passed, 18 failed. Synthetic request context denied direct setup and extra confirmation GET triggered the limiter.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_races_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short tests/dom/identity/test_teacher_destruction_races.py --show-capture=no -r fE

# repairs — 22 passed, 33 deselected. Worker setup and one real confirmation per replay. Includes four new teacher recovery variants.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_races_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short tests/dom/identity/test_teacher_destruction_races.py --show-capture=no -k 'cross_teacher or reset_issuance or redeem or pointer or waiter or (terminal_roster and claim and not unclaim) or (teacher_recovery and (owner or other))'
```

### Manual and browser checks

```zsh
# pre-FK — 66 passed, 22 failed, 1 setup error during interruption, 71 deselected. Failed nodes and interrupted node covered below.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_manual_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short tests/dom/identity/test_{destruction_authority_boundary,teacher_last_class_deletion,roster_deletion_feat_attribution,teacher_lifecycle,passkey_authority,orphaned_user_deletion,admin_membership_gates,pii_retention_deletion,seat_owned_records,multi_teacher_hardening}.py tests/dom/class/test_class_destruction_feat_identity.py tests/dom/prod/test_{unpaid_work_notice,hall_pass_log_seat_lifecycle}.py tests/dom/support/test_support_permissions.py -k 'delet or destr or roster or retention or stale'

# browser — 11 passed. Dialog behavior including keyboard, TOTP input and clearing.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_manual_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short tests/test_timed_delete_gate_browser.py --show-capture=no -rs

# manual — 18 passed, 1 failed. Fixture attempted to generate a code from an undersized seed. Fixed to issue proof before substituting the weak seed.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_manual_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short tests/dom/identity/test_destruction_authority_boundary.py::test_account_delete_targets_only_the_canonical_user tests/dom/identity/test_teacher_last_class_deletion.py::test_deleting_the_only_class_destroys_the_teacher_principal tests/dom/identity/test_teacher_lifecycle.py::test_last_students_require_account_warning_then_destroy tests/dom/identity/test_totp_step_up_concurrency.py::test_FEAT_IDEN_106__destruction_waits_on_the_principal_lock_before_touching_any_other_row tests/dom/identity/test_manual_destruction_proof.py --show-capture=no -x

# seed — 2 passed.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_manual_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short tests/dom/identity/test_manual_destruction_proof.py::test_account_destruction_checks_seed_floor_independently_of_passkey --show-capture=no

# terminal — 20 passed, 135 deselected.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_manual_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short tests/dom/identity/test_{destruction_authority_boundary,roster_deletion_feat_attribution,teacher_lifecycle,passkey_authority,orphaned_user_deletion,admin_membership_gates,pii_retention_deletion,seat_owned_records,multi_teacher_hardening}.py tests/dom/class/test_class_destruction_feat_identity.py tests/dom/prod/test_{unpaid_work_notice,hall_pass_log_seat_lifecycle}.py tests/dom/support/test_support_permissions.py -k 'class_delete_targets or class_delete_ignores or class_delete_class_display or emptying or recorded_feat or stale_account or scheduled_sweep or destroying_an_account or passwordless_outage or class_destruction_deletes_principals or delete_class_requires_confirmation or class_deletion_leaves_no or class_destroy_removes or delete_teacher_cleans or deleting_the_last_class or last_acknowledged_class or teacher_account_destruction_destroys or teacher_account_deletion_removes' --show-capture=no

# interrupted — 1 passed.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_manual_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short tests/dom/identity/test_roster_deletion_feat_attribution.py::test_a_failure_part_way_through_leaves_the_whole_roster_intact --show-capture=no
```

### Shared path regressions

```zsh
# runtime — 124 passed, 6 failed. Three pre-fix class cascades and three direct calls with no session in a synthetic HTTP context.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_runtime_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short tests/dom/identity/test_{session_serialization,passkey_authority,canonical_auth_session,class_context_and_switching,claim_lifecycle,student_recovery,student_unclaim,seat_deletion_is_active_class_scoped,orphaned_user_deletion,sign_out_and_teacher_session_window}.py tests/dom/obligations/test_rent_reconciliation_settlement_lock_order_1640.py

# runtime-retry — 15 passed including all six failures. The full 130 were not rerun together.
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/cth_test_1972_runtime_7dcc33946 /Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -m pytest -q --tb=short tests/dom/identity/test_passkey_authority.py::test_destroying_an_account_does_not_contact_passwordless tests/dom/identity/test_passkey_authority.py::test_passwordless_outage_cannot_block_local_destruction tests/dom/identity/test_claim_lifecycle.py::test_batch_namesakes_get_system_codes_and_bind 'tests/dom/identity/test_student_recovery.py::test_recovery_completion_rechecks_authorization[reissued]' tests/dom/identity/test_student_unclaim.py::test_unclaim_preserves_multi_class_user_and_allows_consolidation tests/test_class_creation_timezone_invariant.py::TestCreateClassBoundaryFeatInvariant tests/test_feat_class_002_modify_class_boundary.py::TestProvisionStudentSeat::test_happy_path_creates_new_seat tests/test_feat_class_002_modify_class_boundary.py::TestRemoveStudentSeat::test_happy_path_removes_unclaimed_seat tests/dom/prod/test_unpaid_work_notice.py::test_DOM_IDEN_002_item2__unclaimed_seat_work_does_not_show_it tests/dom/prod/test_hall_pass_log_seat_lifecycle.py::test_INV_PROD_007__removing_a_previously_claimed_now_unclaimed_seat_succeeds tests/dom/identity/test_roster_dedupe_artifacts.py tests/dom/identity/test_student_unclaim.py::test_unclaim_route_claim_stores_new_generation_and_rejects_stale_session tests/dom/identity/test_orphaned_user_deletion.py::test_B3__class_destruction_deletes_principals_it_orphans
```

### Source and document checks

The index, header and local link checks cover all 18 registered changes. The tracking files are descriptive. Browser gate syntax and whitespace checks are separate.

```sh
node --check static/js/timed-delete-gate.js
git diff --check
/Volumes/CTH-DEV/projects/classroom-economy/.venv/bin/python -B - <<'PY'
import runpy,re,pathlib,subprocess
d=runpy.run_path('tests/dom/docs/test_documentation_index_complete.py')
for k in ('test_every_numbered_document_is_indexed','test_the_index_lists_no_document_that_does_not_exist','test_every_index_link_resolves'):
 d[k](); print(k,'passed')
files=subprocess.check_output(['git','diff','--name-only','docs'],text=True).splitlines()
assert len(files)==18
review=pathlib.Path('docs/TRACKING/TEACHER_DESTRUCTION_1972_REVIEW.md')
for f in files:
 t=pathlib.Path(f).read_text()
 assert '| 2026-12-16 |' in t and '**Ratified v' in t and 'FEAT-IDEN-109' not in t
links=re.findall(r'\]\((\.\./[^)]+)\)',review.read_text())
assert set(files)=={str((review.parent/p).resolve().relative_to(pathlib.Path.cwd())) for p in links}
print('18 ratified headers and review links passed')
checks=runpy.run_path('tests/test_docs_archive_citations.py')
for f in files+list(map(str,review.parent.glob('TEACHER_DESTRUCTION_1972*.md'))):
 for name in ('test_no_unlabelled_archive_citation','test_dependencies_never_cite_archived_material','test_internal_markdown_links_resolve'):
  checks[name](pathlib.Path(f).resolve())
print('Changed document checks passed')
PY
```

## Release review

**Local.** The observed lock edges and both winners in the selected cases support the amended order. The evidence is bounded to these PostgreSQL fixtures and code paths. No full-suite, production data, CI or deployment claim. Release review should still cover intact sign-in after injected teardown failures across all enrollment states, post-SATAR and passkey-only entry variants, lost commit acknowledgement, broader claim/import and ambiguous recovery permutations, and audit/log privacy outside the inspected envelope. Timer values reflect client interaction and cannot independently attest human behavior. The legacy secondary removal path and the binding execution split remain separate findings. Neither is a second teacher destruction executor.

**Provider.** Keep destructive scheduling disabled. Require isolated proof of complete pagination and exact per-user inventory, permissions and tenant isolation, writer/restore and cross-worker exclusion, issuance and UUID non-reuse, exact deletion and absence semantics, uncertain responses, measured budgets and independent authorization. A provider alias may block later enrollment. A residual credential may still be offered externally and cannot establish local ownership. This does not delay the local commit or authorize a cleanup queue.
