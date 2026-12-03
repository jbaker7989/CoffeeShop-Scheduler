"""Store reviewed operating days and dated supervising presence for planning."""

from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None

TABLES = ("store_supervision_operating_days", "store_supervision_duty")


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.store_supervision_operating_days (
            tenant_id uuid NOT NULL,
            location_id integer NOT NULL,
            local_day date NOT NULL,
            operating tstzmultirange NOT NULL,
            source_ref text NOT NULL CHECK (length(trim(source_ref)) > 0),
            PRIMARY KEY (tenant_id, location_id, local_day),
            FOREIGN KEY (tenant_id, location_id) REFERENCES public.stores (tenant_id, location_id)
        )
    """)
    op.execute("""
        CREATE TABLE public.store_supervision_duty (
            tenant_id uuid NOT NULL,
            location_id integer NOT NULL,
            local_day date NOT NULL,
            employee_id integer NOT NULL,
            credential_id uuid NOT NULL,
            on_duty tstzmultirange NOT NULL,
            source_ref text NOT NULL CHECK (length(trim(source_ref)) > 0),
            PRIMARY KEY (tenant_id, location_id, local_day, employee_id),
            FOREIGN KEY (tenant_id, location_id, local_day)
                REFERENCES public.store_supervision_operating_days (tenant_id, location_id, local_day),
            FOREIGN KEY (tenant_id, employee_id, credential_id)
                REFERENCES public.employee_credentials (tenant_id, employee_id, id)
        )
    """)
    for table in TABLES:
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY tenant_isolation ON public.{table}
            USING (tenant_id = public.app_current_tenant())
            WITH CHECK (tenant_id = public.app_current_tenant())
        """)
        # Provisioned from the reviewed operations source; ordinary schedule sessions read only.
        op.execute(f"GRANT SELECT ON public.{table} TO app_ro, app_rw")
        op.execute(f"""
            CREATE TRIGGER open_shift_evidence_write BEFORE INSERT OR UPDATE OR DELETE ON public.{table}
            FOR EACH ROW EXECUTE FUNCTION public.lock_schedule_evidence_write()
        """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM public.store_supervision_operating_days)
            THEN RAISE EXCEPTION 'Cannot remove operating and supervision history'; END IF;
        END $$
    """)
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE public.{table}")
