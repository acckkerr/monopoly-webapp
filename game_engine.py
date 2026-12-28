#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Авторитетный игровой движок Монополии (серверная сторона).

Работает только для онлайн-комнат (online / team). Локальные режимы
(боты / один телефон) по-прежнему выполняются в index.html без сервера.

Все решения и кубики вычисляются здесь; клиент получает снапшот в формате
snapshotState() и список событий для анимации. Ход реализован генератором,
что позволяет точно повторить асинхронную логику index.html (doTurn/resolveLanding),
но без доверия к браузеру.
"""
import json
import math
import os
import secrets
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BOARD_DATA = json.load(open(os.path.join(BASE_DIR, "board.json"), encoding="utf-8"))
GROUPS = BOARD_DATA["groups"]
CUSTOM_RENT = {int(k): v for k, v in BOARD_DATA["customRent"].items()}
BOARD = BOARD_DATA["tiles"]
TILE_BY_NAME = {t["name"]: t["i"] for t in BOARD}

START_BALANCE = 15000
PASS_START = 2000
START_STOP_BONUS = 1000
GAME_TIME_LIMIT_MS = 20 * 60 * 1000
JAIL_FEE = 500
PLAYER_COLORS = ['#b32828', '#0c56a3', '#39883c', '#d57700', '#6a1fa2']
PLAYER_AVATARS = ['🦊', '🐼', '🦉', '🐸', '🐯']
TEAM_COLORS = ['#3b82f6', '#ef4444']
TEAM_NAMES = ['Синяя команда', 'Красная команда']
BOT_NAMES = ['Lashyn', 'Матвей', 'Esteban', 'Johnson']

CHANCE_TEXTS = [
    'Продлите страховку. Заплатите Банку 1,500k.',
    'Возврат налога! Получите 500k.',
    'День рождения! Все игроки платят вам по 500k.',
    'Штраф за превышение скорости. Заплатите 200k.',
    'Вы выиграли в лотерею! Наследство: +1,000k.',
    'Ремонт: половина стоимости каждого филиала, полная — за отель.',
    'Идите в тюрьму. Не проходите через СТАРТ.',
    'Карта «Выход из тюрьмы». Сохраните — пригодится!',
    'Назад на 3 клетки.',
    'Вперёд до ближайшей авиакомпании. Если поле чужое — двойная аренда авиакомпании.',
]
CHANCE_BTNS = [
    'Заплатить 1,500k', 'Получить 500k', 'Собрать подарки 🎁', 'Заплатить 200k',
    'Забрать 1,000k', 'Оплатить ремонт', 'В тюрьму 👮', 'Взять карту 🃏',
    'Идём назад ↩', 'Лететь ✈',
]
CHEST_TEXTS = [
    'Банк выплачивает вам дивиденды: +1,000k.',
    'Оплата врача: заплатите 500k.',
    'Налог на роскошь: заплатите 1,000k.',
    'Продажа акций принесла +800k.',
    'Школьный фонд: каждый игрок платит вам по 300k.',
    'Ошибка банка в вашу пользу: +1,500k.',
    'Карта «Выход из тюрьмы».',
    'Юбилей компании: +1,200k от акционеров.',
]
CHEST_BTNS = [
    'Получить 1,000k', 'Заплатить 500k', 'Заплатить 1,000k', 'Забрать 800k',
    'Собрать взносы', 'Забрать 1,500k', 'Взять карту 🃏', 'Получить 1,200k',
]


def esc(s):
    return (str(s if s is not None else "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


def money(n):
    return "$" + fmt(n)


def fmt(n):
    return f"{round(n):,}".replace(",", " ")


def _num(v):
    try:
        return int(v or 0)
    except Exception:
        return 0


def group_tiles(g):
    return [t["i"] for t in BOARD if t.get("group") == g]


def new_acc():
    return {"props": 0, "houses": 0, "hotels": 0, "trades": 0, "ptrades": 0,
            "jail": 0, "jcards": 0, "rentIn": 0, "rentOut": 0, "taxes": 0,
            "rewards": 0, "spent": 0, "visited": {}, "propRent": {},
            "bestProp": "", "bestPrice": 0}


class Player(dict):
    """Игрок 2 на 2: баланс союзника читает/пишет общую казну команды."""
    def __init__(self, data, lead=None):
        super().__init__(data)
        self._lead = lead

    def __getitem__(self, key):
        if key == "balance" and self._lead is not None:
            return self._lead["balance"]
        return super().__getitem__(key)

    def __setitem__(self, key, value):
        if key == "balance" and self._lead is not None:
            self._lead["balance"] = value
            return
        super().__setitem__(key, value)

    def get(self, key, default=None):
        if key == "balance" and self._lead is not None:
            return self._lead.get("balance", default)
        return super().get(key, default)


class AchTracker:
    """Серверная копия трекера достижений из achievements.js (для авторитетного режима)."""
    def __init__(self):
        self.unlocked = set()
        self.bought_ever = False
        self.built_ever = False
        self.hotel_ever = False
        self.lap_ever = False
        self.tax_ever = False
        self.chance_ever = False
        self.chest_ever = False
        self.double_ever = False
        self.visited = set()
        self.rent_recv_ever = False
        self.rent_paid_ever = False
        self.rent_total = 0
        self.rent_from = {}
        self.rent_round = None
        self.rent_round_total = 0
        self.loss_round = None
        self.loss_round_total = 0
        self.double_turns_streak = 0
        self.last_turn_double = False
        self.turn_has_roll = False
        self.paid_rent_this_turn = False
        self.no_rent_turns = 0
        self.jail_streak = 0
        self.jailed_at_start = False
        self.jail_visits = 0
        self.jail_double_escapes = 0
        self.trades = 0
        self.trade_recv_street_ever = False
        self.trade_group_ever = False
        self.mortgaged_ever = False
        self.min_balance = None
        self.enemy_bankrupt = False
        self.own_land_streak = 0
        self.acq = {}
        self.trade_received = {}


class Game:
    def __init__(self, seats, mode="online", pot=1000, started_at=None, seed=None, ach_points=None, total_count=None):
        self.ach_points = ach_points or {}
        self.mode = mode  # 'online' | 'team'
        self.total_count = total_count or len(seats)
        self.team_mode = (mode == "team")
        self.rng = secrets.SystemRandom()
        self.seed = seed
        self.created = time.time()
        self.started_at = started_at or int(time.time() * 1000)
        self.pot = pot
        self.round = 1
        self.current = 0
        self.over = False
        self.winner_name = None
        self.winner_team = None
        self.team_result = None
        self.classic_result = None
        self.turn_order = [0, 2, 1, 3] if self.team_mode else None
        self.team_earned = [0, 0]
        self.built_this_turn = False
        self.built_street_idx = -1
        self.built_group = None
        self.build_rec = {}
        self.last_roll_sum = 0
        self.last_dice = None
        self.dice_seq = 0
        self.decision_seq = 0
        self.surrender_seq = 0
        self.surrender_msg = None
        self.log = []
        self.ach_events = []
        self.ach_trackers = {}
        self.pending = None
        self.turn_deadline = 0
        self.turn_state = "await_roll"
        self.turn_seq = 0
        self._gen = None
        self._parked_pending = None
        self._trade_ctx = None
        self._resume_after_trade = False
        self._restored_gen = False
        self._bot_next = 0
        self.events = []
        self.players = []
        self.board = []
        self.seats = []
        self._init(seats)

    def _init(self, seats):
        names = list(BOT_NAMES)
        self.rng.shuffle(names)
        bot_idx = 0
        total = max(self.total_count, len(seats))
        self.seats = [dict(s) for s in seats]
        for i in range(total):
            s = next((x for x in seats if _num(x.get("seat")) == i), None)
            if s:
                p = self._make_player(i, s.get("name") or "Игрок", False)
                p["pkey"] = s.get("pkey") or ""
                p["banner"] = s.get("banner") or "none"
                p["dice"] = s.get("dice") or "dice-01-classic"
                av = s.get("avatar") or {}
                p["avatar"] = av.get("emoji") or PLAYER_AVATARS[i % 5]
                if av.get("kind") == "photo":
                    if av.get("tg_id"):
                        p["avatarUrl"] = "/api/avatar/" + str(av["tg_id"])
                    elif av.get("url"):
                        p["avatarUrl"] = av["url"]
                    elif av.get("fallback"):
                        p["avatarUrl"] = av["fallback"]
                p["_avatarDesc"] = av
            else:
                p = self._make_player(i, names[bot_idx % len(names)], True)
                bot_idx += 1
            self.players.append(p)
        if self.team_mode:
            for p in self.players:
                p["team"] = 0 if p["id"] < 2 else 1
            for i, p in enumerate(self.players):
                if i % 2 == 1:
                    self.players[i] = Player(p, self.players[i - 1])
            for lead in (0, 2):
                if lead < len(self.players):
                    cnt = sum(1 for x in self.players if x["team"] == self.players[lead]["team"])
                    self.players[lead]["balance"] = START_BALANCE * cnt
        self.board = [{"owner": None, "buildings": 0, "mortgaged": False, "mortRound": None} for _ in BOARD]
        self.add_log(f"🎉 {'Командная' if self.team_mode else 'Онлайн-'}игра началась! Стартовый капитал каждого — {money(START_BALANCE)}.")
        if self.team_mode:
            self.add_log(f"🤝 Командный режим 2 на 2! Общая казна каждой команды — {money(START_BALANCE * 2)}. Недвижимость и деньги у союзников общие.")
            order = " → ".join(f'<b style="color:{TEAM_COLORS[self.players[i]["team"]]}">{esc(self.players[i]["name"])}</b>' for i in self.turn_order if i < len(self.players))
            self.add_log("Порядок ходов: " + order + ".")
        else:
            self.add_log(f"Первым ходит <b style=\"color:{self.players[0]['color']}\">{esc(self.players[0]['name'])}</b>. Удачи! 🍀")
        self.turn_deadline = time.time() + 60
        self.turn_state = "await_roll"

    @staticmethod
    def _make_player(i, name, is_bot):
        return {"id": i, "name": name, "color": PLAYER_COLORS[i % 5],
                "avatar": PLAYER_AVATARS[i % 5], "avatarUrl": "", "avatarFbUrl": "",
                "banner": "none", "dice": "dice-01-classic", "isBot": is_bot,
                "team": None, "turns": 0, "earned": 0, "acc": new_acc(),
                "balance": START_BALANCE, "pos": 0, "alive": True,
                "inJail": False, "jailAttempts": 0, "jailCards": 0, "ping": None,
                "pkey": "", "_doubleRentOnce": False}

    # ---------- базовые helpers ----------
    def add_log(self, html, player=None):
        if isinstance(player, dict) and player.get("name"):
            line = f'<div class="lm"><b style="color:{player.get("color", "#fff")}">{esc(player["name"])}</b> {html}</div>'
        else:
            line = f'<div class="lm">{html}</div>'
        self.log.append(line)
        if len(self.log) > 140:
            self.log = self.log[-140:]

    def emit(self, ev):
        # Количество строк лога на момент события: клиент показывает их порциями
        # вместе с анимацией (бросок → лог → шаги → окно покупки → лог).
        ev["logLen"] = len(self.log)
        self.events.append(ev)

    def ach(self, aid, seat):
        p = self.players[seat] if 0 <= seat < len(self.players) else None
        if not p or p["isBot"] or (self.ach_points and aid not in self.ach_points):
            return
        if any(e["seat"] == seat and e["id"] == aid for e in self.ach_events):
            return
        self.ach_events.append({"id": aid, "seat": seat, "ts": int(time.time() * 1000)})
        if len(self.ach_events) > 100:
            self.ach_events = self.ach_events[-100:]

    def tracker_of(self, p):
        if p["id"] not in self.ach_trackers:
            self.ach_trackers[p["id"]] = AchTracker()
        return self.ach_trackers[p["id"]]

    def get_ach(self, p, aid):
        t = self.tracker_of(p)
        if aid not in t.unlocked:
            t.unlocked.add(aid)
            self.ach(aid, p["id"])

    def evaluate_achievements(self, p, end_game=False, won=False):
        """Проверка всех 50 достижений по состоянию и событийным флагам."""
        if p["isBot"]:
            return
        t = self.tracker_of(p)
        sid = p["id"]
        if p["alive"]:
            bal = p["balance"]
            if t.min_balance is None or bal < t.min_balance:
                t.min_balance = bal
            own = self.owned_by(p)
            houses = sum(self.board[i]["buildings"] for i in own if self.board[i]["buildings"] < 5)
            hotels = sum(1 for i in own if self.board[i]["buildings"] >= 5)
            complete = [g for g in GROUPS if self.owns_all_group(p, g)]
            red = group_tiles("red")
            games = group_tiles("games")
            rails = sum(1 for i in red if self.owns_tile(p, i))
            utils = sum(1 for i in games if self.owns_tile(p, i))
            streets = sum(1 for x in BOARD if x.get("type") == "street")
            a = self.acc(p)

            def award(aid, cond):
                if cond:
                    self.get_ach(p, aid)

            award("first_buy", t.bought_ever)
            award("landowner", len(own) >= 3)
            award("first_rent", t.rent_recv_ever)
            award("lap_money", t.lap_ever)
            award("taxpayer", t.tax_ever)
            award("traveller", len(t.visited) >= 5)
            award("lucky_double", t.double_ever)
            award("bad_day", t.rent_paid_ever)
            award("collector", t.chance_ever and t.chest_ever)
            award("small_business", t.built_ever)
            award("monopolist", len(complete) >= 1)
            award("builder4", t.built_ever and any(self.board[i]["buildings"] == 4 for i in own))
            award("rail_magnate", rails >= 3)
            award("utility_owner", utils >= len(games))
            award("rich2000", bal >= 20000)
            award("brink", 0 <= bal <= 1000)
            award("untouchable", t.no_rent_turns >= 3)
            award("jail_authority", t.jail_streak >= 3)
            award("generous", t.trade_recv_street_ever)
            award("double_hunter", t.double_turns_streak >= 2)
            award("empire10", len(own) >= 10)
            award("hotel_magnate", t.hotel_ever)
            award("iron_fist", rails >= len(red))
            award("inv_investor", t.rent_total >= 10000)
            award("lucky_ticket", t.own_land_streak >= 3)
            award("trade_master", t.trades >= 5)
            award("jail_escape", t.jail_double_escapes >= 1)
            award("building_boom", houses >= 12)
            award("black_day", t.loss_round == self.round and t.loss_round_total >= 5000)
            award("king_realty", len(complete) >= 2)
            award("rent_nightmare", any(v >= 10000 for v in t.rent_from.values()))
            award("millionaire5000", bal >= 50000)
            award("full_control", hotels >= 3)
            award("enemy_bankruptcy", t.enemy_bankrupt)
            award("escape_master", t.jail_double_escapes >= 3)
            award("great_trader", t.trade_group_ever)
            award("fortune_collector", rails >= len(red) and utils >= len(games))
            award("absolute_magnate", len(own) >= streets)
            award("hotel_king", hotels >= 5)
            award("econ_terror", t.rent_round == self.round and t.rent_round_total >= 20000)
            award("trade_miracle", any(self.owns_all_group(p, g) and all(t.acq.get(i) == "trade" for i in group_tiles(g)) for g in GROUPS))
            award("absolute_luck", t.double_turns_streak >= 3 and not p["inJail"])
        if end_game:
            if won and p["alive"]:
                end_hotels = sum(1 for i in self.owned_by(p) if self.board[i]["buildings"] >= 5)
                hotel_groups = [g for g in GROUPS if not GROUPS[g].get("noBuild") and group_tiles(g)
                                and all(self.owns_tile(p, i) and self.board[i]["buildings"] >= 5 for i in group_tiles(g))]
                self.get_ach(p, "unshakable") if not t.mortgaged_ever else None
                self.get_ach(p, "survivor")
                if t.jail_visits == 0:
                    self.get_ach(p, "invincible")
                if p["balance"] >= 100000:
                    self.get_ach(p, "super_rich")
                if end_hotels == 0:
                    self.get_ach(p, "last_survivor")
                if t.min_balance is not None and t.min_balance <= 10:
                    self.get_ach(p, "impossible_rescue")
                if hotel_groups:
                    self.get_ach(p, "legend_monopoly")
            if not t.mortgaged_ever:
                self.get_ach(p, "no_debt")

    def check_state_achievements(self, p):
        self.evaluate_achievements(p)

    def ach_loss(self, p, amount):
        if p["isBot"] or amount <= 0:
            return
        t = self.tracker_of(p)
        if t.loss_round != self.round:
            t.loss_round = self.round
            t.loss_round_total = 0
        t.loss_round_total += amount
        self.evaluate_achievements(p)

    def ach_turn_start(self, p):
        if p["isBot"]:
            return
        t = self.tracker_of(p)
        t.turn_has_roll = False
        t.paid_rent_this_turn = False
        t.jailed_at_start = bool(p["inJail"])

    def ach_turn_end(self, p):
        if p["isBot"]:
            return
        t = self.tracker_of(p)
        t.jail_streak = t.jail_streak + 1 if t.jailed_at_start else 0
        if p["inJail"] or not t.turn_has_roll:
            t.double_turns_streak = 0
            t.last_turn_double = False
        if not t.paid_rent_this_turn:
            t.no_rent_turns += 1
        else:
            t.no_rent_turns = 0
        self.evaluate_achievements(p)

    def ach_roll(self, p, a, b):
        if p["isBot"]:
            return
        t = self.tracker_of(p)
        first = not t.turn_has_roll
        t.turn_has_roll = True
        if a == b:
            t.double_ever = True
        if first:
            if a == b:
                t.double_turns_streak = (t.double_turns_streak or 0) + 1 if t.last_turn_double else 1
                t.last_turn_double = True
            else:
                t.double_turns_streak = 0
                t.last_turn_double = False
        self.evaluate_achievements(p)

    def acc(self, p):
        if not isinstance(p.get("acc"), dict):
            p["acc"] = new_acc()
        return p["acc"]

    def same_owner(self, a, b):
        if a == b:
            return True
        if not self.team_mode or a is None or b is None:
            return False
        pa, pb = self.players[a], self.players[b]
        return bool(pa and pb and pa["team"] is not None and pa["team"] == pb["team"])

    def owns_tile(self, p, idx):
        t = self.board[idx]
        return bool(p and t["owner"] is not None and self.same_owner(t["owner"], p["id"]))

    def owner_of(self, idx):
        o = self.board[idx]["owner"]
        return self.players[o] if o is not None else None

    def owns_all_group(self, p, g):
        return all(self.owns_tile(p, i) for i in group_tiles(g))

    def owned_by(self, p):
        return [i for i, t in enumerate(BOARD) if t.get("type") == "street" and self.owns_tile(p, i)]

    def team_members(self, tm):
        return [p for p in self.players if p["team"] == tm]

    def round50(self, n):
        return round(n / 50) * 50

    def dice_rent(self, idx, dice_sum=None):
        t = BOARD[idx]
        b = self.board[idx]
        if t.get("type") != "street" or b["mortgaged"] or b["owner"] is None:
            return 0
        base = round(t["price"] * 0.08)
        owner = self.players[b["owner"]]
        g = t["group"]
        if GROUPS[g].get("noBuild"):
            n = sum(1 for x in group_tiles(g) if self.same_owner(self.board[x]["owner"], b["owner"]))
            if g == "red":
                return [0, 250, 500, 1000, 2000][min(4, n)]
            if g == "games":
                ds = dice_sum or self.last_roll_sum or 0
                return ds * (250 if n >= 2 else 100)
            return round(base * (2 ** max(0, n - 1)))
        cr = CUSTOM_RENT.get(idx)
        if cr:
            if b["buildings"] >= 5:
                return cr["hotel"]
            if b["buildings"] > 0:
                return cr["br"][b["buildings"] - 1]
            return cr["base"] * 2 if self.owns_all_group(owner, g) else cr["base"]
        if b["buildings"] >= 5:
            return self.round50(base * 57)
        if b["buildings"] > 0:
            return self.round50(base * [0, 7.6, 15.2, 24.7, 38][b["buildings"]])
        return round(t["price"] * 0.20) if self.owns_all_group(owner, g) else round(t["price"] * 0.10)

    def unmort_cost(self, idx):
        return round(BOARD[idx]["price"] * 0.6)

    def lap_active(self):
        return (time.time() * 1000 - self.started_at) < GAME_TIME_LIMIT_MS

    def group_mortgage_blocked(self, g):
        return any(self.board[i]["mortgaged"] for i in group_tiles(g))

    def build_rec_of(self, p):
        rec = self.build_rec.get(p["id"])
        if not isinstance(rec, dict):
            rec = {"built": [], "groups": []}
            self.build_rec[p["id"]] = rec
        if not isinstance(rec.get("built"), list):
            rec["built"] = []
        if not isinstance(rec.get("groups"), list):
            rec["groups"] = list(dict.fromkeys(BOARD[i]["group"] for i in rec["built"]))
        return rec

    def group_even_after(self, idx, new_buildings):
        """Классическое правило равномерной застройки: разница ≤ 1 во всей группе."""
        g = BOARD[idx]["group"]
        vals = [new_buildings if i == idx else self.board[i]["buildings"]
                for i in group_tiles(g) if not self.board[i]["mortgaged"]]
        return (max(vals) - min(vals)) <= 1 if vals else True

    def build_allowed(self, p, idx):
        rec = self.build_rec_of(p)
        g = BOARD[idx]["group"]
        if idx in rec["built"] or g in rec["groups"]:
            return False
        if self.group_mortgage_blocked(g):
            return False
        return self.group_even_after(idx, self.board[idx]["buildings"] + 1)

    def note_built(self, p, idx, g):
        rec = self.build_rec_of(p)
        if idx not in rec["built"]:
            rec["built"].append(idx)
        if g not in rec["groups"]:
            rec["groups"].append(g)
        rec["count"] = len(rec["built"])
        rec["idx"] = idx
        rec["group"] = g
        if p["id"] == self.current:
            self.built_this_turn = True
            self.built_street_idx = idx
            self.built_group = g

    def reset_build_rec(self, p):
        self.build_rec[p["id"]] = {"built": [], "groups": []}
        if p["id"] == self.current:
            self.built_this_turn = False
            self.built_street_idx = -1
            self.built_group = None

    def add_money(self, p, amount):
        p["balance"] += amount
        if amount > 0 and self.team_mode and p["team"] is not None:
            self.team_earned[p["team"]] += amount
        self.check_state_achievements(p)

    def ask(self, seat, title, text, buttons, tag=None, amount=None, timeout_ms=25000, meta=None):
        """Генератор: создаёт pending и возвращает выбранное значение."""
        self.decision_seq += 1
        did = self.decision_seq
        self.pending = {"id": did, "seat": seat, "title": title, "text": text,
                        "tag": tag, "amount": amount,
                        "buttons": [dict(b) for b in buttons],
                        "deadline": time.time() + max(1, timeout_ms) / 1000.0}
        if isinstance(meta, dict):
            self.pending.update(meta)
        self.turn_state = "await_decision"
        self.emit({"type": "choice", "id": did, "seat": seat, "title": title})
        value = yield self.pending
        if self.pending and self.pending["id"] == did:
            self.pending = None
        return value

    def snapshot(self):
        return {
            "phase": "playing" if not self.over else "playing",
            "players": [{k: p.get(k) for k in ("id", "name", "color", "team", "turns", "earned",
                                              "acc", "avatar", "avatarUrl", "avatarFbUrl", "banner",
                                              "dice", "ping", "isBot", "balance", "pos", "alive",
                                              "inJail", "jailAttempts", "jailCards")} for p in self.players],
            "board": [dict(b, type=BOARD[i]["type"], name=BOARD[i]["name"], price=BOARD[i].get("price", 0))
                      for i, b in enumerate(self.board)],
            "current": self.current, "round": self.round, "pot": self.pot, "over": self.over,
            "builtTurn": self.built_this_turn, "builtStreetIdx": self.built_street_idx,
            "builtGroup": self.built_group, "buildRec": self.build_rec,
            "startedAt": self.started_at,
            "turnLeft": max(0, math.ceil(self.turn_deadline - time.time())) if self.turn_deadline else None,
            "turnPaused": False,
            "turnSeat": self.current,
            "log": list(self.log),
            "pending": self._pending_snap(),
            "lastDice": self.last_dice,
            "achEvents": list(self.ach_events),
            "winnerName": self.winner_name,
            "surrenderMsg": self.surrender_msg,
            "seats": self.seats, "count": len(self.players),
            "teamMode": self.team_mode, "teamOrder": self.turn_order,
            "teamResult": self.team_result, "winnerTeam": self.winner_team,
            "classicResult": self.classic_result,
            "serverAuthoritative": True,
        }

    def _pending_snap(self):
        if not self.pending:
            return None
        p = dict(self.pending)
        p["leftSec"] = max(0, math.ceil(p["deadline"] - time.time()))
        p.pop("deadline", None)
        seat = p.get("seat")
        pl = self.players[seat] if isinstance(seat, int) and 0 <= seat < len(self.players) else None
        for b in p.get("buttons", []):
            b.setdefault("cls", "")
            b.setdefault("localAction", None)
            # Динамически пересчитываем доступность после продажи/залога активов
            if pl and p.get("tag") in ("pay", "buy") and b.get("value") in ("paid", "buy"):
                b["disabled"] = pl["balance"] < (p.get("amount") or 0)
            else:
                b.setdefault("disabled", False)
        return p

    def to_dict(self):
        """Сериализуемое состояние для персиста комнаты (без генераторов)."""
        pending = None
        if self.pending:
            p = dict(self.pending)
            p["leftSec"] = max(0, math.ceil(p["deadline"] - time.time()))
            p.pop("deadline", None)
            pending = p
        trackers = {}
        for sid, tr in self.ach_trackers.items():
            d = dict(tr.__dict__)
            d["unlocked"] = sorted(tr.unlocked)
            d["visited"] = sorted(tr.visited)
            trackers[str(sid)] = d
        return {
            "mode": self.mode, "total_count": self.total_count,
            "started_at": self.started_at, "pot": self.pot, "round": self.round,
            "current": self.current, "turn_order": self.turn_order,
            "team_earned": list(self.team_earned), "over": self.over,
            "winner_name": self.winner_name, "winner_team": self.winner_team,
            "team_result": self.team_result, "classic_result": self.classic_result,
            "built_this_turn": self.built_this_turn, "built_street_idx": self.built_street_idx,
            "built_group": self.built_group, "build_rec": self.build_rec,
            "last_roll_sum": self.last_roll_sum, "last_dice": self.last_dice,
            "dice_seq": self.dice_seq, "decision_seq": self.decision_seq,
            "surrender_seq": self.surrender_seq, "surrender_msg": self.surrender_msg,
            "log": list(self.log), "ach_events": list(self.ach_events),
            "pending": pending, "turn_state": self.turn_state, "turn_seq": self.turn_seq,
            "turnLeft": max(0, math.ceil(self.turn_deadline - time.time())) if self.turn_deadline else None,
            "players": [dict(p) for p in self.players],
            "board": [dict(b) for b in self.board],
            "seats": [dict(s) for s in self.seats],
            "ach_trackers": trackers,
            "trade_ctx": self._trade_ctx,
        }

    @classmethod
    def from_dict(cls, data, ach_points=None):
        """Восстанавливает игру из персиста; неразрушимо для уже завершённых ходов."""
        g = cls.__new__(cls)
        g.rng = secrets.SystemRandom()
        g.seed = None
        g.ach_points = ach_points or {}
        g.mode = data.get("mode", "online")
        g.team_mode = (g.mode == "team")
        g.total_count = _num(data.get("total_count")) or len(data.get("players") or [])
        g.created = time.time()
        g.started_at = data.get("started_at") or int(time.time() * 1000)
        g.pot = _num(data.get("pot", 1000))
        g.round = _num(data.get("round", 1)) or 1
        g.current = _num(data.get("current"))
        g.turn_order = data.get("turn_order")
        te = data.get("team_earned") or [0, 0]
        g.team_earned = [int(te[0] or 0), int(te[1] or 0)]
        g.over = bool(data.get("over"))
        g.winner_name = data.get("winner_name")
        g.winner_team = data.get("winner_team")
        g.team_result = data.get("team_result")
        g.classic_result = data.get("classic_result")
        g.built_this_turn = bool(data.get("built_this_turn"))
        g.built_street_idx = data.get("built_street_idx", -1)
        g.built_group = data.get("built_group")
        g.build_rec = data.get("build_rec") or {}
        g.last_roll_sum = _num(data.get("last_roll_sum"))
        g.last_dice = data.get("last_dice")
        g.dice_seq = _num(data.get("dice_seq"))
        g.decision_seq = _num(data.get("decision_seq"))
        g.surrender_seq = _num(data.get("surrender_seq"))
        g.surrender_msg = data.get("surrender_msg")
        g.log = list(data.get("log") or [])
        g.ach_events = list(data.get("ach_events") or [])
        g.turn_state = data.get("turn_state") or ("finished" if g.over else "await_roll")
        g.turn_seq = _num(data.get("turn_seq"))
        tl = data.get("turnLeft")
        g.turn_deadline = time.time() + max(0, _num(tl)) if tl is not None else time.time() + 60
        g.players = [dict(p) for p in (data.get("players") or [])]
        g.board = [dict(b) for b in (data.get("board") or [])]
        g.seats = [dict(s) for s in (data.get("seats") or [])]
        g.events = []
        g._parked_pending = None
        g._trade_ctx = None
        g._resume_after_trade = False
        g._restored_gen = False
        g._trade_ctx = data.get("trade_ctx")
        g._bot_next = 0
        if g.team_mode:
            for i, p in enumerate(g.players):
                if i % 2 == 1 and i - 1 < len(g.players):
                    g.players[i] = Player(p, g.players[i - 1])
        pend = data.get("pending")
        if isinstance(pend, dict):
            left = _num(pend.get("leftSec"))
            pend = dict(pend)
            pend["deadline"] = time.time() + max(3, left)
            g.pending = pend
        else:
            g.pending = None
        g.ach_trackers = {}
        for sid, td in (data.get("ach_trackers") or {}).items():
            t = AchTracker()
            for k, v in td.items():
                if k == "unlocked":
                    t.unlocked = set(v or [])
                elif k == "visited":
                    t.visited = set(int(x) for x in (v or []))
                else:
                    setattr(t, k, v)
            g.ach_trackers[int(sid)] = t
        g._restore_generator()
        return g

    def _restore_generator(self):
        """После редеплоя генератор хода нельзя сериализовать: создаём обёртку
        вокруг отложенного решения, чтобы клиенты могли доответить и матч продолжился."""
        if self.over:
            self._gen = None
            return
        pend = self.pending

        def _resumed():
            if pend:
                v = yield pend
                tag = pend.get("tag")
                seat = pend.get("seat")
                pl = self.players[seat] if 0 <= seat < len(self.players) else None
                if tag == "pay" and pl:
                    if v == "surrender":
                        self.bankrupt(pl, None)
                    elif v == "paid" and pend.get("amount"):
                        cr = self.players[pend["creditor"]] if pend.get("creditor") is not None and 0 <= pend["creditor"] < len(self.players) else None
                        self.drive(self.pay_amount(pl, pend["amount"], cr, pend.get("reason") or ""))
                elif tag == "buy" and v == "buy" and pl and self.board[pl["pos"]]["owner"] is None:
                    price = BOARD[pl["pos"]]["price"]
                    if pl["balance"] >= price:
                        pl["balance"] -= price
                        self.board[pl["pos"]]["owner"] = pl["id"]
                        self.add_log(f"покупает {BOARD[pl['pos']]['name']} за {fmt(price)}", pl)
                elif tag is None and pl and BOARD[pl["pos"]]["type"] in ("tax", "luxury") and "Заплатите" in pend.get("title", ""):
                    t = BOARD[pl["pos"]]
                    self.drive(self.pay_amount(pl, t["amount"], None, t["name"].lower()))
            return

        self._gen = _resumed()
        self._restored_gen = True
        try:
            if pend:
                next(self._gen)
            else:
                self._gen.close()
                self._gen = None
        except StopIteration:
            self._gen = None

    def pop_events(self):
        ev = list(self.events)
        self.events = []
        return ev

    # ---------- деньги, ликвидация, банкротство ----------
    def liquidate(self, p, need):
        guard = 0
        while p["balance"] < need and guard < 200:
            guard += 1
            idx = next((i for i in self.owned_by(p) if self.board[i]["buildings"] > 0), -1)
            if idx < 0:
                break
            b = self.board[idx]
            g = GROUPS[BOARD[idx]["group"]]["build"]
            if b["buildings"] >= 5:
                b["buildings"] = 4
                p["balance"] += g
                self.add_log(f"продаёт отель компании {BOARD[idx]['name']} за {fmt(g)}", p)
            else:
                b["buildings"] -= 1
                p["balance"] += g
                self.add_log(f"продаёт филиал компании {BOARD[idx]['name']} за {fmt(g)}", p)
            self.emit({"type": "board", "idx": idx})
        guard = 0
        while p["balance"] < need and guard < 100:
            guard += 1
            idx = next((i for i in self.owned_by(p) if not self.board[i]["mortgaged"]), -1)
            if idx < 0:
                break
            b = self.board[idx]
            b["mortgaged"] = True
            b["mortRound"] = self.round
            v = round(BOARD[idx]["price"] / 2)
            p["balance"] += v
            if not p["isBot"]:
                self.tracker_of(p).mortgaged_ever = True
            self.add_log(f"закладывает поле {BOARD[idx]['name']} за {fmt(v)}", p)
            self.emit({"type": "board", "idx": idx})
        return p["balance"] >= need

    def total_budget(self, p):
        s = p["balance"]
        for i in self.owned_by(p):
            t, b = BOARD[i], self.board[i]
            g = GROUPS[t["group"]]
            if not b["mortgaged"]:
                s += round(t["price"] / 2)
            s += g["build"] * (5 if b["buildings"] >= 5 else b["buildings"])
        return s

    def pay_modal(self, payer, amount, creditor, reason):
        to_name = creditor["name"] if creditor else "Банка"
        while payer["balance"] < amount and payer["alive"]:
            btns = [{"label": f"💵 Заплатить {fmt(amount)}", "value": "paid",
                     "disabled": payer["balance"] < amount}]
            if self.total_budget(payer) < amount * 0.75:
                btns.append({"label": "🏳️ Сдаться", "value": "surrender", "cls": "red"})
            v = yield from self.ask(payer["id"], "💸 Не хватает денег",
                f'{esc(payer["name"])}, нужно заплатить <b>{fmt(amount)}</b> — {esc(to_name)}'
                + (f' ({esc(reason)})' if reason else '')
                + f'.<br>Баланс: <b>{money(payer["balance"])}</b>.',
                btns, tag="pay", amount=amount, timeout_ms=25000,
                meta={"creditor": creditor["id"] if creditor else None, "reason": reason})
            if v == "paid":
                return "paid"
            if v == "surrender":
                return "surrender"
            # клиент открывает активы и шлёт asset-интенты,我们再问一次
        return "paid"

    def pay_amount(self, payer, amount, creditor=None, reason="", tile_name=""):
        if not payer["alive"]:
            return False
        to_name = creditor["name"] if creditor else "Банка"
        self.ach_loss(payer, amount)
        pa = self.tracker_of(payer)
        if reason and reason.startswith("аренда"):
            pa.rent_paid_ever = True
            pa.paid_rent_this_turn = True
        if reason and any(k in reason for k in ("налог", "штраф", "страховка", "врач", "ремонт", "роскошь")):
            pa.tax_ever = True
        if creditor and reason and reason.startswith("аренда") and not creditor["isBot"]:
            ca = self.tracker_of(creditor)
            ca.rent_recv_ever = True
            ca.rent_total += amount
            if ca.rent_round != self.round:
                ca.rent_round = self.round
                ca.rent_round_total = 0
            ca.rent_round_total += amount
            ca.rent_from[payer["id"]] = ca.rent_from.get(payer["id"], 0) + amount
            self.evaluate_achievements(creditor)
        if payer["balance"] < amount:
            if payer["isBot"]:
                self.add_log(f"не хватает денег ({money(payer['balance'])}), распродаёт имущество…", payer)
                if not self.liquidate(payer, amount):
                    self.bankrupt(payer, creditor)
                    return False
            else:
                r = yield from self.pay_modal(payer, amount, creditor, reason)
                if r == "surrender":
                    self.add_log("🏳️ сдаётся!", payer)
                    self.bankrupt(payer, creditor)
                    return False
                if not payer["alive"]:
                    return False
        payer["balance"] -= amount
        a = self.acc(payer)
        a["spent"] += amount
        if creditor:
            c = self.acc(creditor)
            c["rentIn"] += amount
            a["rentOut"] += amount
            if tile_name:
                c["propRent"][tile_name] = c["propRent"].get(tile_name, 0) + amount
        else:
            a["taxes"] += amount
        self.add_log(f"платит {esc(to_name)} {fmt(amount)}" + (f" — {esc(reason)}" if reason else ""), payer)
        self.evaluate_achievements(payer)
        if creditor:
            creditor["balance"] += amount
            self.team_earn(creditor, amount)
            creditor["earned"] += amount
        else:
            self.pot += round(amount * 0.5)
        self.emit({"type": "pay", "from": payer["id"], "to": creditor["id"] if creditor else None, "amount": amount})
        return True

    def team_earn(self, p, amount):
        if self.team_mode and p["team"] is not None and amount > 0:
            self.team_earned[p["team"]] += amount

    def bankrupt(self, p, creditor=None):
        if self.over or not p["alive"]:
            return
        if self.team_mode and p["team"] is not None:
            self.bankrupt_team(p, creditor)
            return
        self.add_log("💸 БАНКРОТ! " + (f"имущество переходит игроку {esc(creditor['name'])}" if creditor else "имущество возвращается банку"), p)
        if creditor and not creditor["isBot"]:
            self.tracker_of(creditor).enemy_bankrupt = True
            self.evaluate_achievements(creditor)
        for i in self.owned_by(p):
            b = self.board[i]
            if creditor:
                b["owner"] = creditor["id"]
                b["buildings"] = 0
            else:
                b["owner"] = None
                b["buildings"] = 0
                b["mortgaged"] = False
                b["mortRound"] = None
        if creditor:
            creditor["balance"] += p["balance"]
            creditor["jailCards"] += p["jailCards"]
        p["balance"] = 0
        p["alive"] = False
        p["inJail"] = False
        p["jailCards"] = 0
        self.emit({"type": "bankrupt", "seat": p["id"]})
        alive = [x for x in self.players if x["alive"]]
        if len(alive) <= 1:
            self.win_game(alive[0] if alive else p)

    def bankrupt_team(self, p, creditor=None):
        if self.over:
            return
        tm = p["team"]
        other = 1 - tm
        mates = self.team_members(tm)
        self.add_log(f"💸 БАНКРОТ! {TEAM_NAMES[tm]} не может расплатиться", p)
        if creditor and not creditor["isBot"]:
            self.tracker_of(creditor).enemy_bankrupt = True
            self.evaluate_achievements(creditor)
        for m in mates:
            m["alive"] = False
            m["inJail"] = False
            m["jailCards"] = 0
            m["balance"] = 0
        self.emit({"type": "bankrupt", "seat": p["id"]})
        self.win_game_team(other)

    def compute_team_result(self, win_team):
        teams = []
        for tm in (0, 1):
            mem = self.team_members(tm)
            props = houses = hotels = asset_val = 0
            for i, t in enumerate(BOARD):
                if t.get("type") != "street":
                    continue
                ow = self.owner_of(i)
                if not ow or ow["team"] != tm:
                    continue
                b = self.board[i]
                props += 1
                if b["buildings"] >= 5:
                    hotels += 1
                else:
                    houses += b["buildings"]
                g = GROUPS[t["group"]]
                asset_val += (round(t["price"] / 2) if b["mortgaged"] else t["price"]) + g["build"] * b["buildings"]
            cash = max(0, round(mem[0]["balance"])) if mem else 0
            plist = []
            for m in mem:
                mp = mh = mho = 0
                for i, t in enumerate(BOARD):
                    if t.get("type") == "street" and self.board[i]["owner"] == m["id"]:
                        mp += 1
                        if self.board[i]["buildings"] >= 5:
                            mho += 1
                        else:
                            mh += self.board[i]["buildings"]
                plist.append({"seat": m["id"], "name": m["name"], "avatar": m["avatar"],
                              "avatarUrl": m.get("avatarUrl") or "",
                              "alive": bool(m["alive"]), "props": mp, "houses": mh, "hotels": mho,
                              "turns": m["turns"], "earned": round(m["earned"])})
            teams.append({"team": tm, "cash": cash, "props": props, "houses": houses, "hotels": hotels,
                          "capital": cash + asset_val, "earned": round(self.team_earned[tm]),
                          "players": plist})
        return {"winner": win_team, "teams": teams}

    def compute_classic_result(self, winner):
        def info(p):
            props = houses = hotels = asset_val = 0
            for i, t in enumerate(BOARD):
                if t.get("type") != "street" or self.board[i]["owner"] != p["id"]:
                    continue
                b = self.board[i]
                props += 1
                if b["buildings"] >= 5:
                    hotels += 1
                else:
                    houses += b["buildings"]
                g = GROUPS[t["group"]]
                asset_val += (round(t["price"] / 2) if b["mortgaged"] else t["price"]) + g["build"] * b["buildings"]
            cash = max(0, round(p["balance"]))
            return {"seat": p["id"], "name": p["name"], "avatar": p["avatar"],
                    "avatarUrl": p.get("avatarUrl") or "", "alive": bool(p["alive"]),
                    "cash": cash, "props": props, "houses": houses, "hotels": hotels,
                    "capital": cash + asset_val, "turns": p["turns"], "earned": round(p["earned"])}
        allp = [info(p) for p in self.players]
        w = next((x for x in allp if winner and x["seat"] == winner["id"]), None)
        return {"draw": not winner, "winner": w, "players": allp}

    def win_game_team(self, win_team):
        if self.over:
            return
        self.over = True
        self.winner_team = win_team
        self.team_result = self.compute_team_result(win_team)
        self.winner_name = TEAM_NAMES[win_team]
        self.turn_state = "finished"
        self.pending = None
        for p in self.players:
            self.evaluate_achievements(p, end_game=True, won=(not p["isBot"] and p["team"] == win_team))
        self.emit({"type": "game_over", "winnerTeam": win_team})

    def win_game(self, winner):
        if self.over:
            return
        self.over = True
        self.classic_result = self.compute_classic_result(winner)
        self.winner_name = winner["name"] if winner else None
        self.turn_state = "finished"
        self.pending = None
        for p in self.players:
            self.evaluate_achievements(p, end_game=True, won=(p is winner and not p["isBot"]))
        self.emit({"type": "game_over", "winner": self.winner_name})

    # ---------- движение ----------
    def move_steps(self, p, steps):
        direction = 1 if steps >= 0 else -1
        for _ in range(abs(steps)):
            frm = p["pos"]
            to = (p["pos"] + direction + 40) % 40
            p["pos"] = to
            try:
                self.acc(p)["visited"][str(to)] = 1
            except Exception:
                pass
            if not p["isBot"]:
                t = self.tracker_of(p)
                t.visited.add(to)
                self.evaluate_achievements(p)
            self.emit({"type": "move", "seat": p["id"], "from": frm, "to": to})
            if direction > 0 and to == 0:
                if self.lap_active():
                    p["balance"] += PASS_START
                    self.add_log(f"проходит круг и получает {fmt(PASS_START)}", p)
                    if not p["isBot"]:
                        self.tracker_of(p).lap_ever = True
                        self.evaluate_achievements(p)
                else:
                    self.add_log("проходит круг (выплата за круг отключена: игра идёт больше 20 минут)", p)

    def move_to(self, p, index):
        self.move_steps(p, (index - p["pos"] + 40) % 40)

    def send_to_jail(self, p):
        frm = p["pos"]
        p["pos"] = 10
        p["inJail"] = True
        p["jailAttempts"] = 0
        self.acc(p)["jail"] += 1
        if not p["isBot"]:
            t = self.tracker_of(p)
            t.jail_visits += 1
            t.double_turns_streak = 0
            t.last_turn_double = False
        self.emit({"type": "move", "seat": p["id"], "from": frm, "to": 10})
        self.add_log("👮 попадает в тюрьму!", p)
        if p["isBot"]:
            return
        return (yield from self.ask(p["id"], "👮 В тюрьму!",
            "Отправляйтесь прямо в тюрьму, не получая зарплату за круг. Выйти можно по дублю, за 500k или картой «Выход из тюрьмы».",
            [{"label": "Понятно", "value": True}]))

    def jail_turn(self, p):
        if p["jailCards"] > 0:
            if p["isBot"]:
                p["jailCards"] -= 1
                self.acc(p)["jcards"] += 1
                p["inJail"] = False
                p["jailAttempts"] = 0
                self.add_log("выходит из тюрьмы по карте 🃏", p)
                return "card"
            v = yield from self.ask(p["id"], "⛓ Вы в тюрьме",
                f'Использовать карту «Выход из тюрьмы» ({p["jailCards"]} шт.)?',
                [{"label": "🃏 Использовать карту", "value": "card"},
                 {"label": "🎲 Бросить на дубль", "value": "roll"},
                 {"label": f"💵 Заплатить {fmt(JAIL_FEE)}", "value": "pay", "disabled": p["balance"] < JAIL_FEE}])
            if v == "card":
                p["jailCards"] -= 1
                self.acc(p)["jcards"] += 1
                p["inJail"] = False
                p["jailAttempts"] = 0
                self.add_log("выходит из тюрьмы по карте 🃏", p)
                return "card"
            if v == "pay":
                p["inJail"] = False
                p["balance"] -= JAIL_FEE
                self.pot += 250

                self.add_log(f"платит за выход из тюрьмы {fmt(JAIL_FEE)}", p)
                return "pay"
        if p["isBot"] and p["balance"] > 3000:
            p["inJail"] = False
            p["balance"] -= JAIL_FEE
            self.pot += 250
            self.add_log(f"платит {fmt(JAIL_FEE)} и выходит из тюрьмы", p)
            return "pay"
        if not p["isBot"]:
            v = yield from self.ask(p["id"], "⛓ Вы в тюрьме",
                f'Попытка №{p["jailAttempts"] + 1}. Бросьте дубль, чтобы выйти ({fmt(JAIL_FEE)} — если не выйдет с 3-й попытки) или заплатите сразу.',
                [{"label": "🎲 Бросить на дубль", "value": "roll"},
                 {"label": f"💵 Заплатить {fmt(JAIL_FEE)}", "value": "pay", "disabled": p["balance"] < JAIL_FEE}])
            if v == "pay":
                p["inJail"] = False
                p["balance"] -= JAIL_FEE
                self.pot += 250
                self.add_log(f"платит за выход из тюрьмы {fmt(JAIL_FEE)}", p)
                return "pay"
        return (yield from self.roll_out_of_jail(p))

    def roll_dice(self, seat, note_doubles=False):
        a = self.rng.randrange(1, 7) if not self.seed else self._seeded_roll()
        b = self.rng.randrange(1, 7) if not self.seed else self._seeded_roll()
        self.dice_seq += 1
        self.last_roll_sum = a + b
        p = self.players[seat]
        self.last_dice = {"a": a, "b": b, "seq": self.dice_seq,
                          "seat": seat, "ts": int(time.time() * 1000)}
        self.add_log(f"выбрасывает {a}:{b}" + (" — дубль!" if note_doubles and a == b else ""), p)
        self.ach_roll(p, a, b)
        self.emit({"type": "roll", "seat": seat, "a": a, "b": b, "seq": self.dice_seq})
        return a, b

    def _seeded_roll(self):
        # только для детерминированных тестов
        self.seed = (self.seed * 1103515245 + 12345) & 0x7FFFFFFF
        return 1 + (self.seed // 65536) % 6

    def roll_out_of_jail(self, p):
        a, b = self.roll_dice(p["id"])
        if a == b:
            p["inJail"] = False
            p["jailAttempts"] = 0
            self.add_log("выпал дубль — выходит из тюрьмы!", p)
            if not p["isBot"]:
                t = self.tracker_of(p)
                t.jail_double_escapes += 1
                t.double_ever = True
                self.evaluate_achievements(p)
            self.move_steps(p, a + b)
            return "moved"
        p["jailAttempts"] += 1
        if p["jailAttempts"] >= 3:
            self.add_log(f"3 попытки неудачны — платит {fmt(JAIL_FEE)}", p)
            paid = yield from self.pay_amount(p, JAIL_FEE, None, "выход из тюрьмы")
            if paid and p["alive"]:
                p["inJail"] = False
                p["jailAttempts"] = 0
                self.move_steps(p, a + b)
                return "moved"
            return "jailed"
        self.add_log(f"остаётся в тюрьме (попытка {p['jailAttempts']} из 3)", p)
        return "jailed"

    # ---------- карты ----------
    def draw_card(self, p, kind):
        deck = CHANCE_TEXTS if kind == "chance" else CHEST_TEXTS
        btns = CHANCE_BTNS if kind == "chance" else CHEST_BTNS
        idx = self.rng.randrange(len(deck))
        self.add_log(f"попадает на поле «{'Шанс' if kind == 'chance' else 'Казна'}»", p)
        if not p["isBot"]:
            t = self.tracker_of(p)
            setattr(t, "chance_ever" if kind == "chance" else "chest_ever", True)
            self.evaluate_achievements(p)
        title = "❓ Шанс" if kind == "chance" else "💰 Казна"
        if not p["isBot"]:
            yield from self.ask(p["id"], title, deck[idx], [{"label": btns[idx], "value": True}], timeout_ms=20000)
        else:
            self.add_log("• " + deck[idx])
        yield from self.apply_card(p, kind, idx)

    def apply_card(self, p, kind, idx):
        if kind == "chance":
            if idx == 0:
                yield from self.pay_amount(p, 1500, None, "страховка")
            elif idx == 1:
                self.add_money(p, 500); self.add_log("получает возврат налога 500k", p)
            elif idx == 2:
                for o in list(self.players):
                    if o is not p and o["alive"] and not (self.team_mode and o["team"] == p["team"]):
                        yield from self.pay_amount(o, 500, p, "день рождения")
                        if self.over:
                            return
            elif idx == 3:
                yield from self.pay_amount(p, 200, None, "штраф")
            elif idx == 4:
                self.add_money(p, 1000); self.add_log("получает наследство 1,000k", p)
            elif idx == 5:
                s = 0
                for i in self.owned_by(p):
                    b = self.board[i]
                    bc = GROUPS[BOARD[i]["group"]]["build"]
                    s += bc if b["buildings"] >= 5 else (round(bc / 2) * b["buildings"] if b["buildings"] > 0 else 0)
                if s > 0:
                    yield from self.pay_amount(p, s, None, "ремонт")
                else:
                    self.add_log("филиалов нет — ремонт бесплатный", p)
            elif idx == 6:
                yield from self.send_to_jail(p)
            elif idx == 7:
                p["jailCards"] += 1; self.add_log("получает карту «Выход из тюрьмы» 🃏", p)
            elif idx == 8:
                self.move_steps(p, -3)
            elif idx == 9:
                targets = [21, 23, 24]
                to = next((i for i in targets if i > p["pos"]), targets[0])
                p["_doubleRentOnce"] = True
                self.move_to(p, to)
        else:
            if idx == 0:
                self.add_money(p, 1000); self.add_log("получает дивиденды 1,000k", p)
            elif idx == 1:
                yield from self.pay_amount(p, 500, None, "врач")
            elif idx == 2:
                yield from self.pay_amount(p, 1000, None, "налог")
            elif idx == 3:
                self.add_money(p, 800); self.add_log("продаёт акции +800k", p)
            elif idx == 4:
                for o in list(self.players):
                    if o is not p and o["alive"] and not (self.team_mode and o["team"] == p["team"]):
                        yield from self.pay_amount(o, 300, p, "школьный фонд")
                        if self.over:
                            return
            elif idx == 5:
                self.add_money(p, 1500); self.add_log("банк ошибся в вашу пользу +1,500k", p)
            elif idx == 6:
                p["jailCards"] += 1; self.add_log("получает карту «Выход из тюрьмы» 🃏", p)
            elif idx == 7:
                self.add_money(p, 1200); self.add_log("получает юбилейные выплаты 1,200k", p)

    # ---------- покупка и аукцион ----------
    def try_buy(self, p, idx):
        t = BOARD[idx]
        b = self.board[idx]
        self.add_log(f"попадает на {t['name']} и задумывается о покупке", p)
        buy = False
        if p["isBot"]:
            buy = p["balance"] >= t["price"] + 700
        else:
            while True:
                v = yield from self.ask(p["id"], f"{t['name']} — покупаем?",
                    "Если вы откажетесь, то поле будет выставлено на аукцион.",
                    [{"label": f"Купить за {fmt(t['price'])}", "value": "buy", "disabled": p["balance"] < t["price"]},
                     {"label": "Аукцион", "value": "skip", "cls": "grey"}],
                    tag="buy", amount=t["price"], timeout_ms=25000)
                if v == "buy" and p["balance"] >= t["price"]:
                    buy = True
                    break
                if v == "skip":
                    buy = False
                    break
                if not p["alive"] or self.over:
                    buy = False
                    break
        if buy and p["balance"] >= t["price"]:
            p["balance"] -= t["price"]
            b["owner"] = p["id"]
            b["mortgaged"] = False
            if not p["isBot"]:
                tr = self.tracker_of(p)
                tr.acq[idx] = "buy"
                tr.bought_ever = True
                self.get_ach(p, "first_buy")
                self.evaluate_achievements(p)
            a = self.acc(p)
            a["props"] += 1
            a["spent"] += t["price"]
            if t["price"] > a["bestPrice"]:
                a["bestPrice"] = t["price"]
                a["bestProp"] = t["name"]
            self.add_log(f"покупает {t['name']} за {fmt(t['price'])}", p)
            self.emit({"type": "board", "idx": idx})
            if self.owns_all_group(p, t["group"]):
                self.add_log(("🎉 собирает все поля «" + GROUPS[t["group"]]["label"] + "»! Аренда выросла до максимума")
                             if GROUPS[t["group"]].get("noBuild") else
                             ("🎉 собирает всю группу «" + GROUPS[t["group"]]["label"] + "»! Аренда ×2, можно строить филиалы 🏠"), p)
            return
        self.add_log((f"не хватает денег на {t['name']} ({fmt(t['price'])}) — аукцион") if p["balance"] < t["price"]
                     else (f"отклоняет покупку {t['name']} — аукцион"), p)
        yield from self.run_auction(idx, p["id"])

    def run_auction(self, idx, exclude_id):
        t = BOARD[idx]
        b = self.board[idx]
        if b["owner"] is not None:
            return
        order = [p for p in self.players if p["alive"] and p["id"] != exclude_id]
        if not order:
            return
        bid = t["price"]
        leader = None
        passes = 0
        guard = 0
        turn = 0
        self.add_log(f"🔨 Аукцион: поле {t['name']} выставлено на торги!")
        while guard < 200:
            guard += 1
            cand = order[turn % len(order)]
            turn += 1
            if not cand["alive"]:
                continue
            if leader and cand["id"] == leader["id"]:
                if passes >= len(order) - 1:
                    break
                continue
            next_bid = bid + 100
            raised = False
            if cand["balance"] < next_bid:
                if not cand["isBot"]:
                    yield from self.ask(cand["id"], f"🔨 Аукцион: {t['name']}",
                        f"Текущая ставка: {fmt(bid) if bid else '—'}.<br>У вас недостаточно средств для ставки {fmt(next_bid)} (баланс {money(cand['balance'])}).",
                        [{"label": f"🔨 Ставка {fmt(next_bid)}", "value": "bid", "disabled": True},
                         {"label": "Пропустить", "value": "pass", "cls": "grey"}],
                        tag="auction", amount=next_bid, timeout_ms=20000)
            elif cand["isBot"]:
                if cand["balance"] > next_bid + 600 and self.rng.random() < 0.75:
                    bid = next_bid; leader = cand; passes = 0; raised = True
                    self.add_log(f"🔨 {cand['name']} ставит {fmt(bid)} за {t['name']}", cand)
            else:
                v = yield from self.ask(cand["id"], f"🔨 Аукцион: {t['name']}",
                    f"Текущая ставка: {fmt(bid) if bid else '—'}.<br>Баланс: {money(cand['balance'])}. Назовите {fmt(next_bid)} или пропустите.",
                    [{"label": f"🔨 Ставка {fmt(next_bid)}", "value": "bid"},
                     {"label": "Пропустить", "value": "pass", "cls": "grey"}],
                    tag="auction", amount=next_bid, timeout_ms=20000)
                if v == "bid":
                    bid = next_bid; leader = cand; passes = 0; raised = True
                    self.add_log(f"🔨 {cand['name']} ставит {fmt(bid)} за {t['name']}", cand)
            if not raised:
                passes += 1
                if leader and passes >= len(order) - 1:
                    break
                if not leader and passes >= len(order):
                    break
            if self.over:
                return
        if leader and bid > 0 and leader["balance"] >= bid:
            leader["balance"] -= bid
            b["owner"] = leader["id"]
            b["buildings"] = 0
            b["mortgaged"] = False
            if not leader["isBot"]:
                tr = self.tracker_of(leader)
                tr.acq[idx] = "auction"
                tr.bought_ever = True
                self.get_ach(leader, "first_buy")
                self.evaluate_achievements(leader)
            a = self.acc(leader)
            a["props"] += 1
            a["spent"] += bid
            if bid > a["bestPrice"]:
                a["bestPrice"] = bid
                a["bestProp"] = t["name"]
            self.add_log(f"🔨 {leader['name']} выигрывает аукцион {t['name']} за {fmt(bid)}", leader)
            self.emit({"type": "board", "idx": idx})
        else:
            self.add_log(f"🔨 аукцион по полю {t['name']} не состоялся — ставок нет")

    # ---------- посадка на поле ----------
    def resolve_landing(self, p):
        if self.over or not p["alive"] or p["inJail"]:
            return
        idx = p["pos"]
        t = BOARD[idx]
        b = self.board[idx]
        typ = t["type"]
        if not p["isBot"]:
            tr = self.tracker_of(p)
            tr.own_land_streak = (tr.own_land_streak + 1) if (typ == "street" and self.owns_tile(p, idx)) else 0
            self.evaluate_achievements(p)
        if typ == "start":
            self.add_log("на СТАРТЕ", p)
            if self.lap_active():
                self.add_money(p, START_STOP_BONUS)
                self.add_log(f"бонус за остановку на СТАРТе +{fmt(START_STOP_BONUS)} (итого за круг +{fmt(PASS_START + START_STOP_BONUS)})", p)
            else:
                self.add_log("остановка на СТАРТе без выплаты (игра идёт больше 20 минут)", p)
        elif typ == "street":
            dbl = bool(p.get("_doubleRentOnce"))
            p["_doubleRentOnce"] = False
            if b["owner"] is None:
                yield from self.try_buy(p, idx)
            elif self.owns_tile(p, idx):
                self.add_log(f"на своём поле {t['name']}", p)
            else:
                owner = self.owner_of(idx)
                alive_owner = owner and (any(x["alive"] for x in self.team_members(owner["team"])) if self.team_mode else owner["alive"])
                if not owner or not alive_owner:
                    return
                if b["mortgaged"]:
                    self.add_log(f"поле {t['name']} заложено — ничего не платит", p)
                    return
                rent = self.dice_rent(idx) * (2 if dbl else 1)
                self.add_log(f"попадает на {t['name']}" + (', отель!' if b["buildings"] >= 5 else (f', филиалы ×{b["buildings"]}' if b["buildings"] > 0 else '')) + f" — аренда {fmt(rent)}", p)
                if not p["isBot"] and p["balance"] >= rent:
                    yield from self.ask(p["id"], f"Заплатите {esc(owner['name'])}.",
                        f"Поле «{t['name']}» принадлежит сопернику. Аренда: {fmt(rent)}.",
                        [{"label": f"Заплатить {fmt(rent)}", "value": True}], timeout_ms=20000)
                yield from self.pay_amount(p, rent, owner, "аренда " + t["name"], t["name"])
        elif typ in ("chance", "chest"):
            bpos = p["pos"]
            yield from self.draw_card(p, typ)
            if p["alive"] and not self.over and not p["inJail"] and p["pos"] != bpos:
                yield from self.resolve_landing(p)
        elif typ in ("tax", "luxury"):
            self.add_log(f"попадает на «{t['name']}»", p)
            if not p["isBot"] and p["balance"] >= t["amount"]:
                yield from self.ask(p["id"], "Заплатите Банку.",
                    "Налог на роскошь" if t.get("sub") == "налог" else "Налог в казну. Часть суммы падает в джекпот 🎰.",
                    [{"label": f"Заплатить {fmt(t['amount'])}", "value": True}], timeout_ms=20000)
            yield from self.pay_amount(p, t["amount"], None, t["name"].lower())
        elif typ == "jackpot":
            win = self.pot + 500
            self.pot = 0
            self.add_log(f"🎰 СРЫВАЕТ ДЖЕКПОТ — {fmt(win)}!", p)
            if not p["isBot"]:
                yield from self.ask(p["id"], "🎰 Джекпот!", f"Вы сорвали банк: +{fmt(win)}.",
                    [{"label": f"Забрать {fmt(win)}", "value": True}], timeout_ms=20000)
            self.acc(p)["rewards"] += win
            self.add_money(p, win)

        elif typ == "gotojail":
            yield from self.send_to_jail(p)
        elif typ == "jail":
            self.add_log("в тюрьме просто так (just visiting)", p)

    # ---------- активы и обмен ----------
    def apply_asset_action(self, p, act, idx):
        if idx < 0 or idx >= 40 or not p["alive"] or not self.owns_tile(p, idx):
            return False
        t, b = BOARD[idx], self.board[idx]
        g = GROUPS[t["group"]]
        tr = self.tracker_of(p) if not p["isBot"] else None
        if act == "sellb":
            if b["buildings"] <= 0:
                return False
            nb = 4 if b["buildings"] >= 5 else b["buildings"] - 1
            if not self.group_even_after(idx, nb):
                return False
            was_hotel = b["buildings"] >= 5
            b["buildings"] = nb
            p["balance"] += g["build"]
            self.add_log((f"продаёт отель у {t['name']} +{fmt(g['build'])} (остаётся 4 филиала)" if was_hotel else
                          f"продаёт филиал компании {t['name']} +{fmt(g['build'])}"), p)
        elif act == "build":
            if (not self.build_allowed(p, idx) or p["balance"] < g["build"]
                    or b["buildings"] >= 4 or g.get("noBuild") or not self.owns_all_group(p, t["group"])):
                return False
            p["balance"] -= g["build"]
            b["buildings"] += 1
            self.note_built(p, idx, t["group"])
            a = self.acc(p); a["houses"] += 1; a["spent"] += g["build"]
            self.add_log(f"строит филиал компании {t['name']} 🏠", p)
            if tr:
                tr.built_ever = True
                self.evaluate_achievements(p)
        elif act == "hotel":
            if (not self.build_allowed(p, idx) or p["balance"] < g["build"]
                    or b["buildings"] != 4 or g.get("noBuild") or not self.owns_all_group(p, t["group"])):
                return False
            p["balance"] -= g["build"]
            b["buildings"] = 5
            self.note_built(p, idx, t["group"])
            a = self.acc(p); a["hotels"] += 1; a["spent"] += g["build"]
            self.add_log(f"строит ОТЕЛЬ у {t['name']} 🏨", p)
            if tr:
                tr.built_ever = True
                tr.hotel_ever = True
                self.evaluate_achievements(p)
        elif act == "mort":
            if b["mortgaged"] or b["buildings"] > 0:
                return False
            b["mortgaged"] = True
            b["mortRound"] = self.round
            v = round(t["price"] / 2)
            p["balance"] += v
            if tr:
                tr.mortgaged_ever = True
            self.add_log(f"закладывает {t['name']} за {fmt(v)}", p)
            self.check_state_achievements(p)
        elif act == "unmort":
            v = self.unmort_cost(idx)
            if p["balance"] < v or not b["mortgaged"]:
                return False
            p["balance"] -= v
            b["mortgaged"] = False
            b["mortRound"] = None
            self.add_log(f"выкупает {t['name']} за {fmt(v)}", p)
        else:
            return False
        self.emit({"type": "board", "idx": idx})
        return True

    def trade_valid(self, a, b, terms):
        if not terms or not a["alive"] or not b["alive"] or a["id"] == b["id"]:
            return False
        if self.team_mode and a["team"] == b["team"]:
            return False
        gm, tm = terms.get("giveMoney"), terms.get("getMoney")
        gp, tp = terms.get("giveProps"), terms.get("getProps")
        if not all(isinstance(x, int) and 0 <= x <= 100000000 for x in (gm, tm)):
            return False
        if not isinstance(gp, list) or not isinstance(tp, list) or len(gp) + len(tp) > 40:
            return False
        if len(set(gp)) != len(gp) or len(set(tp)) != len(tp):
            return False
        if any(not isinstance(i, int) or i < 0 or i >= 40 or BOARD[i]["type"] != "street" or self.board[i]["buildings"] > 0 for i in gp + tp):
            return False
        if a["balance"] < gm or b["balance"] < tm:
            return False
        if any(not self.same_owner(self.board[i]["owner"], a["id"]) for i in gp):
            return False
        if any(not self.same_owner(self.board[i]["owner"], b["id"]) for i in tp):
            return False
        return True

    def execute_trade(self, a, b, terms):
        if not self.trade_valid(a, b, terms):
            return False
        gm, gp = terms["giveMoney"], terms["giveProps"]
        tm, tp = terms["getMoney"], terms["getProps"]
        a["balance"] -= gm; b["balance"] += gm
        b["balance"] -= tm; a["balance"] += tm
        aa, ab = self.acc(a), self.acc(b)
        aa["trades"] += 1; ab["trades"] += 1; aa["ptrades"] += 1; ab["ptrades"] += 1
        for i in gp:
            self.board[i]["owner"] = b["id"]; self.emit({"type": "board", "idx": i})
        for i in tp:
            self.board[i]["owner"] = a["id"]; self.emit({"type": "board", "idx": i})
        fp = lambda arr: (", ".join(BOARD[i]["name"] + (" 🔒" if self.board[i]["mortgaged"] else "") for i in arr) if arr else "без полей")
        self.add_log(f'🤝 <b style="color:{a["color"]}">{esc(a["name"])}</b> ⇄ <b style="color:{b["color"]}">{esc(b["name"])}</b>: '
                     + f'{esc(a["name"])} даёт {fmt(gm)}, {fp(gp)} | {esc(b["name"])} даёт {fmt(tm)}, {fp(tp)}')
        ta = self.tracker_of(a) if not a["isBot"] else None
        tb = self.tracker_of(b) if not b["isBot"] else None
        if ta:
            ta.trades += 1
        if tb:
            tb.trades += 1
            if terms["getProps"]:
                tb.trade_recv_street_ever = True
                for i in terms["getProps"]:
                    tb.acq[i] = "trade"
                if any(self.owns_all_group(b, g) for g in GROUPS):
                    tb.trade_group_ever = True
        self.check_state_achievements(a)
        self.check_state_achievements(b)
        return True

    def propose_trade(self, me, other, terms):
        if not self.trade_valid(me, other, terms):
            self.add_log("🤝 сделка не состоялась: условия изменились или предложение некорректно")
            return False, "bad_trade"
        self._resume_after_trade = bool(me["isBot"] and self._gen is not None)
        if other["isBot"]:
            rv = terms["getMoney"] + sum(round(BOARD[i]["price"] * (0.55 if self.board[i]["mortgaged"] else 1)) for i in terms["getProps"])
            gv = terms["giveMoney"] + sum(BOARD[i]["price"] for i in terms["giveProps"])
            if rv - gv >= -(200 + self.rng.random() * 400):
                self.execute_trade(me, other, terms)
            else:
                self.add_log("отклоняет предложение обмена 🤝", other)
            return True, None
        if self.pending:
            self._parked_pending = self.pending
            self.pending = None
        self.decision_seq += 1
        did = self.decision_seq
        summ = (f'<b>{esc(me["name"])}</b> отдаёт: {fmt(terms["giveMoney"])}'
                + (", " + ", ".join(BOARD[i]["name"] for i in terms["giveProps"]) if terms["giveProps"] else "")
                + f'<br><b>{esc(other["name"])}</b> отдаёт: {fmt(terms["getMoney"])}'
                + (", " + ", ".join(BOARD[i]["name"] for i in terms["getProps"]) if terms["getProps"] else ""))
        self._trade_ctx = {"id": did, "me": me["id"], "other": other["id"], "terms": terms}
        self.pending = {"id": did, "seat": other["id"], "title": "🤝 Предложение обмена",
                        "text": summ + "<br><br>Принять сделку?", "tag": "trade",
                        "buttons": [{"label": "✅ Принять", "value": "yes"},
                                    {"label": "❌ Отклонить", "value": "no", "cls": "grey"}],
                        "deadline": time.time() + 20}
        return True, None

    # ---------- цикл хода ----------
    def wait_human_roll(self, p):
        yield from self.ask(p["id"], "Ваш ход!", f'{esc(p["name"])}, ваш ход! Мы болеем за вас! 🎉',
            [{"label": "🎲 Бросить кубики", "value": "roll"}], timeout_ms=60000)

    def bot_build(self, p):
        for g, cfg in GROUPS.items():
            if cfg.get("noBuild") or not self.owns_all_group(p, g) or self.group_mortgage_blocked(g):
                continue
            c = cfg["build"]
            for i in group_tiles(g):
                t, b = BOARD[i], self.board[i]
                if not b["mortgaged"] and b["buildings"] < 4 and p["balance"] > c + 1500 and self.build_allowed(p, i):
                    b["buildings"] += 1; p["balance"] -= c
                    self.note_built(p, i, g)
                    self.add_log(f"строит филиал компании {t['name']}. Аренда возрастает 🏠", p)
                    self.emit({"type": "board", "idx": i})
            for i in group_tiles(g):
                t, b = BOARD[i], self.board[i]
                if not b["mortgaged"] and b["buildings"] == 4 and p["balance"] > c + 2500 and self.build_allowed(p, i):
                    b["buildings"] = 5; p["balance"] -= c
                    self.note_built(p, i, g)
                    self.add_log(f"строит ОТЕЛЬ у компании {t['name']}! 🏨", p)
                    self.emit({"type": "board", "idx": i})

    def bot_propose_trade(self, bot):
        if self.rng.random() > 0.16:
            return
        humans = [p for p in self.players if not p["isBot"] and p["alive"]]
        if not humans or bot["balance"] < 300:
            return
        human = humans[self.rng.randrange(len(humans))]
        props = [i for i in self.owned_by(human) if not self.board[i]["mortgaged"] and self.board[i]["buildings"] == 0]
        if not props:
            return
        target = next((i for i in props if all(x == i or self.same_owner(self.board[x]["owner"], bot["id"]) for x in group_tiles(BOARD[i]["group"]))), None)
        if target is None:
            target = props[self.rng.randrange(len(props))]
        price = BOARD[target]["price"]
        offer = min(int(bot["balance"] // 100) * 100 * 0.6, round(price * (0.95 + self.rng.random() * 0.4) / 100) * 100)
        if offer < round(price * 0.7):
            return
        self.add_log("предлагает обмен 🤝", bot)
        self.propose_trade(bot, human, {"giveMoney": int(offer), "giveProps": [],
                                        "getMoney": 0, "getProps": [target]})

    def run_turn(self, seat):
        if self.over or not self.players[seat]["alive"]:
            return
        p = self.players[seat]
        p["turns"] += 1
        self.turn_seq += 1
        self.turn_deadline = time.time() + 60
        self.turn_state = "await_roll"
        self.ach_turn_start(p)
        self.emit({"type": "turn", "seat": seat})
        self.reset_build_rec(p)
        if p["isBot"]:
            self.bot_build(p)
            if not self.over and not self.pending:
                self.bot_propose_trade(p)
        doubles = 0
        again = True
        while again and not self.over and p["alive"]:
            again = False
            self.reset_build_rec(p)
            if p["inJail"]:
                res = yield from self.jail_turn(p)
                if res == "moved" and p["alive"] and not self.over:
                    yield from self.resolve_landing(p)
                elif res in ("card", "pay") and p["alive"] and not self.over:
                    self.reset_build_rec(p)
                    if p["isBot"]:
                        pass
                    else:
                        yield from self.wait_human_roll(p)
                    if not self.over and p["alive"]:
                        a, b = self.roll_dice(seat, True)
                        self.move_steps(p, a + b)
                        yield from self.resolve_landing(p)
                break
            if p["isBot"]:
                pass
            else:
                yield from self.wait_human_roll(p)
            if self.over or not p["alive"]:
                break
            a, b = self.roll_dice(seat, True)
            if a == b:
                doubles += 1
                if doubles >= 3:
                    self.add_log("три дубля подряд! 😱", p)
                    yield from self.send_to_jail(p)
                    break
                self.add_log("получает ещё один ход, так как выпал дубль", p)
                again = True
                if p["isBot"]:
                    self.bot_build(p)
            self.move_steps(p, a + b)
            yield from self.resolve_landing(p)
            if p["inJail"] or self.over or not p["alive"]:
                break
        self.ach_turn_end(p)

    def release_expired_mortgages(self):
        for i, b in enumerate(self.board):
            if b["mortgaged"] and b["mortRound"] is not None and (self.round - b["mortRound"]) >= 15:
                nm = BOARD[i]["name"]
                b["mortgaged"] = False; b["mortRound"] = None
                b["owner"] = None; b["buildings"] = 0
                self.add_log(f"🔒 Поле «{nm}» было заложено 15 раундов — оно переходит банку и снова доступно для покупки")
                self.emit({"type": "board", "idx": i})

    def mortgage_warnings(self):
        for i, b in enumerate(self.board):
            if not b["mortgaged"] or b["owner"] is None or b["mortRound"] is None:
                continue
            left = 15 - (self.round - b["mortRound"])
            if left in (10, 5):
                o = self.players[b["owner"]]
                self.add_log(f"⏳ {esc(o['name'])}: поле «{esc(BOARD[i]['name'])}» заложено — осталось раундов на выкуп: {left}")

    def _advance_turn_inner(self):
        if self.over:
            return
        prev = self.round
        n = self.current
        if self.team_mode and self.turn_order:
            ord_ = [i for i in self.turn_order if i < len(self.players) and self.players[i]["alive"]]
            if ord_:
                at = ord_.index(n) if n in ord_ else -1
                n = ord_[(at + 1) % len(ord_)]
                if at < 0 or at + 1 >= len(ord_):
                    self.round += 1
            else:
                self.win_game_team(1 - self.players[n]["team"] if 0 <= n < len(self.players) and self.players[n]["team"] is not None else 0)
                return
        else:
            for _ in range(len(self.players) * 2):
                n = (n + 1) % len(self.players)
                if n == 0:
                    self.round += 1
                if self.players[n]["alive"]:
                    break
            else:
                self.win_game(None)
                return
        self.current = n
        if self.round != prev:
            self.mortgage_warnings()
        self.release_expired_mortgages()
        self.turn_deadline = time.time() + 60
        self.turn_state = "await_roll"
        self._gen = None
        self._restored_gen = False
        self.emit({"type": "turn", "seat": n})

    # ---------- внешний API ----------
    def advance_turn(self):
        """Завершает ход и сразу запускает следующий, чтобы клиент не ждал таймера 60 с."""
        if getattr(self, "_advancing", False):
            return
        self._advancing = True
        try:
            self._advance_turn_inner()
        finally:
            self._advancing = False
        self.start_turn_if_needed()

    def start_turn_if_needed(self):
        if getattr(self, "_starting", False):
            return
        self._starting = True
        try:
            for _ in range(20):
                if self.over or self._gen is not None:
                    return
                if not self.players[self.current]["alive"]:
                    self._advance_turn_inner()
                    continue
                self._gen = self.run_turn(self.current)
                try:
                    next(self._gen)
                    return
                except StopIteration:
                    self._gen = None
                    self._restored_gen = False
                    if self.over:
                        return
                    self._advance_turn_inner()
        finally:
            self._starting = False

    def resolve(self, seat, decision_id, value):
        p = self.pending
        if not p or str(p["id"]) != str(decision_id) or p["seat"] != seat:
            return False
        ctx = self._trade_ctx
        if ctx and str(ctx["id"]) == str(decision_id):
            if str(value) not in ("yes", "no"):
                return False
            if value == "yes":
                self.execute_trade(self.players[ctx["me"]], self.players[ctx["other"]], ctx["terms"])
            else:
                self.add_log("отклоняет предложение обмена 🤝", self.players[ctx["other"]])
            self._trade_ctx = None
            self.pending = self._parked_pending
            self._parked_pending = None
            # Если генератор был восстановлен из персиста и висел на этом решенийе,
            # закрываем его, чтобы ход не завис после редеплоя.
            if self._restored_gen and self._gen is not None and not self._resume_after_trade:
                self._restored_gen = False
                try:
                    next(self._gen)
                except StopIteration:
                    self._gen = None
            if self._resume_after_trade and self._gen is not None:
                self._resume_after_trade = False
                try:
                    next(self._gen)
                except StopIteration:
                    self._gen = None
                    if not self.over:
                        self.advance_turn()
            return True
        if value is not None and p["buttons"]:
            allowed = [str(b["value"]) for b in p["buttons"]]
            if str(value) not in allowed:
                return False
            seat_p = self.players[p["seat"]] if 0 <= p["seat"] < len(self.players) else None
            for b in p["buttons"]:
                if str(b["value"]) == str(value):
                    disabled = bool(b.get("disabled"))
                    if seat_p and p.get("tag") in ("pay", "buy") and b.get("value") in ("paid", "buy"):
                        disabled = seat_p["balance"] < (p.get("amount") or 0)
                    if disabled:
                        return False
        if self._gen is None:
            return False
        try:
            self._gen.send(value)
        except StopIteration:
            self._gen = None
            if not self.over:
                self.advance_turn()
        return True

    @staticmethod
    def drive(gen):
        try:
            while True:
                next(gen)
        except StopIteration:
            pass

    def surrender(self, seat):
        if self.over or not self.players[seat]["alive"]:
            return
        p = self.players[seat]
        self.add_log("🏳️ сдаётся!", p)
        self.surrender_seq += 1
        self.surrender_msg = {"seat": seat, "seq": self.surrender_seq}
        # если сейчас висит решение этого игрока — отменяем его перед банкротством
        if self.pending and self.pending["seat"] == seat:
            tag = self.pending.get("tag")
            tv = "surrender" if tag == "pay" else ("no" if tag == "trade" else ("pass" if tag == "auction" else ("skip" if tag == "buy" else False)))
            if self._gen is not None and not self.resolve(seat, self.pending["id"], tv):
                self.pending = None
                self._gen = None
            elif self._gen is None:
                self.pending = None
        self.bankrupt(p, None)
        if not self.over and self.current == seat:
            self._gen = None
            self.advance_turn()

    def retire_timeout(self, seat):
        """Таймаут в 2 на 2: выбывает только не успевший игрок, команда продолжает."""
        if self.over or not self.players[seat]["alive"]:
            return
        p = self.players[seat]
        self.add_log(f"⏱ Время хода истекло — {esc(p['name'])} выбывает из матча, команда продолжает", p)
        if self.pending and self.pending["seat"] == seat:
            self.pending = None
        self._gen = None
        self._restored_gen = False
        p["alive"] = False
        p["inJail"] = False
        self.surrender_seq += 1
        self.surrender_msg = {"seat": seat, "seq": self.surrender_seq}
        mates = [m for m in self.team_members(p["team"]) if m["alive"]] if self.team_mode else []
        if self.team_mode and not mates:
            self.win_game_team(1 - p["team"])
        else:
            self.advance_turn()

    def apply_action(self, seat, action):
        """Обрабатывает действие игрока. Возвращает (ok, error)."""
        if self.over:
            return False, "game_over"
        p = self.players[seat]
        if not p["alive"]:
            return False, "dead"
        typ = action.get("type")
        if typ == "chat":
            self.add_log("💬 " + esc(str(action.get("text") or "")[:120]), p)
            return True, None
        if typ == "decision":
            pend = self.pending
            if pend and pend["seat"] != seat:
                return False, "not_your_turn"
            return self.resolve(seat, action.get("decisionId"), action.get("value")), "bad_decision"
        if typ == "asset":
            allowed = self.pending["seat"] if self.pending else self.current
            if seat != allowed:
                return False, "not_your_turn"
            ok = self.apply_asset_action(p, action.get("act"), _num(action.get("idx")))
            return ok, ("bad_asset" if not ok else None)
        if typ == "tradePropose":
            if seat != self.current:
                return False, "not_your_turn"
            other = self.players[action["toSeat"]] if isinstance(action.get("toSeat"), int) and 0 <= action["toSeat"] < len(self.players) else None
            if not other or not isinstance(action.get("terms"), dict):
                return False, "bad_trade"
            return self.propose_trade(p, other, action["terms"])
        if typ == "surrender":
            self.surrender(seat)
            return True, None
        if typ == "timeout_tick":
            return True, None
        return False, "bad_action"

    def tick(self):
        """Фоновый тик: таймауты решений, мягкий таймаут хода, ход ботов."""
        if self.over:
            return
        now = time.time()
        pend = self.pending
        if pend and now > pend["deadline"]:
            tag = pend.get("tag")
            vals = [b["value"] for b in pend.get("buttons", [])]
            if tag == "pay":
                # При истечении оплаты всегда есть выход: принудительная сдача,
                # иначе «Заплатить» может остаться заблокированным навечно.
                if "surrender" not in vals:
                    pend["buttons"].append({"label": "🏳️ Сдаться", "value": "surrender", "cls": "red"})
                tv = "surrender"
            elif tag == "buy":
                tv = "skip"
            elif tag == "auction":
                tv = "pass"
            elif tag == "trade":
                tv = "no"
            elif "roll" in vals:
                # Не успевший сходить игрок проигрывает по таймеру (не авто-бросок)
                if self.team_mode:
                    self.retire_timeout(pend["seat"])
                else:
                    self.surrender(pend["seat"])
                return
            elif "pass" in vals:
                tv = "pass"
            elif False in vals:
                tv = False
            else:
                tv = vals[0] if vals else False
            self.resolve(pend["seat"], pend["id"], tv)
            return
        if self.turn_state == "await_roll" and self.turn_deadline and now > self.turn_deadline:
            # Время хода истекло — автоматическое поражение; не трогаем чужое решение
            self.turn_deadline = now + 60
            if self.pending and self.pending["seat"] != self.current:
                return
            if self.team_mode:
                self.retire_timeout(self.current)
            else:
                self.surrender(self.current)
            return
        if not self._gen and not self.pending and now - self._bot_next >= 0.6:
            if self.players[self.current]["isBot"]:
                self._bot_next = now
                self.start_turn_if_needed()
