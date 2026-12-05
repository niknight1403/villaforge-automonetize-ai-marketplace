-- Run explicitly as schema owner after schema.sql. Never grant this group ownership.
DO $$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='ams_customer_reader') THEN
   CREATE ROLE ams_customer_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
 END IF;
END $$;
GRANT USAGE ON SCHEMA public TO ams_customer_reader;
GRANT SELECT(issuer,subject,tenant,revoked_at) ON tenant_identities TO ams_customer_reader;
GRANT SELECT(id,tenant,name,state,created_at,updated_at) ON villa_jobs TO ams_customer_reader;
GRANT SELECT(tenant,status,price_id,subscription_synced_at,current_period_end,cancel_at_period_end,credit_units,credits_frozen) ON billing_accounts TO ams_customer_reader;
GRANT SELECT(tenant,units,credit_units,source,outcome,created_at) ON billing_usage TO ams_customer_reader;

-- Defense in depth: no context means no customer rows. The trusted customer
-- process sets issuer and subject transaction-locally after JWT verification.
-- Table owners retain their administrative access; do not make readers owners.
ALTER TABLE public.tenant_identities ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.villa_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.billing_accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.billing_usage ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS ams_customer_identity ON public.tenant_identities;
CREATE POLICY ams_customer_identity ON public.tenant_identities
 FOR SELECT TO ams_customer_reader
 USING (issuer=current_setting('ams.customer_issuer',true)
    AND subject=current_setting('ams.customer_subject',true)
    AND revoked_at IS NULL);

DROP POLICY IF EXISTS ams_customer_villas ON public.villa_jobs;
CREATE POLICY ams_customer_villas ON public.villa_jobs
 FOR SELECT TO ams_customer_reader
 USING (tenant IN (SELECT i.tenant FROM public.tenant_identities i
     WHERE i.issuer=current_setting('ams.customer_issuer',true)
       AND i.subject=current_setting('ams.customer_subject',true)
       AND i.revoked_at IS NULL));

DROP POLICY IF EXISTS ams_customer_accounts ON public.billing_accounts;
CREATE POLICY ams_customer_accounts ON public.billing_accounts
 FOR SELECT TO ams_customer_reader
 USING (tenant IN (SELECT i.tenant FROM public.tenant_identities i
     WHERE i.issuer=current_setting('ams.customer_issuer',true)
       AND i.subject=current_setting('ams.customer_subject',true)
       AND i.revoked_at IS NULL));

DROP POLICY IF EXISTS ams_customer_usage ON public.billing_usage;
CREATE POLICY ams_customer_usage ON public.billing_usage
 FOR SELECT TO ams_customer_reader
 USING (tenant IN (SELECT i.tenant FROM public.tenant_identities i
     WHERE i.issuer=current_setting('ams.customer_issuer',true)
       AND i.subject=current_setting('ams.customer_subject',true)
       AND i.revoked_at IS NULL));
