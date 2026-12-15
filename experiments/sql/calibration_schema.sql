CREATE TABLE IF NOT EXISTS calibration_accounts (
    id BIGINT PRIMARY KEY,
    shard_key INTEGER NOT NULL,
    balance BIGINT NOT NULL,
    version INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS calibration_accounts_shard_idx
    ON calibration_accounts (shard_key);

INSERT INTO calibration_accounts (id, shard_key, balance, version, payload)
SELECT
    gs,
    (gs % 100)::INTEGER,
    (gs * 10)::BIGINT,
    0,
    md5(gs::TEXT) || md5((gs * 17)::TEXT)
FROM generate_series(1, 100000) AS gs
ON CONFLICT (id) DO NOTHING;

ANALYZE calibration_accounts;
