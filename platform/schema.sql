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
