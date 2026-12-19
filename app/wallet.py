"""Wallet repository: accounts, atomic transfers and the double-entry ledger.

The one rule that matters: a transfer's balance check, both balance updates,
the transfer row, its two ledger entries and its PENDING receipt record are
written in ONE database transaction. Either all of them commit or none do.
"""
import uuid
from dataclasses import dataclass
from decimal import Decimal

import psycopg

from .config import settings
from .db import connect, run_in_transaction


class AccountNotFound(Exception):
    pass


class InsufficientBalance(Exception):
    pass


class IdempotencyConflict(Exception):
    """The key was already used for a different sender, receiver or amount."""


class DuplicateOwner(Exception):
    pass


@dataclass
class TransferResult:
    transfer: dict
    receipt: dict | None
    created: bool  # False when an earlier request with the same key is replayed


# --- accounts ----------------------------------------------------------------

def create_account(owner_name: str, initial_balance: Decimal) -> uuid.UUID:
    account_id = uuid.uuid4()
    try:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO accounts(account_id,run_id,owner_name,balance) "
                "VALUES (%s,%s,%s,%s)",
                (account_id, settings.run_id, owner_name, initial_balance),
            )
            conn.commit()
    except psycopg.errors.UniqueViolation as exc:
        raise DuplicateOwner(owner_name) from exc
    return account_id


def list_accounts() -> list[dict]:
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT account_id, owner_name, balance FROM accounts "
            "WHERE run_id=%s ORDER BY owner_name",
            (settings.run_id,),
        )
        return cur.fetchall()


# --- transfers ---------------------------------------------------------------

def _transfer_by_key(cur, idempotency_key: str) -> dict | None:
    cur.execute(
        "SELECT * FROM transfers WHERE run_id=%s AND idempotency_key=%s",
        (settings.run_id, idempotency_key),
    )
    return cur.fetchone()


def _replay(existing: dict, from_account, to_account, amount: Decimal) -> uuid.UUID:
    """Same key again: return the first transfer, but only for the same request."""
    if (existing["from_account"], existing["to_account"], existing["amount"]) != (
        from_account, to_account, amount
    ):
        raise IdempotencyConflict(existing["transfer_id"])
    return existing["transfer_id"]


def create_transfer(from_account: uuid.UUID, to_account: uuid.UUID, amount: Decimal,
                    idempotency_key: str) -> TransferResult:
    def work(conn) -> tuple[uuid.UUID, bool]:
        with conn.cursor() as cur:
            # 1. Idempotency: a key we have seen returns the first transfer.
            existing = _transfer_by_key(cur, idempotency_key)
            if existing:
                return _replay(existing, from_account, to_account, amount), False

            # 2. Lock both account rows, always in account_id order, so two
            #    transfers between the same pair cannot deadlock each other.
            cur.execute(
                "SELECT account_id, balance FROM accounts "
                "WHERE account_id IN (%s,%s) AND run_id=%s "
                "ORDER BY account_id FOR UPDATE",
                (from_account, to_account, settings.run_id),
            )
            rows = {row["account_id"]: row for row in cur.fetchall()}
            if len(rows) != 2:
                raise AccountNotFound()

            # 3. Check the balance while holding the lock: nobody else can
            #    spend the same credits between this check and the UPDATE.
            if rows[from_account]["balance"] < amount:
                raise InsufficientBalance()

            # 4. Move the money, record the transfer, two ledger entries and
            #    the receipt placeholder. One commit for all of it.
            transfer_id, receipt_file_id = uuid.uuid4(), uuid.uuid4()
            cur.execute("UPDATE accounts SET balance=balance-%s WHERE account_id=%s",
                        (amount, from_account))
            cur.execute("UPDATE accounts SET balance=balance+%s WHERE account_id=%s",
                        (amount, to_account))
            cur.execute(
                "INSERT INTO transfers(transfer_id,run_id,idempotency_key,"
                "from_account,to_account,amount,status) "
                "VALUES (%s,%s,%s,%s,%s,%s,'RECEIPT_PENDING')",
                (transfer_id, settings.run_id, idempotency_key,
                 from_account, to_account, amount),
            )
            for account_id, direction in ((from_account, "DEBIT"), (to_account, "CREDIT")):
                cur.execute(
                    "INSERT INTO ledger_entries(entry_id,transfer_id,account_id,"
                    "direction,amount) VALUES (%s,%s,%s,%s,%s)",
                    (uuid.uuid4(), transfer_id, account_id, direction, amount),
                )
            cur.execute(
                "INSERT INTO files(file_id,run_id,owner_name,original_name,"
                "file_kind,transfer_id,status) "
                "VALUES (%s,%s,'wallet-service',%s,'RECEIPT',%s,'PENDING')",
                (receipt_file_id, settings.run_id, f"receipt-{transfer_id}.json",
                 transfer_id),
            )
            return transfer_id, True

    try:
        transfer_id, created = run_in_transaction(work)
    except psycopg.errors.UniqueViolation:
        # Two requests with the same new key raced; the other one committed
        # first. Ours rolled back completely, so return theirs.
        with connect() as conn, conn.cursor() as cur:
            transfer_id = _replay(_transfer_by_key(cur, idempotency_key),
                                  from_account, to_account, amount)
        created = False
    transfer, receipt = get_transfer(transfer_id)
    return TransferResult(transfer, receipt, created)


def get_transfer(transfer_id) -> tuple[dict | None, dict | None]:
    """The transfer row and its receipt file row (either may be None)."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM transfers WHERE transfer_id=%s AND run_id=%s",
                    (transfer_id, settings.run_id))
        transfer = cur.fetchone()
        if not transfer:
            return None, None
        cur.execute("SELECT * FROM files WHERE transfer_id=%s", (transfer_id,))
        return transfer, cur.fetchone()


def ledger_for(transfer_id) -> list[dict]:
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT l.entry_id, l.account_id, l.direction, l.amount "
            "FROM ledger_entries l JOIN transfers t USING (transfer_id) "
            "WHERE l.transfer_id=%s AND t.run_id=%s ORDER BY l.direction",
            (transfer_id, settings.run_id),
        )
        return cur.fetchall()


# --- reconciliation (B7) -----------------------------------------------------

def reconcile() -> dict:
    """Total balance for this run, and every transfer whose ledger is not
    exactly one DEBIT plus one CREDIT of the transfer amount."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS accounts, coalesce(sum(balance),0) AS total_balance "
            "FROM accounts WHERE run_id=%s",
            (settings.run_id,),
        )
        totals = cur.fetchone()
        cur.execute(
            "SELECT t.transfer_id, count(l.entry_id) AS entries, "
            " count(*) FILTER (WHERE l.direction='DEBIT') AS debits, "
            " count(*) FILTER (WHERE l.direction='CREDIT') AS credits "
            "FROM transfers t LEFT JOIN ledger_entries l ON l.transfer_id=t.transfer_id "
            " AND l.amount=t.amount "
            "WHERE t.run_id=%s GROUP BY t.transfer_id "
            "HAVING count(l.entry_id)<>2 "
            " OR count(*) FILTER (WHERE l.direction='DEBIT')<>1 "
            " OR count(*) FILTER (WHERE l.direction='CREDIT')<>1",
            (settings.run_id,),
        )
        broken = cur.fetchall()
        cur.execute("SELECT count(*) AS n FROM transfers WHERE run_id=%s", (settings.run_id,))
        transfers = cur.fetchone()["n"]
    return {"accounts": totals["accounts"], "total_balance": totals["total_balance"],
            "transfers": transfers, "unbalanced_transfers": broken}
