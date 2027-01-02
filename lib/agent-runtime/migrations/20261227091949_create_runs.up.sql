CREATE TABLE threads (
    id uuid PRIMARY KEY,
    status text NOT NULL DEFAULT 'idle'
        CHECK (status IN ('idle', 'busy', 'interrupted', 'deleted')),
    interrupted_by uuid,
    CHECK ((status = 'interrupted') = (interrupted_by IS NOT NULL))
);

CREATE INDEX threads_id_deleted_idx ON threads (id) WHERE status = 'deleted';

CREATE TABLE runs (
    id uuid PRIMARY KEY,
    thread_id uuid NOT NULL REFERENCES threads ON DELETE CASCADE,
    graph_id text NOT NULL,
    status text NOT NULL
        CHECK (status IN ('queued', 'pending', 'running', 'success', 'error', 'interrupted', 'cancelled')),
    multitask_strategy text NOT NULL
        CHECK (multitask_strategy IN ('reject', 'enqueue', 'steer', 'interrupt')),
    yields boolean NOT NULL DEFAULT false,
    input bytea NOT NULL,
    result bytea,
    attempt integer NOT NULL DEFAULT 0,
    drains integer NOT NULL DEFAULT 0,
    heartbeat_at timestamptz,
    cancel_reason text CHECK (cancel_reason IN ('requested', 'superseded', 'taken')),
    error_code text,
    error text,
    taken_by uuid REFERENCES runs,
    traceparent text,
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    ended_at timestamptz,
    end_due_at timestamptz,
    CHECK ((status = 'running') = (heartbeat_at IS NOT NULL)),
    CHECK ((status IN ('success', 'error', 'interrupted', 'cancelled')) = (ended_at IS NOT NULL)),
    CHECK ((cancel_reason IS NOT DISTINCT FROM 'taken') = (taken_by IS NOT NULL)),
    CHECK (cancel_reason IS DISTINCT FROM 'taken' OR status = 'cancelled'),
    CHECK (cancel_reason IS NULL OR status NOT IN ('queued', 'pending')),
    CHECK ((error_code IS NULL AND error IS NULL AND result IS NULL) OR ended_at IS NOT NULL),
    CHECK (end_due_at IS NULL OR ended_at IS NOT NULL),
    CHECK (NOT yields OR multitask_strategy IN ('reject', 'enqueue')),
    CHECK (attempt >= 0 AND drains >= 0 AND drains <= attempt),
    CHECK ((started_at IS NULL) = (attempt = 0))
);

CREATE UNIQUE INDEX runs_thread_id_active_idx ON runs (thread_id) WHERE status IN ('pending', 'running');
CREATE INDEX runs_created_at_pending_idx ON runs (created_at, id) WHERE status = 'pending';
CREATE INDEX runs_heartbeat_at_running_idx ON runs (heartbeat_at) WHERE status = 'running';
CREATE INDEX runs_thread_id_created_at_idx ON runs (thread_id, created_at, id);
CREATE INDEX runs_ended_at_idx ON runs (ended_at) WHERE ended_at IS NOT NULL;
CREATE INDEX runs_end_due_at_idx ON runs (end_due_at) WHERE end_due_at IS NOT NULL;
CREATE INDEX runs_taken_by_idx ON runs (taken_by) WHERE taken_by IS NOT NULL;

CREATE TABLE run_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs ON DELETE CASCADE,
    attempt integer NOT NULL,
    type text NOT NULL,
    payload bytea NOT NULL
);

CREATE INDEX run_events_run_id_id_idx ON run_events (run_id, id);
