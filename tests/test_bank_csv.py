"""Bank account CSV parsing, classification and reconciliation.

Every fixture here is synthetic: no real account number or transaction is used.
"""

from datetime import date
from decimal import Decimal

import pytest

from ragplay.categorize import merchant_key
from ragplay.parsers import ParseError, bank_csv
from ragplay.validate import reconcile_csv

HEADER = ("Account Type,Account Number,Transaction Date,Cheque Number,"
          "Description 1,Description 2,CAD$,USD$")


@pytest.fixture(autouse=True)
def neutral_settings(monkeypatch):
    """Never read the developer's own .env: these settings are what is under test.
    Setting them in the environment also stops load_dotenv() overriding them."""
    monkeypatch.setenv("RAGPLAY_BANK_ISSUER", "")
    monkeypatch.setenv("RAGPLAY_OWN_NAMES", "")


def write_csv(tmp_path, *rows, name="export.csv", header=HEADER, bom=True):
    path = tmp_path / name
    text = "\n".join([header, *rows]) + "\n"
    path.write_text(("\ufeff" if bom else "") + text, encoding="utf-8")
    return path


def test_issuer_comes_from_the_environment(monkeypatch, tmp_path):
    """The CSV never names the bank, so it must not be guessed from the transactions."""
    path = write_csv(tmp_path, "Chequing,11111-5550000,1/5/2026,,INSURANCE TD INS/TD ASSUR,,-12.95,")
    monkeypatch.setenv("RAGPLAY_BANK_ISSUER", "RBC")
    [s] = bank_csv.parse(path)
    assert (s.issuer, s.account_label) == ("RBC", "RBC Chequing")
    monkeypatch.setenv("RAGPLAY_BANK_ISSUER", "")
    [s] = bank_csv.parse(path)
    assert s.issuer == bank_csv.DEFAULT_ISSUER


def test_detect_accepts_the_header_and_rejects_others():
    assert bank_csv.detect(HEADER)
    assert not bank_csv.detect("Date,Description,Amount")


def test_parses_rows_and_flips_the_sign(tmp_path):
    path = write_csv(
        tmp_path,
        "Chequing,11111-5550000,1/12/2026,,HYDRO BILL PMT TORONTO HYDRO,,-172.44,",
        "Chequing,11111-5550000,2/3/2026,,INSURANCE ACME ASSUR,,-189.73,",
    )
    [s] = bank_csv.parse(path)
    assert s.parser == "bank_csv" and s.issuer == bank_csv.DEFAULT_ISSUER
    assert s.card_last4 == "0000"              # last 4 digits only, never the full number
    assert s.account_label == f"{bank_csv.DEFAULT_ISSUER} Chequing"
    assert (s.period_start, s.period_end) == (date(2026, 1, 12), date(2026, 2, 3))
    # The export prints withdrawals negative; the ledger stores spending positive.
    assert [t.amount for t in s.transactions] == [Decimal("172.44"), Decimal("189.73")]
    assert [t.type for t in s.transactions] == ["purchase", "purchase"]
    assert s.transactions[0].post_date == s.transactions[0].txn_date


def test_quoted_commas_do_not_shift_the_columns(tmp_path):
    path = write_csv(
        tmp_path,
        'Savings,22222-7550000,1/14/2026,,"ONLINE BANKING PAYMENT - 1090 MASTERCARD, PC",,-2883.54,',
    )
    [s] = bank_csv.parse(path)
    [t] = s.transactions
    assert t.description == "ONLINE BANKING PAYMENT - 1090 MASTERCARD, PC"
    assert t.amount == Decimal("2883.54")


def test_own_names_come_from_the_environment(monkeypatch):
    """No real name is hard-coded: RAGPLAY_OWN_NAMES decides whose e-transfers are transfers."""
    monkeypatch.setenv("RAGPLAY_OWN_NAMES", "jane doe, J DOE")
    own = bank_csv.own_name_re()
    assert own.search("E-TRANSFER SENT JANE DOE(TD BANK) JM8RN7")          # case folded
    assert own.search("E-TRANSFER REQUEST FULFILLED  JANE   DOE FR29A3")   # spacing varies
    assert not own.search("E-TRANSFER SENT SAM SMITH PLUMBING HCCJ4P")
    assert bank_csv.classify_bank("E-TRANSFER SENT JANE DOE FR29A3") == "transfer"


def test_without_own_names_every_e_transfer_is_spending(monkeypatch):
    monkeypatch.setenv("RAGPLAY_OWN_NAMES", "")
    assert bank_csv.own_name_re() is None
    assert bank_csv.classify_bank("E-TRANSFER SENT JANE DOE FR29A3") == "purchase"


@pytest.mark.parametrize("description,expected", [
    # Paying a credit card: its purchases are already itemised, so this is not spending.
    ("ONLINE BANKING PAYMENT - 1090 MASTERCARD, PC", "payment"),
    ("MISC PAYMENT RBC CREDIT CARD", "payment"),
    ("MONTHLY FEE", "fee"),
    ("OVERDRAFT HANDLING FEE 1 @ $ 5.00", "fee"),
    ("OVERDRAFT INTEREST", "interest"),
    # Between the owner's own accounts: not spending.
    ("E-TRANSFER SENT JANE DOE(TD BANK) JM8RN7", "transfer"),
    ("E-TRANSFER REQUEST FULFILLED JANE DOE FR29A3", "transfer"),
    # Paid to someone else, or out of the account: spending.
    ("E-TRANSFER SENT SAM SMITH PLUMBING HCCJ4P", "purchase"),
    ("SCHEDULED PAYMENT ONLINE TRANSFER", "purchase"),
    ("ONLINE TRANSFER TO DEPOSIT ACCOUNT-5765", "purchase"),
    ("HYDRO BILL PMT TORONTO HYDRO", "purchase"),
    ("PAD CCRA CANADA", "purchase"),
])
def test_classification_rules(description, expected, monkeypatch):
    monkeypatch.setenv("RAGPLAY_OWN_NAMES", "JANE DOE")   # not whatever .env happens to hold
    assert bank_csv.classify_bank(description) == expected


def test_deposits_are_recorded_but_never_spend(tmp_path):
    path = write_csv(tmp_path, "Chequing,11111-5550000,3/2/2026,,PAYROLL DEPOSIT,,1500.00,")
    [s] = bank_csv.parse(path)
    [t] = s.transactions
    assert t.type == "transfer" and t.amount == Decimal("-1500.00")


def test_one_statement_per_account_in_the_file(tmp_path):
    path = write_csv(
        tmp_path,
        "Chequing,11111-5550000,1/5/2026,,MONTHLY FEE,,-12.95,",
        "Savings,22222-7550000,1/6/2026,,MONTHLY FEE,,-4.00,",
    )
    out = bank_csv.parse(path)
    assert sorted(s.card_last4 for s in out) == ["0000", "0000"]
    b = bank_csv.DEFAULT_ISSUER
    assert sorted(s.account_label for s in out) == [f"{b} Chequing", f"{b} Savings"]


def test_cheque_number_and_second_description_are_kept(tmp_path):
    path = write_csv(
        tmp_path,
        "Chequing,11111-5550000,1/5/2026,0241,CHEQUE,ROOF REPAIR,-850.00,",
    )
    [s] = bank_csv.parse(path)
    assert s.transactions[0].description == "CHEQUE ROOF REPAIR CHEQUE 0241"


@pytest.mark.parametrize("row,message", [   # messages are regexes: '$' must be escaped
    ("Chequing,11111-5550000,1/5/2026,,NO AMOUNT,,,", r"no CAD\$ amount"),
    ("Chequing,11111-5550000,1/5/2026,,USD ONLY,,,-20.00", r"USD\$ -20\.00 is not supported"),
    ("Chequing,11111-5550000,2026-01-05,,BAD DATE,,-1.00,", "bad date"),
    ("Chequing,11111-5550000,1/5/2026,,BAD AMOUNT,,xyz,", "bad amount"),
    ("Chequing,11111-5550000,1/5/2026,,,,-1.00,", "no description"),
])
def test_bad_rows_fail_loudly(tmp_path, row, message):
    path = write_csv(tmp_path, row)
    with pytest.raises(ParseError, match=message):
        bank_csv.parse(path)


def test_a_file_that_is_not_an_export_is_rejected(tmp_path):
    path = write_csv(tmp_path, "1/5/2026,coffee,-4.50", header="Date,Description,Amount")
    with pytest.raises(ParseError, match="not a bank account CSV export"):
        bank_csv.parse(path)


def test_reconcile_csv_passes_on_a_clean_file(tmp_path):
    path = write_csv(
        tmp_path,
        "Chequing,11111-5550000,1/5/2026,,MONTHLY FEE,,-12.95,",
        "Savings,22222-7550000,1/6/2026,,HYDRO BILL PMT TORONTO HYDRO,,-172.44,",
    )
    assert reconcile_csv(bank_csv.parse(path), bank_csv.read_rows(path)) == []


def test_reconcile_csv_catches_a_lost_row(tmp_path):
    path = write_csv(
        tmp_path,
        "Chequing,11111-5550000,1/5/2026,,MONTHLY FEE,,-12.95,",
        "Chequing,11111-5550000,1/6/2026,,HYDRO BILL PMT TORONTO HYDRO,,-172.44,",
    )
    statements = bank_csv.parse(path)
    statements[0].transactions.pop()          # simulate a parser dropping a line
    errors = reconcile_csv(statements, bank_csv.read_rows(path))
    assert any("row count" in e for e in errors)
    assert any("total" in e for e in errors)


@pytest.mark.parametrize("raw,key", [
    ("ONLINE BANKING PAYMENT - 9499 ENBRIDGE GAS IN", "ENBRIDGE GAS"),
    ("E-TRANSFER SENT SAM SMITH PLUMBING HCCJ4P", "SAM SMITH PLUMBING"),
    ("E-TRANSFER SENT ALEX LEE ONTARIO ROOFING QRKLQ8", "ALEX LEE ONTARIO ROOFING"),
    # An all-letter confirmation code must be stripped too, or one payee splits in two.
    ("E-TRANSFER SENT ALEX LEE ONTARIO ROOFING NTJSEF", "ALEX LEE ONTARIO ROOFING"),
    # ...but a 6-letter word is only a code at the end of an e-transfer.
    ("ONLINE BANKING PAYMENT - 1621 CITY OF TORONTO", "CITY OF TORONTO"),
    ("HYDRO BILL PMT CITY HYDRO ROOFING", "CITY HYDRO ROOFING"),
    ("HYDRO BILL PMT TORONTO HYDRO", "TORONTO HYDRO"),
    ("PAD CCRA CANADA", "CCRA CANADA"),
    # Card descriptors must be unaffected by the bank cleanup.
    ("SQ *BLUE BOTTLE COF 0423 OAKLAND CA", "BLUE BOTTLE COF OAKLAND"),
    ("STARBUCKS STORE 12345 TORONTO ON", "STARBUCKS STORE TORONTO"),
])
def test_merchant_key_strips_bank_wrapping(raw, key):
    assert merchant_key(raw) == key
