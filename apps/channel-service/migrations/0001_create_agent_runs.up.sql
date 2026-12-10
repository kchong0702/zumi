CREATE TABLE agent_runs (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL,
    source text NOT NULL CHECK (source IN ('app', 'channel', 'schedule')),
    channel_id uuid,
    agent text NOT NULL,
    status text NOT NULL CHECK (status IN ('running', 'finished', 'cancelled', 'error')),
    last_event_id bigint NOT NULL DEFAULT 0,
    owner uuid,
    heartbeat_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    active_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    CHECK ((source = 'channel') = (channel_id IS NOT NULL))
);

CREATE INDEX agent_runs_user_id_created_at_idx ON agent_runs (user_id, created_at);

CREATE INDEX agent_runs_heartbeat_at_idx ON agent_runs (heartbeat_at) WHERE status = 'running';
