CREATE TABLE IF NOT EXISTS villa_jobs (
 id uuid PRIMARY KEY,
 tenant text NOT NULL,
 name text NOT NULL,
 objective text NOT NULL,
 state text NOT NULL CHECK(state IN ('queued','planned','built','verified','failed')),
 plan jsonb, source text, git_bundle bytea, git_sha text,
 attempts integer NOT NULL DEFAULT 0,
 error_code text,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(tenant,name)
);
CREATE TABLE IF NOT EXISTS villa_events (
 seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 job_id uuid NOT NULL REFERENCES villa_jobs(id),
 state text NOT NULL,
 occurred_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS villa_schedules (
 id uuid PRIMARY KEY,
 tenant text NOT NULL,
 objective text NOT NULL,
 interval_seconds integer NOT NULL CHECK(interval_seconds BETWEEN 60 AND 2592000),
 remaining integer NOT NULL CHECK(remaining BETWEEN 0 AND 100),
 next_run timestamptz NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS villa_schedule_due_idx ON villa_schedules(next_run) WHERE remaining > 0;
CREATE INDEX IF NOT EXISTS villa_queue_idx ON villa_jobs(updated_at,id)
 WHERE state IN ('queued','planned','built');
ALTER TABLE villa_events ADD COLUMN IF NOT EXISTS agent_role text;
ALTER TABLE villa_jobs ADD COLUMN IF NOT EXISTS available_at timestamptz NOT NULL DEFAULT now();

CREATE TABLE IF NOT EXISTS villa_pricing_proposals (
 job_id uuid NOT NULL REFERENCES villa_jobs(id),
 observation_id uuid NOT NULL,
 observation jsonb NOT NULL,
 proposal jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(job_id,observation_id)
);

CREATE TABLE IF NOT EXISTS billing_accounts (
 tenant text PRIMARY KEY,
 stripe_customer text UNIQUE,
 stripe_subscription text UNIQUE,
 status text NOT NULL DEFAULT 'free',
 price_id text,
 checkout_url text,
 checkout_id text,
 updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS billing_events (
 event_id text PRIMARY KEY,
 event_type text NOT NULL,
 received_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS billing_usage (
 tenant text NOT NULL REFERENCES billing_accounts(tenant),
 request_id uuid NOT NULL,
 units integer NOT NULL CHECK(units > 0),
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(tenant,request_id)
);
CREATE INDEX IF NOT EXISTS billing_usage_period ON billing_usage(tenant,created_at);

CREATE TABLE IF NOT EXISTS villa_api_keys (
 id uuid PRIMARY KEY,
 job_id uuid NOT NULL REFERENCES villa_jobs(id),
 key_hash text NOT NULL UNIQUE,
 created_at timestamptz NOT NULL DEFAULT now(),
 revoked_at timestamptz
);
ALTER TABLE billing_usage ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'operator';
ALTER TABLE billing_usage ADD COLUMN IF NOT EXISTS outcome text NOT NULL DEFAULT 'reserved';
ALTER TABLE billing_usage ADD COLUMN IF NOT EXISTS job_id uuid REFERENCES villa_jobs(id);

ALTER TABLE billing_accounts ADD COLUMN IF NOT EXISTS subscription_synced_at timestamptz;
ALTER TABLE billing_accounts ADD COLUMN IF NOT EXISTS cancel_at_period_end boolean NOT NULL DEFAULT false;
ALTER TABLE billing_accounts ADD COLUMN IF NOT EXISTS current_period_end timestamptz;
CREATE INDEX IF NOT EXISTS billing_sync_due ON billing_accounts(subscription_synced_at) WHERE stripe_subscription IS NOT NULL;

ALTER TABLE billing_accounts ADD COLUMN IF NOT EXISTS reconcile_after timestamptz NOT NULL DEFAULT now();
CREATE INDEX IF NOT EXISTS billing_reconcile_due ON billing_accounts(reconcile_after) WHERE checkout_id IS NOT NULL OR stripe_subscription IS NOT NULL;

CREATE TABLE IF NOT EXISTS billing_credit_orders (
 id uuid PRIMARY KEY,
 tenant text NOT NULL REFERENCES billing_accounts(tenant),
 stripe_session text UNIQUE,
 stripe_customer text,
 price_id text NOT NULL,
 amount_cents integer NOT NULL CHECK(amount_cents>0),
 units integer NOT NULL CHECK(units>0),
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','credited','review')),
 created_at timestamptz NOT NULL DEFAULT now(),
 credited_at timestamptz
);
ALTER TABLE billing_accounts ADD COLUMN IF NOT EXISTS credit_units bigint NOT NULL DEFAULT 0 CHECK(credit_units>=0);
ALTER TABLE billing_usage ADD COLUMN IF NOT EXISTS credit_units integer NOT NULL DEFAULT 0 CHECK(credit_units>=0 AND credit_units<=units);

ALTER TABLE billing_credit_orders ADD COLUMN IF NOT EXISTS stripe_charge text UNIQUE;
ALTER TABLE billing_accounts ADD COLUMN IF NOT EXISTS credits_frozen boolean NOT NULL DEFAULT false;

ALTER TABLE billing_accounts ADD COLUMN IF NOT EXISTS recurring_amount_cents bigint;
ALTER TABLE billing_accounts ADD COLUMN IF NOT EXISTS recurring_currency text;
ALTER TABLE billing_accounts ADD COLUMN IF NOT EXISTS recurring_interval text;
ALTER TABLE billing_accounts ADD COLUMN IF NOT EXISTS recurring_interval_count integer;
ALTER TABLE billing_accounts ADD COLUMN IF NOT EXISTS recurring_discounted boolean NOT NULL DEFAULT true;

CREATE TABLE IF NOT EXISTS operating_cost_entries (
 id uuid PRIMARY KEY,
 incurred_on date NOT NULL,
 category text NOT NULL CHECK(category IN ('compute','model','storage','network','payment_fee','other')),
 amount_cents bigint NOT NULL CHECK(amount_cents>=0),
 source_reference text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(category,source_reference)
);
CREATE INDEX IF NOT EXISTS operating_cost_month ON operating_cost_entries(incurred_on);

CREATE INDEX IF NOT EXISTS billing_inference_rate ON billing_usage(tenant,created_at) WHERE source='inference';

CREATE TABLE IF NOT EXISTS tenant_identities (
 issuer text NOT NULL,
 subject text NOT NULL,
 tenant text NOT NULL REFERENCES billing_accounts(tenant),
 created_at timestamptz NOT NULL DEFAULT now(),
 revoked_at timestamptz,
 PRIMARY KEY(issuer,subject)
);
CREATE INDEX IF NOT EXISTS tenant_identity_owner ON tenant_identities(tenant);

CREATE TABLE IF NOT EXISTS villa_circuit_breakers (
 job_id uuid PRIMARY KEY REFERENCES villa_jobs(id),
 state text NOT NULL DEFAULT 'closed' CHECK(state IN ('closed','open','half_open')),
 failures integer NOT NULL DEFAULT 0 CHECK(failures>=0),
 epoch bigint NOT NULL DEFAULT 0,
 retry_at timestamptz,
 updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE billing_usage ADD COLUMN IF NOT EXISTS circuit_epoch bigint;

-- Retain adverse charge notifications even when the checkout has not settled.
CREATE TABLE IF NOT EXISTS billing_charge_risks (
 stripe_charge text PRIMARY KEY,
 first_seen_at timestamptz NOT NULL DEFAULT now()
);
