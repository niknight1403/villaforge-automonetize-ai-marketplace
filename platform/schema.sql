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
