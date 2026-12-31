-- Миграция кошелька на реляционные таблицы PostgreSQL (Supabase SQL Editor).
-- Выполнять один раз; данные из mono_kv (wallet:*) можно перенести отдельным скриптом.
-- После применения переключить ServerWalletStore на вызов /rest/v1/rpc/wallet_apply.

CREATE TABLE IF NOT EXISTS users (
  id text PRIMARY KEY,
  created_at bigint NOT NULL
);
CREATE TABLE IF NOT EXISTS user_identities (
  id text PRIMARY KEY,
  user_id text NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  provider text NOT NULL,
  provider_user_id text NOT NULL,
  linked_at bigint NOT NULL,
  UNIQUE (provider, provider_user_id)
);
CREATE INDEX IF NOT EXISTS idx_identities_user ON user_identities(user_id);

CREATE TABLE IF NOT EXISTS coin_wallets (
  user_id text PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  balance bigint NOT NULL DEFAULT 0 CHECK (balance >= 0),
  coin_debt bigint NOT NULL DEFAULT 0 CHECK (coin_debt >= 0),
  updated_at bigint NOT NULL
);

CREATE TABLE IF NOT EXISTS coin_ledger (
  id text PRIMARY KEY,
  user_id text NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  operation_type text NOT NULL,
  amount bigint NOT NULL,
  balance_after bigint NOT NULL,
  reference_id text,
  source text,
  created_at bigint NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ledger_user_time ON coin_ledger(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS coin_packages (
  id text PRIMARY KEY,
  coins_amount integer NOT NULL,
  web_price numeric,
  web_currency text NOT NULL DEFAULT 'RUB',
  telegram_stars_price integer,
  is_active boolean NOT NULL DEFAULT false,
  updated_at bigint
);

CREATE TABLE IF NOT EXISTS payment_orders (
  id text PRIMARY KEY,
  user_id text NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  package_id text NOT NULL REFERENCES coin_packages(id),
  provider text NOT NULL,
  amount numeric NOT NULL,
  currency text NOT NULL,
  coins_amount integer NOT NULL,
  status text NOT NULL CHECK (status IN
    ('pending','processing','paid','failed','cancelled','refunded','partially_refunded')),
  provider_payment_id text,
  payment_url text,
  charge_id text,
  created_at bigint NOT NULL,
  paid_at bigint
);
CREATE INDEX IF NOT EXISTS idx_orders_user_time ON payment_orders(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS payment_transactions (
  id text PRIMARY KEY,
  order_id text NOT NULL REFERENCES payment_orders(id) ON DELETE CASCADE,
  provider text NOT NULL,
  provider_transaction_id text NOT NULL UNIQUE,
  provider_payload jsonb,
  status text NOT NULL,
  created_at bigint NOT NULL
);

CREATE TABLE IF NOT EXISTS payment_refunds (
  id text PRIMARY KEY,
  order_id text NOT NULL REFERENCES payment_orders(id) ON DELETE CASCADE,
  user_id text NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  provider_refund_id text NOT NULL UNIQUE,
  amount numeric NOT NULL,
  status text NOT NULL,
  needs_review boolean NOT NULL DEFAULT false,
  reviewed boolean NOT NULL DEFAULT false,
  created_at bigint NOT NULL
);

CREATE TABLE IF NOT EXISTS wallet_emails (
  user_id text PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  email text NOT NULL,
  updated_at bigint NOT NULL
);

-- Атомарное изменение кошелька + запись в журнал под блокировкой строки.
CREATE OR REPLACE FUNCTION wallet_apply(
  p_user_id text, p_kind text, p_amount bigint,
  p_source text DEFAULT '', p_ref text DEFAULT '', p_op_type text DEFAULT ''
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE
  w coin_wallets%ROWTYPE;
  v_repay bigint := 0;
  v_new_bal bigint;
  v_op text;
BEGIN
  SELECT * INTO w FROM coin_wallets WHERE user_id = p_user_id FOR UPDATE;
  IF NOT FOUND THEN
    INSERT INTO coin_wallets(user_id, balance, coin_debt, updated_at)
    VALUES (p_user_id, 0, 0, (extract(epoch from now())::bigint)) RETURNING * INTO w;
  END IF;
  v_op := COALESCE(NULLIF(p_op_type, ''), p_kind);
  IF p_kind = 'credit' AND p_amount > 0 THEN
    v_repay := LEAST(w.coin_debt, p_amount);
    w.coin_debt := w.coin_debt - v_repay;
    IF v_repay > 0 THEN
      INSERT INTO coin_ledger(id,user_id,operation_type,amount,balance_after,reference_id,source,created_at)
      VALUES ('op_' || gen_random_uuid()::text, p_user_id, 'debt_repayment', -v_repay, w.balance, p_ref, p_source,
              (extract(epoch from now())::bigint));
    END IF;
    v_new_bal := w.balance + (p_amount - v_repay);
  ELSIF p_kind = 'debit' AND p_amount > 0 THEN
    IF w.coin_debt > 0 OR w.balance < p_amount THEN
      RETURN jsonb_build_object('ok', false, 'error',
        CASE WHEN w.coin_debt > 0 THEN 'debt_blocked' ELSE 'insufficient_coins' END,
        'balance', w.balance, 'debt', w.coin_debt);
    END IF;
    v_new_bal := w.balance - p_amount;
  ELSE
    RETURN jsonb_build_object('ok', false, 'error', 'bad_args', 'balance', w.balance);
  END IF;
  UPDATE coin_wallets SET balance = v_new_bal, coin_debt = w.coin_debt,
                          updated_at = (extract(epoch from now())::bigint)
  WHERE user_id = p_user_id;
  INSERT INTO coin_ledger(id,user_id,operation_type,amount,balance_after,reference_id,source,created_at)
  VALUES ('op_' || gen_random_uuid()::text, p_user_id, v_op,
          CASE WHEN p_kind = 'credit' THEN p_amount ELSE -p_amount END,
          v_new_bal, p_ref, p_source, (extract(epoch from now())::bigint));
  RETURN jsonb_build_object('ok', true, 'balance', v_new_bal, 'debt', w.coin_debt);
END; $$;

-- Доступ через PostgREST (service_role всё может; анонимным вызов запрещён):
REVOKE ALL ON FUNCTION wallet_apply(text,text,bigint,text,text,text) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION wallet_apply(text,text,bigint,text,text,text) TO service_role;
