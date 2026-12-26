CREATE TABLE connected_accounts (
    user_id uuid NOT NULL,
    provider text NOT NULL,
    account text NOT NULL,
    scopes text[] NOT NULL,
    tokens bytea NOT NULL,
    nonce bytea NOT NULL,
    expires_at timestamptz,
    reconnect_needed boolean NOT NULL DEFAULT false,
    linked_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, provider)
);

ALTER TABLE marketplace_installs ADD COLUMN tools text[];

DELETE FROM app_sessions;
