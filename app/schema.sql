-- File catalogue: one row per ordinary upload or wallet receipt.
-- Upload:  UPLOADED -> BACKED_UP -> RESTORED
-- Receipt: PENDING (no object yet) -> UPLOADED -> BACKED_UP -> RESTORED
CREATE TABLE IF NOT EXISTS files (
    file_id UUID PRIMARY KEY,
    run_id TEXT NOT NULL,
    owner_name TEXT NOT NULL,
    original_name TEXT NOT NULL,
    file_kind TEXT NOT NULL DEFAULT 'UPLOAD' CHECK (file_kind IN ('UPLOAD', 'RECEIPT')),
    transfer_id UUID,
    original_key TEXT,
    backup_key TEXT,
    restored_key TEXT,
    sha256 TEXT,
    size_bytes BIGINT,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'UPLOADED', 'BACKED_UP', 'RESTORED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Upgrade an endterm database in place (the lab says: keep the endterm
-- data and volumes). On a fresh database these are no-ops.
ALTER TABLE files ADD COLUMN IF NOT EXISTS file_kind TEXT NOT NULL DEFAULT 'UPLOAD';
ALTER TABLE files ADD COLUMN IF NOT EXISTS transfer_id UUID;
DO $$
BEGIN
    -- The endterm CHECK did not allow PENDING (a receipt with no object yet).
    IF EXISTS (SELECT 1 FROM pg_constraint
               WHERE conname = 'files_status_check'
                 AND pg_get_constraintdef(oid) NOT LIKE '%PENDING%') THEN
        ALTER TABLE files DROP CONSTRAINT files_status_check;
        ALTER TABLE files ADD CONSTRAINT files_status_check
            CHECK (status IN ('PENDING', 'UPLOADED', 'BACKED_UP', 'RESTORED'));
    END IF;
END $$;

-- At most one receipt per transfer, even if two workers race.
CREATE UNIQUE INDEX IF NOT EXISTS files_receipt_transfer_idx
    ON files(transfer_id) WHERE transfer_id IS NOT NULL;

-- Backup jobs: exactly one per file (UNIQUE file_id).
-- PENDING -> RUNNING -> VERIFIED; an error returns it to PENDING,
-- and after three attempts it becomes FAILED.
CREATE TABLE IF NOT EXISTS backup_jobs (
    job_id UUID PRIMARY KEY,
    file_id UUID NOT NULL UNIQUE REFERENCES files(file_id),
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'RUNNING', 'VERIFIED', 'FAILED')),
    worker_id TEXT,
    attempts INT NOT NULL DEFAULT 0,
    lease_until TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Wallet accounts. The CHECK is a last line of defence: the API refuses an
-- overdraft first, but the database would also reject a negative balance.
CREATE TABLE IF NOT EXISTS accounts (
    account_id UUID PRIMARY KEY,
    run_id TEXT NOT NULL,
    owner_name TEXT NOT NULL,
    balance NUMERIC(14,2) NOT NULL CHECK (balance >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, owner_name)
);

-- One row per transfer. UNIQUE(run_id, idempotency_key) is what makes a
-- repeated request return the first transfer instead of moving money twice.
CREATE TABLE IF NOT EXISTS transfers (
    transfer_id UUID PRIMARY KEY,
    run_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    from_account UUID NOT NULL REFERENCES accounts(account_id),
    to_account UUID NOT NULL REFERENCES accounts(account_id),
    amount NUMERIC(14,2) NOT NULL CHECK (amount > 0),
    status TEXT NOT NULL CHECK (status IN ('POSTED', 'RECEIPT_PENDING', 'RECEIPT_READY')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, idempotency_key)
);

-- Double-entry ledger: every transfer has one DEBIT and one CREDIT.
CREATE TABLE IF NOT EXISTS ledger_entries (
    entry_id UUID PRIMARY KEY,
    transfer_id UUID NOT NULL REFERENCES transfers(transfer_id),
    account_id UUID NOT NULL REFERENCES accounts(account_id),
    direction TEXT NOT NULL CHECK (direction IN ('DEBIT', 'CREDIT')),
    amount NUMERIC(14,2) NOT NULL CHECK (amount > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ledger_transfer_idx ON ledger_entries(transfer_id);
CREATE INDEX IF NOT EXISTS ledger_account_idx ON ledger_entries(account_id);
