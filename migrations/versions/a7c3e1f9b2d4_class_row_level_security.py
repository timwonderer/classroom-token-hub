"""Enforce class isolation in the database with row-level security.

Origin: the Dec 11 rent waiver incident (d49bc201), where a query without its
class predicate reached other classes. These policies make an equivalent mistake
return only the active class's rows. The tenant is the class.

Policies read transaction-local settings applied by app/rls.py:
  app.class_id, app.user_id, app.class_directory_user, app.rls_scope.
A missing or unknown value matches no row and refuses writes.

ENABLE without FORCE: the owner role (migrations, restores) is not bound; the
runtime role, which owns nothing, always is. Policies name no role, so the same
revision serves production and self-hosting.

Revision ID: a7c3e1f9b2d4
Revises: c3f8a1d6b920
"""
import sqlalchemy as sa
from alembic import op

revision = "a7c3e1f9b2d4"
down_revision = "c3f8a1d6b920"
branch_labels = None
depends_on = None

CLS = "current_setting('app.class_id', true)"
NO_CLASS = "coalesce(current_setting('app.class_id', true), '') = ''"
USER = "nullif(current_setting('app.user_id', true), '')"
DIRECTORY = "nullif(current_setting('app.class_directory_user', true), '')"
SYSTEM = "coalesce(current_setting('app.rls_scope', true), '') = 'system'"

LOOKUP_FUNCTIONS = ("cth_class_id_for_join_code", "cth_class_id_for_public_id")

# Rows carry the tenant directly in class_id.
CLASS_DATA = (
    "economic_engine", "ledger_transaction", "ledger_balance_snapshot", "ledger_command_reservation",
    "attendance_sessions", "hall_pass_logs", "payroll_event", "attendance_interval_invalidation",
    "payroll_cycle_completion", "hall_pass_settings", "store_products", "rent_settings",
    "assessment_events", "bill_cycles", "obligation_command_reservation", "entitlement_events",
    "pending_actions", "insurance_claims", "insurance_claim_productivity_dates", "actor_request_trace",
    "recovery_class_challenges", "student_recovery_codes", "payroll_settings", "class_features",
    "collective_goal_events",
    "job_postings", "job_posting_releases", "job_contracts", "job_contract_events",
    "feature_settings", "insurance_tier_groups", "configuration_import_receipts", "insurance_policies",
    "announcements", "interpretation_cycle_record", "identity_profiles",
)

ACTIVE_CLASS_ISSUE = (
    f"class_public_id = (SELECT c.class_public_id FROM public.classes c WHERE c.class_id = {CLS})"
)
ISSUE_PARENT = "EXISTS (SELECT 1 FROM public.issues i WHERE i.id = issue_id)"
ISSUE_CHILDREN = ("issue_status_history", "issue_resolution_actions", "ticket_correlation_pack")

# Global by design: no class rows (RLS plan §3.3).
GLOBAL = (
    "users", "passkey_credentials", "credential_operations", "issue_categories", "recovery_requests",
    "teacher_signup_attempts", "operational_events", "alembic_version",
)


def _policy_exists(table, name):
    return op.get_bind().execute(sa.text(
        "SELECT 1 FROM pg_policies WHERE schemaname = 'public' AND tablename = :t AND policyname = :n"
    ), {"t": table, "n": name}).first() is not None


def _policy(table, name, *, command="ALL", using=None, check=None):
    # Replay-safe (AGENTS.md rule 4, SOP-DB-001 §VI): an existing policy is left as is.
    if _policy_exists(table, name):
        return
    sql = f"CREATE POLICY {name} ON public.{table} FOR {command}"
    if using is not None:
        sql += f" USING ({using})"
    if check is not None:
        sql += f" WITH CHECK ({check})"
    op.execute(sa.text(sql))


def _class_policies(table, active, *, system_writes=False):
    _policy(table, "cth_class_rw", using=active, check=active)
    _policy(table, "cth_system_read", command="SELECT", using=SYSTEM)
    if system_writes:
        for command in ("INSERT", "UPDATE", "DELETE"):
            kwargs = {"check": SYSTEM} if command == "INSERT" else {"using": SYSTEM}
            if command == "UPDATE":
                kwargs["check"] = SYSTEM
            _policy(table, f"cth_system_{command.lower()}", command=command, **kwargs)


def covered_tables():
    return (
        *CLASS_DATA, "seats", "classes", "store_item_visibility", "issues", *ISSUE_CHILDREN,
        "audit_events", "chain_heads",
    )


def upgrade():
    for table in covered_tables():
        op.execute(sa.text(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY"))

    for table in CLASS_DATA:
        _class_policies(table, f"class_id = {CLS}")

    # Seats: the active class; while no class is active, the signed-in user's own seats.
    _class_policies("seats", f"class_id = {CLS}")
    _policy("seats", "cth_own_seat_discovery", command="SELECT",
            using=f"{NO_CLASS} AND user_id::text = {USER}")

    # Classes: the active class; while no class is active, the classes the signed-in
    # user sits in or whose teacher is the directory user (class metadata only).
    _class_policies("classes", f"class_id = {CLS}")
    _policy("classes", "cth_directory_discovery", command="SELECT", using=(
        f"{NO_CLASS} AND (teacher_user_id::text = {DIRECTORY} OR EXISTS ("
        f"SELECT 1 FROM public.seats s WHERE s.class_id = classes.class_id AND s.user_id::text = {USER}))"
    ))

    # Parent-dependent rows name the active class themselves (RLS plan §8.1).
    _class_policies("store_item_visibility", (
        f"EXISTS (SELECT 1 FROM public.seats s WHERE s.id = seat_id AND s.class_id = {CLS})"
    ))
    _class_policies("issues", ACTIVE_CLASS_ISSUE, system_writes=True)
    for table in ISSUE_CHILDREN:
        # issues has no discovery branch, so its visibility is strictly the active class.
        _class_policies(table, ISSUE_PARENT, system_writes=True)

    # Audit chain: a class's own chain; the system chain holds no class rows and is
    # appended from classless operations, so its rows and head are not class-bound.
    class_chain = f"chain_scope = 'class:' || {CLS}"
    system_chain = "chain_scope = 'system'"
    _policy("audit_events", "cth_class_chain_read", command="SELECT",
            using=f"{class_chain} OR {system_chain} OR {SYSTEM}")
    _policy("audit_events", "cth_chain_append", command="INSERT", check=(
        f"({class_chain} AND class_id = {CLS}) OR ({system_chain} AND class_id IS NULL)"
    ))
    _policy("chain_heads", "cth_chain_head_rw", using=f"{class_chain} OR {system_chain}",
            check=f"{class_chain} OR {system_chain}")
    _policy("chain_heads", "cth_system_read", command="SELECT", using=SYSTEM)

    # The two SECURITY DEFINER lookups, each from one public key of a class to its
    # class id, and nothing else: a join code (sign-up and claim), and a class public id
    # (account setup, whose session keeps only public references).
    op.execute(sa.text(
        """
        CREATE OR REPLACE FUNCTION public.cth_class_id_for_join_code(p_join_code text) RETURNS text
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp
        AS $$ SELECT c.class_id::text FROM public.classes c WHERE c.join_code = p_join_code $$
        """
    ))
    op.execute(sa.text(
        """
        CREATE OR REPLACE FUNCTION public.cth_class_id_for_public_id(p_class_public_id text) RETURNS text
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp
        AS $$ SELECT c.class_id::text FROM public.classes c WHERE c.class_public_id = p_class_public_id $$
        """
    ))
    for fn in LOOKUP_FUNCTIONS:
        op.execute(sa.text(f"REVOKE ALL ON FUNCTION public.{fn}(text) FROM PUBLIC"))
    # Only the runtime role may call it. Its name differs between installations, so the
    # grant goes to whichever non-owner roles already hold the reviewed write grant on
    # seats (production's classroom_user, self-hosting's cthapp). The backup reader
    # holds no write grant and is not included.
    op.execute(sa.text(
        """
        DO $$
        DECLARE runtime_role text;
        BEGIN
            FOR runtime_role IN
                SELECT DISTINCT pg_get_userbyid(a.grantee)
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace,
                LATERAL aclexplode(c.relacl) a
                WHERE n.nspname = 'public' AND c.relname = 'seats'
                  AND a.privilege_type = 'INSERT' AND a.grantee <> 0 AND a.grantee <> c.relowner
            LOOP
                EXECUTE format('GRANT EXECUTE ON FUNCTION public.cth_class_id_for_join_code(text) TO %I',
                               runtime_role);
                EXECUTE format('GRANT EXECUTE ON FUNCTION public.cth_class_id_for_public_id(text) TO %I',
                               runtime_role);
            END LOOP;
        END $$
        """
    ))


def downgrade():
    for fn in LOOKUP_FUNCTIONS:
        op.execute(sa.text(f"DROP FUNCTION IF EXISTS public.{fn}(text)"))
    for table in covered_tables():
        for (name,) in op.get_bind().execute(sa.text(
            "SELECT policyname FROM pg_policies WHERE schemaname = 'public' AND tablename = :t "
            "AND policyname LIKE 'cth\\_%'"
        ), {"t": table}):
            op.execute(sa.text(f'DROP POLICY "{name}" ON public.{table}'))
        op.execute(sa.text(f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY"))
