CREATE TABLE tool_results (
    user_id uuid NOT NULL,
    tool_call_id text NOT NULL,
    tool text NOT NULL,
    arguments jsonb NOT NULL,
    result jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, tool_call_id)
);
