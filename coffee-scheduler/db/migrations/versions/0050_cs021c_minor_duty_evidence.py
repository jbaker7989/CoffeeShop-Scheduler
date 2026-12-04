"""Store source-bound minor duty/equipment evidence for occupation eligibility (CS-021c).

Reserved slot 0050 with ``down_revision = "0047"`` per the CS-021c plan: 0048/0049 belong to the
separate unmerged CS-021e/CS-021h/BUG-062 candidate, so this develops linearly after the current
0047 head and is rebased when those branches land. The tables are provisioned from a reviewed
operations source by a dedicated ``minor_duty_ops`` role; ordinary schedule sessions
(``app_ro``/``app_rw``) read only. No producer is provisioned yet and no real device classification
is approved, so ``FED-MINOR-1415-OCCUPATION`` stays VERIFY (see docs/sdd-cs021c.md).
"""

from alembic import op

revision = "0050"
down_revision = "0047"
branch_labels = None
depends_on = None

TABLES = ("minor_duty_fact", "minor_duty_evidence")  # drop order (child first)


def upgrade() -> None:
    # BUG-096: a unique key on the station's canonical (tenant, station, store) triple so duty
    # evidence can bind to it by composite FK. (tenant_id, station_id) is already the stations PK, so
    # this adds location_id to a key that is unique by construction — no row can violate it — and
    # lets the FK reject any evidence whose store does not match the station's real store.
    op.execute(
        "ALTER TABLE public.stations "
        "ADD CONSTRAINT stations_tenant_station_location_key UNIQUE (tenant_id, station_id, location_id)"
    )
    op.execute("""
        CREATE TABLE public.minor_duty_evidence (
            tenant_id uuid NOT NULL,
            evidence_id uuid NOT NULL DEFAULT gen_random_uuid(),
            location_id integer NOT NULL,
            station_id text NOT NULL,
            complete boolean NOT NULL,
            valid_from date NOT NULL,
            valid_to date,
            provenance text NOT NULL CHECK (length(trim(provenance)) > 0),
            archived boolean NOT NULL DEFAULT false,
            PRIMARY KEY (tenant_id, evidence_id),
            -- BUG-096: bind the evidence to the station's CANONICAL store. Both station_id and
            -- location_id are NOT NULL, so this composite FK (MATCH SIMPLE) rejects a row whose
            -- (tenant, station, store) triple is not a real station at that exact store — closing the
            -- wrong-store, nonexistent, and archived-into-another-store provisioning paths. A station
            -- with no store (location_id IS NULL) cannot anchor evidence at all.
            FOREIGN KEY (tenant_id, station_id, location_id)
                REFERENCES public.stations (tenant_id, station_id, location_id),
            FOREIGN KEY (tenant_id, location_id) REFERENCES public.stores (tenant_id, location_id),
            CHECK (valid_to IS NULL OR valid_to > valid_from)
        )
    """)
    op.execute("""
        CREATE TABLE public.minor_duty_fact (
            tenant_id uuid NOT NULL,
            evidence_id uuid NOT NULL,
            duty_code text NOT NULL CHECK (length(trim(duty_code)) > 0),
            device_class text CHECK (device_class IS NULL OR length(trim(device_class)) > 0),
            PRIMARY KEY (tenant_id, evidence_id, duty_code),
            FOREIGN KEY (tenant_id, evidence_id)
                REFERENCES public.minor_duty_evidence (tenant_id, evidence_id) ON DELETE CASCADE
        )
    """)
    op.execute("CREATE ROLE minor_duty_ops NOLOGIN")
    op.execute("GRANT USAGE ON SCHEMA public TO minor_duty_ops")
    for table in reversed(TABLES):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY tenant_isolation ON public.{table}
            USING (tenant_id = public.app_current_tenant())
            WITH CHECK (tenant_id = public.app_current_tenant())
        """)
        # Provisioned from the reviewed operations source; ordinary schedule sessions read only, so a
        # scheduling request (app_ro/app_rw) can never write duty evidence to broaden eligibility.
        op.execute(f"GRANT SELECT ON public.{table} TO app_ro, app_rw")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON public.{table} TO minor_duty_ops")
        op.execute(f"""
            CREATE TRIGGER minor_duty_evidence_write BEFORE INSERT OR UPDATE OR DELETE ON public.{table}
            FOR EACH ROW EXECUTE FUNCTION public.lock_schedule_evidence_write()
        """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM public.minor_duty_evidence)
            THEN RAISE EXCEPTION 'Cannot remove minor duty/equipment evidence history'; END IF;
        END $$
    """)
    for table in TABLES:
        op.execute(f"REVOKE ALL ON public.{table} FROM app_ro, app_rw, minor_duty_ops")
        op.execute(f"DROP TABLE public.{table}")
    op.execute("REVOKE USAGE ON SCHEMA public FROM minor_duty_ops")
    op.execute("DROP ROLE minor_duty_ops")
    op.execute("ALTER TABLE public.stations DROP CONSTRAINT stations_tenant_station_location_key")
