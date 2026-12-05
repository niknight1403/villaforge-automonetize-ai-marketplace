-- Explicit schema-owner installation. Dedicated gateway login must not own tables.
-- A restricted role may read entitlement fields and reserve/update usage, but
-- never access Stripe credentials, artifact contents, identity or admin tables.
DO $$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='ams_gateway_runtime') THEN
   CREATE ROLE ams_gateway_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
 END IF;
END $$;
GRANT USAGE ON SCHEMA public TO ams_gateway_runtime;
GRANT SELECT(id,tenant,state) ON public.villa_jobs TO ams_gateway_runtime;
GRANT SELECT(job_id,key_hash,revoked_at) ON public.villa_api_keys TO ams_gateway_runtime;
-- PostgreSQL row locking requires UPDATE privilege on at least one column.
-- Grant only job_id; this still permits direct key reassignment if the DB
-- credential is compromised. Use the fixed gateway SQL, never arbitrary SQL.
GRANT UPDATE(job_id) ON public.villa_api_keys TO ams_gateway_runtime;
GRANT SELECT(tenant,status,price_id,subscription_synced_at,current_period_end,credits_frozen,credit_units),
 INSERT(tenant),UPDATE(credit_units) ON public.billing_accounts TO ams_gateway_runtime;
GRANT SELECT(tenant,request_id,units,source,outcome,created_at,circuit_epoch),
 INSERT(tenant,request_id,units,source,outcome,job_id,credit_units,circuit_epoch),
 UPDATE(outcome) ON public.billing_usage TO ams_gateway_runtime;
GRANT SELECT,INSERT,UPDATE ON public.villa_circuit_breakers TO ams_gateway_runtime;
-- Customer RLS may already be enabled. Gateway needs cross-tenant access
-- to these limited columns to validate keys and perform atomic reservations.
DROP POLICY IF EXISTS ams_gateway_jobs ON public.villa_jobs;
CREATE POLICY ams_gateway_jobs ON public.villa_jobs FOR SELECT TO ams_gateway_runtime USING (true);
DROP POLICY IF EXISTS ams_gateway_accounts ON public.billing_accounts;
CREATE POLICY ams_gateway_accounts ON public.billing_accounts FOR ALL TO ams_gateway_runtime USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS ams_gateway_usage ON public.billing_usage;
CREATE POLICY ams_gateway_usage ON public.billing_usage FOR ALL TO ams_gateway_runtime USING (true) WITH CHECK (true);
