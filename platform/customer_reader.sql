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
