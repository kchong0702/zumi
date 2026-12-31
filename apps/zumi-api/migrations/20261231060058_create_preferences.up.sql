CREATE TABLE preferences (
    user_id uuid PRIMARY KEY,
    approvals text NOT NULL DEFAULT 'auto' CHECK (approvals IN ('ask', 'auto', 'always_approve')),
    follow_up text NOT NULL DEFAULT 'queue' CHECK (follow_up IN ('queue', 'steer')),
    capabilities_off text[] NOT NULL DEFAULT '{}',
    always_allowed_tools text[] NOT NULL DEFAULT '{}',
    daily_limit numeric,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
