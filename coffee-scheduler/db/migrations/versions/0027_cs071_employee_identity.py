"""Link staff logins to roster identities and scope the employee database role.

Revision ID: 0027
Revises: 0026
"""

from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None

SELF_SCOPED_TABLES = ("employees", "shift_assignments", "rule_eval_log")


def _replace_auth_lookups(*, with_employee: bool) -> None:
    # PostgreSQL requires dropping functions when their TABLE return type changes.
    extra_column = ", employee_id integer" if with_employee else ""
    extra_value = ", u.employee_id" if with_employee else ""
    definitions = {
        "auth_find_tenant_user(text, text)": f"""
            CREATE FUNCTION public.auth_find_tenant_user(p_tenant_slug text, p_email text)
            RETURNS TABLE (
                id uuid, tenant_id uuid, tenant_slug text, email text,
                password_hash text, role text, is_active boolean{extra_column})
            LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
                SELECT u.id, u.tenant_id, t.slug, u.email::text, u.password_hash, u.role, u.is_active{extra_value}
                FROM public.tenant_users u JOIN public.tenants t ON t.id = u.tenant_id
                WHERE t.slug = p_tenant_slug AND u.email = p_email::public.citext
            $$
        """,
        "auth_get_tenant_user_by_id(uuid, uuid)": f"""
            CREATE FUNCTION public.auth_get_tenant_user_by_id(p_tenant_id uuid, p_user_id uuid)
            RETURNS TABLE (id uuid, tenant_id uuid, role text, is_active boolean{extra_column})
            LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
                SELECT u.id, u.tenant_id, u.role, u.is_active{extra_value}
                FROM public.tenant_users u
                WHERE u.id = p_user_id AND u.tenant_id = p_tenant_id
            $$
        """,
    }
    for signature, definition in definitions.items():
        op.execute(f"DROP FUNCTION public.{signature}")
        op.execute(definition)
        op.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{signature} TO auth_svc")


def upgrade() -> None:
    op.execute("""
        ALTER TABLE public.tenant_users
            ADD COLUMN employee_id integer,
            ADD CONSTRAINT tenant_users_employee_fkey
                FOREIGN KEY (tenant_id, employee_id) REFERENCES public.employees (tenant_id, employee_id),
            ADD CONSTRAINT tenant_users_staff_employee_check
                CHECK (role <> 'staff' OR employee_id IS NOT NULL) NOT VALID
    """)
    # Legacy staff rows have no authoritative roster mapping. Keep them inactive
    # at the auth boundary until explicitly linked, while enforcing every new write.
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM public.tenant_users WHERE role = 'staff' AND employee_id IS NULL
            ) THEN
                ALTER TABLE public.tenant_users VALIDATE CONSTRAINT tenant_users_staff_employee_check;
            END IF;
        END;
        $$
    """)
    op.execute("""
        CREATE UNIQUE INDEX tenant_users_employee_key ON public.tenant_users (tenant_id, employee_id)
        WHERE employee_id IS NOT NULL
    """)
    _replace_auth_lookups(with_employee=True)

    op.execute("""
        CREATE FUNCTION public.app_current_employee() RETURNS integer
        LANGUAGE plpgsql STABLE SET search_path = pg_catalog AS $$
        BEGIN
            RETURN NULLIF(current_setting('app.employee_id', true), '')::integer;
        EXCEPTION WHEN invalid_text_representation OR numeric_value_out_of_range THEN
            RETURN NULL;
        END;
        $$
    """)
    op.execute("CREATE ROLE app_employee NOLOGIN")
    # The default gateway DSN uses the database owner, also used for migrations.
    op.execute("GRANT app_employee TO CURRENT_USER")
    op.execute("GRANT USAGE ON SCHEMA public TO app_employee")
    for table in SELF_SCOPED_TABLES:
        # The existing permissive tenant policy applies to PUBLIC. A restrictive policy
        # composes with it using AND, without changing how app_ro/app_rw are evaluated.
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY employee_self_scope ON public.{table}
            AS RESTRICTIVE TO app_employee
            USING (tenant_id = public.app_current_tenant() AND employee_id = public.app_current_employee())
        """)
        op.execute(f"GRANT SELECT ON public.{table} TO app_employee")

    # A narrow definer read avoids exposing raw schedules and shifts. Explicit scope
    # checks also apply when the function owner can bypass the underlying RLS.
    op.execute("""
        CREATE FUNCTION public.employee_published_schedule(p_employee_id integer)
        RETURNS TABLE (
            schedule_id uuid, week_start date, shift_id uuid, location_id integer, station_id text,
            start_at timestamptz, end_at timestamptz, role text, is_meal_break_covered boolean)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT s.schedule_id, s.week_start, sh.shift_id, sh.location_id, sh.station_id,
                   sh.start_at, sh.end_at, sh.role, a.is_meal_break_covered
            FROM public.shift_assignments a
            JOIN public.shifts sh ON (sh.tenant_id, sh.shift_id) = (a.tenant_id, a.shift_id)
            JOIN public.schedules s ON (s.tenant_id, s.schedule_id) = (sh.tenant_id, sh.schedule_id)
            WHERE a.tenant_id = public.app_current_tenant()
              AND a.employee_id = public.app_current_employee()
              AND a.employee_id = p_employee_id
              AND s.status = 'published'
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.employee_published_schedule(integer) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.employee_published_schedule(integer) TO app_employee")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.employee_published_schedule(integer)")
    for table in SELF_SCOPED_TABLES:
        op.execute(f"DROP POLICY employee_self_scope ON public.{table}")
        op.execute(f"REVOKE SELECT ON public.{table} FROM app_employee")
    op.execute("REVOKE USAGE ON SCHEMA public FROM app_employee")
    op.execute("DROP ROLE app_employee")
    op.execute("DROP FUNCTION public.app_current_employee()")
    _replace_auth_lookups(with_employee=False)
    # The constraints and partial index depend on the column and are dropped with it.
    op.execute("ALTER TABLE public.tenant_users DROP COLUMN employee_id")
