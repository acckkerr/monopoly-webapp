#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Подарочные коды Coin Wallet: одноразовые, многоразовые и безлимитные.

Все проверки, списание лимита и начисление монет выполняются атомарно под RLock
CoinWalletService (общая блокировка с кошельком и журналом операций).
"""
import secrets
import time

MESSAGES = {
    "not_found": "Подарочный код не найден",
    "already_used": "Вы уже использовали этот код",
    "expired": "Срок действия кода истёк",
    "exhausted": "Все активации этого кода уже использованы",
    "inactive": "Этот подарочный код больше не активен",
    "bad_code": "Некорректный подарочный код",
    "rate_limited": "Слишком много попыток. Попробуйте чуть позже",
}


def _now():
    return int(time.time())


def _norm(code):
    return "".join(str(code or "").split()).upper()[:32]


class GiftCodeService:
    def __init__(self, wallet):
        self.w = wallet
        self.lock = wallet.lock  # общий лок с кошельком —Transaction/начисление атомарны

    def _generate(self):
        codes = self.w._all("gift_codes")
        for _ in range(20):
            cand = "MONO-" + secrets.token_hex(2).upper() + "-" + secrets.token_hex(2).upper()
            if cand not in codes:
                return cand
        return "MONO-" + secrets.token_hex(6).upper()

    @staticmethod
    def _clean_limits(coins, max_activations, expires_at):
        try:
            coins = int(coins)
        except Exception:
            return None, "bad_coins"
        if coins <= 0 or coins > 1000000:
            return None, "bad_coins"
        try:
            max_activations = int(max_activations or 0)
        except Exception:
            return None, "bad_limit"
        if max_activations < 0 or max_activations > 1000000:
            return None, "bad_limit"
        try:
            expires_at = int(expires_at or 0)
        except Exception:
            return None, "bad_expiry"
        if expires_at < 0:
            return None, "bad_expiry"
        return (coins, max_activations, expires_at), ""

    def create(self, code=None, coins=0, max_activations=1, expires_at=0, is_active=True):
        lim, err = self._clean_limits(coins, max_activations, expires_at)
        if err:
            return None, err
        coins, max_activations, expires_at = lim
        with self.lock:
            codes = self.w._all("gift_codes")
            key = _norm(code) or self._generate()
            if not key:
                return None, "bad_code"
            if key in codes:
                return None, "duplicate_code"
            row = {"code": key, "coins_amount": coins, "max_activations": max_activations,
                   "used_count": 0, "created_at": _now(), "expires_at": expires_at,
                   "is_active": bool(is_active), "archived": False}
            codes[key] = row
            self.w.store.save("gift_codes", codes)
            return dict(row), ""

    def update(self, code, coins_amount=None, max_activations=None, expires_at=None,
               is_active=None, archived=None, coins=None):
        key = _norm(code)
        with self.lock:
            codes = self.w._all("gift_codes")
            row = codes.get(key)
            if not row:
                return None, "not_found"
            coins_val = coins_amount if coins_amount is not None else (coins if coins is not None else row["coins_amount"])
            lim, err = self._clean_limits(
                coins_val,
                max_activations if max_activations is not None else row["max_activations"],
                expires_at if expires_at is not None else row["expires_at"])
            if err:
                return None, err
            coins, max_activations, expires_at = lim
            if max_activations and max_activations < int(row.get("used_count") or 0):
                return None, "bad_limit"
            row.update({"coins_amount": coins, "max_activations": max_activations,
                        "expires_at": expires_at})
            if is_active is not None:
                row["is_active"] = bool(is_active)
            if archived is not None:
                row["archived"] = bool(archived)
            codes[key] = row
            self.w.store.save("gift_codes", codes)
            return dict(row), ""

    def list_codes(self, include_archived=False):
        with self.lock:
            rows = [dict(r) for r in self.w._all("gift_codes").values() if isinstance(r, dict)]
        rows = [r for r in rows if include_archived or not r.get("archived")]
        rows.sort(key=lambda x: (int(x.get("created_at") or 0), str(x.get("code") or "")), reverse=True)
        return rows

    def redemptions(self, code):
        key = _norm(code)
        with self.lock:
            rows = [dict(r) for r in self.w._all("gift_redemptions").values()
                    if isinstance(r, dict) and r.get("code") == key]
        rows.sort(key=lambda x: int(x.get("ts") or 0), reverse=True)
        return rows

    def redeem(self, code, uid):
        """Атомарно проверяет код и начисляет монеты. Возвращает (coins, error_key)."""
        key = _norm(code)
        if not key or not uid:
            return 0, "bad_code"
        with self.lock:
            codes = self.w._all("gift_codes")
            row = codes.get(key)
            if not isinstance(row, dict):
                return 0, "not_found"
            if not row.get("is_active") or row.get("archived"):
                return 0, "inactive"
            exp = int(row.get("expires_at") or 0)
            if exp and _now() > exp:
                return 0, "expired"
            used_keys = self.w._all("gift_user_codes")
            marker = key + "|" + str(uid)
            if marker in used_keys:
                return 0, "already_used"
            limit = int(row.get("max_activations") or 0)
            used = int(row.get("used_count") or 0)
            if limit and used >= limit:
                return 0, "exhausted"
            coins = int(row["coins_amount"])
            # Единый кошелёк и журнал операций (source='gift_code')
            _, entry = self.w.credit(uid, coins, "gift_code", key, "gift_code")
            if not entry:
                return 0, "credit_failed"
            rid = "gr_" + secrets.token_hex(10)
            self.w._put("gift_redemptions", rid,
                        {"id": rid, "code": key, "user_id": uid, "ts": _now()})
            used_keys[marker] = rid
            self.w.store.save("gift_user_codes", used_keys)
            row["used_count"] = used + 1
            codes[key] = row
            self.w.store.save("gift_codes", codes)
            return coins, ""
