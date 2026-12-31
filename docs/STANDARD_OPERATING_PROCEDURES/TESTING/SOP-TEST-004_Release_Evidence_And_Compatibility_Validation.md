# SOP-TEST-004: Release Evidence and Compatibility Validation

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| SOP-TEST-004     | 1.3     | 2026-12-31     | 1.2        | Standard Operating Procedure |

## I. Purpose

This SOP defines how evidence for release compatibility claims is produced, recorded, reused and invalidated, so that a release is designated Supported for self-hosting after two ordinary manual staging rehearsals and every other supported path is established by scoped automated runtime evidence, without weakening the integrity, provenance or scope of any claim.

## II. Scope

This SOP governs:

- every compatibility claim in the release compatibility matrix in `docs/self-hosting/upgrades.md`;
- the manual staging rehearsals that validate the self-hosting handbook for a release;
- automated upgrade-path validation against historical fixtures;
- historical fixtures, their synthetic cryptographic keysets and their storage;
- the structural fingerprint used to compare installations.

It does not govern self-hosted infrastructure. Evidence here concerns CTH's distributed application and the handbook's own procedures on the reference environment (§XVI). It does not certify an operator's host.

It applies to releases after v2.7.0. v2.7.0 is validated under the procedure in force before this SOP.

## III. Authority Level

Standard Operating Procedure (Tier 2). It implements `INV-ARC-017` §V.A and is subordinate to `INV-CORE-000`, `INV-CORE-001` and `INV-ARC-017`. Where it and a constitutional document disagree, the constitutional document wins and this SOP is corrected.

## IV. Dependencies

- `docs/INVARIANT/ARCHITECTURE/INV-ARC-017_GENERAL_TESTING_INVARIANTS.md`
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-016_LAWFUL_EXISTENCE_AND_AUDIT_LINEAGE.md`
- `docs/STANDARD_OPERATING_PROCEDURES/TESTING/SOP-TEST-001_Validation_Execution_And_Reporting.md`
- `docs/STANDARD_OPERATING_PROCEDURES/TESTING/SOP-TEST-003_Test_Creation.md`
- `docs/STANDARD_OPERATING_PROCEDURES/DATABASE/SOP-DB-001_Migration_Specifications.md`
- `docs/STANDARD_OPERATING_PROCEDURES/DATABASE/SOP-DB-004_Live_V2_Migration_Contract.md`
- `docs/STANDARD_OPERATING_PROCEDURES/DEPLOYMENT/SOP-DEP-002_Production_Transition_Runbook.md`
- `docs/STANDARD_OPERATING_PROCEDURES/SECURITY/SOP-SEC-001_CREDENTIALS_AND_IDENTITY_LOOKUP_OPERATIONS.md`
- `docs/SPEC/SPEC-TEST-001_CANONICAL_TEST_INITIALIZER.md`
- `docs/SPEC/SPEC-TIME-001_CANONICAL_TEMPORAL_RESOLVER.md`

## V. Definitions

### V.1 Validation dimensions

Five dimensions are independent. Passing one establishes nothing about another, and each produces its own result.

| Dimension | Establishes | Does not establish |
|---|---|---|
| **S** Structural equivalence | The database catalog, privileges, roles and Alembic revision equal the target release's fresh install (§XII) | Row contents, data meaning, behavior, host configuration |
| **D** Data integrity | The state satisfies the target release's domain contracts and invariants, including data outside audit lineage (§XIII) | Lineage preservation, behavior |
| **A** Audit continuity | Protected lineage was preserved, within the audit verifier's declared coverage (`exact` before, `extends` after) | Integrity of data outside that coverage |
| **O** Operational correctness | Installation, upgrade, backup, restore, service configuration, reboot and restart work as the handbook documents | Any path or environment not exercised |
| **R** Runtime behavior | The target release's code behaves correctly against the state (§XIV) | Behavior of external providers, unless marked as rehearsed |

### V.2 Results and methods

An **executed result** is the outcome of a check run against specific state. A **validation method** is the check's definition. `INV-ARC-017` §V.A.1–2 apply: S, D, A and R results describe particular state and are always executed against the state the claim concerns. Only O results may be inherited (§VIII).

### V.3 Installation equivalence

An installation is **equivalent at release R** to a fresh install of R, for a declared scope, when S, D, R and, where history was carried, A have each been executed against it and passed. Equivalence is scoped, is not transitive, and never covers host state outside the database, a different PostgreSQL major version, data meaning no D check examines, or an installation whose foundational behavior an operator has changed.

### V.4 Paths

A **path** is a source release (or an empty server) and a target release. The **adjacent path** for release R starts at the immediately preceding supported release. Any other upgrade path is a **skipped-release path**.

## VI. Release Validation Set

A release R is designated **Supported** for self-hosting (`SOP-DEP-002` §VII.B.5) only when, under ordinary conditions:

1. **Rehearsed fresh install of R** on the reference environment, following the handbook as published in R. Where R ships no fresh-install bundle, this is the handbook's documented fresh-install path to R: a fresh install of the supported fresh-install release followed by the documented upgrade to R. O is executed; S, D, R and A are executed on the result.
2. **Rehearsed adjacent upgrade** to R from the newest earlier release designated Supported, following the handbook. O, S, D, A and R are executed.
3. **Automated validation of every skipped-release path** into R (§X–§XIV). S, D, A and R are executed for every applicable fixture. O is inherited only under §VIII.2. Until the Automated class is available (§XVII), a skipped-release path is either rehearsed as its own path or stays **Unverified**.
4. **Additional rehearsals** for every path and step that an invalidation (§IX) reaches, scoped to what it reaches.

Rehearsals 1 and 2 are the only routine manual runs. Additional rehearsals are required only by a named invalidation.

### VI.1 Validation is separate from release

1. A software release and its project-hosted deployment are established under `SOP-DEP-002` §VII.A. Neither the tag, the GitHub release, the version number nor the project-hosted deployment establishes any self-hosting claim. For releases after v2.7.0, a project-hosted deployment is not evidence for a matrix entry or a designation; it may be recorded beside them as production evidence, labeled as such.
2. A release may be tagged and deployed before its validation set is complete. Its designation is then **Not yet validated** and its path entries are **Unverified**.
3. Each path entry is established by its own evidence. The adjacent-upgrade rehearsal (§VI, item 2) makes that path **Supported** when it passes, without waiting for the fresh-install rehearsal (§VI, item 1). The designation becomes Supported only when both have passed.
4. The validation set may be completed after the tag. The designation and entries then change by PR, linking the records, with no new tag or version.
5. When a release that is not yet validated fixes defects reachable on self-hosted installations (`SOP-DEP-002` §VII.B.3), or is the recommended release for running installations (§VII.B.6), its adjacent-upgrade rehearsal is scheduled ahead of other validation work, with priority proportional to the severity and applicability of the fixes it carries, and is tracked as a backlog issue linked from the release record.
6. An invalidation (§IX) that reaches a Supported entry returns it to **Unverified** until the affected steps are rehearsed again; the designation is reviewed in the same PR.

## VII. Evidence Records

Every result, executed or inherited, is recorded with:

1. release, tag and commit;
2. path, with every migration step from source revision to target revision;
3. dimension;
4. evidence class (§XV.1);
5. environment: provider, OS image, CPU architecture, PostgreSQL major and minor version, topology;
6. method identifiers and versions, and the exact commands or handbook sections run (`INV-ARC-017` §V.5);
7. fixtures used, by identifier and content hash;
8. declared scope, and remaining untested or blocked surface (`INV-ARC-017` §VII);
9. outcome label per `SOP-TEST-001` §VI;
10. for inherited results: the source record and the applicability check that justified inheritance.

Rehearsal records are stored under `docs/ops/audits/`. Automated records are retained as CI artifacts and summarized in the release's record. Records contain no PII and no secret values.

## VIII. Inheritance

### VIII.1 Method reuse

| Dimension | Method reusable when | Result inherited |
|---|---|---|
| S | Fingerprint rules (§XII) unchanged | Never |
| D | The governing contract's document version is unchanged and the release migrates none of the contract's tables | Never |
| A | Audit verifier, chain format and coverage declaration unchanged | Never |
| R | Runtime check unchanged and the behavior it covers unchanged | Never |
| O | Not applicable | Only under §VIII.2 |

A method that cannot be reused is written or revised before the release's claims are made.

### VIII.2 O inheritance for a skipped-release path

A skipped-release path P → R may inherit O results from rehearsals 1 and 2 of R only after a recorded, path-specific applicability check shows:

1. every operational prerequisite introduced by any release after P up to and including R (grants, service-unit settings, runtime-file keys, packages, provider configuration, manual steps) is listed, and each is covered by a rehearsed step whose result applies to this path;
2. every intermediate operational requirement of each crossed release (an ordering constraint, a step that must run between two migrations, a one-time remediation) is either satisfied by the path as the handbook documents it or covered by an additional rehearsal;
3. the inputs each inherited step receives on this path, including the outputs of earlier steps and the state the migration chain leaves, match the inputs it received in the rehearsal, or are shown equivalent;
4. no invalidation in §IX applies to the step on this path.

Where any item fails, the affected steps are rehearsed for this path (§VI.4), or the path stays **Unverified**.

## IX. Invalidation

### IX.1 Triggers

| Change in the release | Reopens | Required validation |
|---|---|---|
| Historical data transformation (`SOP-DB-004` H1–H5) | D, A | D methods for the transformed rows on fixtures that hold them, including lineage fixtures (§X.3); A on those paths |
| Destructive or forward-only migration (`migrations/forward_only_register.txt`; M3, M4) | S, D, O | The documented recovery path rehearsed: verified-backup restore onto a replacement target |
| Credential lifecycle or authentication behavior | D, R, O | Every affected credential state, including noncompliant and interrupted states, exercised locally under R; provider ceremonies rehearsed |
| New or changed operational prerequisite | O | The affected steps and their dependents rehearsed |
| Handbook step text, installer or host scripts | O | The step and its dependents rehearsed |
| Reference environment change | O; the fresh-bundle fingerprints | Full fresh-install rehearsal; fingerprints regenerated |
| Audit verifier or audited tables | A | `exact` and `extends` on a path that exercises the change |
| Domain contract amendment | D | The contract's D method added or revised |

### IX.2 Dependency map

Each handbook step declares its inputs (files, settings, database state, outputs of earlier steps) and its outputs, in a dependency map maintained with this SOP. A change invalidates:

1. every later step that consumes an output the change alters, even when that step is unchanged;
2. every earlier step whose output must now satisfy a new or changed consumer;
3. backup, restore and recovery-point steps whenever the set of state they capture changes.

An undeclared dependency found later is a handbook defect. It reopens every result that relied on the missing declaration.

### IX.3 Effect on the matrix

While an invalidation is open for a path, its matrix entry is **Unverified**, whatever evidence it held before.

## X. Historical Fixtures

### X.1 Generation

1. Fixtures are generated from actual tagged releases, beginning with v2.5.0, after those releases are published. No release takes on a fixture obligation at tag time.
2. A fixture of release P is produced by P's own installer and P's own lawful execution paths (FEATs, the canonical initializer as it existed at P), never by direct row writes or by later code.
3. Each fixture has a manifest: identifier, kind, source tag and commit, revision, PostgreSQL version, generator script and its hash, keyset identifier, declared scenarios, parent fixture (for lineage and supplementary fixtures), and content hash.
4. Fixtures contain fictional data only. No production or staging value is used.

### X.2 Kinds

- **Native fixture:** a fresh install of P populated by P's code.
- **Lineage fixture:** a fixture of an earlier release, migrated to P by the real migration chain, then extended by P's code.
- **Supplementary fixture:** an additional fixture of P, generated from P's tag through P's lawful execution paths, covering a historical scenario found after earlier fixtures were frozen.

### X.3 Historical migration effects and population control

A fresh install of P populated by P's code does not represent an installation that reached P through earlier migrations. Identical fingerprints do not establish equivalent data populations.

1. A register maintained with this SOP maps each migration that reads, backfills, transforms or newly constrains rows written under earlier releases to the lineage fixtures that exercise it.
2. Lineage fixtures are retained for materially distinct historical data semantics and the migration dependencies in that register, not for every possible release sequence.
3. A path's automated run uses every native, lineage and supplementary fixture applicable to it.

### X.4 Immutability and integrity

1. A committed fixture and its manifest are immutable. Neither is edited or regenerated in place.
2. A missing scenario is covered by a new supplementary fixture, independently versioned, never by changing an earlier fixture.
3. A frozen fixture is verified by its exact content hash before every use.
4. A regenerated fixture, produced to check reproducibility, must show equivalent declared scenario coverage and lawful state. Byte-identical output is not required. Cryptographic randomness is never weakened, seeded or replaced to obtain deterministic output.
5. Until a scenario is covered by some fixture, paths whose claims depend on it stay **Unverified**.

### X.5 Storage and size

Fixtures are version-controlled under a path defined when the fixture tooling is introduced. The size budget is set from measured fixture sizes when the first fixtures are produced, and recorded in this SOP by amendment.

### X.6 Use beyond release validation

The older-release fixture mechanism is not for release validation only. It serves domain tests and migration tests alike, in any domain. A test that needs historical lawful state (`SPEC-TEST-002` §IX.A) obtains it through this mechanism.

## XI. Synthetic Cryptographic Environment

1. Every fixture is generated under a synthetic keyset covering every key the release requires (including `AUDIT_HMAC_KEY`, `ENCRYPTION_KEY`, `PEPPER_KEY` and `SECRET_KEY`). Keysets are freshly generated, never derived from or equal to production or staging keys, and are published with the fixtures.
2. Fixtures carry genuine cryptographic material: audit lineage, encrypted identity fields, encrypted TOTP seeds and keyed lookup digests produced by the release's own code.
3. Validation runs through the genuine implementation: the audit verifier authenticates the chain with the synthetic key, encrypted values are decrypted, lookups resolve through keyed digests, and fictional credentials sign in through real routes. No authentication, authorization or cryptographic verification is bypassed, exempted or weakened (`INV-ARC-017` §V.A.7).
4. A lineage fixture keeps the keyset of the state it came from, unless a lawful key-rotation operation that the release supports explicitly changes it. Generation never invalidates historical audit lineage or encrypted state.
5. **Containment.** The supported installer and the operational runtime validator reject every known published synthetic fixture key. No synthetic keyset is published before that rejection is in place for every key it contains.

## XII. Structural Fingerprint

The fingerprint is computed from the PostgreSQL catalogs, field by field.

### XII.1 Included

- tables and columns: name, type and modifiers, nullability, default, identity and generated status, collation;
- constraints: kind, columns, expression, foreign-key target, referential actions, deferrability, validity;
- indexes: definition, uniqueness, predicate, validity;
- triggers: table, timing, events, function, enabled state;
- functions: signature, language, volatility, security definer, configuration settings including `search_path`, leakproof and parallel flags, body hash;
- sequences: type, start, increment, minimum, maximum, cycle, cache, ownership;
- schemas, views and their definitions, extensions and versions;
- ownership of every object, by role label;
- every ACL entry on every included object, for every role that holds one, including the application role, the owner role and `PUBLIC`, and including schema `USAGE` and `CREATE` and function `EXECUTE`; default privileges;
- attributes and memberships of every role the installer creates and of every role that holds an ACL entry on an included object, and the transitive membership closure of those roles in both directions: every membership edge reaching or leaving them (with its admin, inherit and set options), and the attributes of every role on those edges that bear on effective access;
- row-level security: enablement and forcing per table, and every policy;
- the Alembic revision.

### XII.2 Excluded or normalized

Each exclusion is a reviewed rule with a stated reason: server-assigned identifiers and physical order; data-dependent values (sequence positions, statistics, sizes); operator-chosen database and cluster names, replaced by role labels; server-generated object names, compared by definition; expression formatting, normalized through the server's own definition functions; the PostgreSQL minor version, recorded but not hashed. The PostgreSQL major version is part of the fingerprint's identity.

### XII.3 Guards

1. Every exclusion rule has a mutation proof (`SOP-TEST-003` §IX.A): a synthetic difference the rule must not hide is shown to be reported.
2. A mismatch produces a structured diff and is a finding until explained.
3. An object present in one installation and absent from the other is a difference.

## XIII. Data Integrity

D methods are read-only checks, versioned with the domain contracts they implement. They include at least: the release's invariant checks per governing contract; that each sequence is ahead of the maximum value of the column it feeds; that every encrypted value decrypts under the fixture's keyset; and that keyed lookup digests resolve the fixture's fictional identities. A contract with no D method is a recorded gap, not an assumed pass.

The fixtures these checks run against come from the mechanism of §X, which also serves domain tests and migration tests (§X.6).

## XIV. Runtime Behavior

1. R methods start the target release's code against the state and exercise it through real routes and services: sign-in for each credential state, ledger reads and writes, hall passes, a scheduled job.
2. Every R result is labeled **local** or **external-provider**. Local behavior is exercised entirely within the release's code and its database. External-provider behavior, such as a passkey ceremony, depends on a service outside CTH and is established only by a manual rehearsal. Automated evidence never claims external-provider behavior.

## XV. Compatibility Matrix

### XV.1 Evidence classes

The status vocabulary of the matrix is unchanged. Each Supported entry also names its evidence class and links its records:

| Class | Meaning |
|---|---|
| **Rehearsed** | A handbook-driven run of this exact path on the reference environment |
| **Automated** | Executed S, D, A and local R on this exact path, with O inherited under §VIII.2 |

Entries of different classes are never presented as the same kind of evidence, even when both are sufficient for Supported.

### XV.2 Rules

1. An entry is Supported only when every applicable dimension has an executed or lawfully inherited result for that path, and no invalidation is open.
2. An Automated entry's claim excludes external-provider behavior, and the entry says so. Where a release's changes reach external-provider behavior on a skipped-release path (§IX.1, credential lifecycle), that path is rehearsed against its own migrated state before the behavior is claimed for it.
3. The mechanical matrix guard (`scripts/check_release_compatibility_matrix.py`) is unchanged and is not evidence of compatibility.

## XVI. Reference Environment

The reference environment is the currently supported deployment environment of the self-hosting handbook, as `docs/self-hosting/` defines it at the release. Changing it is an invalidation under §IX.1.

## XVII. Adoption

This SOP takes effect for releases after v2.7.0. The Automated class is unavailable until the fingerprint, fixture, D, R and CI tooling it requires exist, each introduced by its own reviewed PR. Until then, Supported entries rest on Rehearsed evidence only.

## XVIII. Amendment

Revisions require incrementing the version, updating the Effective Date and populating the Supersedes field, and must remain consistent with `INV-ARC-017` §V.A.

### Revision History

**Version 1.3 (2026-12-31):** New §X.6, and a matching sentence in §XIII: the older-release fixture mechanism serves domain tests and migration tests alike, not release validation only. No evidence rule changes. Owner rulings 2026-12-29.

**Version 1.2 (2026-12-29):** Dependencies: `SOP-DB-004` is renamed `SOP-DB-004_Live_V2_Migration_Contract.md` (its v1.6; owner ruling 2026-12-29). No evidence rule changes.

**Version 1.1 (2026-12-06):** §I and §VI: the validation set establishes the self-hosting designation, not the release; the fresh-install leg follows the documented path where R has no bundle, and the upgrade leg starts from the newest Supported release. New §VI.1 separates validation from release: tag and deploy may precede validation; project-hosted deployment is not self-hosting evidence after v2.7.0; each path is established by its own evidence, so the adjacent upgrade can become Supported before the fresh install; validation can complete after the tag; the upgrade rehearsal of an unvalidated release carrying reachable security fixes is prioritized ahead of its fresh-install rehearsal. Owner direction 2026-12-06.

**Version 1.0 (2026-11-29):** Initial release. Owner approval 2026-11-29.
