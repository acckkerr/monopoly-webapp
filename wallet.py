#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified Coin Wallet: единый аккаунт, кошелёк, журнал и заказы для Web и Telegram.

Хранилище абстрагировано от БД: server.py передаёт адаптер с load(name)/save(name, dict),
который использует существующий CAS-слой Supabase mono_kv (документы wallet:*).
Все изменения баланса идут ТОЛЬКО через CoinWalletService под одним RLock.
Донатные монеты не связаны с деньгами внутри партии.
"""
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from urllib.parse import parse_qsl

PACKAGE_SIZES = (1000, 5000, 10000, 25000, 50000, 100000)
# Подтверждённые владельцем цены (серверный источник истины; env COIN_PACKAGES_CONFIG переопределяет).
APPROVED_PACKAGES = {
    "1000":   {"web_price": 49,   "web_currency": "RUB", "telegram_stars_price": 25,   "is_active": True},
    "5000":   {"web_price": 199,  "web_currency": "RUB", "telegram_stars_price": 100,  "is_active": True},
    "10000":  {"web_price": 349,  "web_currency": "RUB", "telegram_stars_price": 175,  "is_active": True},
    "25000":  {"web_price": 799,  "web_currency": "RUB", "telegram_stars_price": 400,  "is_active": True},
    "50000":  {"web_price": 1449, "web_currency": "RUB", "telegram_stars_price": 725,  "is_active": True},
    "100000": {"web_price": 2699, "web_currency": "RUB", "telegram_stars_price": 1350, "is_active": True},
}
ORDER_STATUSES = ("pending", "processing", "paid", "failed", "cancelled", "refunded", "partially_refunded")


def _now():
    return int(time.time())


def _new_id(prefix):
    return prefix + "_" + secrets.token_hex(10)


class MemoryStore:
    """Для юнит-тестов: та же семантика, что и CAS-документы в mono_kv."""
    def __init__(self):
        self.docs = {}
        self.lock = threading.RLock()

    def load(self, name):
        with self.lock:
            return json.loads(json.dumps(self.docs.get(name) or {}))

    def save(self, name, data):
        with self.lock:
            self.docs[name] = json.loads(json.dumps(data))
            return True


class CoinWalletService:
    def __init__(self, store, secret="monopoly-wallet"):
        self.store = store
        self.secret = secret
        self.lock = threading.RLock()

    # ---------- базовые документы ----------
    def _get(self, doc, key):
        with self.lock:
            return (self.store.load(doc).get(str(key)) or {})

    def _put(self, doc, key, value):
        with self.lock:
            all_rows = self.store.load(doc)
            all_rows[str(key)] = value
            self.store.save(doc, all_rows)

    def _all(self, doc):
        with self.lock:
            return self.store.load(doc)

    # ---------- пользователи и идентичности ----------
    def user_id_for(self, provider, provider_user_id):
        ident_key = str(provider) + ":" + str(provider_user_id)
        ent = self._get("identities", ident_key)
        return ent.get("user_id") or ""

    def identity_provider_id(self, uid, provider):
        for k, v in self._all("identities").items():
            if isinstance(v, dict) and v.get("user_id") == uid and v.get("provider") == provider:
                return v.get("provider_user_id") or ""
        return ""

    def ensure_user(self, provider, provider_user_id):
        """Идемпотентно создаёт user_id, identity и кошелёк для (provider, id)."""
        provider = str(provider or "")
        pid = str(provider_user_id or "")
        if provider not in ("tg", "anon", "web") or not pid:
            return ""
        ident_key = provider + ":" + pid
        with self.lock:
            uid = self.user_id_for(provider, pid)
            if uid:
                users = self._all("users")
                if uid in users:
                    self._ensure_wallet(uid)
                    return uid
            uid = "u_" + hmac.new(self.secret.encode("utf-8"),
                                  ident_key.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
            # Коллизия хэша маловероятна, но проверяем и добавляем соль при необходимости
            users = self._all("users")
            n = 0
            while uid in users:
                n += 1
                uid = "u_" + hmac.new(self.secret.encode("utf-8"),
                                      (ident_key + "|" + str(n)).encode("utf-8"), hashlib.sha256).hexdigest()[:16]
            users[uid] = {"id": uid, "created_at": _now()}
            self.store.save("users", users)
            identities = self._all("identities")
            identities[ident_key] = {"id": ident_key, "user_id": uid, "provider": provider,
                                     "provider_user_id": pid, "linked_at": _now()}
            self.store.save("identities", identities)
            self._ensure_wallet(uid)
            return uid

    def _ensure_wallet(self, uid):
        with self.lock:
            wallets = self._all("wallets")
            if uid not in wallets:
                wallets[uid] = {"id": uid, "user_id": uid, "balance": 0,
                                "coin_debt": 0, "updated_at": _now()}
                self.store.save("wallets", wallets)
            return wallets[uid]

    def get_balance(self, uid):
        return int(self._get("wallets", uid).get("balance") or 0)

    def get_debt(self, uid):
        return int(self._get("wallets", uid).get("coin_debt") or 0)

    def set_email(self, uid, email):
        import re
        email = str(email or "").strip()[:128]
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            return False
        self._put("emails", uid, {"user_id": uid, "email": email, "updated_at": _now()})
        return True

    def get_email(self, uid):
        return str(self._get("emails", uid).get("email") or "")

    def disputes(self, only_open=True):
        rows = [v for v in self._all("refunds").values()
                if isinstance(v, dict) and (not only_open or (v.get("needs_review") and not v.get("reviewed")))]
        rows.sort(key=lambda x: int(x.get("created_at") or 0), reverse=True)
        return rows

    def resolve_dispute(self, refund_id, forgive=False):
        ref = self._get("refunds", refund_id)
        if not ref:
            return None, "not_found"
        if forgive:
            uid = ref.get("user_id")
            w = self._ensure_wallet(uid)
            w["coin_debt"] = max(0, int(w.get("coin_debt") or 0) - int(ref.get("amount") or 0))
            w["updated_at"] = _now()
            self._put("wallets", uid, w)
            self._ledger_append(uid, "debt_forgiven", 0, "admin", refund_id, int(w.get("balance") or 0))
        ref["reviewed"] = True
        ref["resolution"] = "forgiven" if forgive else "kept"
        self._put("refunds", refund_id, ref)
        return ref, ""

    def _ledger_append(self, uid, op_type, amount, source, reference_id, balance_after, extra=None):
        oid = _new_id("op")
        entry = {"id": oid, "user_id": uid, "operation_type": op_type, "amount": int(amount),
                 "balance_after": int(balance_after), "reference_id": str(reference_id or ""),
                 "source": str(source or ""), "created_at": _now()}
        if extra:
            entry.update(extra)
        self._put("ledger", oid, entry)
        return entry

    def credit(self, uid, amount, source, reference_id="", op_type="credit", extra=None):
        """Атомарное начисление; сначала гасит долг после возврата, остаток идёт на баланс."""
        amount = int(amount or 0)
        if not uid or amount <= 0:
            return self.get_balance(uid), None
        with self.lock:
            w = self._ensure_wallet(uid)
            debt = int(w.get("coin_debt") or 0)
            repay = min(debt, amount)
            if repay:
                w["coin_debt"] = debt - repay
                self._ledger_append(uid, "debt_repayment", -repay, source, reference_id,
                                    int(w.get("balance") or 0))
            new_bal = int(w.get("balance") or 0) + (amount - repay)
            w["balance"] = new_bal
            w["updated_at"] = _now()
            self._put("wallets", uid, w)
            entry = self._ledger_append(uid, op_type, amount, source, reference_id, new_bal, extra)
            return new_bal, entry

    def debit(self, uid, amount, source, reference_id="", op_type="debit", allow_negative=False):
        """Атомарное списание. Не уходит в минус и блокируется при непогашенном долге."""
        amount = int(amount or 0)
        if not uid or amount <= 0:
            return self.get_balance(uid), None
        with self.lock:
            w = self._ensure_wallet(uid)
            bal = int(w.get("balance") or 0)
            if int(w.get("coin_debt") or 0) > 0:
                return bal, None
            if bal < amount and not allow_negative:
                return bal, None
            new_bal = bal - amount
            w["balance"] = new_bal
            w["updated_at"] = _now()
            self._put("wallets", uid, w)
            entry = self._ledger_append(uid, op_type, -amount, source, reference_id, new_bal)
            return new_bal, entry

    def ledger(self, uid, limit=50):
        rows = [v for v in self._all("ledger").values() if isinstance(v, dict) and v.get("user_id") == uid]
        rows.sort(key=lambda x: (int(x.get("created_at") or 0), str(x.get("id") or "")), reverse=True)
        return rows[:max(1, min(200, int(limit)))]

    # ---------- привязка аккаунтов (одноразовый код) ----------
    def create_link_code(self, uid, ttl=600):
        with self.lock:
            # Один активный код на пользователя
            codes = {k: v for k, v in self._all("link_codes").items()
                     if v.get("user_id") != uid and int(v.get("exp") or 0) > _now()}
            code = "%06d" % secrets.randbelow(1000000)
            while any(v.get("code") == code for v in codes.values()):
                code = "%06d" % secrets.randbelow(1000000)
            cid = _new_id("link")
            codes[cid] = {"id": cid, "user_id": uid, "code": code, "exp": _now() + int(ttl),
                          "created_at": _now(), "used": False}
            self.store.save("link_codes", codes)
            return code

    def redeem_link_code(self, uid, code):
        """Привязывает другой аккаунт к code. Возвращает (ok, merged_user_id, error)."""
        code = str(code or "").strip()
        if len(code) != 6 or not code.isdigit():
            return False, "", "bad_code"
        with self.lock:
            codes = self._all("link_codes")
            rec = next((v for v in codes.values() if isinstance(v, dict) and
                        v.get("code") == code and not v.get("used") and int(v.get("exp") or 0) > _now()), None)
            if not rec:
                return False, "", "bad_code"
            target_uid = rec["user_id"]
            if target_uid == uid:
                return False, "", "same_account"
            # Объединяем кошельки: баланс и журнал сохраняются, средства не теряются
            src_bal = self.get_balance(uid)
            dst_bal = self.get_balance(target_uid)
            total = src_bal + dst_bal
            wallets = self._all("wallets")
            src_debt = int((wallets.get(uid) or {}).get("coin_debt") or 0)
            dst_debt = int((wallets.get(target_uid) or {}).get("coin_debt") or 0)
            wallets[target_uid] = {"id": target_uid, "user_id": target_uid, "balance": total,
                                   "coin_debt": src_debt + dst_debt, "updated_at": _now()}
            wallets.pop(uid, None)
            self.store.save("wallets", wallets)
            identities = self._all("identities")
            for k, v in identities.items():
                if v.get("user_id") == uid:
                    v["user_id"] = target_uid
                    v["linked_at"] = _now()
            self.store.save("identities", identities)
            users = self._all("users")
            users.pop(uid, None)
            self.store.save("users", users)
            ledger = self._all("ledger")
            for v in ledger.values():
                if isinstance(v, dict) and v.get("user_id") == uid:
                    v["user_id"] = target_uid
            self.store.save("ledger", ledger)
            for doc in ("orders", "refunds"):
                rows = self._all(doc)
                for v in rows.values():
                    if isinstance(v, dict) and v.get("user_id") == uid:
                        v["user_id"] = target_uid
                self.store.save(doc, rows)
            rec["used"] = True
            rec["linked_to"] = uid
            rec["used_at"] = _now()
            self.store.save("link_codes", codes)
            if src_bal:
                self._ledger_append(target_uid, "account_merge", src_bal, "link", rec["id"], total)
            return True, target_uid, ""

    # ---------- пакеты ----------
    def seed_packages(self, config=None):
        """Создаёт 6 пакетов; цены НЕ выдумываются — берутся только из конфигурации сервера."""
        cfg = APPROVED_PACKAGES if config is None else config
        with self.lock:
            pkgs = self._all("packages")
            for coins in PACKAGE_SIZES:
                key = str(coins)
                override = cfg.get(key) or {}
                row = pkgs.get(key) or {"id": key, "coins_amount": coins,
                                        "web_price": None, "web_currency": "RUB",
                                        "telegram_stars_price": None, "is_active": False}
                if override:
                    if "web_price" in override:
                        row["web_price"] = override["web_price"]
                    if "telegram_stars_price" in override:
                        row["telegram_stars_price"] = override["telegram_stars_price"]
                    if "web_currency" in override:
                        row["web_currency"] = override["web_currency"]
                    if "is_active" in override:
                        row["is_active"] = bool(override["is_active"])
                    row["updated_at"] = _now()
                row["is_active"] = bool(row.get("is_active")) and (
                    row.get("web_price") is not None or row.get("telegram_stars_price") is not None)
                pkgs[key] = row
            self.store.save("packages", pkgs)

    def packages(self, active_only=True):
        rows = list(self._all("packages").values())
        rows.sort(key=lambda x: int(x.get("coins_amount") or 0))
        return [dict(r) for r in rows if (not active_only or r.get("is_active"))]

    # ---------- заказы и транзакции ----------
    def create_order(self, uid, package_id, provider):
        pkg = self._get("packages", package_id)
        if not pkg or not pkg.get("is_active"):
            return None, "package_unavailable"
        if provider == "telegram_stars":
            amount, currency = pkg.get("telegram_stars_price"), "XTR"
        elif provider in ("web_sandbox", "web_yookassa"):
            amount, currency = pkg.get("web_price"), pkg.get("web_currency") or "RUB"
        else:
            return None, "provider_disabled"
        if amount is None or int(amount) <= 0:
            return None, "price_not_configured"
        oid = _new_id("ord")
        order = {"id": oid, "user_id": uid, "package_id": str(package_id), "provider": provider,
                 "amount": int(amount), "currency": currency, "coins_amount": int(pkg["coins_amount"]),
                 "status": "pending", "created_at": _now(), "paid_at": None,
                 "invoice_payload": oid, "charge_id": ""}
        self._put("orders", oid, order)
        return order, ""

    def get_order(self, oid):
        return self._get("orders", oid)

    def orders(self, uid, limit=30):
        rows = [v for v in self._all("orders").values() if isinstance(v, dict) and v.get("user_id") == uid]
        rows.sort(key=lambda x: (int(x.get("created_at") or 0), str(x.get("id") or "")), reverse=True)
        return rows[:max(1, min(100, int(limit)))]

    def set_order_meta(self, oid, **fields):
        order = self._get("orders", oid)
        if not order:
            return None
        order.update(fields)
        self._put("orders", oid, order)
        return order

    def set_order_status(self, oid, status):
        order = self._get("orders", oid)
        if not order or status not in ORDER_STATUSES:
            return None
        order["status"] = status
        if status == "paid" and not order.get("paid_at"):
            order["paid_at"] = _now()
        self._put("orders", oid, order)
        return order

    def record_transaction(self, order_id, provider_tx_id, provider, payload=None, status="paid"):
        """Уникальный provider_transaction_id защищает от повторного начисления."""
        provider_tx_id = str(provider_tx_id or "")
        if not provider_tx_id:
            return None, "missing_tx_id"
        txs = self._all("transactions")
        for t in txs.values():
            if isinstance(t, dict) and t.get("provider_transaction_id") == provider_tx_id:
                return None, "duplicate_transaction"
        tid = _new_id("tx")
        txs[tid] = {"id": tid, "order_id": order_id, "provider": provider,
                    "provider_transaction_id": provider_tx_id, "provider_payload": payload or {},
                    "status": status, "created_at": _now()}
        self.store.save("transactions", txs)
        return txs[tid], ""

    def transaction_exists(self, provider_tx_id):
        return any(isinstance(t, dict) and t.get("provider_transaction_id") == str(provider_tx_id)
                   for t in self._all("transactions").values())

    def pay_order(self, oid, provider_tx_id, provider, payload=None):
        """Идемпотентное подтверждение оплаты + начисление монет.
        Возвращает (order, error). Повторный вызов с тем же charge_id не начисляет повторно.
        """
        with self.lock:
            order = self.get_order(oid)
            if not order:
                return None, "order_not_found"
            if order["status"] == "paid":
                return order, "already_paid"
            if order["status"] in ("cancelled", "refunded", "failed"):
                return None, "order_closed"
            tx, err = self.record_transaction(oid, provider_tx_id, provider, payload, "paid")
            if err:
                return None, err
            new_bal, entry = self.credit(order["user_id"], order["coins_amount"],
                                         "purchase:" + provider, oid, "purchase")
            order = self.set_order_status(oid, "paid")
            order["charge_id"] = str(provider_tx_id)
            order["ledger_op_id"] = entry["id"] if entry else ""
            self._put("orders", oid, order)
            return order, ""

    def refund_order(self, oid, provider_refund_id, amount=None):
        """Возврат: корректирует кошелёк, не допуская незаметного ухода в минус."""
        with self.lock:
            order = self.get_order(oid)
            if not order:
                return None, "order_not_found"
            if order["status"] not in ("paid", "partially_refunded"):
                return None, "order_not_paid"
            refunds = self._all("refunds")
            for r in refunds.values():
                if isinstance(r, dict) and r.get("provider_refund_id") == str(provider_refund_id):
                    return None, "duplicate_refund"
            amt = int(amount if amount is not None else order["coins_amount"])
            if amt <= 0 or amt > int(order["coins_amount"]):
                return None, "bad_amount"
            rid = _new_id("ref")
            uid = order["user_id"]
            bal = self.get_balance(uid)
            insufficient = bal < amt
            if insufficient:
                # Не уводим баланс в минус: списываем остаток, разницу фиксируем как долг
                # и ставим спор в очередь ручного разбора администратором.
                w = self._ensure_wallet(uid)
                w["balance"] = 0
                w["coin_debt"] = int(w.get("coin_debt") or 0) + (amt - bal)
                w["updated_at"] = _now()
                self._put("wallets", uid, w)
                self._ledger_append(uid, "refund", -bal, "refund", oid, 0)
                status = "manual_review"
            else:
                self.debit(uid, amt, "refund", oid, "refund")
                status = "completed"
            refunds[rid] = {"id": rid, "order_id": oid, "user_id": uid,
                            "provider_refund_id": str(provider_refund_id), "amount": amt,
                            "status": status, "needs_review": insufficient, "reviewed": False,
                            "created_at": _now()}
            self.store.save("refunds", refunds)
            self.set_order_status(oid, "refunded")
            return refunds[rid], ""
