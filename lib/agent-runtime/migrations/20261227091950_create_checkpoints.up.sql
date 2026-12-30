CREATE TABLE checkpoints (
    thread_id uuid NOT NULL REFERENCES threads ON DELETE CASCADE,
    checkpoint_ns text NOT NULL DEFAULT '',
    checkpoint_id text NOT NULL,
    parent_checkpoint_id text,
    seq bigint GENERATED ALWAYS AS IDENTITY,
    run_id uuid,
    type text NOT NULL,
    checkpoint bytea NOT NULL,
    channel_versions jsonb NOT NULL,
    metadata jsonb NOT NULL,
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);

CREATE INDEX checkpoints_thread_id_checkpoint_ns_seq_idx ON checkpoints (thread_id, checkpoint_ns, seq);

CREATE TABLE checkpoint_blobs (
    thread_id uuid NOT NULL REFERENCES threads ON DELETE CASCADE,
    checkpoint_ns text NOT NULL DEFAULT '',
    channel text NOT NULL,
    version text NOT NULL,
    type text NOT NULL,
    blob bytea,
    PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
);

CREATE TABLE checkpoint_writes (
    thread_id uuid NOT NULL REFERENCES threads ON DELETE CASCADE,
    checkpoint_ns text NOT NULL DEFAULT '',
    checkpoint_id text NOT NULL,
    task_id text NOT NULL,
    idx integer NOT NULL,
    channel text NOT NULL,
    type text NOT NULL,
    blob bytea NOT NULL,
    task_path text NOT NULL DEFAULT '',
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);
