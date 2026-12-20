"""Ingest into the ragplay_test schema (synthetic data only; needs .env and LAN access)."""

import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from ragplay import db, ingest, stats
from ragplay.parsers import acme

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def pdfs(tmp_path_factory):
    out = tmp_path_factory.mktemp("fake")
    subprocess.run(
        [sys.executable, ROOT / "scripts/make_fake_statements.py", "--months", "2",
         "--end", "2026-01", "--out", out],
        check=True, capture_output=True,
    )
    return sorted(out.glob("*.pdf"))


@pytest.fixture
def conn():
    db.migrate(db.TEST_SCHEMA)
    c = db.connect_owner(db.TEST_SCHEMA)
    c.autocommit = True
    assert c.execute("SELECT current_schema()").fetchone()[0] == db.TEST_SCHEMA
    c.execute("TRUNCATE statements CASCADE")
    yield c
    c.execute("TRUNCATE statements CASCADE")
    c.close()


def test_ingest_loads_and_is_idempotent(conn, pdfs):
    first = [ingest.ingest_file(conn, p) for p in pdfs]
    assert [r.status for r in first] == ["loaded"] * len(pdfs)
    n = conn.execute("SELECT count(*) FROM transactions").fetchone()[0]
    assert n == sum(r.transactions for r in first)

    again = [ingest.ingest_file(conn, p) for p in pdfs]
    assert [r.status for r in again] == ["skipped"] * len(pdfs)
    assert conn.execute("SELECT count(*) FROM transactions").fetchone()[0] == n


def test_db_totals_match_statement(conn, pdfs):
    for p in pdfs:
        ingest.ingest_file(conn, p)
    rows = conn.execute("""
        SELECT s.id, s.previous_balance + sum(t.amount) = s.closing_balance,
               sum(t.amount) FILTER (WHERE t.type = 'purchase') = s.total_purchases
        FROM statements s JOIN transactions t ON t.statement_id = s.id GROUP BY s.id""").fetchall()
    assert rows and all(ok1 and ok2 for _, ok1, ok2 in rows)


def test_failed_reconcile_inserts_nothing(conn, pdfs, monkeypatch):
    real_parse = acme.parse

    def drop_a_row(pages):
        s = real_parse(pages)
        s.transactions.pop()
        return s

    monkeypatch.setattr(acme, "parse", drop_a_row)
    r = ingest.ingest_file(conn, pdfs[0])
    assert r.status == "failed" and r.errors
    assert conn.execute("SELECT count(*) FROM statements").fetchone()[0] == 0


def test_insert_error_rolls_back_whole_statement(conn, pdfs, monkeypatch):
    """A failure after the statement row is written must leave no partial statement."""
    real_insert = ingest.insert_statement

    def fail_midway(c, *a):
        real_insert(c, *a)
        raise RuntimeError("boom")

    monkeypatch.setattr(ingest, "insert_statement", fail_midway)
    with pytest.raises(RuntimeError):
        ingest.ingest_file(conn, pdfs[0])
    assert conn.execute("SELECT count(*) FROM statements").fetchone()[0] == 0


# --- bank account CSV exports -------------------------------------------------------------
# Synthetic rows only: no real account number or transaction appears here.

BANK_HEADER = ("Account Type,Account Number,Transaction Date,Cheque Number,"
               "Description 1,Description 2,CAD$,USD$")
JANUARY = [
    "Chequing,11111-5550000,1/12/2026,,HYDRO BILL PMT TORONTO HYDRO,,-172.44,",
    "Chequing,11111-5550000,1/12/2026,,INSURANCE ACME ASSUR,,-189.73,",
    "Chequing,11111-5550000,1/12/2026,,INSURANCE ACME ASSUR,,-119.53,",
    "Chequing,11111-5550000,1/23/2026,,MONTHLY FEE,,-12.95,",
    "Chequing,11111-5550000,1/28/2026,,MISC PAYMENT RBC CREDIT CARD,,-2000.00,",
]
FEBRUARY = ["Chequing,11111-5550000,2/14/2026,,HYDRO BILL PMT TORONTO HYDRO,,-168.10,"]


def write_bank_csv(path, rows):
    path.write_text("\ufeff" + "\n".join([BANK_HEADER, *rows]) + "\n", encoding="utf-8")
    return path


def test_bank_csv_loads_with_the_ledger_sign_convention(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("RAGPLAY_BANK_ISSUER", "Testbank")   # not the developer's own .env
    r = ingest.ingest_file(conn, write_bank_csv(tmp_path / "jan.csv", JANUARY))
    assert r.status == "loaded" and r.transactions == 5 and r.duplicates == 0

    kind, label, last4 = conn.execute(
        "SELECT kind, account_label, card_last4 FROM statements").fetchone()
    assert (kind, label, last4) == ("bank", "Testbank Chequing", "0000")

    by_type = dict(conn.execute("SELECT type, count(*) FROM transactions GROUP BY 1"))
    assert by_type == {"purchase": 3, "fee": 1, "payment": 1}
    # Withdrawals are stored positive, as card purchases are.
    assert conn.execute("SELECT min(amount) FROM transactions").fetchone()[0] > 0
    # Paying the credit card must not count as spending.
    spent = conn.execute(f"SELECT sum(amount) FROM transactions WHERE {stats.SPEND}").fetchone()[0]
    assert spent == Decimal("481.70")


def test_bank_csv_reimport_is_idempotent(conn, tmp_path):
    path = write_bank_csv(tmp_path / "jan.csv", JANUARY)
    assert ingest.ingest_file(conn, path).status == "loaded"
    again = ingest.ingest_file(conn, path)
    assert again.status == "skipped"
    assert conn.execute("SELECT count(*) FROM transactions").fetchone()[0] == 5


def test_overlapping_export_adds_only_the_new_rows(conn, tmp_path):
    """Next month's export repeats the period already loaded, plus the new rows."""
    ingest.ingest_file(conn, write_bank_csv(tmp_path / "jan.csv", JANUARY))
    r = ingest.ingest_file(conn, write_bank_csv(tmp_path / "jan-feb.csv", JANUARY + FEBRUARY))
    assert r.status == "loaded"
    assert (r.transactions, r.duplicates) == (1, 5)
    assert conn.execute("SELECT count(*) FROM transactions").fetchone()[0] == 6


def test_same_charge_twice_in_one_day_is_kept(conn, tmp_path):
    """Two identical rows on one day are a real repeat, not a duplicate to swallow."""
    twice = ["Chequing,11111-5550000,1/12/2026,,PARKING LOT 7,,-15.00,"] * 2
    r = ingest.ingest_file(conn, write_bank_csv(tmp_path / "dup.csv", twice))
    assert r.transactions == 2 and r.duplicates == 0


def test_bank_csv_that_does_not_reconcile_inserts_nothing(conn, tmp_path, monkeypatch):
    from ragplay.parsers import bank_csv

    real_parse = bank_csv.parse

    def drop_a_row(path):
        out = real_parse(path)
        out[0].transactions.pop()
        return out

    monkeypatch.setattr(bank_csv, "parse", drop_a_row)
    r = ingest.ingest_file(conn, write_bank_csv(tmp_path / "jan.csv", JANUARY))
    assert r.status == "failed" and r.errors
    assert conn.execute("SELECT count(*) FROM statements").fetchone()[0] == 0
