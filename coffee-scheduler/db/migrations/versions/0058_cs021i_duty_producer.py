"""Produce minor duty/equipment evidence from a canonical station duty roster (CS-021i).

Adds the canonical, tenant-scoped, effective-dated station duty roster that the trusted producer
reads (``station_duty_roster_versions`` + ``station_duty_roster_lines``), written only by the
``station_duty_roster_ops`` role. Each roster version is bound to the station's canonical store by
composite FK (the BUG-096 pattern) and may not overlap another version of the same station. A duty
may reference several devices (one line per ``(duty_code, equipment_key)``; NULL = no device).

Evidence keeps the migration-0050 tables. ``minor_duty_fact`` is re-keyed to
``(tenant, evidence, duty_code, device_class)`` so a duty can carry several devices. Producer rows
carry their lineage (``source_version`` and ``source_digest``); only the
``refresh_minor_duty_evidence`` SECURITY DEFINER function can write that lineage. It first takes the
tenant schedule-evidence lock (the same lock every roster, catalog and evidence writer takes before
mutating), and only then reads the source, so it always materializes ONE committed source snapshot.
It refuses snapshot-isolated callers, a digest that no longer matches, and re-checks persisted facts
on the idempotent path. An exclusion constraint forbids two current producer rows for one station
whose validity periods overlap. Any roster change archives the station's current producer rows in
the same transaction. The manual ``minor_duty_ops`` writer keeps its documented non-producer path but
restrictive row policies stop it changing, archiving, deleting or re-facting a producer row.

Per-assignment provenance (``minor_duty_assignment_provenance`` + ``minor_duty_assignment_equipment``)
records which assignment/employee was judged on which producer row and source version, and which
exact CS-021j catalog record (or none) each device resolved to on the assignment date. Only
``record_minor_duty_assignment_provenance`` writes it.

The migration seeds no roster or evidence. ``FED-MINOR-1415-OCCUPATION`` stays VERIFY
(docs/sdd-cs021i.md).
"""

from alembic import op

revision = "0058"
down_revision = "0057"
branch_labels = None
depends_on = None

KEY = r"^[a-z0-9]+(_[a-z0-9]+)*$"
REFERENCE = r"^[!-~]([ -~]{0,118}[!-~])?$"
DIGEST = r"^[0-9a-f]{64}$"
DATE_RANGE = "BETWEEN DATE '0001-01-01' AND DATE '9999-12-31'"
EVIDENCE_COLUMNS = "tenant_id, evidence_id, location_id, station_id, complete, valid_from, valid_to, provenance, archived"
LOCK = "PERFORM pg_advisory_xact_lock(hashtextextended('schedule-evidence:' || v_tenant::text, 0));"
# Snapshot isolation would let a writer commit between the caller's snapshot and the lock, so a
# producer write could materialize a source that was already replaced. READ COMMITTED only.
READ_COMMITTED = """
            IF current_setting('transaction_isolation') <> 'read committed' THEN
                RAISE EXCEPTION 'duty evidence writes require READ COMMITTED' USING ERRCODE = '0A000';
            END IF;"""
MANUAL_FACT = """EXISTS (SELECT 1 FROM public.minor_duty_evidence e
                           WHERE e.tenant_id = minor_duty_fact.tenant_id
                             AND e.evidence_id = minor_duty_fact.evidence_id AND e.source_version IS NULL)"""


def upgrade() -> None:
    op.execute(f"""
        CREATE TABLE public.station_duty_roster_versions (
            tenant_id uuid NOT NULL,
            location_id integer NOT NULL,
            station_id text NOT NULL,
            source_version integer NOT NULL CHECK (source_version > 0),
            complete boolean NOT NULL,
            valid_from date NOT NULL CHECK (isfinite(valid_from) AND valid_from {DATE_RANGE}),
            valid_to date CHECK (
                valid_to IS NULL OR (isfinite(valid_to) AND valid_to {DATE_RANGE} AND valid_to > valid_from)
            ),
            source_reference text NOT NULL CHECK (source_reference ~ '{REFERENCE}'),
            PRIMARY KEY (tenant_id, station_id, source_version),
            FOREIGN KEY (tenant_id, station_id, location_id)
                REFERENCES public.stations (tenant_id, station_id, location_id),
            CONSTRAINT station_duty_roster_no_overlap EXCLUDE USING gist (
                tenant_id WITH =, station_id WITH =, daterange(valid_from, valid_to, '[)') WITH &&
            )
        );
        CREATE TABLE public.station_duty_roster_lines (
            tenant_id uuid NOT NULL,
            station_id text NOT NULL,
            source_version integer NOT NULL,
            duty_code text NOT NULL CHECK (length(duty_code) <= 64 AND duty_code ~ '{KEY}'),
            equipment_key text CHECK (
                equipment_key IS NULL OR (length(equipment_key) <= 64 AND equipment_key ~ '{KEY}')
            ),
            -- One line per (duty, device); a duty that uses several devices has several lines.
            CONSTRAINT station_duty_roster_lines_key UNIQUE NULLS NOT DISTINCT
                (tenant_id, station_id, source_version, duty_code, equipment_key),
            FOREIGN KEY (tenant_id, station_id, source_version)
                REFERENCES public.station_duty_roster_versions (tenant_id, station_id, source_version)
                ON DELETE CASCADE
        );

        ALTER TABLE public.minor_duty_evidence
            ADD COLUMN source_version integer CHECK (source_version > 0),
            ADD COLUMN source_digest text CHECK (source_digest ~ '{DIGEST}'),
            ADD CONSTRAINT minor_duty_evidence_lineage CHECK ((source_version IS NULL) = (source_digest IS NULL)),
            ADD CONSTRAINT minor_duty_evidence_one_current EXCLUDE USING gist (
                tenant_id WITH =, station_id WITH =, daterange(valid_from, valid_to, '[)') WITH &&
            ) WHERE (source_version IS NOT NULL AND NOT archived);
        -- A duty may involve several devices: one fact per (duty, device).
        ALTER TABLE public.minor_duty_fact
            DROP CONSTRAINT minor_duty_fact_pkey,
            ADD CONSTRAINT minor_duty_fact_key UNIQUE NULLS NOT DISTINCT
                (tenant_id, evidence_id, duty_code, device_class);

        -- Producer lineage is written only by refresh_minor_duty_evidence: the 0050 provisioning role
        -- keeps its plain evidence writes but can no longer set or change lineage columns ...
        REVOKE INSERT, UPDATE ON public.minor_duty_evidence FROM minor_duty_ops;
        GRANT INSERT ({EVIDENCE_COLUMNS}) ON public.minor_duty_evidence TO minor_duty_ops;
        GRANT UPDATE ({EVIDENCE_COLUMNS}) ON public.minor_duty_evidence TO minor_duty_ops;
        -- ... and, by restrictive row policies, cannot update, archive, delete or re-fact a producer
        -- row. Its manual (lineage-free) rows keep the documented 0050 path, still tenant-scoped.
        CREATE POLICY manual_rows_only_update ON public.minor_duty_evidence AS RESTRICTIVE
            FOR UPDATE TO minor_duty_ops USING (source_version IS NULL) WITH CHECK (source_version IS NULL);
        CREATE POLICY manual_rows_only_delete ON public.minor_duty_evidence AS RESTRICTIVE
            FOR DELETE TO minor_duty_ops USING (source_version IS NULL);
        CREATE POLICY manual_facts_only_insert ON public.minor_duty_fact AS RESTRICTIVE
            FOR INSERT TO minor_duty_ops WITH CHECK ({MANUAL_FACT});
        CREATE POLICY manual_facts_only_update ON public.minor_duty_fact AS RESTRICTIVE
            FOR UPDATE TO minor_duty_ops USING ({MANUAL_FACT}) WITH CHECK ({MANUAL_FACT});
        CREATE POLICY manual_facts_only_delete ON public.minor_duty_fact AS RESTRICTIVE
            FOR DELETE TO minor_duty_ops USING ({MANUAL_FACT});

        CREATE ROLE station_duty_roster_ops NOLOGIN;
        GRANT USAGE ON SCHEMA public TO station_duty_roster_ops;

        CREATE TABLE public.minor_duty_assignment_provenance (
            tenant_id uuid NOT NULL,
            provenance_id uuid NOT NULL DEFAULT gen_random_uuid(),
            shift_id uuid NOT NULL,
            employee_id integer NOT NULL,
            evidence_id uuid NOT NULL,
            location_id integer NOT NULL,
            station_id text NOT NULL,
            local_date date NOT NULL,
            source_version integer NOT NULL CHECK (source_version > 0),
            source_digest text NOT NULL CHECK (source_digest ~ '{DIGEST}'),
            catalog_digest text NOT NULL CHECK (catalog_digest ~ '{DIGEST}'),
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (tenant_id, provenance_id),
            -- The replay identity includes the venue-local date: a persisted shift moved to another day
            -- under the same source/catalog state gets (or reuses) the provenance of THAT exact date.
            UNIQUE (tenant_id, shift_id, employee_id, evidence_id, station_id, local_date, catalog_digest),
            FOREIGN KEY (tenant_id, evidence_id) REFERENCES public.minor_duty_evidence (tenant_id, evidence_id)
        );
        CREATE TABLE public.minor_duty_assignment_equipment (
            tenant_id uuid NOT NULL,
            provenance_id uuid NOT NULL,
            duty_code text NOT NULL,
            equipment_key text NOT NULL,
            catalog_status text NOT NULL CHECK (catalog_status IN ('resolved', 'no_record', 'conflict')),
            classification_id uuid,
            classification text,
            operation_code text,
            catalog_effective_from date,
            catalog_effective_to date,
            approval_reference text,
            CHECK ((catalog_status = 'resolved') = (classification_id IS NOT NULL)),
            PRIMARY KEY (tenant_id, provenance_id, duty_code, equipment_key),
            -- classification_id names the append-only CS-021j record the function resolved; no FK, so
            -- the CS-021j migration keeps its own independent round trip (records are never deleted).
            FOREIGN KEY (tenant_id, provenance_id)
                REFERENCES public.minor_duty_assignment_provenance (tenant_id, provenance_id) ON DELETE CASCADE
        );
    """)
    for table in ("station_duty_roster_versions", "station_duty_roster_lines",
                  "minor_duty_assignment_provenance", "minor_duty_assignment_equipment"):
        op.execute(f"""
            ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY;
            ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY;
            CREATE POLICY tenant_isolation ON public.{table}
                USING (tenant_id = public.app_current_tenant())
                WITH CHECK (tenant_id = public.app_current_tenant());
            GRANT SELECT ON public.{table} TO app_ro, app_rw;
            CREATE TRIGGER {table}_evidence_write
                BEFORE INSERT OR UPDATE OR DELETE ON public.{table}
                FOR EACH ROW EXECUTE FUNCTION public.lock_schedule_evidence_write();
        """)
    op.execute(f"""
        GRANT SELECT ON public.station_duty_roster_versions, public.station_duty_roster_lines
            TO station_duty_roster_ops;
        GRANT INSERT ON public.station_duty_roster_versions TO station_duty_roster_ops;
        GRANT UPDATE (valid_to) ON public.station_duty_roster_versions TO station_duty_roster_ops;
        GRANT INSERT, DELETE ON public.station_duty_roster_lines TO station_duty_roster_ops;

        -- A roster change makes the station's producer evidence stale: archive it in the same
        -- transaction so no reader can judge on it. The next refresh re-derives current evidence.
        CREATE FUNCTION public.invalidate_minor_duty_evidence() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            -- Only valid_to of a version is updatable, so the station key never changes on UPDATE.
            IF TG_OP = 'DELETE' THEN
                UPDATE public.minor_duty_evidence SET archived = true
                WHERE tenant_id = OLD.tenant_id AND station_id = OLD.station_id
                  AND source_version IS NOT NULL AND NOT archived;
            ELSE
                UPDATE public.minor_duty_evidence SET archived = true
                WHERE tenant_id = NEW.tenant_id AND station_id = NEW.station_id
                  AND source_version IS NOT NULL AND NOT archived;
            END IF;
            RETURN NULL;
        END;
        $$;
        REVOKE ALL ON FUNCTION public.invalidate_minor_duty_evidence() FROM PUBLIC;
        CREATE TRIGGER station_duty_roster_invalidate AFTER INSERT OR UPDATE OR DELETE
            ON public.station_duty_roster_versions
            FOR EACH ROW EXECUTE FUNCTION public.invalidate_minor_duty_evidence();
        CREATE TRIGGER station_duty_roster_invalidate AFTER INSERT OR UPDATE OR DELETE
            ON public.station_duty_roster_lines
            FOR EACH ROW EXECUTE FUNCTION public.invalidate_minor_duty_evidence();

        -- The canonical digest. api/duty_evidence.source_digest computes the same value in Python
        -- (a DB test pins the two together). One body line per (duty, device), in byte order.
        CREATE FUNCTION public.station_duty_roster_digest(p_tenant uuid, p_station text, p_version integer)
        RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT encode(sha256(convert_to(
                'v' || v.source_version || '|' || CASE WHEN v.complete THEN 'complete' ELSE 'incomplete' END
                || '|' || to_char(v.valid_from, 'YYYY-MM-DD') || '|' || coalesce(to_char(v.valid_to, 'YYYY-MM-DD'), '')
                || E'\\n' || coalesce((
                    SELECT string_agg(l.duty_code || '|' || coalesce(l.equipment_key, ''), E'\\n'
                                      ORDER BY l.duty_code COLLATE "C", l.equipment_key COLLATE "C" NULLS FIRST)
                    FROM public.station_duty_roster_lines l
                    WHERE l.tenant_id = v.tenant_id AND l.station_id = v.station_id
                      AND l.source_version = v.source_version), ''),
                'UTF8')), 'hex')
            FROM public.station_duty_roster_versions v
            WHERE v.tenant_id = p_tenant AND v.station_id = p_station AND v.source_version = p_version
        $$;
        REVOKE ALL ON FUNCTION public.station_duty_roster_digest(uuid, text, integer) FROM PUBLIC;

        -- The trusted producer write. The tenant comes from the session, never a parameter, and the
        -- duty content is re-read from the canonical roster, never accepted from the caller.
        CREATE FUNCTION public.refresh_minor_duty_evidence(p_station text, p_version integer, p_digest text)
        RETURNS TABLE (evidence_id uuid, outcome text)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        DECLARE
            v_tenant uuid := public.app_current_tenant();
            v_source record;
            v_digest text;
            v_current uuid;
            v_new uuid;
        BEGIN
            IF v_tenant IS NULL THEN
                RAISE EXCEPTION 'tenant context required' USING ERRCODE = '42501';
            END IF;{READ_COMMITTED}
            -- Serialize FIRST, in the same order as every roster/catalog/evidence writer (their write
            -- triggers take this lock before mutating). Every read below therefore sees one committed
            -- source state that cannot change until this transaction ends.
            {LOCK}
            SELECT r.location_id, r.complete, r.valid_from, r.valid_to INTO v_source
            FROM public.station_duty_roster_versions r
            JOIN public.stations s
              ON (s.tenant_id, s.station_id, s.location_id) = (r.tenant_id, r.station_id, r.location_id)
            WHERE r.tenant_id = v_tenant AND r.station_id = p_station AND r.source_version = p_version
              AND s.deleted_at IS NULL;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'canonical duty source not found' USING ERRCODE = 'P0002';
            END IF;
            v_digest := public.station_duty_roster_digest(v_tenant, p_station, p_version);
            IF v_digest IS DISTINCT FROM p_digest THEN
                RAISE EXCEPTION 'canonical duty source changed' USING ERRCODE = '40001';
            END IF;
            -- Idempotent only when the persisted row still equals the source: header AND facts.
            SELECT e.evidence_id INTO v_current FROM public.minor_duty_evidence e
            WHERE e.tenant_id = v_tenant AND e.station_id = p_station AND NOT e.archived
              AND e.source_version = p_version AND e.source_digest = v_digest
              AND e.location_id = v_source.location_id AND e.complete = v_source.complete
              AND e.valid_from = v_source.valid_from AND e.valid_to IS NOT DISTINCT FROM v_source.valid_to
              AND NOT EXISTS (
                  (SELECT f.duty_code, f.device_class FROM public.minor_duty_fact f
                   WHERE f.tenant_id = v_tenant AND f.evidence_id = e.evidence_id
                   EXCEPT ALL
                   SELECT l.duty_code, l.equipment_key FROM public.station_duty_roster_lines l
                   WHERE l.tenant_id = v_tenant AND l.station_id = p_station AND l.source_version = p_version)
                  UNION ALL
                  (SELECT l.duty_code, l.equipment_key FROM public.station_duty_roster_lines l
                   WHERE l.tenant_id = v_tenant AND l.station_id = p_station AND l.source_version = p_version
                   EXCEPT ALL
                   SELECT f.duty_code, f.device_class FROM public.minor_duty_fact f
                   WHERE f.tenant_id = v_tenant AND f.evidence_id = e.evidence_id));
            IF FOUND THEN
                RETURN QUERY SELECT v_current, 'unchanged'::text;
                RETURN;
            END IF;
            UPDATE public.minor_duty_evidence e SET archived = true
            WHERE e.tenant_id = v_tenant AND e.station_id = p_station AND NOT e.archived
              AND e.source_version IS NOT NULL
              AND daterange(e.valid_from, e.valid_to, '[)') && daterange(v_source.valid_from, v_source.valid_to, '[)');
            INSERT INTO public.minor_duty_evidence
                (tenant_id, location_id, station_id, complete, valid_from, valid_to, provenance,
                 source_version, source_digest)
            VALUES (v_tenant, v_source.location_id, p_station, v_source.complete, v_source.valid_from,
                    v_source.valid_to, 'cs021i:station_duty_roster:v' || p_version || ':' || v_digest,
                    p_version, v_digest)
            RETURNING minor_duty_evidence.evidence_id INTO v_new;
            INSERT INTO public.minor_duty_fact (tenant_id, evidence_id, duty_code, device_class)
            SELECT v_tenant, v_new, l.duty_code, l.equipment_key
            FROM public.station_duty_roster_lines l
            WHERE l.tenant_id = v_tenant AND l.station_id = p_station AND l.source_version = p_version;
            RETURN QUERY SELECT v_new, 'created'::text;
        END;
        $$;
        REVOKE ALL ON FUNCTION public.refresh_minor_duty_evidence(text, integer, text) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION public.refresh_minor_duty_evidence(text, integer, text) TO app_rw;

        -- The CS-021j catalog record in force for every device of one evidence row on one date:
        -- exactly one record = resolved; none = no_record; several = conflict (no record is chosen).
        CREATE FUNCTION public.minor_duty_catalog_resolution(p_tenant uuid, p_evidence uuid, p_day date)
        RETURNS TABLE (duty_code text, equipment_key text, catalog_status text, classification_id uuid,
                       classification text, operation_code text, effective_from date, effective_to date,
                       approval_reference text)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT d.duty_code, d.device_class,
                   CASE count(c.classification_id) WHEN 0 THEN 'no_record' WHEN 1 THEN 'resolved' ELSE 'conflict' END,
                   CASE WHEN count(c.classification_id) = 1 THEN (array_agg(c.classification_id))[1] END,
                   CASE WHEN count(c.classification_id) = 1 THEN (array_agg(c.classification))[1] END,
                   CASE WHEN count(c.classification_id) = 1 THEN (array_agg(c.operation_code))[1] END,
                   CASE WHEN count(c.classification_id) = 1 THEN (array_agg(c.effective_from))[1] END,
                   CASE WHEN count(c.classification_id) = 1 THEN (array_agg(c.effective_to))[1] END,
                   CASE WHEN count(c.classification_id) = 1 THEN (array_agg(c.approval_reference))[1] END
            FROM (SELECT DISTINCT f.duty_code, f.device_class FROM public.minor_duty_fact f
                  WHERE f.tenant_id = p_tenant AND f.evidence_id = p_evidence AND f.device_class IS NOT NULL) d
            LEFT JOIN public.minor_equipment_classifications c
              ON c.tenant_id = p_tenant AND c.equipment_key = d.device_class
             AND c.effective_from <= p_day AND (c.effective_to IS NULL OR p_day < c.effective_to)
            GROUP BY d.duty_code, d.device_class
        $$;
        REVOKE ALL ON FUNCTION public.minor_duty_catalog_resolution(uuid, uuid, date) FROM PUBLIC;

        -- Per-assignment provenance: which assignment/employee was judged on which producer row and
        -- source version, and which exact catalog record each device resolved to on the venue-local
        -- assignment date. Takes only the canonical assignment key; derives everything else.
        CREATE FUNCTION public.record_minor_duty_assignment_provenance(p_shift uuid, p_employee integer)
        RETURNS TABLE (provenance_id uuid, outcome text, evidence_id uuid, station_id text, local_date date)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        DECLARE
            v_tenant uuid := public.app_current_tenant();
            v_assignment record;
            v_day date;
            v_version integer;
            v_digest text;
            v_evidence uuid;
            v_catalog text;
            v_existing uuid;
            v_new uuid;
        BEGIN
            IF v_tenant IS NULL THEN
                RAISE EXCEPTION 'tenant context required' USING ERRCODE = '42501';
            END IF;{READ_COMMITTED}
            {LOCK}
            SELECT sh.location_id, sh.station_id, sh.start_at, t.timezone INTO v_assignment
            FROM public.shift_assignments a
            JOIN public.shifts sh ON (sh.tenant_id, sh.shift_id) = (a.tenant_id, a.shift_id)
            JOIN public.employees em ON (em.tenant_id, em.employee_id) = (a.tenant_id, a.employee_id)
            JOIN public.tenants t ON t.id = a.tenant_id
            WHERE a.tenant_id = v_tenant AND a.shift_id = p_shift AND a.employee_id = p_employee
              AND a.deleted_at IS NULL AND sh.deleted_at IS NULL AND em.deleted_at IS NULL;
            IF NOT FOUND OR v_assignment.start_at IS NULL OR v_assignment.location_id IS NULL THEN
                RETURN QUERY SELECT NULL::uuid, 'assignment_absent'::text, NULL::uuid, NULL::text, NULL::date;
                RETURN;
            END IF;
            IF v_assignment.station_id IS NULL THEN
                RETURN QUERY SELECT NULL::uuid, 'no_station'::text, NULL::uuid, NULL::text, NULL::date;
                RETURN;
            END IF;
            v_day := (v_assignment.start_at AT TIME ZONE v_assignment.timezone)::date;
            SELECT r.source_version INTO v_version
            FROM public.station_duty_roster_versions r
            JOIN public.stations s
              ON (s.tenant_id, s.station_id, s.location_id) = (r.tenant_id, r.station_id, r.location_id)
            WHERE r.tenant_id = v_tenant AND r.station_id = v_assignment.station_id
              AND r.location_id = v_assignment.location_id AND s.deleted_at IS NULL
              AND r.valid_from <= v_day AND (r.valid_to IS NULL OR v_day < r.valid_to);
            IF NOT FOUND THEN
                RETURN QUERY SELECT NULL::uuid, 'no_source'::text, NULL::uuid, v_assignment.station_id, v_day;
                RETURN;
            END IF;
            v_digest := public.station_duty_roster_digest(v_tenant, v_assignment.station_id, v_version);
            -- Current only when the persisted row equals the source: header AND facts (no drift).
            SELECT e.evidence_id INTO v_evidence FROM public.minor_duty_evidence e
            JOIN public.station_duty_roster_versions r
              ON (r.tenant_id, r.station_id, r.source_version) = (e.tenant_id, e.station_id, e.source_version)
            WHERE e.tenant_id = v_tenant AND e.station_id = v_assignment.station_id AND NOT e.archived
              AND e.source_version = v_version AND e.source_digest = v_digest
              AND e.location_id = r.location_id AND e.complete = r.complete
              AND e.valid_from = r.valid_from AND e.valid_to IS NOT DISTINCT FROM r.valid_to
              AND NOT EXISTS (
                  (SELECT f.duty_code, f.device_class FROM public.minor_duty_fact f
                   WHERE f.tenant_id = v_tenant AND f.evidence_id = e.evidence_id
                   EXCEPT ALL
                   SELECT l.duty_code, l.equipment_key FROM public.station_duty_roster_lines l
                   WHERE l.tenant_id = v_tenant AND l.station_id = e.station_id AND l.source_version = v_version)
                  UNION ALL
                  (SELECT l.duty_code, l.equipment_key FROM public.station_duty_roster_lines l
                   WHERE l.tenant_id = v_tenant AND l.station_id = e.station_id AND l.source_version = v_version
                   EXCEPT ALL
                   SELECT f.duty_code, f.device_class FROM public.minor_duty_fact f
                   WHERE f.tenant_id = v_tenant AND f.evidence_id = e.evidence_id));
            IF NOT FOUND THEN
                RAISE EXCEPTION 'duty evidence is not current for the canonical source' USING ERRCODE = '40001';
            END IF;
            SELECT encode(sha256(convert_to(coalesce(string_agg(
                       r.duty_code || '|' || r.equipment_key || '|' || r.catalog_status || '|'
                       || coalesce(r.classification_id::text, '') || '|' || coalesce(r.classification, '') || '|'
                       || coalesce(r.operation_code, '') || '|' || coalesce(to_char(r.effective_from, 'YYYY-MM-DD'), '')
                       || '|' || coalesce(to_char(r.effective_to, 'YYYY-MM-DD'), ''),
                       E'\\n' ORDER BY r.duty_code COLLATE "C", r.equipment_key COLLATE "C"), ''), 'UTF8')), 'hex')
            INTO v_catalog
            FROM public.minor_duty_catalog_resolution(v_tenant, v_evidence, v_day) r;
            -- Replay identity: assignment + evidence + station + EXACT venue-local date + catalog state.
            SELECT p.provenance_id INTO v_existing FROM public.minor_duty_assignment_provenance p
            WHERE p.tenant_id = v_tenant AND p.shift_id = p_shift AND p.employee_id = p_employee
              AND p.evidence_id = v_evidence AND p.station_id = v_assignment.station_id
              AND p.local_date = v_day AND p.catalog_digest = v_catalog;
            IF FOUND THEN
                RETURN QUERY SELECT v_existing, 'unchanged'::text, v_evidence, v_assignment.station_id, v_day;
                RETURN;
            END IF;
            INSERT INTO public.minor_duty_assignment_provenance
                (tenant_id, shift_id, employee_id, evidence_id, location_id, station_id, local_date,
                 source_version, source_digest, catalog_digest)
            VALUES (v_tenant, p_shift, p_employee, v_evidence, v_assignment.location_id,
                    v_assignment.station_id, v_day, v_version, v_digest, v_catalog)
            RETURNING minor_duty_assignment_provenance.provenance_id INTO v_new;
            INSERT INTO public.minor_duty_assignment_equipment
                (tenant_id, provenance_id, duty_code, equipment_key, catalog_status, classification_id,
                 classification, operation_code, catalog_effective_from, catalog_effective_to, approval_reference)
            SELECT v_tenant, v_new, r.duty_code, r.equipment_key, r.catalog_status, r.classification_id,
                   r.classification, r.operation_code, r.effective_from, r.effective_to, r.approval_reference
            FROM public.minor_duty_catalog_resolution(v_tenant, v_evidence, v_day) r;
            RETURN QUERY SELECT v_new, 'created'::text, v_evidence, v_assignment.station_id, v_day;
        END;
        $$;
        REVOKE ALL ON FUNCTION public.record_minor_duty_assignment_provenance(uuid, integer) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION public.record_minor_duty_assignment_provenance(uuid, integer) TO app_rw;
    """)


def downgrade() -> None:
    op.execute(f"""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.station_duty_roster_versions)
               OR EXISTS (SELECT 1 FROM public.minor_duty_evidence WHERE source_version IS NOT NULL)
               OR EXISTS (SELECT 1 FROM public.minor_duty_assignment_provenance) THEN
                RAISE EXCEPTION 'Cannot remove canonical duty roster or produced duty evidence history';
            END IF;
            IF EXISTS (SELECT 1 FROM public.minor_duty_fact
                       GROUP BY tenant_id, evidence_id, duty_code HAVING count(*) > 1) THEN
                RAISE EXCEPTION 'Cannot restore one device per duty: multi-device duty evidence exists';
            END IF;
        END $$;
        DROP FUNCTION public.record_minor_duty_assignment_provenance(uuid, integer);
        DROP FUNCTION public.minor_duty_catalog_resolution(uuid, uuid, date);
        DROP FUNCTION public.refresh_minor_duty_evidence(text, integer, text);
        DROP FUNCTION public.station_duty_roster_digest(uuid, text, integer);
        REVOKE ALL ON public.minor_duty_assignment_equipment FROM app_ro, app_rw;
        REVOKE ALL ON public.minor_duty_assignment_provenance FROM app_ro, app_rw;
        DROP TABLE public.minor_duty_assignment_equipment;
        DROP TABLE public.minor_duty_assignment_provenance;
        REVOKE ALL ON public.station_duty_roster_lines FROM app_ro, app_rw, station_duty_roster_ops;
        REVOKE ALL ON public.station_duty_roster_versions FROM app_ro, app_rw, station_duty_roster_ops;
        DROP TABLE public.station_duty_roster_lines;
        DROP TABLE public.station_duty_roster_versions;
        DROP FUNCTION public.invalidate_minor_duty_evidence();
        REVOKE USAGE ON SCHEMA public FROM station_duty_roster_ops;
        DROP ROLE station_duty_roster_ops;
        DROP POLICY manual_facts_only_delete ON public.minor_duty_fact;
        DROP POLICY manual_facts_only_update ON public.minor_duty_fact;
        DROP POLICY manual_facts_only_insert ON public.minor_duty_fact;
        DROP POLICY manual_rows_only_delete ON public.minor_duty_evidence;
        DROP POLICY manual_rows_only_update ON public.minor_duty_evidence;
        REVOKE INSERT ({EVIDENCE_COLUMNS}), UPDATE ({EVIDENCE_COLUMNS}) ON public.minor_duty_evidence FROM minor_duty_ops;
        GRANT INSERT, UPDATE ON public.minor_duty_evidence TO minor_duty_ops;
        ALTER TABLE public.minor_duty_fact
            DROP CONSTRAINT minor_duty_fact_key,
            ADD CONSTRAINT minor_duty_fact_pkey PRIMARY KEY (tenant_id, evidence_id, duty_code);
        ALTER TABLE public.minor_duty_evidence
            DROP CONSTRAINT minor_duty_evidence_one_current,
            DROP CONSTRAINT minor_duty_evidence_lineage,
            DROP COLUMN source_digest,
            DROP COLUMN source_version;
    """)
