#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Административная панель управления РЕАЛЬНО существующими системами Монополии.

Не содержит вымышленных разделов: только профили, кошелёк, журнал, заказы,
пакеты, подарочные коды, матчи, активные комнаты, привязки аватаров,
достижения, ежедневные задания и диагностика. Все мутации логируются.
"""
import hashlib
import time

class AdminError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _now():
    return int(time.time())


class AdminAPI:
    def __init__(self, wallet, gifts, ctx):
        self.w = wallet
        self.g = gifts
        self.ctx = ctx

    # ---------- журнал административных действий ----------
    def _log(self, admin_id, action, target, detail, result="ok"):
        log = self.w._all("admin_log")
        entry = {"id": "adm_" + str(len(log) + 1) + "_" + str(_now()),
                 "admin_hash": hashlib.sha256(str(admin_id or "").encode("utf-8")).hexdigest()[:12],
                 "action": action, "target": str(target or "")[:120],
                 "detail": str(detail or "")[:400], "result": result, "ts": _now()}
        log[entry["id"]] = entry
        rows = sorted(log.values(), key=lambda x: int(x.get("ts") or 0), reverse=True)[:500]
        self.w.store.save("admin_log", {r["id"]: r for r in rows})
        return entry

    def _uid_for(self, key):
        return self.ctx["uid_for"](key)

    def _sync_profile(self, key, bal):
        self.ctx["sync_profile_coins"](key, bal)

    def handle(self, action, data, admin_id):
        fn = getattr(self, "do_" + str(action or ""), None)
        if not callable(fn):
            raise AdminError("bad_action", 400)
        out = fn(data or {})
        if action in ("balance_adjust", "mass_adjust", "package_update", "room_close",
                      "avatar_unbind", "gift_create", "gift_update", "gift_archive"):
            self._log(admin_id, action,
                      data.get("key") or data.get("code") or data.get("id") or data.get("tg_id"),
                      out.get("summary", ""))
        return out

    # ---------- 1. Dashboard ----------
    def do_overview(self, d):
        users = self.w._all("users")
        wallets = self.w._all("wallets")
        ledger = list(self.w._all("ledger").values())
        orders = list(self.w._all("orders").values())
        profiles = self.ctx["profiles"]()
        day = _now() - 86400
        by_day = {}
        issued = spent = 0
        for e in ledger:
            if not isinstance(e, dict):
                continue
            amt = int(e.get("amount") or 0)
            if amt >= 0:
                issued += amt
            else:
                spent += -amt
            dt = time.strftime("%Y-%m-%d", time.gmtime(int(e.get("created_at") or 0)))
            slot = by_day.setdefault(dt, {"in": 0, "out": 0, "count": 0})
            slot["in" if amt >= 0 else "out"] += abs(amt)
            slot["count"] += 1
        daily = [{"date": k, **by_day[k]} for k in sorted(by_day)[-30:]]
        recent_ledger = sorted([e for e in ledger if isinstance(e, dict)],
                               key=lambda x: int(x.get("created_at") or 0), reverse=True)[:15]
        paid = [o for o in orders if isinstance(o, dict) and o.get("status") == "paid"]
        return {
            "users_total": len(users), "profiles_total": len(profiles),
            "wallets_total": len(wallets),
            "online_players": self.ctx["online_players"](),
            "active_rooms": len(self.ctx["rooms"]()),
            "new_users_today": sum(1 for u in users.values()
                                   if isinstance(u, dict) and int(u.get("created_at") or 0) >= day),
            "active_profiles_day": sum(1 for p in profiles.values()
                                       if isinstance(p, dict) and int(p.get("last_seen") or 0) >= day),
            "total_balance": sum(int((w or {}).get("balance") or 0) for w in wallets.values()
                                 if isinstance(w, dict)),
            "total_debt": sum(int((w or {}).get("coin_debt") or 0) for w in wallets.values()
                              if isinstance(w, dict)),
            "issued_coins": issued, "spent_coins": spent,
            "ledger_count": len(ledger), "matches_total": len(self.ctx["matches"]()),
            "paid_orders": len(paid),
            "paid_orders_amount": sum(int((o.get("amount") or 0) * 100) for o in paid),
            "gift_codes_active": sum(1 for c in self.g.list_codes() if c.get("is_active") and not c.get("archived")),
            "daily_economy": daily, "recent_ledger": recent_ledger,
            "recent_admin_actions": list(self.w._all("admin_log").values())[-10:][::-1],
        }

    # ---------- 2. Пользователи ----------
    def do_users_list(self, d):
        q = str(d.get("q") or "").strip().lower()
        limit = max(1, min(100, int(d.get("limit") or 50)))
        offset = max(0, int(d.get("offset") or 0))
        profiles = self.ctx["profiles"]()
        ident = self.w._all("identities")
        rows = []
        for key, p in profiles.items():
            if not isinstance(p, dict):
                continue
            if q and q not in str(key).lower() and q not in str(p.get("name") or "").lower() \
                    and q != str(p.get("uid") or ""):
                continue
            uid = (ident.get(key) or {}).get("user_id") or self._uid_for(key)
            w = self.w._get("wallets", uid)
            rows.append({"key": key, "uid": p.get("uid"), "user_id": uid,
                         "name": p.get("name") or "", "balance": int(w.get("balance") or 0),
                         "debt": int(w.get("coin_debt") or 0),
                         "played": int(p.get("played") or 0), "wins": int(p.get("wins") or 0),
                         "coins_mirror": int(p.get("coins") or 0),
                         "last_seen": p.get("last_seen"), "created_at": p.get("created_at"),
                         "device_bound": bool(p.get("device")), "sync_code": p.get("sync_code") or "",
                         "banner": p.get("banner") or "none", "dice": p.get("dice") or ""})
        rows.sort(key=lambda x: int(x.get("last_seen") or 0), reverse=True)
        return {"total": len(rows), "rows": rows[offset:offset + limit]}

    def do_user_detail(self, d):
        key = str(d.get("key") or "")
        profiles = self.ctx["profiles"]()
        p = profiles.get(key)
        if not isinstance(p, dict):
            raise AdminError("user_not_found", 404)
        uid = (self.w._all("identities").get(key) or {}).get("user_id") or self._uid_for(key)
        w = self.w._get("wallets", uid)
        return {"profile": p, "wallet": w, "user_id": uid,
                "ledger": self.w.ledger(uid, 50),
                "orders": self.w.orders(uid, 20),
                "email": self.w.get_email(uid),
                "identities": [v for v in self.w._all("identities").values()
                               if isinstance(v, dict) and v.get("user_id") == uid]}

    def do_balance_adjust(self, d):
        key = str(d.get("key") or "")
        direction = str(d.get("direction") or "credit")
        try:
            amount = int(d.get("amount") or 0)
        except Exception:
            raise AdminError("bad_amount")
        reason = str(d.get("reason") or "").strip()
        if amount <= 0 or amount > 1000000:
            raise AdminError("bad_amount")
        if len(reason) < 3:
            raise AdminError("reason_required")
        if not self.ctx["profiles"]().get(key):
            raise AdminError("user_not_found", 404)
        uid = self._uid_for(key)
        if direction == "credit":
            bal, entry = self.w.credit(uid, amount, "admin_adjust", reason, "admin_credit")
        elif direction == "debit":
            bal, entry = self.w.debit(uid, amount, "admin_adjust", reason, "admin_debit")
            if not entry:
                raise AdminError("insufficient_balance")
        else:
            raise AdminError("bad_direction")
        self._sync_profile(key, bal)
        self.ctx["save_profiles"]()
        return {"ok": True, "balance": bal, "ledger_id": entry["id"] if entry else "",
                "summary": "%s %d монет: %s" % (direction, amount, reason)}

    def do_mass_adjust(self, d):
        keys = d.get("keys") or []
        if not isinstance(keys, list) or not keys or len(keys) > 200:
            raise AdminError("bad_keys")
        reason = str(d.get("reason") or "").strip()
        if len(reason) < 3:
            raise AdminError("reason_required")
        done = 0
        for key in keys:
            try:
                self.do_balance_adjust({**d, "key": key})
                done += 1
            except AdminError:
                pass
        return {"ok": True, "adjusted": done,
                "summary": "массово %s: %d пользователей" % (d.get("direction"), done)}

    # ---------- 3. Экономика ----------
    def do_ledger(self, d):
        rows = [r for r in self.w._all("ledger").values() if isinstance(r, dict)]
        src = str(d.get("source") or "").strip()
        uid = str(d.get("user_id") or "").strip()
        if src:
            rows = [r for r in rows if src.lower() in str(r.get("source") or "").lower()]
        if uid:
            rows = [r for r in rows if r.get("user_id") == uid]
        rows.sort(key=lambda x: int(x.get("created_at") or 0), reverse=True)
        return {"total": len(rows), "rows": rows[:max(1, min(200, int(d.get("limit") or 100)))]}

    def do_packages_list(self, d):
        return {"packages": self.w.packages(active_only=False)}

    def do_package_update(self, d):
        pid = str(d.get("id") or "")
        pkgs = self.w._all("packages")
        row = pkgs.get(pid)
        if not isinstance(row, dict):
            raise AdminError("package_not_found", 404)
        for field in ("web_price", "telegram_stars_price"):
            if field in d and d[field] is not None and d[field] != "":
                try:
                    val = int(d[field])
                except Exception:
                    raise AdminError("bad_price")
                if val < 0:
                    raise AdminError("bad_price")
                row[field] = val
        if "is_active" in d:
            row["is_active"] = bool(d["is_active"]) and (
                row.get("web_price") is not None or row.get("telegram_stars_price") is not None)
        row["updated_at"] = _now()
        pkgs[pid] = row
        self.w.store.save("packages", pkgs)
        return {"ok": True, "package": row, "summary": "пакет %s обновлён" % pid}

    # ---------- Матчи и комнаты ----------
    def do_matches_list(self, d):
        rows = [dict(m) for m in self.ctx["matches"]().values() if isinstance(m, dict)]
        mode = str(d.get("mode") or "")
        if mode:
            rows = [m for m in rows if m.get("mode") == mode]
        rows.sort(key=lambda x: int(x.get("ended") or x.get("started") or 0), reverse=True)
        return {"total": len(rows), "rows": rows[:max(1, min(100, int(d.get("limit") or 50)))]}

    def do_rooms_list(self, d):
        return {"rooms": self.ctx["rooms"]()}

    def do_room_close(self, d):
        code = str(d.get("code") or "")
        ok = self.ctx["close_room"](code)
        if not ok:
            raise AdminError("room_not_found", 404)
        return {"ok": True, "summary": "комната %s закрыта" % code}

    # ---------- Контент: аватары ----------
    def do_avatars_list(self, d):
        av = self.ctx["avatars"]()
        return {"total": len(av),
                "rows": [{"tg_id": k, **v} for k, v in list(av.items())[:200] if isinstance(v, dict)]}

    def do_avatar_unbind(self, d):
        tid = str(d.get("tg_id") or "")
        av = self.ctx["avatars"]()
        if tid not in av:
            raise AdminError("binding_not_found", 404)
        av.pop(tid, None)
        self.ctx["save_avatars"]()
        return {"ok": True, "summary": "привязка фото %s удалена" % tid}

    # ---------- Достижения и задания ----------
    def do_achievements_stats(self, d):
        points = self.ctx["ach_points"]
        counts = {aid: 0 for aid in points}
        for p in self.ctx["profiles"]().values():
            if not isinstance(p, dict):
                continue
            for aid in (p.get("achievements") or {}):
                if aid in counts:
                    counts[aid] += 1
        return {"achievements": [{"id": aid, "points": points[aid], "users": cnt}
                                 for aid, cnt in counts.items()]}

    def do_quests_stats(self, d):
        today = time.strftime("%Y-%m-%d", time.gmtime())
        dist = {}
        for p in self.ctx["profiles"]().values():
            if not isinstance(p, dict):
                continue
            dq = p.get("daily_quests") or {}
            if dq.get("date") != today:
                continue
            for qid in (dq.get("ids") or []):
                dist[qid] = dist.get(qid, 0) + 1
        return {"date": today, "distribution": dist}

    def do_content_catalog(self, d):
        return self.ctx["content_catalog"]()

    # ---------- Подарочные коды ----------
    def do_gift_list(self, d):
        return {"codes": self.g.list_codes(include_archived=bool(d.get("include_archived")))}

    def do_gift_create(self, d):
        row, err = self.g.create(code=d.get("code"), coins=d.get("coins_amount"),
                                 max_activations=d.get("max_activations", 1),
                                 expires_at=d.get("expires_at", 0), is_active=d.get("is_active", True))
        if err:
            raise AdminError(err)
        return {"ok": True, "code": row, "summary": "создан код %s" % row["code"]}

    def do_gift_update(self, d):
        row, err = self.g.update(d.get("code"), coins_amount=d.get("coins_amount"),
                                 max_activations=d.get("max_activations"),
                                 expires_at=d.get("expires_at"), is_active=d.get("is_active"),
                                 archived=d.get("archived"))
        if err:
            raise AdminError(err)
        return {"ok": True, "code": row, "summary": "обновлён код %s" % row["code"]}

    def do_gift_archive(self, d):
        row, err = self.g.update(d.get("code"), archived=True, is_active=False)
        if err:
            raise AdminError(err)
        return {"ok": True, "summary": "архивирован код %s" % row["code"]}

    def do_gift_redemptions(self, d):
        return {"redemptions": self.g.redemptions(d.get("code"))}

    # ---------- Лог и система ----------
    def do_admin_log(self, d):
        rows = list(self.w._all("admin_log").values())
        rows.sort(key=lambda x: int(x.get("ts") or 0), reverse=True)
        return {"total": len(rows), "rows": rows[:max(1, min(100, int(d.get("limit") or 50)))]}

    def do_system_info(self, d):
        return {"storage": "supabase" if self.ctx["supabase_enabled"]() else "local",
                "profiles_loaded": self.ctx["profiles_loaded"](),
                "admin_token_set": bool(self.ctx["admin_token_set"]()),
                "telegram_secret_set": bool(self.ctx["telegram_secret_set"]()),
                "sandbox": bool(self.ctx["sandbox"]()),
                "stars": self.ctx["stars_diag"]()}
