CREATE TABLE schedules (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL,
    task text NOT NULL,
    timing jsonb NOT NULL,
    timezone text NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    next_run_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX schedules_user_id_idx ON schedules (user_id);
CREATE INDEX schedules_next_run_at_idx ON schedules (next_run_at);

CREATE TABLE schedule_runs (
    id uuid PRIMARY KEY,
    schedule_id uuid NOT NULL REFERENCES schedules ON DELETE CASCADE,
    status text NOT NULL,
    attempts integer NOT NULL,
    run_after timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX schedule_runs_schedule_id_created_at_idx ON schedule_runs (schedule_id, created_at);
CREATE INDEX schedule_runs_run_after_idx ON schedule_runs (run_after);
