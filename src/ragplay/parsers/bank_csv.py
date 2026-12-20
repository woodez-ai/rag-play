"""Parser for bank account CSV exports (chequing and savings).

The layout below is what RBC and TD both export; the file itself never names the bank,
so the name shown in the app comes from RAGPLAY_BANK_ISSUER in .env (see issuer()).

Unlike the card parsers this reads a CSV, not a PDF, so it takes a path rather than pages
and can return more than one statement: one per account number in the file.

Layout (header row, UTF-8 with BOM):

    Account Type,Account Number,Transaction Date,Cheque Number,Description 1,Description 2,CAD$,USD$
    Chequing,00000-1234567,1/12/2026,,INSURANCE ACME ASSUR,,-189.73,

Sign: the export is negative for money leaving the account. The ledger's convention
(sql/001_schema.sql) is the opposite — spending is positive — so amounts are negated on
the way in. A positive row (a deposit) becomes a negative `transfer`, which is stored but
never counted as spend.

Only the last 4 digits of the account number are kept, as with card numbers.
"""

import csv
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from dotenv import load_dotenv

from ragplay.parsers import ParsedStatement, ParsedTxn, ParseError

HEADER = ("Account Type", "Account Number", "Transaction Date", "Description 1", "CAD$")
DATE_FMT = "%m/%d/%Y"
DEFAULT_ISSUER = "Bank"


def issuer() -> str:
    """The bank's name for the dashboard, from RAGPLAY_BANK_ISSUER in .env (e.g. "RBC").

    A CSV export carries the account type and number but never the bank, and guessing it
    from the transaction descriptors gets it wrong: an account full of "TD INSURANCE"
    payments can be an RBC account.
    """
    load_dotenv(Path(__file__).resolve().parents[3] / ".env")
    return os.environ.get("RAGPLAY_BANK_ISSUER", "").strip() or DEFAULT_ISSUER

# Ordered: first match wins. Everything that falls through is spending.
#
# Deliberately NOT here, so they stay 'purchase' and count as spend:
#   ONLINE TRANSFER TO ..., SCHEDULED PAYMENT ONLINE TRANSFER -- money left the account
#   E-TRANSFER SENT <someone else>                            -- paid to another person
# Move a pattern into this list to stop it counting; that is the only edit needed.
BANK_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bOVERDRAFT\s+INTEREST\b"), "interest"),
    (re.compile(r"\bMONTHLY\s+FEE\b|\bOVERDRAFT\s+HANDLING\s+FEE\b|\bSERVICE\s+CHARGE\b"), "fee"),
    (re.compile(r"\bMASTERCARD\b|\bCREDIT\s+CARD\b|\bVISA\b|\bAMEX\b"), "payment"),
]


def own_names() -> tuple[str, ...]:
    """Names the bank prints for the account holder, from RAGPLAY_OWN_NAMES in .env, comma
    separated (e.g. "JANE DOE,J DOE"). An e-transfer naming one of them moved money between
    the owner's own accounts, so it is a transfer rather than spending. Left unset, every
    e-transfer counts as spending. Kept out of the code so no real name is committed.
    """
    load_dotenv(Path(__file__).resolve().parents[3] / ".env")
    return tuple(n.strip().upper() for n in os.environ.get("RAGPLAY_OWN_NAMES", "").split(",")
                 if n.strip())


def own_name_re() -> re.Pattern[str] | None:
    names = own_names()
    if not names:
        return None
    # Escape each word and rejoin: re.escape() escapes the space itself, so escaping
    # the whole name and then substituting leaves a literal backslash in the pattern.
    alternatives = "|".join(r"\s+".join(re.escape(w) for w in n.split()) for n in names)
    return re.compile(r"\bE-?TRANSFER\b.*\b(?:" + alternatives + r")\b")


@dataclass
class Row:
    """One CSV line, kept so reconcile_csv() can check the parse against the file."""
    account: str
    account_type: str
    txn_date: date
    description: str
    cad: Decimal          # as printed: negative for a withdrawal


def detect(header_line: str) -> bool:
    return all(col in header_line for col in HEADER)


def classify_bank(description: str, own: re.Pattern[str] | None = None) -> str:
    """Which transaction type a bank row is. Deposits are handled by the caller.
    `own` is own_name_re(); passed in so it is built once per file, not per row."""
    d = " ".join(description.upper().split())
    for pattern, kind in BANK_RULES:
        if pattern.search(d):
            return kind
    own = own_name_re() if own is None else own
    if own is not None and own.search(d):
        return "transfer"
    return "purchase"


def _last4(account_number: str) -> str:
    digits = re.sub(r"\D", "", account_number)
    if len(digits) < 4:
        raise ParseError(f"account number has fewer than 4 digits: {account_number!r}")
    return digits[-4:]


def read_rows(path: Path) -> list[Row]:
    """Every data line of the CSV, in file order. Raises ParseError on anything unexpected."""
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)          # quoted commas are common in Description 1
        if reader.fieldnames is None or not detect(",".join(reader.fieldnames)):
            raise ParseError(f"{path.name}: not a bank account CSV export "
                             f"(header: {reader.fieldnames})")
        rows: list[Row] = []
        for n, r in enumerate(reader, start=2):   # line 1 is the header
            if not any((v or "").strip() for v in r.values()):
                continue                           # blank line
            cad, usd = (r.get("CAD$") or "").strip(), (r.get("USD$") or "").strip()
            if not cad:
                # A USD-only row would silently understate spend if it were skipped.
                raise ParseError(f"{path.name} line {n}: no CAD$ amount"
                                 + (f" (USD$ {usd} is not supported)" if usd else ""))
            try:
                amount = Decimal(cad.replace(",", "").replace("$", ""))
            except InvalidOperation:
                raise ParseError(f"{path.name} line {n}: bad amount {cad!r}") from None
            raw_date = (r.get("Transaction Date") or "").strip()
            try:
                when = datetime.strptime(raw_date, DATE_FMT).date()
            except ValueError:
                raise ParseError(f"{path.name} line {n}: bad date {raw_date!r} "
                                 f"(expected M/D/YYYY)") from None
            desc = " ".join(part for part in (
                (r.get("Description 1") or "").strip(),
                (r.get("Description 2") or "").strip(),
            ) if part)
            cheque = (r.get("Cheque Number") or "").strip()
            if cheque:
                desc = f"{desc} CHEQUE {cheque}".strip()
            if not desc:
                raise ParseError(f"{path.name} line {n}: no description")
            rows.append(Row(
                account=(r.get("Account Number") or "").strip(),
                account_type=(r.get("Account Type") or "").strip() or "Account",
                txn_date=when, description=desc, cad=amount,
            ))
    if not rows:
        raise ParseError(f"{path.name}: no data rows")
    return rows


def parse(path: Path) -> list[ParsedStatement]:
    """One ParsedStatement per account number in the file."""
    rows = read_rows(path)
    by_account: dict[str, list[Row]] = {}
    for row in rows:
        by_account.setdefault(row.account, []).append(row)

    own = own_name_re()
    bank = issuer()
    out: list[ParsedStatement] = []
    for account, account_rows in by_account.items():
        last4 = _last4(account)
        txns = []
        for row in account_rows:
            if row.cad > 0:                   # a deposit: recorded, never counted as spend
                kind = "transfer"
            else:
                kind = classify_bank(row.description, own)
            txns.append(ParsedTxn(
                txn_date=row.txn_date, post_date=row.txn_date, description=row.description,
                amount=-row.cad,              # withdrawal (negative) -> positive spend
                type=kind, card_last4=last4,
            ))
        dates = [t.txn_date for t in txns]

        def total(*kinds: str) -> Decimal:
            return sum((t.amount for t in txns if t.type in kinds), Decimal("0.00"))

        out.append(ParsedStatement(
            parser="bank_csv", issuer=bank, card_last4=last4,
            account_label=f"{bank} {account_rows[0].account_type}".strip(),
            period_start=min(dates), period_end=max(dates),
            previous_balance=Decimal("0.00"),       # a CSV export carries no balances
            new_balance=Decimal("0.00"),
            payments_credits=-total("payment", "refund", "transfer"),
            purchases=total("purchase"), cash_advances=Decimal("0.00"),
            interest=total("interest"), fees=total("fee"),
            transactions=txns,
        ))
    return out
