CREATE TABLE tool_idempotency_keys (
    user_id uuid NOT NULL,
    tool_call_id text NOT NULL,
    tool text NOT NULL,
    arguments jsonb NOT NULL,
    response jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, tool_call_id)
);
