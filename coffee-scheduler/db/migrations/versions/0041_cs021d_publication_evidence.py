"""Attach planned supervision review revisions to the immutable publication audit."""

from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION public.audit_published_supervision_evidence() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        DECLARE
            review jsonb;
            v_location integer;
            v_week date;
        BEGIN
            SELECT location_id, week_start INTO STRICT v_location, v_week
            FROM public.schedules WHERE tenant_id = NEW.tenant_id AND schedule_id = NEW.schedule_id;
            WITH applicable AS (
                SELECT r.effective_from, r.effective_to, r.value_num
                FROM public.labor_rules r JOIN public.tenants t ON t.id = r.tenant_id
                WHERE r.tenant_id = NEW.tenant_id AND r.rule_id = 'NYC-FPC-COVERAGE'
                  AND r.metric = 'supervising_certified_staff_on_site'
                  AND r.enforcement = 'HARD' AND r.operator = '>=' AND r.unit = 'HEADCOUNT'
                  AND r.verification_status = 'VERIFIED' AND r.deleted_at IS NULL
                  AND r.jurisdiction = ANY(string_to_array(t.jurisdiction, '+'))
                  AND r.effective_from < v_week + 7
                  AND (r.effective_to IS NULL OR v_week < r.effective_to)
            )
            SELECT jsonb_build_object(
                'location_id', v_location, 'week_start', v_week, 'schedule_version', NEW.version,
                'rule_id', 'NYC-FPC-COVERAGE',
                'rule_versions', jsonb_agg(jsonb_build_object(
                    'from', effective_from, 'to', effective_to, 'minimum', value_num
                ) ORDER BY effective_from),
                'days', (
                    SELECT jsonb_agg(jsonb_build_object(
                        'day', d.local_day, 'revision', d.revision, 'source_digest', d.source_digest
                    ) ORDER BY d.local_day)
                    FROM public.store_supervision_operating_days d
                    WHERE d.tenant_id = NEW.tenant_id AND d.location_id = v_location
                      AND d.local_day >= v_week AND d.local_day < v_week + 7
                      AND EXISTS (SELECT FROM applicable a WHERE a.effective_from <= d.local_day
                                  AND (a.effective_to IS NULL OR d.local_day < a.effective_to))
                )
            ) INTO review FROM applicable HAVING count(*) > 0;
            IF review IS NOT NULL THEN
                INSERT INTO public.audit_log (tenant_id, actor_id, actor_type, action, target_type, target_id, after, at)
                VALUES (NEW.tenant_id, NEW.published_by, 'tenant_user', 'supervision.planned_validation',
                        'schedule', NEW.schedule_id, review, NEW.published_at);
            END IF;
            RETURN NULL;
        END
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.audit_published_supervision_evidence() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER schedule_version_supervision_audit AFTER INSERT ON public.schedule_versions
        FOR EACH ROW EXECUTE FUNCTION public.audit_published_supervision_evidence()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER schedule_version_supervision_audit ON public.schedule_versions")
    op.execute("DROP FUNCTION public.audit_published_supervision_evidence()")
