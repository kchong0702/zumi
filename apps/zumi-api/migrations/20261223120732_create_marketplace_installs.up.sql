CREATE TABLE marketplace_installs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL,
    kind text NOT NULL,
    item_id text NOT NULL,
    version text NOT NULL,
    digest text,
    files jsonb,
    approved_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, item_id)
);
