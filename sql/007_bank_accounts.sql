-- 007: bank accounts (chequing/savings CSV exports) in the same ledger as credit cards.
--
-- A bank account's withdrawals are spending just like card purchases, so they live in
-- `transactions` and every existing query (dashboard, budgets, anomalies, text-to-SQL)
-- picks them up with no change. What is new:
--
--   statements.kind        'card' (a monthly PDF) | 'bank' (one CSV export per account)
--   statements.account_label  'TD Chequing', 'TD Savings' -- cards leave this NULL
--   type 'transfer'        money that moved but was not spent: between the owner's own
--                          accounts, and deposits. Excluded from spend like 'payment'.
--   transactions.row_key   per-row dedupe, so re-importing a CSV whose period overlaps an
--                          earlier one adds only the new rows. NULL for card rows.
--
-- card_last4 is reused as "last 4 digits of the account" (00000-1234567 -> 4567), so the
-- existing CHECK still holds; `kind` is what separates a bank account from a card that
-- happens to end in the same four digits.

ALTER TABLE statements
    ADD COLUMN kind          text NOT NULL DEFAULT 'card' CHECK (kind IN ('card', 'bank')),
    ADD COLUMN account_label text;

ALTER TABLE transactions DROP CONSTRAINT transactions_type_check;
ALTER TABLE transactions ADD CONSTRAINT transactions_type_check
    CHECK (type IN ('purchase', 'payment', 'refund', 'fee', 'interest', 'transfer'));

-- UNIQUE ignores NULLs, so existing card rows (row_key IS NULL) are untouched and
-- unconstrained; only bank rows take part in dedupe.
ALTER TABLE transactions ADD COLUMN row_key text;
CREATE UNIQUE INDEX transactions_row_key_idx ON transactions (row_key);
