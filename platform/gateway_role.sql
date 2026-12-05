-- Explicit schema-owner installation. Dedicated gateway login must not own tables.
-- A restricted role may read entitlement fields and reserve/update usage, but
-- never access Stripe credentials, artifact contents, identity or admin tables.
DO $$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='ams_gateway_runtime') THEN
   CREATE ROLE ams_gateway_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
 END IF;
END $$;
GRANT USAGE ON SCHEMA public TO ams_gateway_runtime;
REVOKE SELECT(id,tenant,state) ON public.villa_jobs FROM ams_gateway_runtime;
-- Fixed SECURITY DEFINER lookup preserves the existing row lock without
-- granting direct key hash access or permission to change key ownership.
CREATE OR REPLACE FUNCTION public.ams_gateway_key_tenant(p_job uuid,p_hash text)
RETURNS text LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT j.tenant FROM public.villa_api_keys k JOIN public.villa_jobs j ON j.id=k.job_id
 WHERE k.key_hash=p_hash AND k.job_id=p_job AND k.revoked_at IS NULL AND j.state='verified'
 FOR SHARE OF k
$$;
REVOKE ALL ON FUNCTION public.ams_gateway_key_tenant(uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.ams_gateway_key_tenant(uuid,text) TO ams_gateway_runtime;
REVOKE ALL ON public.villa_api_keys FROM ams_gateway_runtime;
REVOKE SELECT(job_id,key_hash,revoked_at),UPDATE(job_id) ON public.villa_api_keys FROM ams_gateway_runtime;
GRANT SELECT(tenant,status,price_id,subscription_synced_at,current_period_end,credits_frozen,credit_units),
 INSERT(tenant),UPDATE(credit_units) ON public.billing_accounts TO ams_gateway_runtime;
GRANT SELECT(tenant,request_id,units,source,outcome,created_at,circuit_epoch),
 INSERT(tenant,request_id,units,source,outcome,job_id,credit_units,circuit_epoch),
 UPDATE(outcome) ON public.billing_usage TO ams_gateway_runtime;
GRANT SELECT,INSERT,UPDATE ON public.villa_circuit_breakers TO ams_gateway_runtime;
-- Customer RLS may already be enabled. Gateway needs cross-tenant access
-- to these limited columns to validate keys and perform atomic reservations.
DROP POLICY IF EXISTS ams_gateway_jobs ON public.villa_jobs;
-- Job ownership is resolved only by the fixed definer function above.
DROP POLICY IF EXISTS ams_gateway_accounts ON public.billing_accounts;
CREATE POLICY ams_gateway_accounts ON public.billing_accounts FOR ALL TO ams_gateway_runtime USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS ams_gateway_usage ON public.billing_usage;
CREATE POLICY ams_gateway_usage ON public.billing_usage FOR ALL TO ams_gateway_runtime USING (true) WITH CHECK (true);
