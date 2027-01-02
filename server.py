#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Онлайн-сервер Монополии: статика игры + комнаты для мультиплеера (long polling).

Только стандартная библиотека Python — pip не нужен.

Запуск:
    python server.py            # порт 8090 (можно PORT=xxxx)
    ngrok http 8090             # публичный HTTPS для Telegram / телефонов

API (JSON, CORS включён — годится и для статики с GitHub Pages):
  POST /api/create   {name, count}            -> {code, seat, seats, count}
  POST /api/join     {code, name}             -> {code, seat, seats, count} | {error}
  POST /api/hostStart{code, seat=0}           -> {ok}
  GET  /api/state?code=XXXXXX&since=N         -> {version, state}            (long poll до 25с)
  POST /api/state    {code, seat=0, state}    -> {ok, version}  (публикует хост)
  POST /api/intent   {code, seat, intent}     -> {ok}           (действия гостей)
  GET  /api/intents?code=XXXXXX&since=N       -> {intents:[...]}            (long poll)
  POST /api/roll     {code, seat, pid}        -> {ok, dice}     (серверный бросок)
  POST /api/rollDone {code, seat, pid, seq}   -> {ok}           (разрешить следующий бросок)

Модель: хост (seat 0) ведёт партию на своём клиенте и публикует снапшоты состояния,
гости шлют интенты (решения, действия с полями, чат, обмен, сдача). Комнаты приватные
по коду из 6 символов; это не hardened-auth (initData проверяется на клиенте для имени).
"""
import base64
import collections
import importlib
import hashlib
import hmac
import json
import os
import queue
import re
import random
import secrets
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from wallet import CoinWalletService, APPROVED_PACKAGES, PACKAGE_SIZES
from gift_codes import GiftCodeService, MESSAGES as GIFT_MESSAGES
from admin_panel import AdminAPI, AdminError
from urllib.parse import urlparse, parse_qs, parse_qsl, quote

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", "8090"))
# Внешняя база (Supabase, бесплатный тариф) вместо локальных JSON — переживает передеплои на Render.
# Если env не заданы, сервер работает как раньше на локальных avatars.json/profiles.json.
SUPABASE_URL = (os.environ.get("SUPABASE_URL") or "").strip().rstrip("/")
SUPABASE_KEY = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ.get("SUPABASE_KEY") or os.environ.get("SUPABASE_ANON_KEY") or "").strip()
SUPABASE_ENABLED = bool(SUPABASE_URL and SUPABASE_KEY)
# Точный allowlist origin вместо подстановочных доменов: злоумышленник не может
# зарегистрировать *.ngrok-free.app / *.onrender.com и стучаться к API от его имени.
ALLOWED_ORIGINS = [o.strip().rstrip("/") for o in (os.environ.get("ALLOWED_ORIGINS") or "").split(",") if o.strip()]
ALLOW_WILDCARD_ORIGINS = (os.environ.get("ALLOW_WILDCARD_ORIGINS", "0").strip().lower() in ("1", "true", "yes"))
WEBAPP_URL = (os.environ.get("WEBAPP_URL") or "").strip().rstrip("/")
RENDER_EXTERNAL_URL = (os.environ.get("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
RENDER_EXTERNAL_HOSTNAME = (os.environ.get("RENDER_EXTERNAL_HOSTNAME") or "").strip().rstrip("/")
DEFAULT_TRUSTED_ORIGINS = [
    "https://sienna-comet-afe4.htmlkin.ru",
    "https://monopoly-webapp.onrender.com",
    "https://monopoly-webapp-7mm6.onrender.com",
]
if RENDER_EXTERNAL_HOSTNAME:
    DEFAULT_TRUSTED_ORIGINS.append("https://" + RENDER_EXTERNAL_HOSTNAME)
for _u in (WEBAPP_URL, RENDER_EXTERNAL_URL):
    if _u:
        try:
            _p = urlparse(_u)
            if _p.scheme in ("https", "http") and _p.netloc:
                DEFAULT_TRUSTED_ORIGINS.append(f"{_p.scheme}://{_p.netloc}")
        except Exception:
            pass
SERVER_AUTHORITATIVE = (os.environ.get("SERVER_AUTHORITATIVE", "1").strip().lower() not in ("0", "false", "no"))
try:
    game_engine = importlib.import_module("game_engine")
except Exception as _ge:
    game_engine = None
    print("[engine] game_engine.py unavailable, falling back to host-authoritative mode", flush=True)
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LEN = 6


def new_pid():
    """Криптографически стойкий идентификатор места: единственный ключ доступа к seat."""
    return secrets.token_hex(6)


# ---- ограничение частоты запросов ----
_rate_lock = threading.Lock()
_rate_hits = {}
RATE_LIMITS = {
    "/api/create": (20, 600),
    "/api/join": (40, 600),
    "/api/rejoin": (60, 600),
    "/api/leave": (60, 600),
    "/api/hostStart": (40, 600),
    "/api/seatDice": (60, 60),
    "/api/profile": (150, 60),
    "/api/avatar/set": (20, 60),
    "/api/auth/session": (120, 600),
    "/api/auth/refresh": (120, 600),
    "/api/auth/logout": (30, 600),
    "/api/intent": (240, 60),
    "/api/state": (600, 60),
    "/api/wallet": (60, 60),
    "/api/wallet/link_code": (10, 600),
    "/api/wallet/link": (20, 600),
    "/api/wallet/orders": (30, 600),
    "/api/wallet/stars/invoice": (30, 600),
    "/api/wallet/webhook": (600, 60),
    "/api/wallet/webhook/yookassa": (600, 60),
    "/api/wallet/refund": (60, 60),
    "/api/wallet/gift/redeem": (40, 60),
    "/api/wallet/gift/admin": (200, 60),
    "/api/admin": (300, 60),
}


def client_ip(handler):
    xff = handler.headers.get("X-Forwarded-For") or ""
    if xff:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        # За прокси (Render/nginx $proxy_add_x_forwarded_for) первый элемент —
        # реальный клиент, остальные добавлены цепочкой; без прокси — адрес сокета.
        if len(parts) >= 2:
            return parts[0]
    return handler.client_address[0] if handler.client_address else "?"


def rate_limited(handler, path):
    spec = RATE_LIMITS.get(path)
    if not spec:
        return False
    limit, window = spec
    ip = client_ip(handler)
    now = time.time()
    key = (ip, path)
    with _rate_lock:
        q = _rate_hits.get(key)
        if q is None:
            q = _rate_hits[key] = collections.deque()
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            return True
        q.append(now)
        if len(_rate_hits) > 5000:
            for k in [k for k, v in _rate_hits.items() if not v or now - v[-1] > window]:
                _rate_hits.pop(k, None)
    return False


_pid_hits = {}


def rate_limited_pid(pid, limit, window=60):
    """Дополнительный лимит по подтверждённому pid: не зависит от подмены X-Forwarded-For."""
    if not pid:
        return False
    now = time.time()
    key = str(pid)[:64]
    with _rate_lock:
        q = _pid_hits.get(key)
        if q is None:
            q = _pid_hits[key] = collections.deque()
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            return True
        q.append(now)
        if len(_pid_hits) > 5000:
            for k in [k for k, v in _pid_hits.items() if not v or now - v[-1] > window]:
                _pid_hits.pop(k, None)
    return False


def _seat_ok(room, seat, pid):
    """Проверка, что запрос пришёл от владельца места (pid выдаётся при create/join)."""
    try:
        s = next((x for x in room.seats if int(x.get("seat", -1)) == int(seat)), None)
        return bool(s and pid and str(s.get("pid")) == str(pid))
    except Exception:
        return False


INTENT_TYPES = ("dice", "decision", "asset", "chat", "tradePropose", "timerPause", "ping", "surrender")
ALLOWED_ASSET_ACTS = ("build", "hotel", "sellb", "mort", "unmort")


def sanitize_intent(it):
    """Строгая проверка и нормализация интента гостя (иначе 400)."""
    if not isinstance(it, dict):
        return None
    t = str(it.get("type") or "")
    if t not in INTENT_TYPES:
        return None
    out = {"type": t}
    if t == "decision":
        did = str(it.get("decisionId") or "")
        if not did or len(did) > 80:
            return None
        v = it.get("value")
        if v is not None and (not isinstance(v, (bool, int, float, str)) or len(str(v)) > 64):
            return None
        out["decisionId"] = did
        out["value"] = v
    elif t == "asset":
        try:
            idx = int(it.get("idx"))
        except Exception:
            return None
        if str(it.get("act") or "") not in ALLOWED_ASSET_ACTS or idx < 0 or idx >= 40:
            return None
        out["act"] = str(it["act"])
        out["idx"] = idx
    elif t == "chat":
        out["text"] = str(it.get("text") or "")[:120]
    elif t == "dice":
        out["dice"] = sanitize_dice(it.get("dice"))
    elif t == "tradePropose":
        try:
            to = int(it.get("toSeat"))
        except Exception:
            return None
        terms = it.get("terms")
        if to < 0 or to > 4 or not isinstance(terms, dict):
            return None

        def _props(v):
            if not isinstance(v, list) or len(v) > 40:
                return None
            res = []
            for x in v:
                try:
                    xi = int(x)
                except Exception:
                    return None
                if xi < 0 or xi >= 40 or xi in res:
                    return None
                res.append(xi)
            return res

        def _money(v):
            try:
                m = int(v)
            except Exception:
                return None
            return m if 0 <= m <= 100000000 else None

        gm, tm = _money(terms.get("giveMoney", 0)), _money(terms.get("getMoney", 0))
        gp, tp = _props(terms.get("giveProps", [])), _props(terms.get("getProps", []))
        if gm is None or tm is None or gp is None or tp is None:
            return None
        out["toSeat"] = to
        out["terms"] = {"giveMoney": gm, "giveProps": gp, "getMoney": tm, "getProps": tp}
    elif t == "timerPause":
        out["paused"] = bool(it.get("paused"))
    elif t == "ping":
        try:
            ms = int(it.get("ms") or 0)
        except Exception:
            return None
        out["ms"] = max(0, min(9999, ms))
    iid = str(it.get("intentId") or "")[:80]
    if iid:
        out["intentId"] = iid
    return out


# Минимальные данные доски для серверного «судьи» (синхронизированы с index.html).
# Используются, чтобы отклонить заведомо невозможные действия гостей, даже если
# хост-клиент скомпрометирован. Полный расчёт экономики пока остаётся на хосте.
STREET_GROUP = {
    1:'pink', 3:'pink', 6:'orange', 8:'orange', 9:'orange',
    11:'lightblue', 12:'games', 13:'lightblue', 14:'lightblue',
    15:'red', 16:'blue', 18:'blue', 19:'blue',
    21:'green', 23:'green', 24:'green', 25:'red',
    26:'yellow', 27:'yellow', 28:'games', 29:'yellow',
    31:'purple', 32:'purple', 34:'purple', 35:'red',
    37:'premium', 39:'premium',
}
STREET_PRICE = {
    1:600, 3:600, 6:1000, 8:1000, 9:1200, 11:1400, 12:1500, 13:1400, 14:1600,
    15:2000, 16:1800, 18:1800, 19:2000, 21:2200, 23:2200, 24:2400, 25:2000,
    26:2600, 27:2600, 28:1500, 29:2800, 31:3000, 32:3000, 34:3200, 35:2000,
    37:3500, 39:4000,
}
GROUP_BUILD = {'pink':500, 'orange':500, 'games':600, 'lightblue':750, 'red':1000,
               'blue':1000, 'green':1250, 'yellow':1500, 'purple':1750, 'premium':2000}
GROUP_NOBUILD = {'red', 'games'}
GROUP_TILES = {}
for _tile_i, _tile_g in STREET_GROUP.items():
    GROUP_TILES.setdefault(_tile_g, []).append(_tile_i)

ALLOWED_BANNERS = ("none", "aurora", "sunset", "royal", "ice", "forest",
                   "snow", "blackhole", "sakura", "maple", "cats", "mask", "galaxy", "neon", "gaze", "jelly",
                   "samurai", "whiteblade", "lilies", "dragon", "eyedark", "shadowduel", "crimsonmoon")
# Баннеры, которые существуют только для указанных display_id
EXCLUSIVE_BANNERS = {"crimsonmoon": (1, 2)}


def case_pool_for_uid(pool, uid):
    try:
        u = int(uid or 0)
    except Exception:
        u = 0
    out = [(bid, w) for bid, w in pool if bid not in EXCLUSIVE_BANNERS or u in EXCLUSIVE_BANNERS[bid]]
    return out or pool


def banner_allowed_for(bid, uid):
    try:
        u = int(uid or 0)
    except Exception:
        u = 0
    return bid not in EXCLUSIVE_BANNERS or u in EXCLUSIVE_BANNERS[bid]


PRIVACY_FIELDS = ("stats", "history", "achievements", "charts", "compare")
PRIVACY_LEVELS = ("everyone", "friends", "nobody")


def default_privacy():
    return {"stats": "everyone", "history": "everyone", "achievements": "everyone",
            "charts": "everyone", "compare": "everyone"}


def privacy_of(prof):
    out = default_privacy()
    p = prof.get("privacy") if isinstance(prof, dict) else None
    if isinstance(p, dict):
        for k in PRIVACY_FIELDS:
            v = str(p.get(k) or "")
            if v in PRIVACY_LEVELS:
                out[k] = v
    return out


def can_view(viewer, target, prof, field):
    if viewer and target and viewer == target:
        return True
    level = privacy_of(prof).get(field, "everyone")
    if level == "nobody":
        return False
    if level == "friends":
        try:
            tp = profiles.get(target) or {}
            return viewer in (tp.get("friends") or [])
        except Exception:
            return False
    return True


def public_stats_payload(viewer, target, tp):
    can = {f: can_view(viewer, target, tp, f) for f in PRIVACY_FIELDS}
    out = {"ok": True,
           "target": {"uid": _num(tp.get("uid")), "name": str(tp.get("name") or "")[:24],
                      "banner": tp.get("banner") or "none"},
           "can": can}
    st = ensure_stats(tp)
    if can["stats"]:
        out["stats"] = {k: st.get(k) for k in (
            "games", "wins", "losses", "draws", "duration", "streak", "best_streak", "earned",
            "props", "houses", "hotels", "trades", "player_trades", "jail", "jail_cards",
            "rent_in", "rent_out", "taxes", "rewards", "visited", "best_prop", "best_prop_price",
            "profit_prop", "profit_value")}
        out["modes"] = st.get("modes")
        out["ach_count"] = len(_sanitize_achievements(tp.get("achievements"))) if can["achievements"] else 0
        if can["achievements"]:
            out["stats_ach_count"] = len(tp.get("stats_ach") or {})
    if can["charts"] and can["stats"]:
        out["daily"] = st.get("daily")
    if can["achievements"]:
        out["achievements"] = [a for a in stats_ach_progress(st) if a["done"]]
        out["ach_unlocked"] = tp.get("stats_ach") or {}
    return out


def uid_of_key(pkey):
    try:
        p = profiles.get(sanitize_profile_key(pkey) or "")
        return int((p or {}).get("uid") or 0)
    except Exception:
        return 0


def sanitize_banner(v):
    s = str(v or "none")
    return s if s in ALLOWED_BANNERS else "none"


ALLOWED_DICE = ("dice-01-classic", "dice-02-oak", "dice-03-marble", "dice-04-steel", "dice-05-crystal",
                "dice-06-imperial", "dice-07-ruby", "dice-08-ice", "dice-09-holographic", "dice-10-artifact")


def sanitize_dice(v):
    s = str(v or "")
    return s if s in ALLOWED_DICE else "dice-01-classic"


# ===== Достижения: идентификаторы, редкости и очки =====
ACH_BY_RARITY = {
    "common": (["first_buy", "landowner", "first_rent", "lap_money", "taxpayer", "traveller", "lucky_double", "bad_day", "collector", "small_business"], 1),
    "uncommon": (["monopolist", "builder4", "rail_magnate", "utility_owner", "rich2000", "brink", "untouchable", "jail_authority", "generous", "double_hunter"], 3),
    "rare": (["empire10", "hotel_magnate", "iron_fist", "inv_investor", "lucky_ticket", "trade_master", "no_debt", "jail_escape", "building_boom", "black_day"], 5),
    "epic": (["king_realty", "rent_nightmare", "millionaire5000", "full_control", "unshakable", "enemy_bankruptcy", "escape_master", "great_trader", "fortune_collector", "survivor"], 10),
    "legendary": (["absolute_magnate", "hotel_king", "econ_terror", "invincible", "super_rich", "last_survivor", "trade_miracle", "impossible_rescue", "absolute_luck", "legend_monopoly"], 20),
}
ACH_POINTS = {}
for _ids, _pts in ACH_BY_RARITY.values():
    for _id in _ids:
        ACH_POINTS[_id] = _pts


def _sanitize_achievements(raw):
    """Оставляет только известные id достижений с числовой меткой времени."""
    out = {}
    if not isinstance(raw, dict):
        return out
    for _k, _v in raw.items():
        if isinstance(_k, str) and _k in ACH_POINTS:
            try:
                out[_k] = int(_v or 0)
            except Exception:
                out[_k] = 0
    return out


def _ach_points(unlocked):
    if not isinstance(unlocked, dict):
        return 0
    return sum(ACH_POINTS.get(k, 0) for k in unlocked.keys() if isinstance(k, str))


def _dice_for_pkey(pkey, fallback=""):
    _p = None
    try:
        _p = profiles.get(pkey or "") if pkey else None
    except Exception:
        _p = None
    if _p and _p.get("dice"):
        return sanitize_dice(_p.get("dice"))
    return sanitize_dice(fallback)


# ================= Статистика игроков =================
STATS_FILE = os.path.join(BASE_DIR, "matches.json")
matches = {}
matches_lock = threading.Lock()

# Ежедневные задания засчитываются ТОЛЬКО в серверных онлайн-партиях.
DAILY_QUESTS = [
    {"id": "online3",    "title": "Сыграть 3 онлайн-партии",            "target": 3,      "reward": 80},
    {"id": "win2",       "title": "Победить в 2 онлайн-партиях",        "target": 2,      "reward": 150},
    {"id": "props12",    "title": "Собрать 12 полей в онлайн-партиях",  "target": 12,     "reward": 120},
    {"id": "build8",     "title": "Построить 8 филиалов или отелей",    "target": 8,      "reward": 160},
    {"id": "rent100k",   "title": "Получить 100 000k аренды",           "target": 100000, "reward": 180},
    {"id": "trades3",    "title": "Заключить 3 сделки с игроками",      "target": 3,      "reward": 120},
    {"id": "survive3",   "title": "Завершить 3 партии без банкротства", "target": 3,      "reward": 140},
    {"id": "online30m",  "title": "Провести 30 минут в онлайн-партиях", "target": 1800,   "reward": 250, "unit": "min"},
]

STATS_ACH = [
    ("first_win", "Первая победа", "Выиграть первый матч", 1),
    ("winner10", "Победитель", "Одержать 10 побед", 10),
    ("veteran50", "Опытный игрок", "Сыграть 50 матчей", 50),
    ("champion100", "Настоящий чемпион", "Одержать 100 побед", 100),
    ("streak5", "Серия побед", "Выиграть 5 матчей подряд", 5),
    ("magnate50", "Магнат", "Приобрести 50 объектов недвижимости", 50),
    ("builder20", "Строитель", "Построить 20 домов", 20),
    ("hotel10", "Отельный магнат", "Построить 10 отелей", 10),
    ("team10", "Командный игрок", "Выиграть 10 матчей 2 на 2", 10),
    ("hours100", "Ветеран", "Провести в игре 100 часов", 360000),
]


def _num(v):
    try:
        return int(v or 0)
    except Exception:
        return 0


def _mode_zero():
    return {"games": 0, "wins": 0, "losses": 0, "draws": 0, "duration": 0, "earned": 0, "props": 0, "partners": {}}


def default_stats():
    return {
        "games": 0, "wins": 0, "losses": 0, "draws": 0, "duration": 0,
        "earned": 0, "spent": 0, "streak": 0, "best_streak": 0,
        "props": 0, "houses": 0, "hotels": 0, "trades": 0, "player_trades": 0,
        "jail": 0, "jail_cards": 0, "rent_in": 0, "rent_out": 0, "taxes": 0, "rewards": 0,
        "visited": 0, "best_prop": "", "best_prop_price": 0, "profit_prop": "", "profit_value": 0,
        "modes": {"classic": _mode_zero(), "team": _mode_zero()},
        "daily": {}, "updated": 0,
    }


def ensure_stats(prof):
    st = prof.get("stats")
    if not isinstance(st, dict):
        st = prof["stats"] = default_stats()
    for k, v in default_stats().items():
        if k not in st:
            st[k] = v
    if not isinstance(st.get("modes"), dict):
        st["modes"] = {"classic": _mode_zero(), "team": _mode_zero()}
    for m in ("classic", "team"):
        ms = st["modes"].get(m)
        if not isinstance(ms, dict):
            ms = st["modes"][m] = _mode_zero()
        for k, v in _mode_zero().items():
            if k not in ms:
                ms[k] = v
    if not isinstance(st.get("daily"), dict):
        st["daily"] = {}
    return st


def stats_ach_progress(st):
    st = st or default_stats()
    vals = {
        "first_win": _num(st.get("wins")), "winner10": _num(st.get("wins")),
        "veteran50": _num(st.get("games")), "champion100": _num(st.get("wins")),
        "streak5": _num(st.get("best_streak")), "magnate50": _num(st.get("props")),
        "builder20": _num(st.get("houses")), "hotel10": _num(st.get("hotels")),
        "team10": _num((st.get("modes", {}).get("team", {}) or {}).get("wins")),
        "hours100": _num(st.get("duration")),
    }
    out = []
    for aid, name, desc, need in STATS_ACH:
        cur = min(_num(vals.get(aid)), need)
        out.append({"id": aid, "name": name, "desc": desc, "need": need, "value": cur,
                    "done": cur >= need, "pct": int(round(cur * 100.0 / need)) if need else 100})
    return out


def _grant_stats_achievements(prof):
    st = ensure_stats(prof)
    unlocked = prof.get("stats_ach")
    if not isinstance(unlocked, dict):
        unlocked = prof["stats_ach"] = {}
    now = int(time.time())
    for a in stats_ach_progress(st):
        if a["done"] and a["id"] not in unlocked:
            unlocked[a["id"]] = now
    return unlocked


def backfill_stats(prof):
    """Разовый перенос старых сохранённых показателей профиля в новую статистику."""
    st = ensure_stats(prof)
    if _num(st.get("games")) > 0:
        return False
    played = _num(prof.get("played"))
    wins = _num(prof.get("wins"))
    if played <= 0:
        return False
    st["games"] = played
    st["wins"] = min(max(0, wins), played)
    st["losses"] = max(0, played - st["wins"])
    st["duration"] = max(0, _num(prof.get("total_duration")))
    st["earned"] = max(0, _num(prof.get("earnings")))
    st["best_streak"] = st["wins"]
    st["props"] = max(0, _num(prof.get("purchases")))
    st["player_trades"] = max(0, _num(prof.get("deals")))
    st["trades"] = st["player_trades"]
    st["best_prop"] = str(prof.get("best_property") or "")[:40]
    st["best_prop_price"] = max(0, _num(prof.get("best_price")))
    for mt in prof.get("matches") or []:
        try:
            ts = _num(mt.get("g")) / 1000.0
            day = time.strftime("%Y-%m-%d", time.localtime(ts))
            b = st["daily"].setdefault(day, {"games": 0, "wins": 0, "earned": 0, "spent": 0})
            b["games"] = _num(b.get("games")) + 1
            if mt.get("won"):
                b["wins"] = _num(b.get("wins")) + 1
        except Exception:
            pass
    st["backfilled"] = True
    st["updated"] = int(time.time())
    _grant_stats_achievements(prof)
    return True


def backfill_all_stats():
    changed = False
    for p in profiles.values():
        if isinstance(p, dict) and backfill_stats(p):
            changed = True
    if changed:
        save_profiles()


def load_matches():
    global matches
    if SUPABASE_ENABLED:
        try:
            matches = {str(k): v for k, v in _load_remote_doc("matches").items() if isinstance(v, dict)}
            if not matches:
                matches = _load_json_file(STATS_FILE)
            return
        except Exception as e:
            print("[storage] Supabase load matches failed, fallback to file:", e, flush=True)
    matches = _load_json_file(STATS_FILE)


def _daily_quest_ids(today, key=""):
    """3 случайных задания на сутки для конкретного профиля: детерминированы по
    (дата, ключ профиля, секрет сервера), поэтому не меняются при перезагрузке и
    одинаковы на всех инстансах, но у разных игроков выпадают разные наборы.
    """
    seed = hmac.new(_session_secret().encode("utf-8"),
                    ("daily_quests|" + str(today) + "|" + str(key)).encode("utf-8"),
                    hashlib.sha256).digest()
    rng = random.Random(int.from_bytes(seed, "big"))
    return [q["id"] for q in rng.sample(DAILY_QUESTS, min(3, len(DAILY_QUESTS)))]


def _quest_state(prof, key=""):
    """3 ежедневных задания: раз в сутки (UTC) для каждого игрока выбираются заново."""
    today = time.strftime("%Y-%m-%d", time.gmtime())
    qs = prof.get("daily_quests") if isinstance(prof.get("daily_quests"), dict) else {}
    if qs.get("date") != today:
        qs = {"date": today, "ids": _daily_quest_ids(today, key), "progress": {}, "claimed": []}
        prof["daily_quests"] = qs
    ids = qs.get("ids")
    if not isinstance(ids, list) or len(ids) != 3:
        ids = _daily_quest_ids(today, key)
        qs["ids"] = ids
    prog = qs.get("progress") if isinstance(qs.get("progress"), dict) else {}
    claimed = qs.get("claimed") if isinstance(qs.get("claimed"), list) else []
    by_id = {q["id"]: q for q in DAILY_QUESTS}
    return {"date": today, "quests": [
        {"id": by_id[qid]["id"], "title": by_id[qid]["title"], "target": by_id[qid]["target"],
         "reward": by_id[qid]["reward"], "unit": by_id[qid].get("unit", ""),
         "progress": min(by_id[qid]["target"], int(_num(prog.get(qid)))),
         "claimed": qid in claimed}
        for qid in ids if qid in by_id]}


def _advance_daily_quests(prof, key="", won=False, props=0, houses=0, hotels=0,
                          rent_in=0, ptrades=0, alive=True, duration=0):
    """Прогресс по итогам ОДНОЙ онлайн-партии (вызывается только из record_room_match)."""
    selected = {q["id"]: q["target"] for q in _quest_state(prof, key)["quests"]}
    prog = prof["daily_quests"].setdefault("progress", {})
    def add(qid, val):
        if qid not in selected:
            return
        prog[qid] = min(selected[qid], int(_num(prog.get(qid))) + max(0, int(_num(val))))
    add("online3", 1)
    add("props12", props)
    add("build8", int(_num(houses)) + int(_num(hotels)))
    add("rent100k", rent_in)
    add("trades3", ptrades)
    add("online30m", duration)
    if won:
        add("win2", 1)
    if alive:
        add("survive3", 1)


def save_matches():
    if SUPABASE_ENABLED:
        try:
            _save_remote_doc("matches", matches, merge=True)
            return
        except Exception as e:
            print("[storage] Supabase save matches failed, fallback to file:", e, flush=True)
    _save_json_file(STATS_FILE, matches)


def _legacy_from_match(prof, match, entry):
    """Старые счётчики профиля (played/wins/история/сделки) обновляет только запись матча."""
    mid = str(match.get("id") or "")
    won = bool(entry.get("won"))
    dur = max(0, _num(match.get("duration")))
    prof["played"] = _num(prof.get("played")) + 1
    pg = prof.get("played_games") if isinstance(prof.get("played_games"), list) else []
    if mid not in pg:
        pg.append(mid)
    prof["played_games"] = pg[-300:]
    if won:
        prof["wins"] = _num(prof.get("wins")) + 1
        wg = prof.get("win_games") if isinstance(prof.get("win_games"), list) else []
        wg.append(mid)
        prof["win_games"] = wg[-300:]
    else:
        prof["bankruptcies"] = _num(prof.get("bankruptcies")) + 1
        bg = prof.get("bankrupt_games") if isinstance(prof.get("bankrupt_games"), list) else []
        bg.append(mid)
        prof["bankrupt_games"] = bg[-300:]
    prof["finished"] = _num(prof.get("finished")) + 1
    prof["total_duration"] = _num(prof.get("total_duration")) + dur
    ms = prof.get("matches") if isinstance(prof.get("matches"), list) else []
    if not any(isinstance(x, dict) and x.get("g") == mid for x in ms):
        ms.append({"g": mid, "won": won, "d": dur})
    prof["matches"] = ms[-50:]
    acc = entry.get("acc") if isinstance(entry.get("acc"), dict) else {}
    prof["deals"] = _num(prof.get("deals")) + max(0, _num(acc.get("ptrades")))
    prof["purchases"] = _num(prof.get("purchases")) + max(0, _num(acc.get("props")))
    if acc.get("bestProp") and _num(acc.get("bestPrice")) > _num(prof.get("best_price")):
        prof["best_property"] = str(acc.get("bestProp"))[:40]
        prof["best_price"] = _num(acc.get("bestPrice"))
    prof["earnings"] = _num(prof.get("earnings")) + max(0, _num(entry.get("earned")))


def apply_match_to_profile(prof, match, entry):
    st = ensure_stats(prof)
    won = bool(entry.get("won"))
    draw = bool(entry.get("draw"))
    mode = match.get("mode") if match.get("mode") in ("classic", "team") else "classic"
    ms = st["modes"][mode]
    dur = max(0, _num(match.get("duration")))
    earned = max(0, _num(entry.get("earned")))
    props = max(0, _num(entry.get("props")))
    acc = entry.get("acc") if isinstance(entry.get("acc"), dict) else {}

    st["games"] += 1
    ms["games"] += 1
    if draw:
        st["draws"] += 1; ms["draws"] += 1; st["streak"] = 0
    elif won:
        st["wins"] += 1; ms["wins"] += 1; st["streak"] = _num(st.get("streak")) + 1
        st["best_streak"] = max(_num(st.get("best_streak")), st["streak"])
    else:
        st["losses"] += 1; ms["losses"] += 1; st["streak"] = 0
    st["duration"] += dur; ms["duration"] += dur
    st["earned"] += earned; ms["earned"] += earned
    st["props"] += props; ms["props"] += props
    st["houses"] += max(0, _num(acc.get("houses")))
    st["hotels"] += max(0, _num(acc.get("hotels")))
    st["trades"] += max(0, _num(acc.get("trades")))
    st["player_trades"] += max(0, _num(acc.get("ptrades")))
    st["jail"] += max(0, _num(acc.get("jail")))
    st["jail_cards"] += max(0, _num(acc.get("jcards")))
    st["rent_in"] += max(0, _num(acc.get("rentIn")))
    st["rent_out"] += max(0, _num(acc.get("rentOut")))
    st["taxes"] += max(0, _num(acc.get("taxes")))
    st["rewards"] += max(0, _num(acc.get("rewards")))
    st["spent"] += max(0, _num(acc.get("spent")))
    vis = acc.get("visited")
    if isinstance(vis, dict):
        st["visited"] += len(vis)
    bp = str(acc.get("bestProp") or "")
    if bp and _num(acc.get("bestPrice")) > _num(st.get("best_prop_price")):
        st["best_prop"] = bp
        st["best_prop_price"] = _num(acc.get("bestPrice"))
    pr = acc.get("propRent")
    if isinstance(pr, dict) and pr:
        name, val = max(pr.items(), key=lambda kv: _num(kv[1]))
        if _num(val) > _num(st.get("profit_value")):
            st["profit_prop"] = str(name)
            st["profit_value"] = _num(val)
    if mode == "team":
        mate = str(entry.get("mate") or "")
        if mate:
            ms["partners"][mate] = _num(ms["partners"].get(mate)) + 1
    day = time.strftime("%Y-%m-%d", time.localtime(_num(match.get("ended")) or time.time()))
    bucket = st["daily"].setdefault(day, {"games": 0, "wins": 0, "earned": 0, "spent": 0})
    bucket["games"] = _num(bucket.get("games")) + 1
    if won:
        bucket["wins"] = _num(bucket.get("wins")) + 1
    bucket["earned"] = _num(bucket.get("earned")) + earned
    bucket["spent"] = _num(bucket.get("spent")) + max(0, _num(acc.get("spent")))
    for d in sorted(st["daily"].keys())[:-120]:
        st["daily"].pop(d, None)
    st["updated"] = int(time.time())
    _grant_stats_achievements(prof)


def record_room_match(room, state):
    if not isinstance(state, dict) or not state.get("over"):
        return None
    started_raw = _num(state.get("startedAt")) or _num(room.created)
    # startedAt клиента приходит в миллисекундах, room.created и ended — в секундах
    started = int(started_raw / 1000) if started_raw > 10 ** 12 else int(started_raw)
    mid = "%s:%s" % (room.code, started)
    with room.cond:
        if getattr(room, "recorded_match", None) == mid:
            return None
        room.recorded_match = mid
    with matches_lock:
        if mid in matches:
            return None
    players_state = state.get("players") or []
    team_mode = bool(state.get("teamMode"))
    winner_team = state.get("winnerTeam")
    classic_res = state.get("classicResult") or {}
    try:
        classic_winner_seat = int(((classic_res.get("winner") or {}).get("seat")))
    except Exception:
        classic_winner_seat = None
    ended = int(time.time())
    duration = max(0, ended - started) if started else 0
    board = state.get("board") or []
    parts = []
    for s in room.seats:
        pk = sanitize_profile_key(s.get("pkey"))
        if not pk:
            continue
        seat = _num(s.get("seat"))
        pl = next((x for x in players_state if _num(x.get("id")) == seat), None)
        if not isinstance(pl, dict):
            continue
        team = pl.get("team")
        won = False
        if team_mode:
            won = winner_team is not None and team == winner_team
        elif classic_winner_seat is not None:
            won = seat == classic_winner_seat
        else:
            won = bool(state.get("winnerName")) and pl.get("name") == state.get("winnerName")
        props = houses = hotels = 0
        for tl in board:
            if not isinstance(tl, dict):
                continue
            ow = tl.get("owner")
            if ow is None or _num(ow) != seat:
                continue
            props += 1
            b = _num(tl.get("buildings"))
            if b >= 5:
                hotels += 1
            else:
                houses += b
        parts.append({
            "pkey": pk, "seat": seat, "name": str(pl.get("name") or s.get("name") or "")[:24],
            "team": team if team_mode else None, "won": bool(won), "draw": False,
            "alive": bool(pl.get("alive", True)),
            "balance": _num(pl.get("balance")), "turns": _num(pl.get("turns")),
            "earned": _num(pl.get("earned")), "acc": pl.get("acc") if isinstance(pl.get("acc"), dict) else {},
            "props": props, "houses": houses, "hotels": hotels, "mate": "",
        })
    # не засчитываем тестовые/неполноценные матчи
    if not parts or len(players_state) < 2 or duration < 30:
        with room.cond:
            room.recorded_match = None
        return None
    if team_mode:
        for e in parts:
            mate = next((x for x in parts if x["team"] == e["team"] and x["seat"] != e["seat"]), None)
            e["mate"] = mate["pkey"] if mate else ""
    match = {
        "id": mid, "code": room.code, "mode": "team" if team_mode else "classic",
        "started": started, "ended": ended, "duration": duration,
        "winnerTeam": winner_team if team_mode else None,
        "winner": str(state.get("winnerName") or "")[:24],
        "players": parts,
    }
    with profiles_lock:
        for e in parts:
            prof = profiles.get(e["pkey"])
            if prof is None:
                prof = {"name": e["name"], "sync_code": "", "coins": 0}
                profiles[e["pkey"]] = prof
            if not prof.get("name"):
                prof["name"] = e["name"]
            apply_match_to_profile(prof, match, e)
            _legacy_from_match(prof, match, e)
            _acc = e.get("acc") or {}
            _advance_daily_quests(prof, e["pkey"], won=bool(e["won"]), props=int(_num(e.get("props"))),
                                  houses=int(_num(_acc.get("houses"))),
                                  hotels=int(_num(_acc.get("hotels"))),
                                  rent_in=int(_num(_acc.get("rentIn"))),
                                  ptrades=int(_num(_acc.get("ptrades"))),
                                  alive=bool(e.get("alive", True)),
                                  duration=int(_num(match.get("duration"))))
            _wallet_credit(e["pkey"], 25 + (75 if e["won"] else 0), "match_reward", mid)
        save_profiles()
    with matches_lock:
        matches[mid] = match
        save_matches()
    return match


LOCAL_MODES = ("bots", "hotseat", "local", "classic", "team")


def record_client_match(key, data):
    """Матч, сыгранный локально (боты/hotseat): клиент присылает отчёт, сервер помечает его непроверенным."""
    started_raw = _num(data.get("started"))
    started = int(started_raw / 1000) if started_raw > 10 ** 12 else int(started_raw)
    duration = max(0, min(86400, _num(data.get("duration"))))
    now = int(time.time())
    if (started <= 0 or duration < 30 or started > now + 60 or started < now - 86400
            or duration > (now - started) + 120):
        return {"error": "bad_match"}, 400
    mode = str(data.get("mode") or "bots")
    if mode not in LOCAL_MODES:
        mode = "bots"
    mid = "local:%s:%s" % (key, started)
    with profiles_lock:
        prof = profiles.get(key)
        if prof is None:
            return {"error": "not_found"}, 404
        name = str(prof.get("name") or data.get("name") or "Игрок")[:24]
    raw_acc = data.get("acc") if isinstance(data.get("acc"), dict) else {}
    acc = {}
    for _ak in ("props", "houses", "hotels", "trades", "ptrades", "jail", "jcards",
                "rentIn", "rentOut", "taxes", "rewards", "spent", "bestPrice"):
        acc[_ak] = max(0, min(100000, _num(raw_acc.get(_ak))))
    for _dk in ("visited", "propRent"):
        dv = raw_acc.get(_dk)
        if isinstance(dv, dict):
            acc[_dk] = {str(k)[:40]: max(0, min(100000, _num(v))) for k, v in list(dv.items())[:40]}
    acc["bestProp"] = str(raw_acc.get("bestProp") or "")[:40]
    entry = {"pkey": key, "seat": 0, "name": name, "team": None,
             "won": bool(data.get("won")), "draw": bool(data.get("draw")),
             "balance": max(0, min(5000000, _num(data.get("balance")))),
             "turns": max(0, min(duration // 2 + 10, _num(data.get("turns")))),
             "earned": max(0, min(5000000, _num(data.get("earned")))),
             "acc": acc,
             "props": max(0, min(len(STREET_GROUP), _num(data.get("props")))),
             "houses": 0, "hotels": 0, "mate": ""}
    match = {"id": mid, "code": "local", "mode": mode, "started": started, "ended": started + duration,
             "duration": duration, "winnerTeam": None, "winner": str(data.get("winner") or "")[:24],
             "players": [entry], "verified": False}
    with matches_lock:
        if mid in matches:
            return {"ok": True, "dup": True, "id": mid}, 200
        matches[mid] = match  # резерв против одновременного двойного отчёта
    try:
        with profiles_lock:
            prof = profiles.get(key)
            if prof is not None:
                apply_match_to_profile(prof, match, entry)
                _legacy_from_match(prof, match, entry)
                # Задания начисляются только за онлайн-партии (record_room_match)
                # награда за локальную партию ограничена дневным лимитом (матч не проверен сервером)
                _day = time.strftime("%Y-%m-%d")
                if prof.get("local_reward_day") != _day:
                    prof["local_reward_day"] = _day
                    prof["local_reward_count"] = 0
                if _num(prof.get("local_reward_count")) < 20:
                    prof["local_reward_count"] = _num(prof.get("local_reward_count")) + 1
                    _wallet_credit(key, 25 + (75 if entry["won"] else 0), "local_match_reward", mid)
                save_profiles()
        with matches_lock:
            save_matches()
    except Exception:
        with matches_lock:
            matches.pop(mid, None)
        raise
    return {"ok": True, "id": mid}, 200


def stats_summary(prof):
    st = ensure_stats(prof)
    keys = ("games", "wins", "losses", "draws", "duration", "earned", "spent", "streak", "best_streak",
            "props", "houses", "hotels", "trades", "player_trades", "jail", "jail_cards",
            "rent_in", "rent_out", "taxes", "rewards", "visited", "best_prop", "best_prop_price",
            "profit_prop", "profit_value")
    return {
        "uid": _num(prof.get("uid")), "name": str(prof.get("name") or "")[:24],
        "coins": _num(prof.get("coins")),
        "stats": {k: st.get(k) for k in keys},
        "modes": st.get("modes"), "daily": st.get("daily"),
        "achievements": stats_ach_progress(st), "ach_unlocked": prof.get("stats_ach") or {},
    }


def matches_page(key, page=1, size=10, mode="", result="", q="", sort="desc"):
    with matches_lock:
        rows = []
        for m in matches.values():
            me = next((p for p in (m.get("players") or []) if p.get("pkey") == key), None)
            if not me:
                continue
            if mode and m.get("mode") != mode:
                continue
            res = "win" if me.get("won") else ("draw" if me.get("draw") else "lose")
            if result and res != result:
                continue
            if q:
                ql = q.lower()
                names = " ".join(str(p.get("name") or "") for p in (m.get("players") or [])).lower()
                if ql not in names:
                    continue
            rows.append(m)
        rows.sort(key=lambda m: m.get("ended") or 0, reverse=(sort != "asc"))
        total = len(rows)
        page = max(1, _num(page) or 1)
        size = max(1, min(50, _num(size) or 10))
        chunk = rows[(page - 1) * size: page * size]
        out = []
        for m in chunk:
            me = next((p for p in (m.get("players") or []) if p.get("pkey") == key), {})
            out.append({
                "id": m.get("id"), "mode": m.get("mode"), "started": m.get("started"), "ended": m.get("ended"),
                "duration": m.get("duration"), "winner": m.get("winner"), "winnerTeam": m.get("winnerTeam"),
                "result": "win" if me.get("won") else ("draw" if me.get("draw") else "lose"),
                "balance": me.get("balance"), "props": me.get("props"), "houses": me.get("houses"),
                "hotels": me.get("hotels"), "team": me.get("team"), "mate": me.get("mate"),
                "players": [{"name": p.get("name"), "team": p.get("team"), "won": p.get("won")} for p in (m.get("players") or [])],
            })
        return {"total": total, "page": page, "size": size, "items": out}


def _rank_value(metric, st, mode):
    ms = (st.get("modes", {}) or {}).get(mode or "", {}) or {}
    games = _num(ms.get("games")) if mode else _num(st.get("games"))
    wins = _num(ms.get("wins")) if mode else _num(st.get("wins"))
    if metric == "wins":
        return wins
    if metric == "winrate":
        return round(wins * 100.0 / games, 1) if games else 0
    if metric == "games":
        return games
    if metric == "earned":
        return _num(ms.get("earned")) if mode else _num(st.get("earned"))
    if metric == "streak":
        return _num(st.get("best_streak"))
    if metric == "team_wins":
        return _num((st.get("modes", {}).get("team", {}) or {}).get("wins"))
    return wins


RANK_METRICS = ("wins", "winrate", "games", "earned", "streak", "team_wins")


def rankings(key, metric="wins", mode=""):
    metric = metric if metric in RANK_METRICS else "wins"
    min_games = 5 if metric == "winrate" else 0
    rows = []
    for k, p in profiles.items():
        if not isinstance(p, dict):
            continue
        st = ensure_stats(p)
        if _num(st.get("games")) < max(1, min_games):
            continue
        if mode and not _num(((st.get("modes", {}) or {}).get(mode, {}) or {}).get("games")):
            continue
        rows.append({"key": k, "uid": _num(p.get("uid")), "name": str(p.get("name") or "")[:24],
                     "value": _rank_value(metric, st, mode)})
    rows.sort(key=lambda r: r["value"], reverse=True)
    me = None
    for i, r in enumerate(rows):
        if r["key"] == key:
            me = {"rank": i + 1, "uid": r["uid"], "name": r["name"], "value": r["value"]}
            break
    return {"metric": metric, "mode": mode or "all", "total": len(rows), "minGames": min_games,
            "top": [{"uid": r["uid"], "name": r["name"], "value": r["value"]} for r in rows[:10]],
            "me": me}


def recompute_stats():
    """Безопасный пересчёт агрегатов из сохранённой истории матчей."""
    with profiles_lock:
        for p in profiles.values():
            if isinstance(p, dict):
                p["stats"] = default_stats()
                p["stats_ach"] = {}
    with matches_lock:
        allm = sorted(matches.values(), key=lambda m: m.get("ended") or 0)
    with profiles_lock:
        for m in allm:
            for e in m.get("players") or []:
                prof = profiles.get(e.get("pkey"))
                if prof is not None:
                    apply_match_to_profile(prof, m, e)
        save_profiles()
    print("[stats] recomputed from %d matches" % len(allm), flush=True)


class Room:
    def __init__(self, code, count, host_name, title=None, mode="online", public=True, avatar=None, banner=None, pkey=None, dice=None):
        self.code = code
        self.mode = mode if mode in ("online", "team", "bots") else "online"
        self.authoritative = bool(SERVER_AUTHORITATIVE and game_engine and self.mode in ("online", "team"))
        try:
            _cnt = int(count or 4)
        except Exception:
            _cnt = 4
        self.count = 4 if self.mode == "team" else max(2, min(5, _cnt))
        self.title = ((title or "").strip()[:40]) or ("Лобби " + (host_name or "Игрок")[:24])
        self.public = bool(public)
        self.phase = "waiting"
        self.seats = [{"name": (host_name or "Игрок")[:24], "seat": 0, "pid": new_pid(), "banner": (sanitize_banner(banner) if banner_allowed_for(sanitize_banner(banner), uid_of_key(pkey)) else "none"), "pkey": sanitize_profile_key(pkey), "dice": _dice_for_pkey(sanitize_profile_key(pkey), dice),
                       "avatar": avatar or {"kind": "emoji", "emoji": ALLOWED_EMOJIS[0]}}]
        self.state = self.waiting_snapshot()
        self.version = 1
        self.intents = []
        self.seen_intents = set()
        self.seen_order = collections.deque()
        self.turn_seat = None
        self.pending_seat = None
        self.cond = threading.Condition()
        self.created = time.time()
        self.recorded_match = None
        self.engine = None
        self.events_by_version = {}
        self.engine_sig = None
        # Теневая модель сервера: синхронизируется из снапшотов хоста и позволяет
        # отклонять невозможные действия гостей и генерировать честные кубики.
        self.game = {"players": {}, "board": {}, "turn_state": "await_roll",
                     "pending": None, "dice": None, "dice_seq": 0, "server_seq": 0,
                     "turn_deadline": 0, "last_current": None, "last_timeout_tick": 0}

    def waiting_snapshot(self):
        return {"phase": self.phase, "seats": list(self.seats), "count": self.count,
                "title": self.title, "mode": self.mode, "public": self.public,
                "serverAuthoritative": self.authoritative}

    def touch_state(self, new_state):
        with self.cond:
            self.state = new_state
            self.version += 1
            self.cond.notify_all()
            return self.version

    def engine_signature(self):
        g = self.engine
        return (g.dice_seq, g.decision_seq, g.round, g.current, len(g.log),
                g.over, g.surrender_seq, g.turn_state,
                sum(1 for b in g.board if b["owner"] is not None),
                sum(b["buildings"] + (100 if b["mortgaged"] else 0) for b in g.board),
                tuple(p["balance"] for p in g.players),
                tuple(p["pos"] for p in g.players))

    def publish_engine(self):
        """Публикует снапшот движка и связанные с этой версией события для всех клиентов."""
        g = self.engine
        ev = g.pop_events()
        self.state = g.snapshot()
        self.version += 1
        self.events_by_version[self.version] = ev
        if len(self.events_by_version) > 60:
            for k in sorted(self.events_by_version)[:-60]:
                self.events_by_version.pop(k, None)
        self.turn_seat = g.current
        pend = g.pending or g._parked_pending
        self.pending_seat = pend["seat"] if pend else None
        self.engine_sig = self.engine_signature()
        if g.over:
            try:
                record_room_match(self, self.state)
            except Exception as _e:
                print("[stats] record failed:", _e, flush=True)
            self.phase = "closed"
            _enqueue_delete(self.code)
        _save_room(self, immediate=g.over)
        self.cond.notify_all()

    def add_intent(self, seat, intent):
        with self.cond:
            intent = dict(intent or {})
            iid = str(intent.get("intentId") or "")[:80]
            if iid:
                if iid in self.seen_intents:
                    return None
                self.seen_intents.add(iid)
                self.seen_order.append(iid)
                while len(self.seen_order) > 2000:
                    self.seen_intents.discard(self.seen_order.popleft())
            item = dict(intent)
            item["seat"] = seat
            item["_idx"] = len(self.intents)
            item["intent"] = dict(intent)
            self.intents.append(item)
            self.cond.notify_all()
            return item["_idx"]


rooms = {}
rooms_lock = threading.Lock()
ROOMS_FILE = os.path.join(BASE_DIR, "rooms.json")
rooms_persist = {}
# Кэш последних успешно прочитанных/записанных снапшотов: кратковременный сбой
# Supabase при рестарте не должен «терять» живые матчи, которые уже есть в БД.
rooms_cache = {}
_room_cache_lock = threading.Lock()
_room_save_q = queue.Queue()


def _device_hash(tok):
    return hashlib.sha256(str(tok or "").encode("utf-8")).hexdigest()


def _check_device(prof, device_token):
    """Возвращает (ok, new_device_token). Для старых профилей выполняет мягкую привязку."""
    stored = prof.get("device") if isinstance(prof, dict) else None
    if stored:
        return (bool(device_token) and hmac.compare_digest(stored, _device_hash(device_token))), ""
    tok = str(device_token or secrets.token_urlsafe(32))[:128]
    if isinstance(prof, dict):
        prof["device"] = _device_hash(tok)
    return True, tok


def _room_writer():
    """Асинхронная запись комнат: сеть Supabase не тормозит игровые запросы."""
    while True:
        item = _room_save_q.get()
        try:
            if item[0] == "save":
                _save_room_payload(item[1], item[2])
            elif item[0] == "delete":
                _delete_room_payload(item[1])
        except Exception as _e:
            print("[rooms] write failed:", _e, flush=True)
        _room_save_q.task_done()


def _enqueue_save(code, payload):
    _room_save_q.put(("save", code, payload))


def _enqueue_delete(code):
    _room_save_q.put(("delete", code))


def _room_doc_id(code):
    return "room:" + str(code)


def _load_all_room_payloads():
    if SUPABASE_ENABLED:
        last_err = None
        for attempt in range(2):
            try:
                # Выбираем только комнаты, не таща весь profiles/avatars/matches
                rows = _supabase_request("GET", "/rest/v1/mono_kv?select=id,data&id=like.room:*")
                out = {}
                for row in rows or []:
                    did = str(row.get("id") or "")
                    if did.startswith("room:") and isinstance(row.get("data"), dict):
                        out[did[5:]] = row["data"]
                with _room_cache_lock:
                    rooms_cache.clear()
                    rooms_cache.update(out)
                # синхронизируем локальную копию с удалённым источником
                rooms_persist.clear()
                rooms_persist.update(out)
                _save_json_file(ROOMS_FILE, rooms_persist)
                return out
            except Exception as e:
                last_err = e
                if attempt == 0:
                    time.sleep(0.3)
        # При рестарте процесс pristine: локальная копия — единственный источник,
        # если Supabase временно недоступна.
        local = {str(k): v for k, v in _load_json_file(ROOMS_FILE).items() if isinstance(v, dict)}
        with _room_cache_lock:
            local.update(rooms_cache)
        print(f"[rooms] supabase load failed, using local mirror ({len(local)} room(s)):", last_err, flush=True)
        return local
    out = {str(k): v for k, v in _load_json_file(ROOMS_FILE).items() if isinstance(v, dict)}
    if out:
        with _room_cache_lock:
            rooms_cache.clear()
            rooms_cache.update(out)
        return out
    with _room_cache_lock:
        return dict(rooms_cache)


def _save_room_payload(code, payload):
    with _room_cache_lock:
        rooms_cache[str(code)] = payload
    # Локальная копия всегда актуальна: при сбое Supabase/редеплое матч не пропадёт
    rooms_persist[str(code)] = payload
    _save_json_file(ROOMS_FILE, rooms_persist)
    if SUPABASE_ENABLED:
        try:
            row = _remote_doc_row(_room_doc_id(code))
            # Не откатываем комнату на более старую версию, если другой инстанс уже записал новую
            if row and isinstance(row[1], dict) and _num(row[1].get("version") or 0) > _num(payload.get("version") or 0):
                newer = row[1]
                with _room_cache_lock:
                    rooms_cache[str(code)] = newer
                rooms_persist[str(code)] = newer
                _save_json_file(ROOMS_FILE, rooms_persist)
                return True
            _save_remote_doc(_room_doc_id(code), payload)
            return True
        except Exception as e:
            print("[rooms] supabase save failed, local mirror kept:", e, flush=True)
            return False
    return True


def _delete_room_payload(code):
    with _room_cache_lock:
        rooms_cache.pop(str(code), None)
    rooms_persist.pop(str(code), None)
    _save_json_file(ROOMS_FILE, rooms_persist)
    if SUPABASE_ENABLED:
        try:
            _supabase_request("DELETE", "/rest/v1/mono_kv?id=eq." + quote(_room_doc_id(code), safe=""))
        except Exception:
            pass


def _save_room(room, immediate=False):
    """Троттлит запись снапшота комнаты: не чаще раза в 2 с, кроме ключевых событий."""
    now = time.time()
    if not immediate and getattr(room, "last_saved", 0) and now - room.last_saved < 2.0:
        room.save_dirty = True
        return
    room.last_saved = now
    room.save_dirty = False
    payload = {
        "code": room.code, "count": room.count, "mode": room.mode, "public": room.public,
        "title": room.title, "phase": room.phase, "created": room.created,
        "seats": list(room.seats), "version": room.version,
        "authoritative": room.authoritative, "saved": now,
        "state": room.engine.to_dict() if room.engine is not None else room.state,
    }
    _enqueue_save(room.code, payload)


def restore_room(payload):
    """Восстанавливает Room (вместе с движком) из сохранённого снапшота."""
    if not game_engine or not payload.get("authoritative") or not isinstance(payload.get("state"), dict):
        return None
    code = str(payload["code"])
    room = Room.__new__(Room)
    room.code = code
    room.mode = payload.get("mode", "online")
    room.count = _num(payload.get("count", 4))
    room.title = payload.get("title") or "Лобби"
    room.public = bool(payload.get("public", True))
    room.phase = payload.get("phase", "playing")
    room.seats = list(payload.get("seats") or [])
    room.created = _num(payload.get("created")) or time.time()
    # Увеличиваем версию при восстановлении: клиенты, державшие long-poll на старой
    # версии до редеплоя, сразу получат свежий снапшот, а не будут висеть 25 с.
    room.version = (_num(payload.get("version", 1)) or 1) + 1
    room.intents = []
    room.seen_intents = set()
    room.seen_order = collections.deque()
    room.turn_seat = None
    room.pending_seat = None
    room.cond = threading.Condition()
    room.recorded_match = None
    room.authoritative = True
    room.game = {"players": {}, "board": {}, "turn_state": "await_roll",
                 "pending": None, "dice": None, "dice_seq": 0, "server_seq": 0,
                 "turn_deadline": 0, "last_current": None, "last_timeout_tick": 0}
    room.engine = game_engine.Game.from_dict(payload["state"], ach_points=ACH_POINTS)
    room.events_by_version = {}
    room.engine_sig = room.engine_signature()
    room.state = room.engine.snapshot()
    room.last_saved = time.time()
    room.save_dirty = False
    sync_game_from_state(room, room.state)
    if room.engine.over:
        try:
            record_room_match(room, room.state)
        except Exception as _e:
            print("[stats] restore record failed:", _e, flush=True)
    return room


def load_rooms():
    """Загружает живые комнаты из Supabase/файла при старте сервера."""
    now = time.time()
    restored = 0
    try:
        for code, payload in _load_all_room_payloads().items():
            if payload.get("phase") == "closed" or now - _num(payload.get("saved")) > 6 * 3600:
                _delete_room_payload(code)
                continue
            room = restore_room(payload)
            if room:
                rooms[code] = room
                restored += 1
        if restored:
            print(f"[rooms] restored {restored} active room(s)", flush=True)
    except Exception as e:
        print("[rooms] load failed:", e, flush=True)


def load_room_by_code(code):
    code = (code or "").upper()
    payload = _load_all_room_payloads().get(code)
    if not payload or payload.get("phase") == "closed" or time.time() - _num(payload.get("saved")) > 6 * 3600:
        return None
    room = restore_room(payload)
    if room:
        with rooms_lock:
            rooms[code] = room
    return room


def sync_game_from_state(room, state):
    """Обновляет теневую модель сервера из снапшота хоста (не меняет dice/turn_state сервера)."""
    g = room.game
    pl = {}
    for p in state.get("players") or []:
        if isinstance(p, dict) and p.get("id") is not None:
            try:
                pl[int(p["id"])] = {"balance": _num(p.get("balance")), "pos": _num(p.get("pos")),
                                    "alive": bool(p.get("alive", True)), "team": p.get("team")}
            except Exception:
                pass
    if pl:
        g["players"] = pl
    bd = {}
    for i, b in enumerate(state.get("board") or []):
        if isinstance(b, dict):
            bd[i] = {"owner": None if b.get("owner") is None else _num(b.get("owner")),
                     "buildings": _num(b.get("buildings")), "mortgaged": bool(b.get("mortgaged"))}
    if bd:
        g["board"] = bd
    pend = state.get("pending")
    g["pending"] = (
        {"id": str(pend.get("id") or ""), "seat": _num(pend.get("seat")),
         "buttons": [str(x.get("value")) for x in (pend.get("buttons") or []) if isinstance(x, dict)]}
        if isinstance(pend, dict) else None
    )
    cur = state.get("current")
    if cur is not None:
        try:
            ci = int(cur)
            if g.get("last_current") is not None and ci != g["last_current"]:
                g["turn_state"] = "await_roll"
            g["last_current"] = ci
        except Exception:
            pass
    if state.get("over"):
        g["turn_state"] = "finished"
    tl = state.get("turnLeft")
    if tl is not None:
        g["turn_deadline"] = time.time() + max(0, _num(tl))


def judge_asset(room, seat, act, idx):
    """Серверная проверка действия с недвижимостью по теневой модели. Возвращает ошибку или None."""
    if idx not in STREET_GROUP:
        return "not_street"
    g = room.game
    b = g["board"].get(idx)
    me = g["players"].get(seat)
    if not isinstance(b, dict) or not isinstance(me, dict) or not me.get("alive"):
        return "state_unknown"  # хост ещё не опубликовал снапшот — не блокируем
    own = b.get("owner")

    def _ally(a, c):
        if a == c:
            return True
        pa, pc = g["players"].get(a), g["players"].get(c)
        return bool(room.mode == "team" and pa and pc and pa.get("team") is not None and pa.get("team") == pc.get("team"))

    if own is None or not _ally(own, seat):
        return "not_owner"  # чужое поле — сервер не даст заложить/построить
    grp = STREET_GROUP[idx]
    mates = GROUP_TILES[grp]

    def _owned_all():
        return all(isinstance(g["board"].get(i), dict) and g["board"][i].get("owner") is not None
                   and _ally(g["board"][i]["owner"], seat) for i in mates)

    def _group_mortgaged():
        return any(isinstance(g["board"].get(i), dict) and g["board"][i].get("mortgaged") for i in mates)

    if act == "mort":
        if b.get("mortgaged") or b.get("buildings", 0) > 0:
            return "cannot_mortgage"
    elif act == "unmort":
        if not b.get("mortgaged") or me.get("balance", 0) < round(STREET_PRICE[idx] * 0.6):
            return "cannot_unmortgage"
    elif act in ("build", "hotel"):
        if grp in GROUP_NOBUILD or not _owned_all() or _group_mortgaged() or me.get("balance", 0) < GROUP_BUILD[grp]:
            return "cannot_build"
        if act == "build" and b.get("buildings", 0) >= 4:
            return "cannot_build"
        if act == "hotel" and b.get("buildings", 0) != 4:
            return "cannot_hotel"
    elif act == "sellb":
        if b.get("buildings", 0) <= 0:
            return "cannot_sell"
    return None


_last_periodic_cleanup = 0


def _sync_wallet_mirror():
    """Сверяет зеркало prof['coins'] с coin_wallets из кэша (без сетевых запросов на профиль)."""
    try:
        changed = False
        wallets = wallet.store.load("wallets")
        ident = wallet.store.load("identities")
        with profiles_lock:
            for key, prof in profiles.items():
                if not isinstance(prof, dict):
                    continue
                uid = (ident.get(key) or {}).get("user_id")
                bal = int((wallets.get(uid) or {}).get("balance") or 0) if uid else int(_num(prof.get("coins") or 0))
                if int(_num(prof.get("coins") or 0)) != bal:
                    prof["coins"] = bal
                    changed = True
            if changed:
                save_profiles()
    except Exception as e:
        print("[wallet] mirror sync failed:", e, flush=True)


def periodic_cleanup(now):
    """Фоновая очистка сессий, комнат, rate-limit'ов и сверка кошелька (раз в 60 с)."""
    global _last_periodic_cleanup
    if now - _last_periodic_cleanup < 60:
        return
    _last_periodic_cleanup = now
    try:
        _sync_wallet_mirror()
    except Exception:
        pass
    try:
        _cleanup_sessions(now)
    except Exception:
        pass
    try:
        _cleanup_rooms()
    except Exception:
        pass
    try:
        with _rate_lock:
            for store in (_rate_hits, _pid_hits):
                for k in [k for k, q in store.items()
                          if not q or (isinstance(q, collections.deque) and now - q[-1] > 600)]:
                    store.pop(k, None)
    except Exception:
        pass
    try:
        stale = [c for c, p in list(rooms_persist.items())
                 if now - _num(p.get("saved") or p.get("created") or 0) > 6 * 3600]
        if stale:
            for c in stale:
                rooms_persist.pop(c, None)
                with _room_cache_lock:
                    rooms_cache.pop(c, None)
            _save_json_file(ROOMS_FILE, rooms_persist)
    except Exception:
        pass


def room_ticker():
    """Серверные таймеры хода: авто-бросок при истечении времени вместо банкротства."""
    while True:
        try:
            now = time.time()
            periodic_cleanup(now)
            with rooms_lock:
                active = list(rooms.values())
            for room in active:
                with room.cond:
                    if room.phase != "playing":
                        continue
                    if room.engine is not None:
                        room.engine.tick()
                        room.engine.start_turn_if_needed()
                        if room.engine_signature() != room.engine_sig:
                            room.publish_engine()
                        elif getattr(room, "save_dirty", False) and now - room.last_saved > 2.0:
                            _save_room(room)
                        continue
                    g = room.game
                    dl = g.get("turn_deadline") or 0
                    if g.get("turn_state") == "await_roll" and dl and now > dl and g.get("last_timeout_tick", 0) < dl:
                        g["last_timeout_tick"] = dl
                        g["server_seq"] += 1
                        seat = room.turn_seat if room.turn_seat is not None else 0
                        room.add_intent(seat, {"type": "timeout_tick", "ts": int(now),
                                               "server_seq": g["server_seq"]})
                        room.version += 1
                        room.cond.notify_all()
        except Exception:
            pass
        time.sleep(0.5)


def _supabase_request(method, path, body=None, extra_headers=None):
    url = SUPABASE_URL + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"apikey": SUPABASE_KEY, "Accept": "application/json"}
    # Новые ключи Supabase (sb_...) принимаются только по заголовку apikey;
    # Authorization: Bearer для них даёт 403. Legacy JWT (eyJ...) нужен и Bearer.
    if not SUPABASE_KEY.startswith("sb_"):
        headers["Authorization"] = "Bearer " + SUPABASE_KEY
    if data is not None:
        headers["Content-Type"] = "application/json"
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            text = resp.read().decode("utf-8")
            return json.loads(text) if text.strip() else None
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "ignore")[:300]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} {body}") from e


def _remote_doc_row(doc_id):
    """Возвращает (rev, payload, wrapped); старые документы без обёртки считаются rev=0."""
    rows = _supabase_request("GET", "/rest/v1/mono_kv?select=data&id=eq." + quote(doc_id, safe=""))
    if not isinstance(rows, list) or not rows or not isinstance(rows[0].get("data"), dict):
        return None
    raw = rows[0]["data"]
    if "_rev" in raw and "payload" in raw and isinstance(raw.get("payload"), dict):
        try:
            rev = int(raw.get("_rev") or 0)
        except Exception:
            rev = 0
        return rev, raw["payload"], True
    return 0, raw, False


def _load_remote_doc(doc_id):
    row = _remote_doc_row(doc_id)
    return row[1] if row else {}


def _save_remote_doc(doc_id, data, merge=False):
    """CAS-запись в mono_kv через условие data->>_rev=eq.<rev>.

    При конфликте (другой инстанс успел записать документ) перечитываем и
    объединяем по ключам, чтобы не потерять профили/avatars/матчи.
    """
    for attempt in range(4):
        row = _remote_doc_row(doc_id)
        rev = row[0] if row else 0
        remote = row[1] if row else {}
        is_wrapped = row[2] if row else False
        if merge and isinstance(remote, dict) and isinstance(data, dict):
            if doc_id == "profiles":
                # Слияние профилей по ключам: пустой/новый локальный профиль НИКОГДА не
                # перезаписывает существующий удалённый с данными (защита от потери аккаунта
                # при кратковременном сбое Supabase/редеплое). Псевдоключи CAS вычищаем.
                merged = {pk: pv for pk, pv in remote.items()
                          if pk not in ("_rev", "payload") and isinstance(pv, dict)}
                for pk, pv in data.items():
                    if pk in ("_rev", "payload") or not isinstance(pv, dict):
                        continue
                    rv = remote.get(pk)
                    if not isinstance(rv, dict):
                        merged[pk] = pv
                        continue
                    remote_has_data = bool(rv.get("name") or _num(rv.get("played")) or
                                           _num(rv.get("coins")) or rv.get("achievements") or
                                           rv.get("stats") or rv.get("sync_code"))
                    local_empty = (not pv.get("name") and not _num(pv.get("played")) and
                                   not _num(pv.get("wins")) and not pv.get("achievements") and
                                   not pv.get("stats") and not pv.get("sync_code"))
                    if remote_has_data and local_empty:
                        continue
                    if _num(pv.get("last_seen") or 0) >= _num(rv.get("last_seen") or 0):
                        merged[pk] = pv
            else:
                merged = {**remote, **data}
        else:
            merged = data
        wrapped = {"_rev": rev + 1, "payload": merged}
        cond = "data->>_rev=is.null" if (row and not is_wrapped) else "data->>_rev=eq." + str(rev)
        try:
            if row is not None:
                res = _supabase_request(
                    "PATCH",
                    "/rest/v1/mono_kv?id=eq." + quote(doc_id, safe="") + "&" + cond,
                    {"data": wrapped}, {"Prefer": "return=representation"})
            else:
                res = _supabase_request(
                    "POST", "/rest/v1/mono_kv?on_conflict=id", [{"id": doc_id, "data": wrapped}],
                    {"Prefer": "resolution=nothing,return=representation"})
            if isinstance(res, list) and res:
                if merge and isinstance(data, dict):
                    data.clear(); data.update(merged)
                return True
        except Exception as e:
            if attempt == 0:
                print("[storage] CAS unavailable, fallback to upsert:", e, flush=True)
                _supabase_request("POST", "/rest/v1/mono_kv?on_conflict=id",
                                  [{"id": doc_id, "data": wrapped}],
                                  {"Prefer": "resolution=merge-duplicates,return=minimal"})
                if merge and isinstance(data, dict):
                    data.clear(); data.update(merged)
                return True
            raise
    return False


def _load_json_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {str(k): v for k, v in data.items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


def _save_json_file(path, data):
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass

# --- аватары, привязанные к Telegram ID (сохраняются на диске) ---
ALLOWED_EMOJIS = ["🦊", "🐼", "🦉", "🐸", "🐱", "🐶", "🦁", "🐵"]
AVATARS_FILE = os.path.join(BASE_DIR, "avatars.json")
AVATAR_CACHE_DIR = os.path.join(BASE_DIR, "avatars_cache")
avatars = {}


def load_avatars():
    global avatars
    if SUPABASE_ENABLED:
        try:
            avatars = {str(k): v for k, v in _load_remote_doc("avatars").items() if isinstance(v, dict)}
            if not avatars:
                avatars = _load_json_file(AVATARS_FILE)  # мягкая миграция старого локального файла
            return
        except Exception as e:
            print(f"[storage] Supabase load avatars failed, fallback to file: {e}", flush=True)
    avatars = _load_json_file(AVATARS_FILE)


def save_avatars():
    if SUPABASE_ENABLED:
        try:
            _save_remote_doc("avatars", avatars, merge=True)
            return
        except Exception as e:
            print(f"[storage] Supabase save avatars failed, fallback to file: {e}", flush=True)
    _save_json_file(AVATARS_FILE, avatars)


load_avatars()

# --- профили игроков: имя, привязанное к Telegram ID (или устройству), и статистика игр ---
PROFILES_FILE = os.path.join(BASE_DIR, "profiles.json")
profiles = {}
profiles_lock = threading.RLock()
SUPABASE_PROFILES_LOADED = False


def load_profiles():
    global profiles, SUPABASE_PROFILES_LOADED
    if SUPABASE_ENABLED:
        try:
            # Защита от ироничной обёртки CAS / мусора: 'payload' и '_rev' не профили
            profiles = {str(k): v for k, v in _load_remote_doc("profiles").items()
                        if isinstance(v, dict) and k not in ("_rev", "payload")}
            if not profiles:
                profiles = {str(k): v for k, v in _load_json_file(PROFILES_FILE).items()
                            if isinstance(v, dict) and k not in ("_rev", "payload")}  # мягкая миграция
            SUPABASE_PROFILES_LOADED = True
            return
        except Exception as e:
            print(f"[storage] Supabase load profiles failed, fallback to file: {e}", flush=True)
    profiles = _load_json_file(PROFILES_FILE)


def save_profiles():
    if SUPABASE_ENABLED:
        try:
            _save_remote_doc("profiles", profiles, merge=True)
            return
        except Exception as e:
            print(f"[storage] Supabase save profiles failed, fallback to file: {e}", flush=True)
    _save_json_file(PROFILES_FILE, profiles)


load_profiles()


def _max_uid():
    mx = 0
    for p in profiles.values():
        if isinstance(p, dict):
            try:
                v = int(p.get("uid") or 0)
                if v > mx:
                    mx = v
            except Exception:
                pass
    return mx


def _valid_uid(prof):
    try:
        v = int(prof.get("uid") or 0)
        return v if v > 0 else 0
    except Exception:
        return 0


def _ensure_uid(prof, key):
    """UID постоянный: существующий номер никогда не пересчитывается; новый = max+1."""
    u = _valid_uid(prof)
    if u:
        return u
    prof["uid"] = _max_uid() + 1
    return prof["uid"]


def assign_all_uids():
    """Выдаёт uid только профилям без номера и разводит уже существующие дубли.
    Уникальные uid НЕ меняются никогда — ни при рестарте, ни при появлении новых игроков.
    """
    used = set()
    changed = False
    ordered = sorted(profiles.items(),
                     key=lambda kv: (_num(kv[1].get("last_seen") or 0) if isinstance(kv[1], dict) else 0, str(kv[0])))
    for k, p in ordered:
        if not isinstance(p, dict):
            continue
        u = _valid_uid(p)
        if u and u not in used:
            used.add(u)
            continue
        # Нет номера или дубль от старой сборки: выдаём новый свободный, не трогая чужие
        p["uid"] = _max_uid() + 1
        used.add(p["uid"])
        changed = True
    if changed:
        save_profiles()


try:
    assign_all_uids()
except Exception as _e:
    print("[storage] uid assignment failed:", _e, flush=True)


def upgrade_sync_codes():
    """Короткие коды синхронизации дополняем до 10 цифр (защита от перебора)."""
    used = set()
    for _p in profiles.values():
        if isinstance(_p, dict):
            _c = str(_p.get("sync_code") or "")
            if len(_c) == 10 and _c.isdigit():
                used.add(_c)
    changed = False
    for _p in profiles.values():
        if not isinstance(_p, dict):
            continue
        _c = str(_p.get("sync_code") or "")
        if len(_c) == 10 and _c.isdigit():
            continue
        if _c.isdigit() and _c:
            _cand = _c
            while len(_cand) < 10:
                _cand += str(secrets.randbelow(10))
            while _cand in used:
                _cand = str(secrets.randbelow(10 ** 10)).zfill(10)
        else:
            _cand = str(secrets.randbelow(10 ** 10)).zfill(10)
            while _cand in used:
                _cand = str(secrets.randbelow(10 ** 10)).zfill(10)
        _p["sync_code"] = _cand
        used.add(_cand)
        changed = True
    if changed:
        save_profiles()


try:
    upgrade_sync_codes()
except Exception as _e:
    print("[storage] sync code upgrade failed:", _e, flush=True)


def drop_legacy_achievements():
    """Удаляет сохранённые достижения старой системы из всех профилей."""
    removed = 0
    for _p in profiles.values():
        if isinstance(_p, dict):
            for _k in ("ach_unlocked", "ach_points"):
                if _k in _p:
                    _p.pop(_k, None)
                    removed += 1
    if removed:
        save_profiles()
    return removed


_legacy_ach_removed = drop_legacy_achievements()
if _legacy_ach_removed:
    print(f"[storage] removed legacy achievement fields: {_legacy_ach_removed}", flush=True)


def sanitize_profile_key(v):
    s = str(v or "")[:64]
    if ":" not in s:
        return ""
    kind, rest = s.split(":", 1)
    if kind == "tg":
        return s if rest.isdigit() and 1 <= len(rest) <= 20 else ""
    if kind == "anon":
        return s if rest and len(rest) <= 40 and all(c.isalnum() or c in "-_" for c in rest) else ""
    return ""


def sanitize_tg_id(v):
    s = str(v or "")
    return s if s.isdigit() and 1 <= len(s) <= 20 else ""


def sanitize_photo_url(v):
    s = str(v or "").strip()
    if len(s) > 600:
        return ""
    try:
        p = urlparse(s)
    except Exception:
        return ""
    host = (p.hostname or "").lower()
    if p.scheme != "https" or p.username or p.password:
        return ""
    if host == "t.me" or host == "telegram.org" or host.endswith(".telegram.org"):
        return s
    return ""


def sanitize_emoji(v):
    s = str(v or "")
    return s if s in ALLOWED_EMOJIS else ""


def _sniff_image_ct(data):
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"GIF8":
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _download_photo_bytes(url, max_bytes=2 * 1024 * 1024):
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
            "Accept": "image/avif,image/webp,image/*,*/*;q=0.8",
            "Referer": "https://telegram.org/"})
        with urllib.request.urlopen(req, timeout=15) as r:
            ct = r.headers.get_content_type() or ""
            data = r.read(max_bytes + 1)
        if not data:
            return None, "network:empty"
        if len(data) > max_bytes:
            return None, "too_large:%d" % len(data)
        _sniff = _sniff_image_ct(data)
        if _sniff:
            ct = _sniff
        elif not ct.startswith("image/"):
            return None, "bad_content_type:%s" % (ct or "none")
        return (data, ct), "ok"
    except urllib.error.HTTPError as e:
        return None, "http_%d" % e.code
    except Exception as e:
        return None, "network:%s" % type(e).__name__


def cache_avatar_photo(tg_id, url):
    path = os.path.join(AVATAR_CACHE_DIR, tg_id + ".img")
    existing = avatars.get(tg_id) or {}
    if os.path.exists(path):
        return existing.get("content_type") or "image/jpeg"
    _res, _reason = _download_photo_bytes(url)
    if not _res:
        return ""
    data, ct = _res
    try:
        os.makedirs(AVATAR_CACHE_DIR, exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
    except Exception:
        pass
    return ct


def _bot_token():
    t = (os.environ.get("TELEGRAM_BOT_TOKEN") or os.environ.get("BOT_TOKEN") or "").strip()
    if t:
        return t
    try:
        with open(os.path.join(BASE_DIR, "token.txt"), encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def check_tg_init_data(init_data, max_age=2 * 24 * 3600):
    """Проверяет initData. Возвращает (user, reason): reason = '' | 'no_token' | 'missing' | 'hash' | 'expired' | 'user'."""
    tok = _bot_token()
    if not tok:
        return None, "no_token"
    if not init_data:
        return None, "missing"
    try:
        pairs = dict(parse_qsl(str(init_data), keep_blank_values=True))
    except Exception:
        return None, "hash"
    received = pairs.pop("hash", "")
    if not received:
        return None, "hash"
    check = "\n".join("%s=%s" % (k, pairs[k]) for k in sorted(pairs))
    secret = hmac.new(b"WebAppData", tok.encode("utf-8"), hashlib.sha256).digest()
    calc = hmac.new(secret, check.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, received):
        return None, "hash"
    try:
        auth_date = int(pairs.get("auth_date") or 0)
        if auth_date > time.time() + 300:
            return None, "future"
        if max_age and auth_date < time.time() - max_age:
            return None, "expired"
        user = json.loads(pairs.get("user") or "{}")
        if not isinstance(user, dict) or not user.get("id"):
            return None, "user"
        return user, ""
    except Exception:
        return None, "user"


def verify_tg_init_data(init_data, max_age=2 * 24 * 3600):
    return check_tg_init_data(init_data, max_age)[0]


# ===== Серверные сессии вместо повторного использования Telegram initData =====
# initData принимается ТОЛЬКО на /api/auth/session в течение INITDATA_MAX_AGE,
# дальше клиент использует короткоживущий access-токен и отзываемый refresh-токен.
SESSION_TTL = 2 * 3600
REFRESH_TTL = 30 * 24 * 3600
INITDATA_MAX_AGE = 3600
_sessions_lock = threading.Lock()
_sessions = {}   # access -> {"key", "refresh", "exp", "auth_date"}
_refresh = {}    # refresh -> {"key", "exp", "auth_date", "access"}


def _cleanup_sessions(now):
    for store in (_sessions, _refresh):
        for k in [k for k, v in store.items() if v.get("exp", 0) < now]:
            store.pop(k, None)


_revoked_refresh = set()


def _session_secret():
    return (_bot_token() or SUPABASE_KEY or "monopoly-local")


# ===== Unified Coin Wallet (Web + Telegram Stars) =====
class ServerWalletStore:
    """Адаптер CoinWalletService: in-memory кэш + CAS-запись в Supabase mono_kv (wallet:*)
    или локальные JSON-файлы. Чтения НЕ ходят в сеть на каждый запрос — только один
    запрос при старте и запись при реальном изменении.
    """
    def __init__(self):
        self._cache = {}
        self._loaded = False
        self._lock = threading.RLock()

    def _path(self, name):
        return os.path.join(BASE_DIR, "wallet_" + str(name) + ".json")

    def reload(self):
        with self._lock:
            if SUPABASE_ENABLED:
                try:
                    rows = _supabase_request("GET", "/rest/v1/mono_kv?select=id,data&id=like.wallet:*")
                    cache = {}
                    for row in rows or []:
                        did = str(row.get("id") or "")
                        raw = row.get("data")
                        if not did.startswith("wallet:") or not isinstance(raw, dict):
                            continue
                        payload = raw.get("payload") if ("_rev" in raw and isinstance(raw.get("payload"), dict)) else raw
                        cache[did[7:]] = payload
                    self._cache = cache
                except Exception as e:
                    print("[wallet] cache reload failed, keep existing:", e, flush=True)
            else:
                self._cache = {}
                try:
                    for fn in os.listdir(BASE_DIR):
                        if fn.startswith("wallet_") and fn.endswith(".json"):
                            self._cache[fn[7:-5]] = _load_json_file(os.path.join(BASE_DIR, fn))
                except Exception:
                    pass
            self._loaded = True

    def load(self, name):
        with self._lock:
            if not self._loaded:
                self.reload()
            return json.loads(json.dumps(self._cache.get(str(name)) or {}))

    def save(self, name, data):
        name = str(name)
        with self._lock:
            if not self._loaded:
                self.reload()
            self._cache[name] = json.loads(json.dumps(data))
        if SUPABASE_ENABLED:
            try:
                return _save_remote_doc("wallet:" + name, data, merge=True)
            except Exception as e:
                print("[wallet] save failed, local cache kept:", e, flush=True)
                return False
        _save_json_file(self._path(name), data)
        return True


wallet = CoinWalletService(ServerWalletStore(), _session_secret())


def _wallet_packages_config():
    raw = (os.environ.get("COIN_PACKAGES_CONFIG") or "").strip()
    if raw:
        try:
            cfg = json.loads(raw)
            if isinstance(cfg, dict):
                return cfg
        except Exception as e:
            print("[wallet] bad COIN_PACKAGES_CONFIG:", e, flush=True)
    path = os.path.join(BASE_DIR, "coin_packages.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                cfg = json.load(f)
            if isinstance(cfg, dict):
                return cfg
        except Exception:
            pass
    return APPROVED_PACKAGES


def _wallet_uid_for_key(key):
    key = str(key or "")
    if key.startswith("tg:"):
        return wallet.ensure_user("tg", key[3:])
    if key.startswith("anon:"):
        return wallet.ensure_user("anon", key)
    return wallet.ensure_user("web", key)


def _wallet_credit(key, amount, source, reference_id=""):
    uid = _wallet_uid_for_key(key)
    bal, _ = wallet.credit(uid, amount, source, reference_id)
    prof = profiles.get(str(key or ""))
    if isinstance(prof, dict):
        prof["coins"] = bal
    return bal


def _set_profile_coins_locked(key, bal):
    with profiles_lock:
        prof = profiles.get(str(key or ""))
        if isinstance(prof, dict):
            prof["coins"] = int(bal)


def _wallet_debit(key, amount, source, reference_id=""):
    uid = _wallet_uid_for_key(key)
    bal, entry = wallet.debit(uid, amount, source, reference_id)
    if entry:
        prof = profiles.get(str(key or ""))
        if isinstance(prof, dict):
            prof["coins"] = bal
    return bal, entry


def _wallet_migrate_profiles():
    """Однократный перенос существующих профильных монет в единый кошелёк."""
    migrated = wallet._all("migrated")
    for key, prof in list(profiles.items()):
        if key in migrated or not isinstance(prof, dict):
            continue
        bal = int(_num(prof.get("coins") or 0))
        uid = _wallet_uid_for_key(key)
        if bal:
            cur = wallet.get_balance(uid)
            if cur < bal:
                wallet.credit(uid, bal - cur, "migration", key, "migration")
            prof["coins"] = wallet.get_balance(uid)
        migrated[key] = True
    wallet.store.save("migrated", migrated)


gifts = GiftCodeService(wallet)


def _admin_rooms():
    with rooms_lock:
        active = list(rooms.values())
    return [{"code": r.code, "phase": r.phase, "mode": r.mode, "count": r.count,
             "seats": [{"seat": s.get("seat"), "name": s.get("name")} for s in (r.seats or [])],
             "version": r.version, "created": r.created} for r in active]


def _admin_close_room(code):
    code = str(code or "").strip().upper()
    with rooms_lock:
        room = rooms.pop(code, None)
    if not room:
        return False
    try:
        with room.cond:
            room.cond.notify_all()
    except Exception:
        pass
    _enqueue_delete(code)
    try:
        _delete_room_payload(code)
    except Exception:
        pass
    return True


admin_api = AdminAPI(wallet, gifts, {
    "uid_for": lambda key: _wallet_uid_for_key(key),
    "sync_profile_coins": lambda key, bal: _set_profile_coins_locked(key, bal),
    "save_profiles": lambda: save_profiles(),
    "profiles": lambda: dict(profiles),
    "matches": lambda: dict(matches),
    "avatars": lambda: dict(avatars),
    "save_avatars": lambda: save_avatars(),
    "rooms": _admin_rooms,
    "online_players": lambda: sum(len(r["seats"]) for r in _admin_rooms() if r["phase"] == "playing"),
    "close_room": _admin_close_room,
    "ach_points": ACH_POINTS,
    "supabase_enabled": lambda: SUPABASE_ENABLED,
    "profiles_loaded": lambda: SUPABASE_PROFILES_LOADED,
    "admin_token_set": lambda: bool(WALLET_ADMIN_TOKEN),
    "telegram_secret_set": lambda: bool(TELEGRAM_WEBHOOK_SECRET),
    "sandbox": lambda: WALLET_SANDBOX,
    "stars_diag": lambda: _wallet_stars_diag(),
    "content_catalog": lambda: {
        "banners": list(ALLOWED_BANNERS), "exclusive_banners": {k: list(v) for k, v in EXCLUSIVE_BANNERS.items()},
        "dice": list(ALLOWED_DICE),
        "cases": {"bronze": {"price": 50}, "silver": {"price": 150}, "gold": {"price": 400}},
        "package_sizes": list(PACKAGE_SIZES),
    },
})

_gift_attempts = {}
_gift_attempts_lock = threading.Lock()


def _gift_rate_limited(uid, limit=10, window=60):
    now = time.time()
    with _gift_attempts_lock:
        q = _gift_attempts.setdefault(str(uid), collections.deque())
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            return True
        q.append(now)
        if len(_gift_attempts) > 5000:
            for k in [k for k, d in _gift_attempts.items() if not d or now - d[-1] > window]:
                _gift_attempts.pop(k, None)
    return False


try:
    wallet.store.reload()
    wallet.seed_packages(_wallet_packages_config())
    _wallet_migrate_profiles()
except Exception as _e:
    print("[wallet] init failed:", _e, flush=True)


def _token_version(key):
    """Версия токенов профиля хранится в Supabase, поэтому отзыв переживает редеплой."""
    try:
        prof = profiles.get(str(key or ""))
        return int(prof.get("token_version") or 0) if isinstance(prof, dict) else 0
    except Exception:
        return 0


def make_refresh_token(key, auth_date=None):
    """Подписанный refresh с версией профиля: переживает редеплой и отзывается logout."""
    now = time.time()
    ad = int(auth_date or now)
    exp = int(now) + REFRESH_TTL
    ver = _token_version(key)
    msg = f"refresh|{key}|{ad}|{exp}|{ver}"
    sig = hmac.new(_session_secret().encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{msg}|{sig}".encode("utf-8")).decode("ascii")


def parse_refresh_token(token):
    try:
        plain, sig = base64.urlsafe_b64decode(str(token or "").encode("utf-8")).decode("utf-8").rsplit("|", 1)
        parts = plain.split("|")
        # 4 части = токены старого формата (версия 0), 5 = с token_version
        if len(parts) not in (4, 5) or parts[0] != "refresh":
            return None
        key, ad, exp = parts[1], int(parts[2]), int(parts[3])
        ver = int(parts[4]) if len(parts) == 5 else 0
        if exp < time.time() or not sanitize_profile_key(key):
            return None
        calc = hmac.new(_session_secret().encode("utf-8"), plain.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, sig):
            return None
        if ver != _token_version(key):
            return None
        return key, ad, ver
    except Exception:
        return None


def issue_session(key, auth_date=None):
    now = time.time()
    ad = int(auth_date or now)
    refresh = make_refresh_token(key, ad)
    access = secrets.token_urlsafe(32)
    with _sessions_lock:
        _cleanup_sessions(now)
        _refresh[refresh] = {"key": key, "auth_date": ad, "exp": now + REFRESH_TTL, "access": access}
        _sessions[access] = {"key": key, "refresh": refresh, "auth_date": ad, "exp": now + SESSION_TTL}
    return access, refresh


def make_session_token(key, ttl=SESSION_TTL):
    """Выдаёт access-токен серверной сессии (используется и при sync_redeem)."""
    access, _refresh_token = issue_session(key)
    return access


def check_session_token(token, key):
    with _sessions_lock:
        s = _sessions.get(str(token or ""))
        return bool(s and s["key"] == key and s["exp"] > time.time())


def refresh_session(refresh_token):
    now = time.time()
    tok = str(refresh_token or "")
    parsed = parse_refresh_token(tok)
    if not parsed:
        return None, None
    key, ad, _ver = parsed
    with _sessions_lock:
        if tok in _revoked_refresh:
            return None, None
        _cleanup_sessions(now)
        r = _refresh.get(tok)
        if r and r.get("access") in _sessions:
            _sessions.pop(r["access"], None)
        access = secrets.token_urlsafe(32)
        _refresh[tok] = {"key": key, "auth_date": ad, "exp": now + REFRESH_TTL, "access": access}
        _sessions[access] = {"key": key, "refresh": tok, "auth_date": ad, "exp": now + SESSION_TTL}
    return access, tok


def _bump_token_version(key):
    """Инвалидирует все ранее выданные refresh-токены профиля (сохраняется в БД)."""
    key = str(key or "")
    if not key or not sanitize_profile_key(key):
        return
    with profiles_lock:
        prof = profiles.get(key)
        if prof is None:
            prof = {}
            profiles[key] = prof
        prof["token_version"] = int(prof.get("token_version") or 0) + 1
        save_profiles()


def revoke_session(token, refresh_token=None):
    with _sessions_lock:
        s = _sessions.pop(str(token or ""), None)
        key = s.get("key") if s else ""
        if s and s.get("refresh"):
            _refresh.pop(s["refresh"], None)
            _revoked_refresh.add(s["refresh"])
    # profiles_lock берём только после отпускания _sessions_lock (иначе возможен deadlock)
    if key:
        _bump_token_version(key)
        return
    parsed = parse_refresh_token(refresh_token)
    if parsed:
        _bump_token_version(parsed[0])


def _check_profile_auth(data, key):
    """tg-ключ подтверждается только серверной сессией; initData не принимается повторно."""
    if not key.startswith("tg:"):
        # Анонимный профиль в браузере работает без входа, но поддельный initData отклоняем
        if data.get("initData") and _bot_token() and verify_tg_init_data(data.get("initData")) is None:
            return "bad_initdata"
        if data.get("session") and not check_session_token(data.get("session"), key):
            return "session_expired"
        return ""
    if not _bot_token():
        return ""
    if check_session_token(data.get("session"), key):
        return ""
    if data.get("initData"):
        # Прямое использование initData больше не допускается: нужен обмен на сессию
        return "initdata_replay_blocked"
    return "session_required"


def _check_tg_auth(data, tg_id):
    if not _bot_token():
        return ""
    key = "tg:" + str(tg_id)
    if check_session_token(data.get("session"), key):
        return ""
    if data.get("initData"):
        return "initdata_replay_blocked"
    return "session_required"


def _cached_photo_b64(tg_id):
    try:
        _p = os.path.join(AVATAR_CACHE_DIR, tg_id + ".img")
        if os.path.exists(_p) and os.path.getsize(_p) <= 2 * 1024 * 1024:
            with open(_p, "rb") as f:
                return base64.b64encode(f.read()).decode("ascii")
    except Exception:
        pass
    return ""


def fetch_tg_photo_binding(tg_id):
    tok = _bot_token()
    if not tok:
        return None, "no_token", ""
    try:
        req = urllib.request.Request(
            "https://api.telegram.org/bot%s/getUserProfilePhotos?user_id=%s&limit=1" % (tok, tg_id),
            headers={"User-Agent": "MonopolyServer/1.0"})
        with urllib.request.urlopen(req, timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
        photos = ((data or {}).get("result") or {}).get("photos") or []
        if not photos or not photos[0]:
            return None, "no_photos", ""
        file_id = photos[0][-1].get("file_id")
        if not file_id:
            return None, "no_photos", ""
        req2 = urllib.request.Request(
            "https://api.telegram.org/bot%s/getFile?file_id=%s" % (tok, file_id),
            headers={"User-Agent": "MonopolyServer/1.0"})
        with urllib.request.urlopen(req2, timeout=5) as r2:
            fdata = json.loads(r2.read().decode("utf-8"))
        file_path = ((fdata or {}).get("result") or {}).get("file_path")
        if not file_path:
            return None, "no_file_path", ""
        _res, _dl_reason = _download_photo_bytes("https://api.telegram.org/file/bot%s/%s" % (tok, file_path))
        if not _res:
            return None, "download_failed", _dl_reason
        _data, ct = _res
        _b = {"kind": "photo", "photo_url": "", "content_type": ct, "updated": int(time.time())}
        _b64 = base64.b64encode(_data).decode("ascii")
        if _b64:
            _b["photo_b64"] = _b64
        avatars[tg_id] = _b
        save_avatars()
        try:
            os.makedirs(AVATAR_CACHE_DIR, exist_ok=True)
            with open(os.path.join(AVATAR_CACHE_DIR, tg_id + ".img"), "wb") as f:
                f.write(_data)
        except Exception:
            pass
        return photo_desc(tg_id), "ok", ""
    except Exception:
        return None, "api_error", ""


def photo_desc(tg_id, fallback=""):
    d = {"kind": "photo", "tg_id": tg_id, "url": "/api/avatar/" + tg_id}
    if fallback:
        d["fallback"] = fallback
    return d


_photo_fetch_at = {}
_photo_fetch_lock = threading.Lock()


def ensure_tg_photo(tg_id):
    """Подтягивает фото из Telegram один раз и кэширует на сервере (не чаще раза в 10 минут)."""
    if not tg_id or not _bot_token():
        return None
    try:
        if ("tg:" + str(tg_id)) not in profiles:
            return None
    except Exception:
        return None
    now = time.time()
    with _photo_fetch_lock:
        if now - _photo_fetch_at.get(tg_id, 0) < 600:
            return None
        _photo_fetch_at[tg_id] = now
    desc, reason, detail = fetch_tg_photo_binding(tg_id)
    if not desc:
        print(f"[avatar] lazy fetch tg={tg_id} reason={reason} detail={detail}", flush=True)
    return desc


def profile_avatar_desc(key):
    try:
        if not str(key).startswith("tg:"):
            return None
        tid = sanitize_tg_id(str(key)[3:])
        if not tid:
            return None
        return binding_to_desc(avatars.get(tid), tid)
    except Exception:
        return None


def store_photo_binding(tg_id, url):
    ct = cache_avatar_photo(tg_id, url)
    _b = {"kind": "photo", "photo_url": url,
          "content_type": ct or "image/jpeg", "updated": int(time.time())}
    _b64 = _cached_photo_b64(tg_id)
    if _b64:
        _b["photo_b64"] = _b64
    avatars[tg_id] = _b
    save_avatars()
    return photo_desc(tg_id, url)


def binding_to_desc(binding, tg_id):
    if not isinstance(binding, dict):
        return None
    if binding.get("kind") == "emoji":
        e = sanitize_emoji(binding.get("emoji"))
        if e:
            return {"kind": "emoji", "emoji": e, "explicit": True}
    if binding.get("kind") == "photo":
        if binding.get("photo_b64"):
            return photo_desc(tg_id)
        _u = sanitize_photo_url(binding.get("photo_url"))
        if _u:
            return photo_desc(tg_id, _u)
        if os.path.exists(os.path.join(AVATAR_CACHE_DIR, tg_id + ".img")):
            return photo_desc(tg_id)
    return None


def _friend_rows(prof):
    keys = []
    for f in ("friends", "friend_in", "friend_out"):
        v = prof.get(f) or []
        if isinstance(v, list):
            for k in v:
                if isinstance(k, str) and k not in keys:
                    keys.append(k)
    out = {}
    for k in keys:
        p = profiles.get(k) or {}
        av = None
        if k.startswith("tg:") and k[3:] in avatars:
            av = binding_to_desc(avatars.get(k[3:]), k[3:])
        try:
            ls = int(p.get("last_seen") or 0)
        except Exception:
            ls = 0
        out[k] = {"uid": int(p.get("uid") or 0), "name": str(p.get("name") or "")[:24], "banner": p.get("banner") or "none", "last_seen": ls, "avatar": av, "online": bool(ls and int(time.time()) - ls <= 100)}
    return out


def resolve_avatar(data, seat):
    data = data or {}
    tg = sanitize_tg_id(data.get("tg_id") or data.get("tgId"))
    kind = str(data.get("avatar_kind") or "")
    emoji = sanitize_emoji(data.get("emoji") or data.get("avatar_emoji"))
    photo = sanitize_photo_url(data.get("photo_url"))
    if tg and kind == "emoji" and emoji:
        avatars[tg] = {"kind": "emoji", "emoji": emoji, "updated": int(time.time())}
        save_avatars()
        return {"kind": "emoji", "emoji": emoji, "explicit": True}
    if tg and photo and kind in ("photo", ""):
        return store_photo_binding(tg, photo)
    if tg and tg in avatars:
        d = binding_to_desc(avatars[tg], tg)
        if d:
            return d
    elif tg:
        # Если Telegram-фото ещё не было загружено, подтягиваем его один раз при создании комнаты
        try:
            ensure_tg_photo(tg)
            d = binding_to_desc(avatars.get(tg), tg)
            if d:
                return d
        except Exception:
            pass
    if emoji:
        return {"kind": "emoji", "emoji": emoji}
    if photo:
        return {"kind": "photo", "url": photo}
    return {"kind": "emoji", "emoji": ALLOWED_EMOJIS[seat % 4]}


def make_code():
    _cleanup_rooms()
    while True:
        code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))
        with rooms_lock:
            if code not in rooms:
                return code


def _cleanup_rooms(max_age=6 * 3600, max_rooms=120):
    """Убирает заброшенные комнаты, чтобы память сервера и Supabase не росли бесконечно."""
    now = time.time()
    removed = []
    with rooms_lock:
        for code, room in list(rooms.items()):
            try:
                stale = now - room.created > max_age
            except Exception:
                stale = True
            if stale:
                rooms.pop(code, None)
                removed.append(code)
        if len(rooms) > max_rooms:
            for code, room in sorted(rooms.items(), key=lambda kv: kv[1].created)[: len(rooms) - max_rooms]:
                rooms.pop(code, None)
                removed.append(code)
    for code in removed:
        try:
            _enqueue_delete(code)
        except Exception:
            pass


# ===== Платёжные адаптеры и утилиты кошелька =====
WALLET_SANDBOX = (os.environ.get("WALLET_SANDBOX") or "").strip() in ("1", "true", "yes")
WALLET_WEBHOOK_SECRET = (os.environ.get("WALLET_WEBHOOK_SECRET") or _session_secret()).strip()
TELEGRAM_WEBHOOK_SECRET = (os.environ.get("TELEGRAM_WEBHOOK_SECRET") or "").strip()
WALLET_ADMIN_TOKEN = (os.environ.get("WALLET_ADMIN_TOKEN") or "").strip()
YOOKASSA_SHOP_ID = (os.environ.get("YOOKASSA_SHOP_ID") or "").strip()
YOOKASSA_SECRET_KEY = (os.environ.get("YOOKASSA_SECRET_KEY") or "").strip()
YOOKASSA_RETURN_URL = (os.environ.get("YOOKASSA_RETURN_URL") or "").strip() or (
    (os.environ.get("WEBAPP_URL") or "https://monopoly-webapp-7mm6.onrender.com").rstrip("/") + "/?wallet_return=1")
YOOKASSA_IPS = ("185.71.76.", "185.71.77.", "77.75.153.", "77.75.154.", "77.75.156.11",
                "77.75.156.35", "2a02:5180:")


def _yookassa_enabled():
    return bool(YOOKASSA_SHOP_ID and YOOKASSA_SECRET_KEY)


def _yookassa_api(method, path, body=None, idempotence_key=None):
    auth = base64.b64encode((YOOKASSA_SHOP_ID + ":" + YOOKASSA_SECRET_KEY).encode("utf-8")).decode("ascii")
    headers = {"Authorization": "Basic " + auth, "Accept": "application/json"}
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"
    if idempotence_key:
        headers["Idempotence-Key"] = str(idempotence_key)
    req = urllib.request.Request("https://api.yookassa.ru/v3" + path, data=data,
                                 headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _yookassa_ip_ok(handler):
    ip = client_ip(handler)
    return any(ip.startswith(prefix) for prefix in YOOKASSA_IPS)


def _tg_api(method, payload):
    tok = _bot_token()
    if not tok:
        raise RuntimeError("bot_token_missing")
    req = urllib.request.Request("https://api.telegram.org/bot" + tok + "/" + method,
                                 data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            out = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            out = json.loads(e.read().decode("utf-8"))
        except Exception:
            raise RuntimeError("Telegram HTTP " + str(e.code)) from e
        raise RuntimeError(str(out.get("description") or ("Telegram HTTP " + str(e.code)))) from e
    if isinstance(out, dict) and not out.get("ok"):
        raise RuntimeError(str(out.get("description") or "telegram_api_error"))
    return out


def _wallet_session_uid(data):
    key = sanitize_profile_key(data.get("key") or "")
    if not key:
        return "", ""
    err = _check_profile_auth(data, key)
    if err:
        return "", ""
    return key, _wallet_uid_for_key(key)


def _wallet_webhook_ok(headers, raw_body):
    """Проверка подписи HMAC-SHA256 вебхука Web-провайдера."""
    sig = headers.get("X-Wallet-Signature") or ""
    calc = hmac.new(WALLET_WEBHOOK_SECRET.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, calc)


def _wallet_stars_diag():
    info = (_tg_api("getWebhookInfo", {}) or {}).get("result") or {}
    me = (_tg_api("getMe", {}) or {}).get("result") or {}
    star_err = ""
    try:
        star_bal = (_tg_api("getMyStarBalance", {}) or {}).get("result") or {}
    except Exception as e:
        star_bal = {}
        star_err = str(e)[:200]
    orders = wallet.store.load("orders")
    paid = [o for o in orders.values()
            if isinstance(o, dict) and o.get("status") == "paid" and o.get("provider") == "telegram_stars"]
    return {"ok": True, "bot": me.get("username"),
            "star_balance": star_bal.get("amount"), "star_error": star_err,
            "paid_stars_orders": len(paid),
            "webhook_url": info.get("url"),
            "pending_updates": info.get("pending_update_count"),
            "last_error": info.get("last_error_message"),
            "env_secret_set": bool(TELEGRAM_WEBHOOK_SECRET),
            "env_webhook_url_set": bool(os.environ.get("TELEGRAM_WEBHOOK_URL")),
            "admin_token_set": bool(WALLET_ADMIN_TOKEN)}


def _wallet_answer_pre_checkout(query_id, ok, error_message=""):
    try:
        _tg_api("answerPreCheckoutQuery", {"pre_checkout_query_id": query_id, "ok": bool(ok),
                                           **({} if ok else {"error_message": error_message or "Не удалось подтвердить заказ"})})
    except Exception as e:
        print("[wallet] answerPreCheckoutQuery failed:", e, flush=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def handle(self):
        try:
            super().handle()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass

    def log_message(self, fmt, *args):
        pass

    CORS_EXTRA_HOSTS = ("localhost", "127.0.0.1", "::1")

    def _cors_origin(self):
        origin = (self.headers.get("Origin") or "").strip().rstrip("/")
        if not origin:
            return ""
        exact = set(ALLOWED_ORIGINS) | set(DEFAULT_TRUSTED_ORIGINS)
        if origin in exact:
            return origin
        try:
            p = urlparse(origin)
            host = (p.hostname or "").lower()
            port = p.port
        except Exception:
            return ""
        if not host:
            return ""
        # Локальная разработка: http://localhost:* и 127.0.0.1:*
        if host in self.CORS_EXTRA_HOSTS and p.scheme in ("http", "https"):
            return origin
        if ALLOW_WILDCARD_ORIGINS and p.scheme == "https":
            if host.endswith((".ngrok-free.app", ".ngrok.io", ".htmlkin.ru", ".onrender.com")):
                return origin
        return ""

    def _cors_header(self):
        origin = self._cors_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors_header()
        self.send_header("Access-Control-Allow-Headers", "Content-Type, ngrok-skip-browser-warning")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors_header()
        self.send_header("Access-Control-Allow-Headers", "Content-Type, ngrok-skip-browser-warning")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    MAX_BODY = 2 * 1024 * 1024

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except Exception:
            length = 0
        if length > self.MAX_BODY:
            self.close_connection = True
            length = self.MAX_BODY
        length = max(0, length)
        raw = self.rfile.read(length) if length else b"{}"
        self._raw_body = raw
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    def get_room(self, code):
        code = (code or "").upper()
        with rooms_lock:
            room = rooms.get(code)
        if room is None:
            room = load_room_by_code(code)
        return room

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/wallet/stars/diag":
            try:
                return self.send_json(_wallet_stars_diag())
            except Exception as e:
                return self.send_json({"ok": False, "error": str(e)[:200]}, 502)

        if path == "/api/state":
            code = (qs.get("code") or [""])[0]
            try:
                since = max(0, int((qs.get("since") or ["0"])[0]))
            except ValueError:
                since = 0
            room = self.get_room(code)
            if not room:
                return self.send_json({"error": "not_found"}, 404)
            with room.cond:
                room.cond.wait_for(lambda: room.version > since, timeout=25)
                out = {"version": room.version, "state": room.state}
                if room.engine is not None:
                    out["events"] = room.events_by_version.get(room.version, [])
                    out["authoritative"] = True
                return self.send_json(out)

        if path == "/api/intents":
            code = (qs.get("code") or [""])[0]
            try:
                since = max(0, int((qs.get("since") or ["0"])[0]))
            except ValueError:
                since = 0
            room = self.get_room(code)
            if not room:
                return self.send_json({"error": "not_found"}, 404)
            with room.cond:
                room.cond.wait_for(lambda: len(room.intents) > since, timeout=25)
                return self.send_json({"intents": room.intents[since:]})

        if path.startswith("/api/avatar/"):
            tg_id = sanitize_tg_id(path.rsplit("/", 1)[-1])
            binding = avatars.get(tg_id) if tg_id else None
            if tg_id and not binding:
                try:
                    ensure_tg_photo(tg_id)
                except Exception:
                    pass
                binding = avatars.get(tg_id)
            cache_path = os.path.join(AVATAR_CACHE_DIR, tg_id + ".img") if tg_id else ""
            # Фото из кэша отдаём, даже если сейчас выбран эмодзи: его можно вернуть кнопкой.
            if tg_id and cache_path and os.path.exists(cache_path):
                with open(cache_path, "rb") as f:
                    body = f.read()
                _ct = _sniff_image_ct(body) or (binding.get("content_type") if isinstance(binding, dict) else "") or "image/jpeg"
                self.send_response(200)
                self.send_header("Content-Type", _ct)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self._cors_header()
                self.end_headers()
                self.wfile.write(body)
                return
            if not tg_id or not binding or binding.get("kind") != "photo":
                return self.send_json({"error": "not_found"}, 404)
            if binding.get("photo_b64"):
                try:
                    body = base64.b64decode(binding.get("photo_b64"))
                    self.send_response(200)
                    self.send_header("Content-Type", binding.get("content_type") or "image/jpeg")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "public, max-age=86400")
                    self._cors_header()
                    self.end_headers()
                    self.wfile.write(body)
                    return
                except Exception:
                    pass
            url = sanitize_photo_url(binding.get("photo_url"))
            if url:
                self.send_response(302)
                self.send_header("Location", url)
                self.send_header("Cache-Control", "no-cache")
                self._cors_header()
                self.end_headers()
                return
            return self.send_json({"error": "not_found"}, 404)

        if path == "/api/ping":
            return self.send_json({"ok": True, "photo_fetch": bool(_bot_token()),
                                   "storage": "supabase" if SUPABASE_ENABLED else "local"})

        if path == "/api/lobbies":
            with rooms_lock:
                all_rooms = list(rooms.values())
            lobbies = []
            for room in all_rooms:
                if room.phase != "waiting" or not room.public:
                    continue
                lobbies.append({
                    "code": room.code, "title": room.title, "mode": room.mode,
                    "count": room.count, "created": room.created,
                    "seats": [{"name": s["name"], "seat": s["seat"], "banner": s.get("banner") or "none",
                               "avatar": s.get("avatar") or {"kind": "emoji", "emoji": ALLOWED_EMOJIS[s.get("seat", 0) % 4]}}
                              for s in room.seats],
                })
            lobbies.sort(key=lambda r: r["created"], reverse=True)
            return self.send_json({"lobbies": lobbies})

        if path in ("/zagruska.mp4", "/zagruskatelephone.mp4"):
            fpath = os.path.join(BASE_DIR, path.lstrip("/"))
            if not os.path.exists(fpath):
                return self.send_json({"error": "not_found"}, 404)
            size = os.path.getsize(fpath)
            range_hdr = self.headers.get("Range") or ""
            start, end, status = 0, size - 1, 200
            if range_hdr.startswith("bytes="):
                try:
                    lo, hi = range_hdr[6:].split("-", 1)
                    start = int(lo) if lo else 0
                    end = int(hi) if hi else size - 1
                    status = 206
                except Exception:
                    start, end, status = 0, size - 1, 200
            end = min(end, size - 1)
            with open(fpath, "rb") as f:
                f.seek(start)
                body = f.read(end - start + 1)
            self.send_response(status)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.send_header("Cache-Control", "public, max-age=86400")
            self._cors_header()
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/logo.png":
            fpath = os.path.join(BASE_DIR, "logo.png")
            if not os.path.exists(fpath):
                return self.send_json({"error": "not_found"}, 404)
            with open(fpath, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self._cors_header()
            self.end_headers()
            self.wfile.write(body)
            return

        if path.startswith("/banners/"):
            _name = os.path.basename(path)
            if not re.fullmatch(r"banner-\d{2}\.(mp4|jpg)", _name or ""):
                return self.send_json({"error": "not_found"}, 404)
            fpath = os.path.join(BASE_DIR, "banners", _name)
            if not os.path.exists(fpath):
                return self.send_json({"error": "not_found"}, 404)
            if _name.endswith(".jpg"):
                with open(fpath, "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "public, max-age=604800")
                self._cors_header()
                self.end_headers()
                self.wfile.write(body)
                return
            size = os.path.getsize(fpath)
            range_hdr = self.headers.get("Range") or ""
            start, end, status = 0, size - 1, 200
            if range_hdr.startswith("bytes="):
                try:
                    lo, hi = range_hdr[6:].split("-", 1)
                    start = int(lo) if lo else 0
                    end = int(hi) if hi else size - 1
                    status = 206
                except Exception:
                    start, end, status = 0, size - 1, 200
            end = min(end, size - 1)
            with open(fpath, "rb") as f:
                f.seek(start)
                body = f.read(end - start + 1)
            self.send_response(status)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.send_header("Cache-Control", "public, max-age=604800")
            self._cors_header()
            self.end_headers()
            self.wfile.write(body)
            return

        # Скины кубиков: /monopoly_dice/<id>.png (превью) и /dice_faces/<id>-atlas.png (текстуры граней)
        _dice_dir = None
        if path.startswith("/monopoly_dice/"):
            _dice_dir = "monopoly_dice"
        elif path.startswith("/dice_faces/"):
            _dice_dir = "dice_faces"
        if _dice_dir:
            _name = os.path.basename(path)
            if not re.fullmatch(r"dice-\d{2}-[a-z]+(-atlas)?\.png", _name or ""):
                return self.send_json({"error": "not_found"}, 404)
            fpath = os.path.join(BASE_DIR, _dice_dir, _name)
            if not os.path.exists(fpath):
                return self.send_json({"error": "not_found"}, 404)
            with open(fpath, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=604800")
            self._cors_header()
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/achievements.js":
            fpath = os.path.join(BASE_DIR, "achievements.js")
            try:
                with open(fpath, "rb") as f:
                    body = f.read()
            except FileNotFoundError:
                return self.send_json({"error": "achievements.js not found"}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self._cors_header()
            self.end_headers()
            self.wfile.write(body)
            return

        if path in ("/", "/index.html", "/legal.html", "/terms.html", "/privacy.html", "/admin.html", "/admin"):
            fpath = os.path.join(BASE_DIR, "index.html" if path in ("/", "/index.html")
                                 else ("privacy.html" if path == "/privacy.html" else
                                       ("admin.html" if path in ("/admin.html", "/admin") else "legal.html")))
            try:
                with open(fpath, "rb") as f:
                    body = f.read()
            except FileNotFoundError:
                return self.send_json({"error": "index.html not found"}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self._cors_header()
            self.end_headers()
            self.wfile.write(body)
            return

        return self.send_json({"error": "not_found"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if rate_limited(self, path):
            return self.send_json({"error": "rate_limited"}, 429)
        data = self.read_json()

        if path == "/api/auth/session":
            init = data.get("initData")
            key = ""
            auth_date = None
            dev_out = ""
            if init:
                user, reason = check_tg_init_data(init, max_age=INITDATA_MAX_AGE)
                if not user:
                    return self.send_json({"error": {"expired": "initdata_expired", "future": "initdata_future"}.get(reason, "initdata_invalid")}, 401)
                key = "tg:" + str(user["id"])
                try:
                    auth_date = int(dict(parse_qsl(init, keep_blank_values=True)).get("auth_date") or 0)
                except Exception:
                    auth_date = None
            else:
                key = sanitize_profile_key(data.get("key") or "")
                if not key.startswith("anon:"):
                    return self.send_json({"error": "initdata_missing"}, 401)
                dev_in = str(data.get("device") or "")[:128]
                with profiles_lock:
                    prof = profiles.get(key)
                    if prof is None:
                        prof = {"name": "", "coins": 100}
                        profiles[key] = prof
                    ok_dev, new_dev = _check_device(prof, dev_in)
                    if not ok_dev:
                        return self.send_json({"error": "device_mismatch"}, 401)
                    save_profiles()
                if new_dev:
                    dev_out = new_dev
                else:
                    dev_out = ""
            access, refresh = issue_session(key, auth_date)
            uid = _wallet_uid_for_key(key)
            out = {"ok": True, "key": key, "session": access,
                   "refresh": refresh, "expires": SESSION_TTL,
                   "user_id": uid, "wallet_balance": wallet.get_balance(uid)}
            if dev_out:
                out["device_token"] = dev_out
            return self.send_json(out)

        if path == "/api/auth/refresh":
            access, refresh = refresh_session(data.get("refresh"))
            if not access:
                return self.send_json({"error": "session_expired"}, 401)
            with _sessions_lock:
                s = _sessions.get(access)
                key = s["key"] if s else ""
            dev_out = ""
            mismatch = False
            if key.startswith("anon:"):
                dev_in = str(data.get("device") or "")[:128]
                with profiles_lock:
                    prof = profiles.get(key)
                    ok_dev, new_dev = _check_device(prof, dev_in)
                    if not ok_dev:
                        mismatch = True
                    elif new_dev:
                        save_profiles()
                        dev_out = new_dev
                if mismatch:
                    revoke_session(access)
                    return self.send_json({"error": "device_mismatch"}, 401)
            out = {"ok": True, "session": access, "refresh": refresh, "expires": SESSION_TTL}
            if dev_out:
                out["device_token"] = dev_out
            return self.send_json(out)

        if path == "/api/auth/logout":
            revoke_session(data.get("session"), data.get("refresh"))
            return self.send_json({"ok": True})

        if path == "/api/seatDice":
            room = self.get_room(data.get("code") or "")
            if not room:
                return self.send_json({"error": "not_found"}, 404)
            _pid = str(data.get("pid") or "")
            _dice = sanitize_dice(data.get("dice"))
            with room.cond:
                _seat = next((s for s in room.seats if s.get("pid") == _pid), None)
                if _seat is None:
                    return self.send_json({"error": "bad_pid"}, 403)
                _seat["dice"] = _dice
                _pk = _seat.get("pkey") or ""
                if _pk:
                    with profiles_lock:
                        _prof = profiles.get(_pk)
                        if _prof:
                            _prof["dice"] = _dice
                            profiles[_pk] = _prof
                            save_profiles()
                room.add_intent(_seat.get("seat"), {"type": "dice", "dice": _dice, "pid": _pid})
                if room.phase == "waiting":
                    room.state = room.waiting_snapshot()
                room.version += 1
                room.cond.notify_all()
            return self.send_json({"ok": True, "dice": _dice, "seats": room.seats})

        if path == "/api/create":
            code = make_code()
            room = Room(code, data.get("count", 4), data.get("name") or "Игрок",
                        title=data.get("title"), mode=data.get("mode") or "online",
                        public=data.get("public", True), avatar=resolve_avatar(data, 0), banner=data.get("banner"), dice=data.get("dice"),
                        pkey=data.get("pkey") or (("tg:" + sanitize_tg_id(data.get("tg_id"))) if sanitize_tg_id(data.get("tg_id")) else ""))
            with rooms_lock:
                rooms[code] = room
            _save_room(room, immediate=True)
            return self.send_json({"code": code, "seat": 0, "pid": room.seats[0]["pid"], "seats": room.seats,
                                   "count": room.count, "title": room.title, "mode": room.mode,
                                   "public": room.public, "authoritative": room.authoritative})

        if path == "/api/join":
            code = (data.get("code") or "").strip().upper()
            room = self.get_room(code)
            if not room:
                return self.send_json({"error": "not_found"}, 404)
            avatar = resolve_avatar(data, len(room.seats))
            with room.cond:
                if room.phase == "closed":
                    return self.send_json({"error": "room_closed"}, 409)
                if room.phase != "waiting":
                    return self.send_json({"error": "already_started"}, 409)
                if len(room.seats) >= room.count:
                    return self.send_json({"error": "room_full"}, 409)
                seat = len(room.seats)
                pid = new_pid()
                _pk = sanitize_profile_key(data.get("pkey")) or (("tg:" + sanitize_tg_id(data.get("tg_id"))) if sanitize_tg_id(data.get("tg_id")) else "")
                room.seats.append({"name": (data.get("name") or "Игрок")[:24], "seat": seat, "pid": pid, "banner": (sanitize_banner(data.get("banner")) if banner_allowed_for(sanitize_banner(data.get("banner")), uid_of_key(_pk)) else "none"), "pkey": _pk, "dice": _dice_for_pkey(_pk, data.get("dice")), "avatar": avatar})
                room.state = room.waiting_snapshot()
                room.version += 1
                room.cond.notify_all()
            _save_room(room, immediate=True)
            return self.send_json({"code": code, "seat": seat, "pid": pid, "seats": room.seats, "count": room.count,
                                   "title": room.title, "mode": room.mode, "public": room.public})

        if path == "/api/rejoin":
            code = (data.get("code") or "").strip().upper()
            pid = str(data.get("pid") or "")
            room = self.get_room(code)
            if not room:
                return self.send_json({"error": "not_found"}, 404)
            with room.cond:
                if room.phase == "closed":
                    return self.send_json({"error": "room_closed"}, 409)
                seat_obj = next((x for x in room.seats if x.get("pid") == pid), None)
                if seat_obj is None:
                    return self.send_json({"error": "bad_pid"}, 403)
                return self.send_json({"ok": True, "code": room.code, "seat": seat_obj.get("seat"), "pid": pid,
                                       "seats": room.seats, "count": room.count, "title": room.title,
                                       "mode": room.mode, "phase": room.phase,
                                       "authoritative": room.authoritative, "intents_count": len(room.intents)})

        if path == "/api/leave":
            room = self.get_room(data.get("code") or "")
            if not room:
                return self.send_json({"error": "not_found"}, 404)
            try:
                seat = int(data.get("seat", -1))
            except Exception:
                seat = -1
            if not _seat_ok(room, seat, data.get("pid")):
                return self.send_json({"error": "forbidden"}, 403)
            resp, status = {"ok": True}, 200
            with room.cond:
                if room.phase == "closed":
                    resp = {"ok": True, "already_closed": True}
                elif seat == 0:
                    # создатель лобби вышел — закрываем комнату для всех
                    host = next((s for s in room.seats if s.get("seat") == 0), None)
                    left_name = host["name"] if host else "Создатель лобби"
                    room.phase = "closed"
                    room.seats = [s for s in room.seats if s.get("seat") != 0]
                    for i, s in enumerate(room.seats):
                        s["seat"] = i
                    room.state = {"phase": "closed", "seats": list(room.seats), "count": room.count,
                                  "hostLeft": True, "leftName": left_name}
                    room.version += 1
                    room.cond.notify_all()
                elif room.phase != "waiting":
                    resp, status = {"error": "already_started"}, 409
                else:
                    idx = next((i for i, s in enumerate(room.seats) if s.get("seat") == seat), None)
                    if idx is not None:
                        del room.seats[idx]
                        for i, s in enumerate(room.seats):
                            s["seat"] = i
                        room.state = room.waiting_snapshot()
                        room.version += 1
                        room.cond.notify_all()
            if room.phase == "closed":
                _enqueue_delete(room.code)
            else:
                _save_room(room, immediate=True)
            return self.send_json(resp, status)

        if path == "/api/avatar/set":
            tg_id = sanitize_tg_id(data.get("tg_id") or data.get("tgId"))
            if not tg_id:
                return self.send_json({"error": "bad_tg_id"}, 400)
            _auth_err = _check_tg_auth(data, tg_id)
            if _auth_err:
                return self.send_json({"error": _auth_err}, 401)
            kind = str(data.get("avatar_kind") or data.get("kind") or "")
            emoji = sanitize_emoji(data.get("emoji") or data.get("avatar_emoji"))
            photo = sanitize_photo_url(data.get("photo_url"))
            if kind == "fetch_photo":
                _desc, _reason, _detail = fetch_tg_photo_binding(tg_id)
                if not _desc:
                    _desc = binding_to_desc(avatars.get(tg_id), tg_id)
                    if _desc and _desc.get("kind") == "photo":
                        _reason = "stored"
                if _desc and _desc.get("kind") == "photo":
                    return self.send_json({"ok": True, "avatar": _desc})
                print(f"[avatar] fetch_photo tg={tg_id} reason={_reason} detail={_detail}", flush=True)
                return self.send_json({"error": "no_photo", "token_configured": bool(_bot_token()), "reason": _reason, "detail": _detail}, 404)
            if kind == "emoji" and emoji:
                _old = avatars.get(tg_id)
                _b = {"kind": "emoji", "emoji": emoji, "updated": int(time.time())}
                if isinstance(_old, dict) and _old.get("kind") == "photo":
                    # не теряем фото: его можно вернуть кнопкой «Использовать фото из Telegram»
                    _b["prev_photo"] = {k: _old[k] for k in ("photo_url", "content_type", "photo_b64") if _old.get(k)}
                avatars[tg_id] = _b
                save_avatars()
                return self.send_json({"ok": True, "avatar": {"kind": "emoji", "emoji": emoji, "explicit": True}})
            if kind == "restore_photo":
                _cur = avatars.get(tg_id)
                _pp = _cur.get("prev_photo") if isinstance(_cur, dict) else None
                if not _pp:
                    return self.send_json({"error": "no_photo"}, 404)
                _b = {"kind": "photo", "updated": int(time.time())}
                _b.update(_pp)
                avatars[tg_id] = _b
                save_avatars()
                return self.send_json({"ok": True, "avatar": photo_desc(tg_id, sanitize_photo_url(_b.get("photo_url")))})
            if photo:
                if data.get("preserve_existing") and tg_id in avatars:
                    stored = binding_to_desc(avatars[tg_id], tg_id)
                    if stored:
                        return self.send_json({"ok": True, "avatar": stored})
                return self.send_json({"ok": True, "avatar": store_photo_binding(tg_id, photo)})
            stored = binding_to_desc(avatars.get(tg_id), tg_id) or {"kind": "emoji", "emoji": ALLOWED_EMOJIS[0]}
            return self.send_json({"ok": True, "avatar": stored})

        # ===== Unified Coin Wallet API =====
        if path == "/api/wallet":
            key, uid = _wallet_session_uid(data)
            if not uid:
                return self.send_json({"error": "session_required"}, 401)
            return self.send_json({"ok": True, "user_id": uid,
                                   "balance": wallet.get_balance(uid),
                                   "debt": wallet.get_debt(uid),
                                   "email": wallet.get_email(uid),
                                   "ledger": wallet.ledger(uid, 50),
                                   "orders": wallet.orders(uid, 30),
                                   "packages": wallet.packages(True),
                                   "sandbox": WALLET_SANDBOX,
                                   "web_provider": "web_yookassa" if _yookassa_enabled() else ("web_sandbox" if WALLET_SANDBOX else ""),
                                   "telegram_user": key.startswith("tg:")})

        if path == "/api/wallet/email":
            key, uid = _wallet_session_uid(data)
            if not uid:
                return self.send_json({"error": "session_required"}, 401)
            if not wallet.set_email(uid, data.get("email")):
                return self.send_json({"error": "bad_email"}, 400)
            return self.send_json({"ok": True, "email": wallet.get_email(uid)})

        if path == "/api/wallet/disputes":
            admin = self.headers.get("X-Wallet-Admin") or ""
            if not WALLET_ADMIN_TOKEN or not hmac.compare_digest(admin, WALLET_ADMIN_TOKEN):
                return self.send_json({"error": "forbidden"}, 403)
            rid = str(data.get("refund_id") or "")
            if rid:
                ref, err = wallet.resolve_dispute(rid, forgive=bool(data.get("forgive")))
                if err:
                    return self.send_json({"error": err}, 404)
                return self.send_json({"ok": True, "refund": ref})
            return self.send_json({"ok": True, "disputes": wallet.disputes()})

        if path == "/api/admin":
            admin = self.headers.get("X-Wallet-Admin") or ""
            if not WALLET_ADMIN_TOKEN or not hmac.compare_digest(admin, WALLET_ADMIN_TOKEN):
                return self.send_json({"error": "forbidden"}, 403)
            try:
                res = admin_api.handle(data.get("action"), data, admin)
                return self.send_json({"ok": True, **res})
            except AdminError as e:
                return self.send_json({"ok": False, "error": e.message}, e.status)
            except Exception as e:
                print("[admin] error:", e, flush=True)
                return self.send_json({"ok": False, "error": str(e)[:200]}, 500)

        if path == "/api/wallet/gift/redeem":
            key, uid = _wallet_session_uid(data)
            if not uid:
                return self.send_json({"error": "session_required", "message": "Необходима авторизация"}, 401)
            if _gift_rate_limited(uid):
                return self.send_json({"error": "rate_limited", "message": GIFT_MESSAGES["rate_limited"]}, 429)
            coins, err = gifts.redeem(data.get("code"), uid)
            if err:
                return self.send_json({"error": err, "message": GIFT_MESSAGES.get(err, "Не удалось активировать код")}, 400)
            return self.send_json({"ok": True, "coins": coins,
                                   "balance": wallet.get_balance(uid),
                                   "message": "Вы получили %d монет!" % coins})

        if path == "/api/wallet/gift/admin":
            admin = self.headers.get("X-Wallet-Admin") or ""
            if not WALLET_ADMIN_TOKEN or not hmac.compare_digest(admin, WALLET_ADMIN_TOKEN):
                return self.send_json({"error": "forbidden"}, 403)
            action = str(data.get("action") or "list")
            if action == "list":
                return self.send_json({"ok": True, "codes": gifts.list_codes(include_archived=bool(data.get("include_archived")))})
            if action == "redemptions":
                return self.send_json({"ok": True, "redemptions": gifts.redemptions(data.get("code"))})
            if action == "create":
                row, err = gifts.create(code=data.get("code"), coins=data.get("coins_amount"),
                                        max_activations=data.get("max_activations", 1),
                                        expires_at=data.get("expires_at", 0),
                                        is_active=data.get("is_active", True))
                if err:
                    return self.send_json({"error": err}, 400)
                return self.send_json({"ok": True, "code": row})
            if action == "update":
                row, err = gifts.update(data.get("code"),
                                        coins=data.get("coins_amount"),
                                        max_activations=data.get("max_activations"),
                                        expires_at=data.get("expires_at"),
                                        is_active=data.get("is_active"),
                                        archived=data.get("archived"))
                if err:
                    return self.send_json({"error": err}, 400)
                return self.send_json({"ok": True, "code": row})
            if action == "archive":
                row, err = gifts.update(data.get("code"), archived=True, is_active=False)
                if err:
                    return self.send_json({"error": err}, 400)
                return self.send_json({"ok": True, "code": row})
            return self.send_json({"error": "bad_action"}, 400)

        if path == "/api/wallet/link_code":
            key, uid = _wallet_session_uid(data)
            if not uid:
                return self.send_json({"error": "session_required"}, 401)
            return self.send_json({"ok": True, "code": wallet.create_link_code(uid), "expires": 600})

        if path == "/api/wallet/link":
            key, uid = _wallet_session_uid(data)
            if not uid:
                return self.send_json({"error": "session_required"}, 401)
            ok, merged, err = wallet.redeem_link_code(uid, data.get("code"))
            if not ok:
                return self.send_json({"error": err}, 400)
            with profiles_lock:
                for pk, prof in profiles.items():
                    if isinstance(prof, dict) and _wallet_uid_for_key(pk) == merged:
                        prof["coins"] = wallet.get_balance(merged)
                save_profiles()
            return self.send_json({"ok": True, "user_id": merged, "balance": wallet.get_balance(merged)})

        if path == "/api/wallet/orders":
            key, uid = _wallet_session_uid(data)
            if not uid:
                return self.send_json({"error": "session_required"}, 401)
            provider = str(data.get("provider") or "")
            if provider == "telegram_stars" and not key.startswith("tg:"):
                return self.send_json({"error": "telegram_required"}, 403)
            if provider == "web_sandbox" and not WALLET_SANDBOX:
                return self.send_json({"error": "provider_disabled"}, 403)
            if provider == "web_yookassa" and not _yookassa_enabled():
                return self.send_json({"error": "provider_disabled"}, 403)
            if provider not in ("telegram_stars", "web_sandbox", "web_yookassa"):
                return self.send_json({"error": "provider_disabled"}, 403)
            order, err = wallet.create_order(uid, str(data.get("package_id") or ""), provider)
            if err:
                return self.send_json({"error": err}, 400)
            if provider == "web_yookassa":
                try:
                    pay_body = {
                        "amount": {"value": "%.2f" % order["amount"], "currency": order["currency"]},
                        "capture": True,
                        "confirmation": {"type": "redirect", "return_url": YOOKASSA_RETURN_URL},
                        "description": "%d монет Монополия" % order["coins_amount"],
                        "metadata": {"order_id": order["id"], "user_id": order["user_id"]},
                    }
                    if (os.environ.get("YOOKASSA_RECEIPT") or "").strip() in ("1", "true", "yes"):
                        email = wallet.get_email(uid)
                        if not email:
                            return self.send_json({"error": "email_required_for_receipt"}, 400)
                        item = {"description": "%d монет Монополия" % order["coins_amount"],
                                "quantity": "1.00",
                                "amount": {"value": "%.2f" % order["amount"], "currency": order["currency"]},
                                "payment_subject": "service", "payment_mode": "full_payment"}
                        vat = (os.environ.get("YOOKASSA_VAT_CODE") or "").strip()
                        if vat:
                            item["vat_code"] = int(vat)
                        pay_body["receipt"] = {"customer": {"email": email}, "items": [item]}
                    pay = _yookassa_api("POST", "/payments", pay_body, idempotence_key=order["id"])
                    order = wallet.set_order_meta(order["id"], status="processing",
                                                  provider_payment_id=pay.get("id", ""),
                                                  payment_url=(pay.get("confirmation") or {}).get("confirmation_url", ""))
                except Exception as e:
                    wallet.set_order_status(order["id"], "failed")
                    return self.send_json({"error": "provider_error", "detail": str(e)[:160]}, 502)
            return self.send_json({"ok": True, "order": order,
                                   "payment_url": order.get("payment_url") or ""})

        if path == "/api/wallet/stars/invoice":
            key, uid = _wallet_session_uid(data)
            if not uid or not key.startswith("tg:"):
                return self.send_json({"error": "telegram_required"}, 403)
            order, err = wallet.create_order(uid, str(data.get("package_id") or ""), "telegram_stars")
            if err:
                return self.send_json({"error": err}, 400)
            wallet.set_order_status(order["id"], "processing")
            try:
                inv = _tg_api("createInvoiceLink", {
                    "title": "Монеты Монополия",
                    "description": "%d монет для профиля" % order["coins_amount"],
                    "payload": order["id"], "currency": "XTR",
                    "prices": [{"label": "%d монет" % order["coins_amount"], "amount": order["amount"]}],
                })
                res = inv.get("result")
                link = res if isinstance(res, str) else ((res or {}).get("invoice_link") or "")
            except Exception as e:
                wallet.set_order_status(order["id"], "failed")
                return self.send_json({"error": "invoice_failed", "detail": str(e)[:300]}, 502)
            return self.send_json({"ok": True, "order": order, "invoice_link": link})

        if path == "/api/wallet/pay/sandbox":
            # Только тестовый режим (WALLET_SANDBOX=1): реальные деньги не списываются.
            if not WALLET_SANDBOX:
                return self.send_json({"error": "provider_disabled"}, 403)
            key, uid = _wallet_session_uid(data)
            if not uid:
                return self.send_json({"error": "session_required"}, 401)
            order = wallet.get_order(str(data.get("order_id") or ""))
            if not order or order["user_id"] != uid or order["provider"] != "web_sandbox":
                return self.send_json({"error": "forbidden"}, 403)
            done, err = wallet.pay_order(order["id"], "sandbox:" + order["id"], "web_sandbox", {"sandbox": True})
            if err:
                return self.send_json({"error": err}, 409)
            return self.send_json({"ok": True, "balance": wallet.get_balance(uid), "order": done})

        if path == "/api/wallet/webhook/yookassa":
            if not _yookassa_enabled():
                return self.send_json({"error": "provider_disabled"}, 403)
            if (os.environ.get("YOOKASSA_ENFORCE_IP") or "").strip() in ("1", "true", "yes") and not _yookassa_ip_ok(self):
                return self.send_json({"error": "forbidden"}, 403)
            # Подлинность подтверждаем серверным GET к ЮKassa (уведомления не подписаны HMAC),
            # IP-allowlist дополнительно отсекает чужие запросы.
            evt = str(data.get("event") or "")
            obj = data.get("object") or {}
            ptype = str(obj.get("payment_id") or obj.get("id") or "")
            if not ptype:
                return self.send_json({"ok": True})
            try:
                if evt == "refund.succeeded":
                    rf = _yookassa_api("GET", "/refunds/" + quote(ptype, safe=""))
                    pay_id = str(rf.get("payment_id") or "")
                    pay = _yookassa_api("GET", "/payments/" + quote(pay_id, safe="")) if pay_id else {}
                    oid = str(((pay.get("metadata") or {}).get("order_id")) or "")
                    order = wallet.get_order(oid)
                    if order and order["provider"] == "web_yookassa" and rf.get("status") == "succeeded":
                        amt = int(round(float((rf.get("amount") or {}).get("value") or 0)))
                        if amt == order["amount"] and (rf.get("amount") or {}).get("currency") == order["currency"]:
                            wallet.refund_order(oid, ptype, amt)
                    return self.send_json({"ok": True})
                pay = _yookassa_api("GET", "/payments/" + quote(ptype, safe=""))
                oid = str(((pay.get("metadata") or {}).get("order_id")) or "")
                order = wallet.get_order(oid)
                if not order or order["provider"] != "web_yookassa":
                    return self.send_json({"ok": True})
                amt = int(round(float((pay.get("amount") or {}).get("value") or 0)))
                currency_ok = (pay.get("amount") or {}).get("currency") == order["currency"]
                amount_ok = amt == order["amount"]
                if evt == "payment.succeeded" and pay.get("status") == "succeeded" and pay.get("paid") and currency_ok and amount_ok:
                    wallet.pay_order(oid, ptype, "web_yookassa", pay)
                elif evt == "payment.canceled" and pay.get("status") == "canceled":
                    wallet.set_order_status(oid, "cancelled")
            except Exception as e:
                print("[wallet] yookassa webhook verify failed:", e, flush=True)
            return self.send_json({"ok": True})

        if path == "/api/wallet/webhook":
            if not _wallet_webhook_ok(self.headers, getattr(self, "_raw_body", b"{}")):
                return self.send_json({"error": "bad_signature"}, 401)
            event = str(data.get("event") or "")
            oid = str(data.get("order_id") or "")
            order = wallet.get_order(oid)
            if not order:
                return self.send_json({"error": "order_not_found"}, 404)
            if event == "payment.succeeded":
                if int(data.get("amount") or 0) != order["amount"] or data.get("currency") != order["currency"]:
                    return self.send_json({"error": "amount_mismatch"}, 400)
                done, err = wallet.pay_order(oid, data.get("transaction_id") or data.get("charge_id"),
                                             order["provider"], data)
                if err:
                    return self.send_json({"error": err}, 409)
                return self.send_json({"ok": True, "balance": wallet.get_balance(order["user_id"])})
            if event == "payment.failed":
                wallet.set_order_status(oid, "failed")
                return self.send_json({"ok": True})
            if event == "payment.cancelled":
                wallet.set_order_status(oid, "cancelled")
                return self.send_json({"ok": True})
            if event == "payment.refunded":
                ref, err = wallet.refund_order(oid, data.get("refund_id") or data.get("transaction_id"))
                if err:
                    return self.send_json({"error": err}, 400)
                return self.send_json({"ok": True, "refund": ref})
            return self.send_json({"error": "unknown_event"}, 400)

        if path == "/tg/webhook":
            if TELEGRAM_WEBHOOK_SECRET:
                if not hmac.compare_digest(self.headers.get("X-Telegram-Bot-Api-Secret-Token") or "",
                                           TELEGRAM_WEBHOOK_SECRET):
                    return self.send_json({"error": "bad_secret"}, 401)
            pcq = data.get("pre_checkout_query")
            if isinstance(pcq, dict):
                oid = str(pcq.get("invoice_payload") or "")
                order = wallet.get_order(oid)
                tg_id = str(((pcq.get("from") or {}).get("id")) or "")
                uid = wallet.user_id_for("tg", tg_id)
                ok = bool(order and order["currency"] == "XTR" and order["status"] in ("pending", "processing")
                          and order["amount"] == int(pcq.get("total_amount") or 0)
                          and uid and order["user_id"] == uid)
                _wallet_answer_pre_checkout(pcq.get("id"), ok, "" if ok else "Заказ не найден или сумма не совпадает")
                return self.send_json({"ok": True})
            msg = data.get("message")
            if isinstance(msg, dict):
                sp = msg.get("successful_payment")
                if isinstance(sp, dict):
                    oid = str(sp.get("invoice_payload") or "")
                    order = wallet.get_order(oid)
                    tg_id = str(((msg.get("from") or {}).get("id")) or "")
                    uid = wallet.user_id_for("tg", tg_id)
                    charge = str(sp.get("telegram_payment_charge_id") or "")
                    if not order or not uid or order["user_id"] != uid or order["currency"] != "XTR":
                        return self.send_json({"ok": True})
                    if int(sp.get("total_amount") or 0) != order["amount"]:
                        return self.send_json({"ok": True})
                    wallet.pay_order(oid, charge, "telegram_stars", sp)
                    return self.send_json({"ok": True})
                text = (msg.get("text") or "").strip()
                chat_id = (msg.get("chat") or {}).get("id")
                if text.startswith("/terms"):
                    _tg_api("sendMessage", {"chat_id": chat_id, "text":
                        "Условия: покупаемые монеты — виртуальная валюта только вне игровых партий. "
                        "Они не дают игровых денег, недвижимости или преимуществ внутри партии. "
                        "Монеты привязаны к единому аккаунту и не выводятся обратно в деньги."})
                elif text.startswith("/paysupport"):
                    _tg_api("sendMessage", {"chat_id": chat_id, "text":
                        "Поддержка платежей: по вопросам оплаты и возвратов напишите администратору проекта."})
            return self.send_json({"ok": True})

        if path == "/api/wallet/stars/diag":
            try:
                return self.send_json(_wallet_stars_diag())
            except Exception as e:
                return self.send_json({"ok": False, "error": str(e)[:200]}, 502)

        if path == "/api/wallet/stars/setup":
            _key, _uid = _wallet_session_uid(data)
            if not _uid:
                return self.send_json({"error": "session_required"}, 401)
            hook = str(os.environ.get("TELEGRAM_WEBHOOK_URL") or "").strip() or (
                "https://" + (os.environ.get("RENDER_EXTERNAL_HOSTNAME") or "monopoly-webapp-7mm6.onrender.com")
                + "/tg/webhook")
            secret = TELEGRAM_WEBHOOK_SECRET
            if not secret:
                return self.send_json({"error": "env_missing", "need": ["TELEGRAM_WEBHOOK_SECRET"]}, 400)
            try:
                out = _tg_api("setWebhook", {"url": hook, "secret_token": secret,
                                             "allowed_updates": ["message", "pre_checkout_query"],
                                             "drop_pending_updates": False})
                return self.send_json({"ok": bool(out.get("ok")), "webhook_url": hook})
            except Exception as e:
                return self.send_json({"ok": False, "error": str(e)[:200]}, 502)

        if path == "/api/wallet/refund":
            admin = self.headers.get("X-Wallet-Admin") or ""
            if not WALLET_ADMIN_TOKEN or not hmac.compare_digest(admin, WALLET_ADMIN_TOKEN):
                return self.send_json({"error": "forbidden"}, 403)
            oid = str(data.get("order_id") or "")
            order = wallet.get_order(oid)
            if not order:
                return self.send_json({"error": "order_not_found"}, 404)
            ref_id = str(data.get("refund_id") or ("admin:" + oid))
            ref, err = wallet.refund_order(oid, ref_id, data.get("amount"))
            if err:
                return self.send_json({"error": err}, 400)
            if order["provider"] == "web_yookassa" and order.get("provider_payment_id") and not ref["needs_review"]:
                try:
                    yk_ref = _yookassa_api("POST", "/refunds", {
                        "payment_id": order["provider_payment_id"],
                        "amount": {"value": "%.2f" % ref["amount"], "currency": order["currency"]},
                        "description": "Возврат монет Монополия",
                    }, idempotence_key=ref_id)
                    wallet.store.save("refunds", {**wallet._all("refunds"),
                                                  ref["id"]: {**ref, "provider_refund_id": yk_ref.get("id", ref_id)}})
                except Exception as _e:
                    print("[wallet] yookassa refund failed:", _e, flush=True)
            if order["provider"] == "telegram_stars" and order.get("charge_id") and not ref["needs_review"]:
                tg_uid = wallet.identity_provider_id(order["user_id"], "tg")
                if tg_uid:
                    try:
                        _tg_api("refundStarPayment", {"user_id": int(tg_uid),
                                                      "telegram_payment_charge_id": order["charge_id"]})
                    except Exception as _e:
                        print("[wallet] refundStarPayment failed:", _e, flush=True)
            return self.send_json({"ok": True, "refund": ref})

        if path == "/api/profile":
            key = sanitize_profile_key(data.get("key"))
            if not key:
                return self.send_json({"error": "bad_key"}, 400)
            # Ежедневные задания добавляем во все успешные ответы профиля
            _orig_send_json = self.send_json
            def _profile_send(obj, status=200):
                self.send_json = _orig_send_json  # не оставлять обёртку для следующих запросов keep-alive
                if isinstance(obj, dict) and not obj.get("error"):
                    try:
                        with profiles_lock:
                            _p = profiles.get(key)
                            if isinstance(_p, dict):
                                _q = _quest_state(_p, key)
                                _uid = _wallet_uid_for_key(key)
                                _wbal = wallet.get_balance(_uid)
                                _p["coins"] = _wbal  # зеркало профиля всегда синхронно с кошельком
                        if isinstance(_p, dict):
                            obj = dict(obj)
                            obj["dailyQuests"] = _q
                            obj["user_id"] = _uid
                            obj["wallet_balance"] = _wbal
                            obj["coins"] = _wbal  # единый источник правды — coin_wallets
                    except Exception:
                        pass
                return _orig_send_json(obj, status)
            self.send_json = _profile_send
            action = str(data.get("action") or "get")
            # эти отчёты клиента больше не меняют профиль: всё считается серверной записью матча
            _client_report = action in ("result", "finish", "event", "earn")
            # Вход по коду синхронизации: код сам по себе является доказательством,
            # поэтому запрос принимается даже с ещё не подтверждённого tg-ключа.
            if action != "sync_redeem":
                _auth_err = _check_profile_auth(data, key)
                if _auth_err:
                    return self.send_json({"error": _auth_err}, 401)
            if action == "match_report":
                if not check_session_token(data.get("session"), key):
                    return self.send_json({"error": "session_required"}, 401)
                if rate_limited_pid(data.get("session"), 30, 86400):
                    return self.send_json({"error": "rate_limited"}, 429)
                _res, _status = record_client_match(key, data)
                return self.send_json(_res, _status)
            with profiles_lock:
                prof = profiles.get(key) or {"name": "", "played": 0, "wins": 0, "played_games": [], "win_games": [],
                                              "banner": "none", "dice": "dice-01-classic", "earnings": 0, "bankruptcies": 0, "bankrupt_games": [],
                                              "deals": 0, "purchases": 0, "finished": 0, "total_duration": 0,
                                              "best_property": "", "best_price": 0, "matches": [], "deal_games": [], "buy_games": []}
                prof["last_seen"] = int(time.time())
                if "coins" not in prof:
                    prof["coins"] = 100
                    _wallet_credit(key, 100, "welcome", key)
                if not isinstance(prof.get("case_grants"), list):
                    prof["case_grants"] = []
                if not isinstance(prof.get("case_history"), list):
                    prof["case_history"] = []
                prof["dice"] = sanitize_dice(prof.get("dice"))
                prof["achievements"] = _sanitize_achievements(prof.get("achievements"))
                _uid_before = prof.get("uid")
                _ensure_uid(prof, key)
                if prof.get("uid") != _uid_before:
                    save_profiles()
                if not prof.get("sync_code"):
                    for _try in range(20):
                        _cand = "%010d" % secrets.randbelow(10 ** 10)
                        if all((_p.get("sync_code") != _cand) for _p in profiles.values()):
                            prof["sync_code"] = _cand
                            break
                if key.lower().startswith("anon:6afe27") and not prof.get("coin_grant_6afe27"):
                    _wallet_credit(key, 10000, "grant", "6afe27")
                    prof["coin_grant_6afe27"] = True
                for _g in ("anon:6afe27", "tg:1011268044"):
                    _flag = "grant100k_" + _g.replace(":", "_")
                    _hit = (key.lower() == _g) if _g.startswith("tg:") else key.lower().startswith(_g)
                    if _hit and not prof.get(_flag):
                        _wallet_credit(key, 100000, "grant", _g)
                        prof[_flag] = True
                _case_prize = None
                _linked_key = None
                _ach_new = []
                _now_inv = int(time.time())
                for _f in ("invites_in", "invites_out"):
                    _v = prof.get(_f)
                    if isinstance(_v, list):
                        prof[_f] = [x for x in _v if isinstance(x, dict) and _now_inv - int(x.get("ts") or 0) <= 600]
                if action == "invites_poll":
                    return self.send_json({"ok": True, "invites_in": prof.get("invites_in") or [], "invites_out": prof.get("invites_out") or [], "notices": prof.get("notices") or []})
                if action == "quest_claim":
                    qid = str(data.get("questId") or "")
                    qdef = next((q for q in DAILY_QUESTS if q["id"] == qid), None)
                    if not qdef:
                        return self.send_json({"error": "bad_quest"}, 400)
                    qs = _quest_state(prof, key)
                    qrow = next((q for q in qs["quests"] if q["id"] == qid), None)
                    if not qrow:
                        return self.send_json({"error": "bad_quest"}, 400)
                    if qrow["claimed"] or qrow["progress"] < qdef["target"]:
                        return self.send_json({"error": "quest_not_ready"}, 400)
                    prof["daily_quests"]["claimed"].append(qid)
                    _wallet_credit(key, int(qdef["reward"]), "quest:" + qid, qs["date"])
                    save_profiles()
                    return self.send_json({"ok": True, "reward": int(qdef["reward"]),
                                           "coins": int(prof["coins"]), "dailyQuests": _quest_state(prof, key)})
                if action == "sync_redeem":
                    if int(prof.get("sync_lock_until") or 0) > int(time.time()):
                        return self.send_json({"error": "locked"}, 400)
                    _code = str(data.get("code") or "").strip()
                    _tk = None; _tprof = None
                    if _code:
                        for _k, _p in list(profiles.items()):
                            if str(_p.get("sync_code") or "") != _code:
                                continue
                            if _k == key:
                                return self.send_json({"error": "same_account"}, 400)
                            _tk = _k; _tprof = _p; break
                    if not _tk:
                        prof["sync_fails"] = int(prof.get("sync_fails") or 0) + 1
                        if prof["sync_fails"] >= 10:
                            prof["sync_lock_until"] = int(time.time()) + 60
                            prof["sync_fails"] = 0
                        profiles[key] = prof
                        save_profiles()
                        return self.send_json({"error": "bad_code"}, 400)
                    # Объединяем единый кошелёк и идентичности, чтобы монеты не раздваивались
                    _src_uid = _wallet_uid_for_key(key)
                    _dst_uid = _wallet_uid_for_key(_tk)
                    if _src_uid and _dst_uid and _src_uid != _dst_uid:
                        _move = wallet.get_balance(_src_uid)
                        if _move:
                            wallet.debit(_src_uid, _move, "account_merge", "sync_redeem")
                            _sd = wallet.get_debt(_src_uid); _dd = wallet.get_debt(_dst_uid)
                            if _sd:
                                _dw = wallet._ensure_wallet(_dst_uid)
                                _dw["coin_debt"] = _sd + _dd
                                wallet._put("wallets", _dst_uid, _dw)
                            wallet.credit(_dst_uid, _move, "account_merge", "sync_redeem")
                        _ids = wallet._all("identities")
                        for _ident in _ids.values():
                            if isinstance(_ident, dict) and _ident.get("user_id") == _src_uid:
                                _ident["user_id"] = _dst_uid
                        wallet.store.save("identities", _ids)
                        prof["coins"] = wallet.get_balance(_dst_uid)
                    profiles[_tk] = _tprof
                    prof = _tprof
                    key = _tk
                    _linked_key = _tk

                elif action == "ach_unlock":
                    _ids = data.get("ids") or []
                    if isinstance(_ids, list):
                        _ach = prof.get("achievements") or {}
                        _now_ms = int(time.time() * 1000)
                        for _aid in _ids[:100]:
                            _aid = str(_aid or "")
                            if _aid in ACH_POINTS and _aid not in _ach:
                                _ach[_aid] = _now_ms
                                _ach_new.append(_aid)
                        prof["achievements"] = _ach
                elif action == "name":
                    name = str(data.get("name") or "").strip()[:24]
                    if name:
                        prof["name"] = name
                elif action == "banner":
                    _nb = sanitize_banner(data.get("banner"))
                    if not banner_allowed_for(_nb, prof.get("uid")):
                        _nb = "none"
                    prof["banner"] = _nb
                elif action == "privacy":
                    _pr = data.get("privacy")
                    if isinstance(_pr, dict):
                        _curp = privacy_of(prof)
                        for _f in PRIVACY_FIELDS:
                            if str(_pr.get(_f) or "") in PRIVACY_LEVELS:
                                _curp[_f] = _pr[_f]
                        prof["privacy"] = _curp
                elif action == "dice":
                    _nd = sanitize_dice(data.get("dice"))
                    _grants = prof.get("case_grants") or []
                    if _nd != "dice-01-classic" and _nd not in _grants:
                        return self.send_json({"error": "dice_locked"}, 403)
                    prof["dice"] = _nd
                elif action == "earn" and not _client_report:
                    try:
                        amt = int(data.get("amount") or 0)
                    except Exception:
                        amt = 0
                    amt = max(0, min(amt, 10000000))
                    prof["earnings"] = int(prof.get("earnings") or 0) + amt
                elif action == "event" and not _client_report:
                    _ev = str(data.get("event") or "")
                    gid = str(data.get("gameId") or "")[:64]
                    if _ev == "bankrupt":
                        bg = prof.get("bankrupt_games") or []
                        if gid and gid not in bg:
                            prof["bankruptcies"] = int(prof.get("bankruptcies") or 0) + 1
                            bg.append(gid)
                            prof["bankrupt_games"] = bg[-300:]
                    elif _ev == "deal":
                        if gid:
                            prof["deals"] = int(prof.get("deals") or 0) + 1
                            dg = prof.get("deal_games") or []
                            dg.append(gid)
                            prof["deal_games"] = dg[-300:]
                    elif _ev == "buy":
                        if gid:
                            try:
                                _price = int(data.get("price") or 0)
                            except Exception:
                                _price = 0
                            _price = max(0, min(_price, 10000000))
                            prof["purchases"] = int(prof.get("purchases") or 0) + 1
                            bg2 = prof.get("buy_games") or []
                            bg2.append(gid)
                            prof["buy_games"] = bg2[-500:]
                            if _price > int(prof.get("best_price") or 0):
                                prof["best_price"] = _price
                                prof["best_property"] = str(data.get("propName") or "")[:40]
                elif action == "finish" and not _client_report:
                    gid = str(data.get("gameId") or "")[:64]
                    if gid:
                        _matches = prof.get("matches") or []
                        if gid not in [m.get("g") for m in _matches if isinstance(m, dict)]:
                            try:
                                _dur = int(data.get("duration") or 0)
                            except Exception:
                                _dur = 0
                            _dur = max(0, min(_dur, 86400))
                            prof["finished"] = int(prof.get("finished") or 0) + 1
                            prof["total_duration"] = int(prof.get("total_duration") or 0) + _dur
                            _matches.append({"g": gid, "won": bool(data.get("won")), "d": _dur})
                            prof["matches"] = _matches[-50:]
                elif action == "case_open":
                    _cases = {
                        "bronze": (50, [("snow", 20), ("cats", 20), ("sakura", 18), ("sunset", 18), ("ice", 12), ("forest", 12),
                                        ("dice-02-oak", 10), ("dice-03-marble", 8), ("dice-04-steel", 6),
                                        ("lilies", 10), ("eyedark", 10)], 30),
                        "silver": (150, [("blackhole", 22), ("maple", 22), ("galaxy", 20), ("neon", 18), ("mask", 18),
                                         ("dice-05-crystal", 10), ("dice-06-imperial", 8), ("dice-07-ruby", 6),
                                         ("samurai", 8), ("whiteblade", 6)], 75),
                        "gold": (400, [("gaze", 34), ("jelly", 34), ("royal", 32),
                                       ("dice-08-ice", 8), ("dice-09-holographic", 6), ("dice-10-artifact", 4),
                                       ("dragon", 5), ("shadowduel", 5)], 200),
                    }
                    _cid = str(data.get("caseId") or "")
                    _spec = _cases.get(_cid)
                    if not _spec:
                        return self.send_json({"error": "bad_case"}, 400)
                    _price, _pool, _refund = _spec
                    _pool = case_pool_for_uid(_pool, prof.get("uid"))
                    _bal = wallet.get_balance(_wallet_uid_for_key(key))
                    if _bal < _price:
                        return self.send_json({"error": "insufficient_coins", "coins": _bal}, 400)

                    def _already(_bid):
                        if _bid in (prof.get("case_grants") or []):
                            return True
                        if _bid.startswith("dice-"):
                            return False
                        if _bid in ("none", "aurora", "snow", "cats"):
                            return True
                        _pd = int(prof.get("played") or 0); _wn = int(prof.get("wins") or 0); _dl = int(prof.get("deals") or 0)
                        _need = {"sakura": _pd >= 10, "blackhole": _wn >= 5, "mask": _pd >= 25, "galaxy": _wn >= 15,
                                 "maple": _wn >= 10, "neon": _dl >= 10, "gaze": _wn >= 25, "jelly": _pd >= 50}
                        return bool(_need.get(_bid))

                    _pick = secrets.SystemRandom().choices([x[0] for x in _pool], weights=[x[1] for x in _pool], k=1)[0]
                    _dup = _already(_pick)
                    _bal, _debit_op = _wallet_debit(key, _price, "case_open", "case:" + _cid)
                    if not _debit_op:
                        err_code = "debt_blocked" if wallet.get_debt(_wallet_uid_for_key(key)) > 0 else "insufficient_coins"
                        return self.send_json({"error": err_code, "coins": _bal}, 400)
                    if _dup:
                        _bal = _wallet_credit(key, _refund, "case_duplicate_refund", "case:" + _cid)
                    else:
                        _gr = prof.get("case_grants") or []
                        if _pick not in _gr:
                            _gr.append(_pick)
                        prof["case_grants"] = _gr[-100:]
                    prof["coins"] = wallet.get_balance(_wallet_uid_for_key(key))
                    prof["cases_opened"] = int(prof.get("cases_opened") or 0) + 1
                    _hist = prof.get("case_history") or []
                    _hist.append({"case": _cid, "banner": _pick, "duplicate": _dup, "refund": (_refund if _dup else 0), "ts": _now_inv})
                    prof["case_history"] = _hist[-50:]
                    _is_dice = _pick.startswith("dice-")
                    _case_prize = {"case": _cid, "banner": _pick, "kind": ("dice" if _is_dice else "banner"),
                                   "duplicate": _dup, "refund": (_refund if _dup else 0), "price": _price, "coins": _bal}
                    if _is_dice:
                        _case_prize["dice"] = _pick
                elif action in ("friend_add", "friend_respond", "friend_remove"):
                    def _fl(p, f):
                        v = p.get(f)
                        if not isinstance(v, list):
                            v = []
                            p[f] = v
                        return v

                    def _add(lst, x):
                        if x not in lst:
                            lst.append(x)

                    def _del(lst, x):
                        if x in lst:
                            lst.remove(x)

                    _raw_tk = str(data.get("target") or data.get("targetKey") or data.get("fromKey") or "").strip()
                    _tk = sanitize_profile_key(_raw_tk)
                    if not _tk:
                        _m = re.fullmatch(r"#?(\d{1,9})", _raw_tk)
                        if _m:
                            _want = int(_m.group(1))
                            for _k2, _p2 in profiles.items():
                                try:
                                    if int((_p2 or {}).get("uid") or 0) == _want:
                                        _tk = _k2
                                        break
                                except Exception:
                                    pass
                            if not _tk:
                                _tk = sanitize_profile_key("tg:" + _m.group(1))
                    if not _tk or _tk == key:
                        return self.send_json({"error": "bad_target"}, 400)
                    _tg = _tk[3:] if _tk.startswith("tg:") else ""
                    _tprof = profiles.get(_tk)
                    if _tprof is None and not (_tg and _tg in avatars):
                        return self.send_json({"error": "not_found"}, 404)
                    if _tprof is None:
                        _tprof = {"name": "", "played": 0, "wins": 0, "played_games": [], "win_games": [],
                                  "banner": "none", "earnings": 0, "bankruptcies": 0, "bankrupt_games": [],
                                  "deals": 0, "purchases": 0, "finished": 0, "total_duration": 0,
                                  "best_property": "", "best_price": 0, "matches": [], "deal_games": [], "buy_games": [],
                                  "friends": [], "friend_in": [], "friend_out": [], "last_seen": 0}
                        profiles[_tk] = _tprof
                    _mf = _fl(prof, "friends"); _mi = _fl(prof, "friend_in"); _mo = _fl(prof, "friend_out")
                    _tf = _fl(_tprof, "friends"); _ti = _fl(_tprof, "friend_in"); _to = _fl(_tprof, "friend_out")
                    if action == "friend_add":
                        if _tk in _mf:
                            pass
                        elif key in _to:
                            _del(_to, key); _del(_mi, _tk); _add(_mf, _tk); _add(_tf, key)
                        elif _tk not in _mo:
                            _mo.append(_tk); _add(_ti, key)
                    elif action == "friend_respond":
                        _del(_mi, _tk); _del(_to, key)
                        if data.get("accept"):
                            _add(_mf, _tk); _add(_tf, key)
                    else:
                        _del(_mf, _tk); _del(_mi, _tk); _del(_mo, _tk)
                        _del(_tf, key); _del(_ti, key); _del(_to, key)
                    prof["friends"] = _mf[-300:]; prof["friend_in"] = _mi[-300:]; prof["friend_out"] = _mo[-300:]
                    _tprof["friends"] = _tf[-300:]; _tprof["friend_in"] = _ti[-300:]; _tprof["friend_out"] = _to[-300:]
                elif action in ("invite_send", "invite_respond", "invite_cancel", "notice_ack"):
                    def _il(p, f):
                        v = p.get(f)
                        if not isinstance(v, list):
                            v = []
                            p[f] = v
                        return v

                    _now2 = int(time.time())
                    if action == "invite_send":
                        _tk = sanitize_profile_key(data.get("target") or data.get("targetKey"))
                        _code = str(data.get("code") or "").strip().upper()
                        if not _tk or _tk == key:
                            return self.send_json({"error": "bad_target"}, 400)
                        _room = self.get_room(_code)
                        if not _room:
                            return self.send_json({"error": "room_not_found"}, 404)
                        if _room.phase != "waiting":
                            return self.send_json({"error": "room_started"}, 409)
                        # приглашать в комнату может только её участник
                        if not any(s.get("pkey") == key for s in _room.seats):
                            return self.send_json({"error": "not_in_room"}, 403)
                        _tprof = profiles.get(_tk)
                        _tg = _tk[3:] if _tk.startswith("tg:") else ""
                        if _tprof is None and not (_tg and _tg in avatars):
                            return self.send_json({"error": "not_found"}, 404)
                        if _tk not in (prof.get("friends") or []):
                            return self.send_json({"error": "not_friend"}, 403)
                        if _tprof is None:
                            _tprof = {"name": "", "played": 0, "wins": 0, "played_games": [], "win_games": [],
                                      "banner": "none", "earnings": 0, "bankruptcies": 0, "bankrupt_games": [],
                                      "deals": 0, "purchases": 0, "finished": 0, "total_duration": 0,
                                      "best_property": "", "best_price": 0, "matches": [], "deal_games": [], "buy_games": [],
                                      "friends": [], "friend_in": [], "friend_out": [], "last_seen": 0}
                            profiles[_tk] = _tprof
                        _tin = [x for x in _il(_tprof, "invites_in") if isinstance(x, dict) and _now2 - int(x.get("ts") or 0) <= 600]
                        _mout = [x for x in _il(prof, "invites_out") if isinstance(x, dict) and _now2 - int(x.get("ts") or 0) <= 600]
                        if not any(x.get("code") == _code and x.get("from") == key for x in _tin):
                            _iid = _code + ":" + key + ":" + str(_now2)
                            _tin.append({"id": _iid, "code": _code, "from": key, "ts": _now2})
                            _mout.append({"id": _iid, "code": _code, "to": _tk, "ts": _now2})
                        _tprof["invites_in"] = _tin[-20:]
                        prof["invites_out"] = _mout[-20:]
                    elif action == "invite_cancel":
                        _iid3 = str(data.get("inviteId") or "")[:128]
                        _found3 = None
                        _mout3 = []
                        for x in _il(prof, "invites_out"):
                            if isinstance(x, dict) and x.get("id") == _iid3:
                                _found3 = x
                            else:
                                _mout3.append(x)
                        prof["invites_out"] = _mout3
                        if _found3:
                            _tk3 = _found3.get("to")
                            _tp3 = profiles.get(_tk3) if isinstance(_tk3, str) else None
                            if _tp3 is not None:
                                _tp3["invites_in"] = [x for x in _il(_tp3, "invites_in") if not (isinstance(x, dict) and x.get("id") == _iid3)]
                    elif action == "notice_ack":
                        _nid = str(data.get("noticeId") or "")[:128]
                        _nl2 = prof.get("notices")
                        if isinstance(_nl2, list):
                            prof["notices"] = [x for x in _nl2 if not (isinstance(x, dict) and x.get("id") == _nid)]
                    else:
                        _iid2 = str(data.get("inviteId") or "")[:128]
                        _found = None
                        _mine = []
                        for x in _il(prof, "invites_in"):
                            if isinstance(x, dict) and x.get("id") == _iid2:
                                _found = x
                            else:
                                _mine.append(x)
                        prof["invites_in"] = _mine
                        if _found:
                            _fk = _found.get("from")
                            _fprof = profiles.get(_fk) if isinstance(_fk, str) else None
                            if _fprof is not None:
                                _fprof["invites_out"] = [x for x in _il(_fprof, "invites_out") if not (isinstance(x, dict) and x.get("id") == _iid2)]
                                if not data.get("accept"):
                                    _nl = _fprof.get("notices")
                                    if not isinstance(_nl, list):
                                        _nl = []
                                    _nl.append({"id": "n" + str(_now2) + ":" + key, "kind": "declined", "from": key, "code": _found.get("code") or "", "ts": _now2})
                                    _fprof["notices"] = _nl[-20:]
                elif action == "public":
                    _tk = sanitize_profile_key(data.get("target") or data.get("targetKey"))
                    if not _tk:
                        return self.send_json({"error": "bad_target"}, 400)
                    _tp = profiles.get(_tk)
                    if not isinstance(_tp, dict):
                        return self.send_json({"error": "not_found"}, 404)
                    _tg = _tk[3:] if _tk.startswith("tg:") else ""
                    _av = binding_to_desc(avatars.get(_tg), _tg) if _tg and _tg in avatars else None
                    try:
                        _ls = int(_tp.get("last_seen") or 0)
                    except Exception:
                        _ls = 0
                    _can = {f: can_view(key, _tk, _tp, f) for f in PRIVACY_FIELDS}
                    _prof_out = {
                        "uid": int(_tp.get("uid") or 0), "name": str(_tp.get("name") or "")[:24],
                        "banner": _tp.get("banner") or "none", "can": _can,
                        "last_seen": _ls, "online": bool(_ls and int(time.time()) - _ls <= 100),
                    }
                    if _can["achievements"]:
                        _prof_out["achievements"] = _sanitize_achievements(_tp.get("achievements"))
                        _prof_out["ach_points"] = _ach_points(_tp.get("achievements"))
                    if _can["stats"]:
                        _prof_out.update({
                            "played": int(_tp.get("played") or 0), "wins": int(_tp.get("wins") or 0),
                            "earnings": int(_tp.get("earnings") or 0), "bankruptcies": int(_tp.get("bankruptcies") or 0),
                            "deals": int(_tp.get("deals") or 0), "purchases": int(_tp.get("purchases") or 0),
                            "finished": int(_tp.get("finished") or 0), "total_duration": int(_tp.get("total_duration") or 0),
                            "best_property": str(_tp.get("best_property") or "")[:40], "best_price": int(_tp.get("best_price") or 0),
                        })
                    if _can["history"]:
                        _prof_out.update({
                            "matches": (_tp.get("matches") or [])[-10:],
                            "played_games": _tp.get("played_games") or [], "win_games": _tp.get("win_games") or [],
                            "bankrupt_games": _tp.get("bankrupt_games") or [], "deal_games": _tp.get("deal_games") or [],
                            "buy_games": _tp.get("buy_games") or [],
                        })
                    return self.send_json({"ok": True, "target": _tk, "avatar": _av, "profile": _prof_out})
                elif action == "result" and not _client_report:
                    gid = str(data.get("gameId") or "")[:64]
                    if gid:
                        pg = prof.get("played_games") or []
                        if gid not in pg:
                            prof["played"] = int(prof.get("played") or 0) + 1
                            pg.append(gid)
                            prof["played_games"] = pg[-300:]
                        if data.get("won"):
                            wg = prof.get("win_games") or []
                            if gid not in wg:
                                prof["wins"] = int(prof.get("wins") or 0) + 1
                                wg.append(gid)
                                prof["win_games"] = wg[-300:]
                profiles[key] = prof
                save_profiles()
                _linked_access, _linked_refresh = (issue_session(_linked_key) if _linked_key else ("", ""))
                return self.send_json({"ok": True, "uid": int(prof.get("uid") or 0), "privacy": privacy_of(prof), "name": prof.get("name", ""), "played": int(prof.get("played") or 0), "wins": int(prof.get("wins") or 0),
                                       "banner": prof.get("banner") or "none", "avatar": profile_avatar_desc(key), "dice": sanitize_dice(prof.get("dice")), "achievements": prof.get("achievements") or {}, "ach_points": _ach_points(prof.get("achievements")), "ach_count": len(prof.get("achievements") or {}), "ach_new": _ach_new, "banner_all": bool(prof.get("banner_all")), "coins": int(prof.get("coins") or 0), "case_grants": prof.get("case_grants") or [], "cases_opened": int(prof.get("cases_opened") or 0), "case_history": (prof.get("case_history") or [])[-12:], "case_prize": _case_prize, "sync_code": prof.get("sync_code") or "", "linked_key": _linked_key, "session_token": _linked_access, "refresh_token": _linked_refresh, "earnings": int(prof.get("earnings") or 0), "bankruptcies": int(prof.get("bankruptcies") or 0),
                                       "deals": int(prof.get("deals") or 0), "purchases": int(prof.get("purchases") or 0),
                                       "finished": int(prof.get("finished") or 0), "total_duration": int(prof.get("total_duration") or 0),
                                       "best_property": str(prof.get("best_property") or "")[:40], "best_price": int(prof.get("best_price") or 0),
                                       "matches": (prof.get("matches") or [])[-50:],
                                       "played_games": prof.get("played_games") or [], "win_games": prof.get("win_games") or [],
                                       "bankrupt_games": prof.get("bankrupt_games") or [],
                                       "deal_games": prof.get("deal_games") or [], "buy_games": prof.get("buy_games") or [],
                                       "friends": prof.get("friends") or [], "friend_in": prof.get("friend_in") or [], "friend_out": prof.get("friend_out") or [],
                                       "invites_in": prof.get("invites_in") or [], "invites_out": prof.get("invites_out") or [], "notices": prof.get("notices") or [],
                                       "friend_profiles": _friend_rows(prof)})

        if path == "/api/hostStart":
            room = self.get_room(data.get("code") or "")
            if not room:
                return self.send_json({"error": "not_found"}, 404)
            if int(data.get("seat", -1)) != 0:
                return self.send_json({"error": "forbidden"}, 403)
            if not _seat_ok(room, 0, data.get("pid")):
                return self.send_json({"error": "forbidden"}, 403)
            if rate_limited_pid(data.get("pid"), 900, 60):
                return self.send_json({"error": "rate_limited"}, 429)
            with room.cond:
                if len(room.seats) < (1 if room.mode in ("bots", "team") else 2):
                    return self.send_json({"error": "not_enough_players"}, 409)
                room.phase = "playing"
                if room.authoritative and game_engine:
                    room.engine = game_engine.Game(room.seats, mode=room.mode, ach_points=ACH_POINTS, total_count=room.count)
                    room.engine.start_turn_if_needed()
                    room.publish_engine()
                    _save_room(room, immediate=True)
                else:
                    room.state = room.waiting_snapshot()
                    room.version += 1
                    room.cond.notify_all()
            return self.send_json({"ok": True, "authoritative": room.authoritative})

        if path == "/api/roll":
            room = self.get_room(data.get("code") or "")
            if not room:
                return self.send_json({"error": "not_found"}, 404)
            if room.engine is not None:
                return self.send_json({"error": "engine_managed"}, 409)
            try:
                seat = int(data.get("seat", -1))
            except Exception:
                seat = -1
            if seat < 0 or seat >= len(room.seats):
                return self.send_json({"error": "bad_seat"}, 400)
            if not _seat_ok(room, seat, data.get("pid")):
                return self.send_json({"error": "forbidden"}, 403)
            with room.cond:
                if room.phase != "playing":
                    return self.send_json({"error": "not_playing"}, 409)
                g = room.game
                if g["turn_state"] != "await_roll":
                    return self.send_json({"error": "already_rolled", "seq": g["dice_seq"], "dice": g["dice"]}, 409)
                a = secrets.randbelow(6) + 1
                b = secrets.randbelow(6) + 1
                g["dice_seq"] += 1
                g["server_seq"] += 1
                g["dice"] = {"a": a, "b": b, "seq": g["dice_seq"],
                             "seat": seat, "ts": int(time.time() * 1000)}
                g["turn_state"] = "moving"
                g["turn_deadline"] = time.time() + 60
                room.version += 1
                room.cond.notify_all()
                return self.send_json({"ok": True, "dice": g["dice"], "server_seq": g["server_seq"], "version": room.version})

        if path == "/api/rollDone":
            room = self.get_room(data.get("code") or "")
            if not room:
                return self.send_json({"error": "not_found"}, 404)
            try:
                seat = int(data.get("seat", -1))
            except Exception:
                seat = -1
            if not _seat_ok(room, seat, data.get("pid")):
                return self.send_json({"error": "forbidden"}, 403)
            with room.cond:
                g = room.game
                _seq = _num(data.get("seq"))
                if _seq == g["dice_seq"] and g["turn_state"] != "finished":
                    g["turn_state"] = "await_roll"
                    g["turn_deadline"] = time.time() + 60
                    room.version += 1
                    room.cond.notify_all()
                return self.send_json({"ok": True, "turn_state": g["turn_state"]})

        if path == "/api/state":
            room = self.get_room(data.get("code") or "")
            if not room:
                return self.send_json({"error": "not_found"}, 404)
            if room.engine is not None:
                return self.send_json({"error": "host_not_authoritative"}, 403)
            if int(data.get("seat", -1)) != 0:
                return self.send_json({"error": "forbidden"}, 403)
            if not _seat_ok(room, 0, data.get("pid")):
                return self.send_json({"error": "forbidden"}, 403)
            state = data.get("state")
            if not isinstance(state, dict):
                return self.send_json({"error": "bad_state"}, 400)
            # фазу диктует сервер: снапшот до старта не может прикинуться playing
            state["phase"] = room.phase
            try:
                room.turn_seat = int(state.get("current")) if state.get("current") is not None else None
            except Exception:
                room.turn_seat = None
            _pend = state.get("pending")
            try:
                room.pending_seat = int(_pend.get("seat")) if isinstance(_pend, dict) and _pend.get("seat") is not None else None
            except Exception:
                room.pending_seat = None
            sync_game_from_state(room, state)
            ver = room.touch_state(state)
            try:
                record_room_match(room, state)
            except Exception as _e:
                print("[stats] record failed:", _e, flush=True)
            return self.send_json({"ok": True, "version": ver})

        if path == "/api/intent":
            room = self.get_room(data.get("code") or "")
            if not room:
                return self.send_json({"error": "not_found"}, 404)
            try:
                seat = int(data.get("seat", -1))
            except Exception:
                seat = -1
            if seat < 0 or seat >= len(room.seats):
                return self.send_json({"error": "bad_seat"}, 400)
            if not _seat_ok(room, seat, data.get("pid")):
                return self.send_json({"error": "forbidden"}, 403)
            if rate_limited_pid(data.get("pid"), 180, 60):
                return self.send_json({"error": "rate_limited"}, 429)
            it = sanitize_intent(data.get("intent"))
            if it is None:
                return self.send_json({"error": "bad_intent"}, 400)
            ity = it["type"]
            if room.engine is not None:
                with room.cond:
                    if ity in ("dice", "timerPause", "ping"):
                        room.add_intent(seat, it)
                        return self.send_json({"ok": True})
                    ok, err = room.engine.apply_action(seat, it)
                    if not ok:
                        return self.send_json({"error": err or "bad_action"}, 409)
                    room.engine.start_turn_if_needed()
                    idx = room.add_intent(seat, it)
                    if idx is None:
                        return self.send_json({"ok": True, "dup": True})
                    room.publish_engine()
                return self.send_json({"ok": True, "idx": idx, "version": room.version})
            # Решения и паузу таймера принимаем только от того места, которому они адресованы —
            # во всех режимах, не только в командном (иначе один игрок решает за другого).
            if ity == "decision":
                allowed = room.pending_seat if room.pending_seat is not None else room.turn_seat
                if allowed is not None and seat != allowed:
                    return self.send_json({"error": "not_your_turn"}, 409)
                pend = room.game.get("pending")
                if pend and pend.get("buttons") and it["value"] is not None:
                    try:
                        want = str(it["value"])
                    except Exception:
                        want = ""
                    if want not in pend["buttons"]:
                        return self.send_json({"error": "bad_decision_value"}, 400)
            elif ity == "asset" and seat != 0:
                err = judge_asset(room, seat, it["act"], it["idx"])
                if err:
                    return self.send_json({"error": err}, 409)
            elif ity == "timerPause":
                if room.turn_seat is not None and seat != room.turn_seat:
                    return self.send_json({"error": "not_your_turn"}, 409)
            elif ity == "tradePropose":
                if it["toSeat"] >= len(room.seats) or it["toSeat"] == seat:
                    return self.send_json({"error": "bad_seat"}, 400)
                if room.mode == "team":
                    if seat // 2 == it["toSeat"] // 2:
                        return self.send_json({"error": "same_team"}, 403)
                    if room.turn_seat is not None and seat != room.turn_seat:
                        return self.send_json({"error": "not_your_turn"}, 409)
            elif ity == "asset":
                # Управление активами разрешено в свой ход или пока висит твоё решение
                # (например, не хватает денег на аренду и нужно продать филиал/заложить поле).
                allowed = room.pending_seat if room.pending_seat is not None else room.turn_seat
                if allowed is not None and seat != allowed:
                    return self.send_json({"error": "not_your_turn"}, 409)
            idx = room.add_intent(seat, it)
            if idx is None:
                return self.send_json({"ok": True, "dup": True})
            return self.send_json({"ok": True, "idx": idx})

        if path in ("/api/stats", "/api/matches", "/api/rankings", "/api/public_stats"):
            key = sanitize_profile_key(data.get("key"))
            if not key:
                return self.send_json({"error": "bad_key"}, 400)
            _auth_err = _check_profile_auth(data, key)
            if _auth_err:
                return self.send_json({"error": _auth_err}, 401)
            if path == "/api/stats":
                with profiles_lock:
                    prof = profiles.get(key)
                    if prof is None:
                        return self.send_json({"error": "not_found"}, 404)
                    ensure_stats(prof)
                    out = stats_summary(prof)
                    out["privacy"] = privacy_of(prof)
                return self.send_json({"ok": True, **out})
            _target = sanitize_profile_key(data.get("target"))
            if path == "/api/matches":
                _view = key
                if _target and _target != key:
                    with profiles_lock:
                        _tp2 = profiles.get(_target)
                        _allowed = isinstance(_tp2, dict) and can_view(key, _target, _tp2, "history")
                    if not _allowed:
                        return self.send_json({"error": "forbidden"}, 403)
                    _view = _target
                out = matches_page(_view, data.get("page", 1), data.get("size", 10), str(data.get("mode") or ""),
                                   str(data.get("result") or ""), str(data.get("q") or ""), str(data.get("sort") or "desc"))
                return self.send_json({"ok": True, **out})
            if path == "/api/public_stats":
                if not _target:
                    return self.send_json({"error": "bad_target"}, 400)
                with profiles_lock:
                    _tp2 = profiles.get(_target)
                    if not isinstance(_tp2, dict):
                        return self.send_json({"error": "not_found"}, 404)
                    out = public_stats_payload(key, _target, _tp2)
                    _can_rank = can_view(key, _target, _tp2, "stats")
                    if _can_rank:
                        out["rankings"] = {m: rankings(_target, m, "") for m in ("wins", "winrate", "games", "streak", "team_wins")}
                return self.send_json(out)
            with profiles_lock:
                out = rankings(key, str(data.get("metric") or "wins"), str(data.get("mode") or ""))
                if _target and _target != key:
                    _tp2 = profiles.get(_target)
                    if isinstance(_tp2, dict) and can_view(key, _target, _tp2, "stats"):
                        out["target"] = rankings(_target, out["metric"], "" if out["mode"] == "all" else out["mode"])["me"]
            return self.send_json({"ok": True, **out})

        return self.send_json({"error": "not_found"}, 404)


load_matches()
try:
    backfill_all_stats()
except Exception as _e:
    print("[stats] backfill failed:", _e, flush=True)
if (os.environ.get("STATS_RECOMPUTE") or "").strip() in ("1", "true", "yes"):
    try:
        recompute_stats()
    except Exception as _e:
        print("[stats] recompute failed:", _e, flush=True)


load_rooms()


def main():
    if (os.environ.get("RENDER") or os.environ.get("RENDER_EXTERNAL_HOSTNAME")) and not (
            SUPABASE_ENABLED and SUPABASE_PROFILES_LOADED):
        raise RuntimeError("FATAL: Supabase profiles unavailable on Render — "
                           "refuse to serve empty accounts instead of risking profile loss")
    threading.Thread(target=_room_writer, daemon=True).start()
    threading.Thread(target=room_ticker, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"[server] Monopoly online server: http://localhost:{PORT}/  (ngrok http {PORT} — для Telegram)", flush=True)
    print(f"[cors] exact allowlist: {sorted(set(ALLOWED_ORIGINS) | set(DEFAULT_TRUSTED_ORIGINS))}; "
          f"wildcards={'ON' if ALLOW_WILDCARD_ORIGINS else 'OFF'} "
          f"(задайте ALLOWED_ORIGINS=https://ваш-домен для прода)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
