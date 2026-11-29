# SOP-DB-006: Upgrade Path Evidence and Fixture Lineage

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| SOP-DB-006       | 1.0     | 2026-11-29     | —          | Normative |

## I. Purpose

Implements `INV-ARC-017` §VIII's evidence-inheritance principle for self-hosted upgrade-path
validation. That invariant states the principle and its limits; this document is the normative
home for everything release-specific: the concrete form of the five evidence dimensions, fixture
lineage construction and its security/reproducibility/storage contract, cryptographic handling and
synthetic key containment, the fingerprint's catalog scope, the required manual-rehearsal count,
the automated skip-path validation pipeline, and the compatibility matrix's evidence labeling.

The objective is to reduce redundant manual execution while preserving the integrity, provenance,
and scope of every compatibility claim — never to reduce validation rigor.

## II. Scope

All upgrade paths between supported self-hosted releases recorded in the compatibility matrix in
`docs/self-hosting/upgrades.md`. Applies from the matrix's supported fresh-install floor forward.

**v2.7.0 is explicitly outside this document's scope.** Nothing here establishes, requires, or
schedules fixture generation for v2.7.0, now or as a condition of its release; v2.7.0's own
compatibility entries remain governed solely by the full manual rehearsal evidence already
recorded for it. Extending fixture-lineage coverage to v2.7.0, if ever undertaken, is a separate,
later decision under this SOP's own maintenance cadence (§VII.6), never a release obligation.

## III. Authority Level

Normative (SOP Tier). Subordinate to `INV-CORE-000` and `INV-ARC-017`. Implements `INV-ARC-017`
§VIII; may not narrow or contradict it.

## IV. Dependencies

- `docs/INVARIANT/CORE/INV-CORE-000_CORE_INVARIANTS.md`
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-017_GENERAL_TESTING_INVARIANTS.md` §VIII (governing principle)
- `docs/STANDARD_OPERATING_PROCEDURES/DATABASE/SOP-DB-001_Migration_Specifications.md` §V.C (schema
  era / baseline-equivalence vocabulary, reused rather than redefined here)
- `docs/STANDARD_OPERATING_PROCEDURES/TESTING/SOP-TEST-001_Validation_Execution_And_Reporting.md`
- `docs/SPEC/SPEC-TEST-001_CANONICAL_TEST_INITIALIZER.md`
- `docs/DOMAIN/DOM-OPS-002_AUDIT_LINEAGE_INTEGRITY.md` §5.4 (the audit-registration allowlist this
  document's Audit continuity dimension is scoped to, by reference — not amended here)
- `docs/self-hosting/upgrades.md` (the descriptive compatibility matrix this document's evidence
  labels populate; Tier 3, cites this document, never the reverse)
- `migrations/forward_only_register.txt`

## V. The Five Evidence Dimensions

An upgrade-path compatibility claim is evaluated across five independent dimensions. Passing one
proves nothing about another. No claim may cite fewer dimensions than it actually covers, and no
claim may use one dimension's result as a substitute for another's.

1. **Structural equivalence (S)** — normalized schema: tables, columns, constraints, indexes,
   triggers, functions, sequence configuration, grants, object ownership, role membership,
   privileges granted to `PUBLIC`, row-level security policies, function execution settings
   (including `search_path`), and the Alembic revision. A sequence's current value is excluded from
   this structural comparison (environment-specific, not structural) but is checked under Data
   integrity where relevant (consistency with `is_called`, no collision risk).
2. **Data integrity (D)** — migrated state satisfies the target release's domain contracts and
   invariants, including state the audit/lineage mechanism does not sign.
3. **Audit continuity (A)** — the declared audit chains (`chain_heads`/`audit_events`) extend
   without a shortened or substituted history, scoped strictly to `DOM-OPS-002` §5.4's registered
   allowlist. A claim under this dimension must name that scope explicitly; "audit continuity
   verified" without naming the registered tables it covers is not a conforming claim.
4. **Operational correctness (O)** — the written handbook procedure (installation, upgrade,
   backup, restore, service configuration, restart) is correct and complete, proportional to what a
   human following it on a real host can discover wrong. For a skip-path, O may be inherited from
   the two rehearsals required by §VI only after the path-specific applicability check in §VIII.2
   confirms the target's documented requirements are the true cumulative union across every
   skipped release for that specific entry point — never assumed from the target release's section
   alone.
5. **Runtime evidence (R)** — that the application actually behaves correctly against a specific
   path's resulting database and configuration. Split in two:
   - **Locally exercisable** — app boot, `check readiness`, FEAT-level smoke operations the target
     release's own test suite already exercises. Automatable; runs fresh for every path, including
     every skip-path, as part of the pipeline in §VIII.
   - **Externally dependent** — Turnstile challenge/response, Passwordless.dev WebAuthn ceremonies
     and the `totp-replace` step-up, Cloudflare Access admission. Requires a live external party;
     remains manual-rehearsal territory, covered only by the two rehearsals in §VI, never claimed
     as automated.

## VI. Required Manual Rehearsals

Every ordinary release requires exactly two full handbook-driven rehearsals, each covering all
five dimensions directly:

1. A direct fresh install of the release.
2. An upgrade from the immediately preceding supported release.

No other upgrade path into that release is manually rehearsed by default. A skip-path (an upgrade
spanning two or more releases) is instead validated per §VIII, falling back to an additional manual
rehearsal only when §IX applies.

## VII. Fixture Lineages

### VII.1 Reconstruction method

A fixture lineage is reconstructed from the actual tagged releases, never independently
synthesized at each revision. A fresh installation of release P, populated by P's own code, does
not establish that it represents an installation that *reached* P through earlier migrations; a
column dropped two releases ago, a default whose meaning changed, or a row shape only a genuinely
historical install carries are each invisible to a schema-only comparison.

1. Check out the actual `v2.5.0` tag — the matrix's own supported fresh-install floor; nothing
   earlier is in scope. Install fresh and populate synthetic data through that release's own
   application code (the canonical provisioning path, `SPEC-TEST-001`).
2. To extend the lineage to the next release, apply that release's actual migrations to the same
   populated database — never a fresh install at that revision with newly-synthesized data.
3. Optionally add further synthetic activity through that release's own code before continuing.
4. Repeat forward, one real tagged release at a time.

### VII.2 Population control

Lineages are retained for materially distinct historical data semantics and migration-dependency
effects, not enumerated for every possible historical release sequence. A new lineage earns its
place by covering a scenario no existing lineage covers; it is not added merely because a new
release exists.

### VII.3 Supplementary fixtures

An original fixture lineage and its provenance record are immutable once committed — never edited
in place. When a previously unidentified historical scenario needs validating, a new supplementary
fixture lineage may be added, generated by actually checking out and running the relevant tagged
release's own lawful execution paths — never by hand-editing an existing frozen fixture.
Supplementary fixtures are independently versioned and immutable on the same terms as an original
lineage.

### VII.4 Cryptographic reproducibility and synthetic key containment

Fixtures are full database dumps, carrying `PIIEncryptedType` ciphertext and signed audit lineage,
not schema-only artifacts. CI must be able to decrypt encrypted fields and re-verify the audit
chain's HMAC when it re-runs the pipeline against them, which requires a dedicated, reproducible,
isolated synthetic cryptographic environment: one fixed key family (`SECRET_KEY`, `PEPPER_KEY`,
`ENCRYPTION_KEY`, `AUDIT_HMAC_KEY`, `CONFIGURATION_EXPORT_KEY`) used only to generate and re-verify
fixtures, provisioned as a protected CI secret, never a production or staging secret.

The supported installer and the operational runtime validator **SHALL reject** any configuration
presenting a known published synthetic fixture key, for any real installation, the same class of
check already applied to published Turnstile testing-key prefixes. Synthetic keys stay usable only
inside isolated test/CI environments, running the genuine cryptographic implementation unmodified.
No authentication, authorization, or cryptographic verification bypass is introduced anywhere to
make fixtures work.

### VII.5 Lineage fixture key continuity

A lineage fixture preserves the synthetic keyset of its originating state as it is extended
forward; generation tooling never swaps in a new key family partway through a lineage. The one
exception is a lawful, in-application key-rotation operation deliberately exercised as part of
building a historical scenario, recorded as part of that lineage's own history. Outside that case,
fixture generation must never re-encrypt or re-sign existing state under a different key, and must
never invalidate historical audit lineage or encrypted state as a side effect of extending the
lineage.

### VII.6 Security and storage contract

Fixture data is synthetic but encrypted and signed under a real (if dedicated) cryptographic
regime, and is handled with the same operational discipline as a real backup artifact:
access-controlled storage, the fixture-only key family stored as a protected secret and never
committed in plaintext, and a documented rotation/retirement path. Rotating the fixture key family
invalidates every existing fixture's re-verifiability, which is why it is its own isolated key
family, never shared with a real installation's keys.

Extending fixture-lineage coverage to any release, including a future v2.7.0, is a maintenance
activity under this subsection's own cadence, performed independently of and after that release's
ship/tag process — never added to that release's own readiness gate.

### VII.7 Artifact integrity versus semantic reproducibility

A frozen, committed fixture is verified by exact content-hash comparison — the same byte-for-byte
standard a fresh-install bundle's `schema_sha256` already holds its committed schema to. Extending
or regenerating a fixture is held to equivalent declared scenario coverage and lawful state, not
byte-for-byte identity: genuine cryptographic randomness (salts, IVs, nonces, random UUIDs)
legitimately differs between two equally lawful generation runs. This document never authorizes
weakening or replacing that randomness to force a deterministic hash; the comparison standard for a
regenerated fixture is whether it still satisfies the same declared invariants and scenario
categories (dimensions S, D, A, R), not whether its digest matches.

### VII.8 Size budget and reference environment

Deliberately not fixed here. The fixture size budget and exact reference environment are set from
measured fixture sizes and the currently supported deployment environment, recorded when the first
lineage is built, not invented ahead of having any fixtures to measure.

## VIII. Automated Skip-Path Validation Pipeline

For a skip-path (§VI's two rehearsals do not cover it directly), the following executes and
produces its own dated, scoped, provenance-linked evidence record — never merged into an adjacent
hop's rehearsal record:

1. Migrate the representative fixture at the entry revision forward to the target revision using
   the actual migration chain.
2. Run the structural fingerprint comparison (dimension S, §V.1's full catalog scope).
3. Run the target release's domain-invariant tests against the migrated state (dimension D).
4. Run the audit-continuity `exact`/`extends` check, scoped to `DOM-OPS-002` §5.4's allowlist
   (dimension A).
5. Run the locally-exercisable runtime checks (dimension R, local half).
6. **Path-specific operational applicability check (dimension O).** Confirm, for this specific
   entry point, that the target release's documented requirements are the true union of every
   skipped release's cumulative prerequisites and intermediate operational requirements — not an
   assumption from the target release's own section in isolation.
7. Record the result: which dimensions were checked, their outcomes, the fixture lineage and
   revision used, and the date — linked from the compatibility matrix per §X.

## IX. Invalidation Triggers

Any of the following, within the span a skip-path crosses, requires an additional manual rehearsal
rather than relying on the automated pipeline alone:

- A destructive or historical-data-transforming migration (a backfill, a lossy column drop, a
  semantic reinterpretation of an existing column).
- A new or changed entry in `migrations/forward_only_register.txt`.
- A change to credential lifecycle, identity, or session-authority logic.
- A new or changed operational prerequisite (runtime setting, grant, service-template field,
  external provider configuration) not yet exercised by a rehearsal that actually adds it.
- A change to the `DOM-OPS-002` §5.4 audit-registration allowlist.
- A change to the fingerprint/comparison logic itself, until it has its own mutation proof.
- **Upstream and downstream dependency drift.** A step's own script or documented command being
  textually unchanged does not establish it is unaffected; confirm nothing upstream of it in the
  span changed what it actually receives or produces before treating it as inherited.

## X. Compatibility Matrix Labeling

`docs/self-hosting/upgrades.md`'s matrix uses, in place of a single undifferentiated `Supported`:

- **`Supported (rehearsed)`** — a full manual handbook rehearsal exists for exactly this path.
- **`Supported (composed)`** — the adjacent hops are each `Supported (rehearsed)`, and the §VIII
  pipeline's evidence record exists, is dated, and is linked from the matrix. The record states
  which dimensions it covers and which it explicitly does not.
- **`Unverified`**, **`Unsupported`**, **`Prohibited`** — unchanged.

## XI. Relationship to Other Documents

This document is referenced from, not duplicated into, `SOP-TEST-001`, `SOP-DB-001`, and the
deployment SOPs. `docs/self-hosting/upgrades.md` remains Tier 3 (descriptive); it cites this
document and `INV-ARC-017` §VIII rather than defining runtime rules itself, per `SOP-DOC-000` §V.

## XII. Amendment

Revisions to this document require incrementing the version number, updating the Effective Date,
populating the Supersedes field, and confirming continued compatibility with `INV-ARC-017` §VIII.

> v1.0 (2026-11-29): initial adoption (owner rulings 2026-11-29), implementing `INV-ARC-017` §VIII
> for self-hosted upgrade-path evidence. Supersedes no prior document. Automated pipeline tooling,
> actual fixture lineages, and the matrix/checker-script update are separate, subsequently reviewed
> implementation work, not adopted by this document's own ratification.
