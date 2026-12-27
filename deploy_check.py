#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Боевая проверка деплоя: python deploy_check.py https://ваш-домен.onrender.com

Использует временный anon-профиль и комнату, которую закрывает в конце.
Не затрагивает реальные профили; для полной проверки Telegram в конце нужно
открыть Mini App через бота на телефоне.
"""
import json, sys, time, urllib.error, urllib.request
sys.stdout.reconfigure(encoding="utf-8")

BASE = (sys.argv[1] if len(sys.argv) > 1 else "https://monopoly-webapp.onrender.com").rstrip("/")
ok_all = True


def req(method, path, body=None, headers=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    h = {"Content-Type": "application/json", "ngrok-skip-browser-warning": "1"}
    if headers:
        h.update(headers)
    r = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            raw = resp.read()
            try:
                return resp.status, json.loads(raw.decode("utf-8")), resp.headers
            except Exception:
                return resp.status, raw, resp.headers
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8")), e.headers
        except Exception:
            return e.code, {}, e.headers
    except Exception as e:
        return 0, {"error": str(e)}, {}


def check(name, cond, detail=""):
    global ok_all
    ok_all = ok_all and bool(cond)
    print(("PASS" if cond else "FAIL"), name, (":: " + str(detail)[:180]) if detail else "")


st, ping, _ = req("GET", "/api/ping")
check("/api/ping", st == 200 and ping.get("ok"), ping)
check("TELEGRAM_BOT_TOKEN задан (photo_fetch)", ping.get("photo_fetch") is True, ping.get("photo_fetch"))

st, html, hdr = req("GET", "/index.html")
text = html.decode("utf-8", "ignore") if isinstance(html, bytes) else ""
check("/index.html отдаётся (авторитетная версия)", st == 200 and "serverAuthoritative" in text and "ensureSession" in text,
      (st, len(text)))
origin = BASE
st, _, ch = req("GET", "/api/ping", headers={"Origin": origin})
check("CORS разрешает собственный домен", ch.get("Access-Control-Allow-Origin") == origin, ch.get("Access-Control-Allow-Origin"))

key = "anon:deploycheck%08d" % int(time.time())
st, sess, _ = req("POST", "/api/auth/session", {"key": key, "device": "deploy-check-device"})
check("Сессия выдана", st == 200 and sess.get("session") and sess.get("device_token"), st)
session = sess.get("session", "")
st, prof, _ = req("POST", "/api/profile", {"key": key, "session": session})
check("Профиль по сессии", st == 200 and prof.get("ok"), prof.get("error"))

st, room, _ = req("POST", "/api/create", {"name": "DeployHost", "count": 2, "mode": "online", "pkey": key})
code, hpid = room.get("code"), room.get("pid")
check("Комната создана (авторитетная)", st == 200 and room.get("authoritative") is True, room.get("authoritative"))
st, guest, _ = req("POST", "/api/join", {"code": code, "name": "DeployGuest"})
gpid = guest.get("pid")
check("Второй игрок вошёл", st == 200 and gpid, guest.get("error"))
st, hs, _ = req("POST", "/api/hostStart", {"code": code, "seat": 0, "pid": hpid})
check("Матч стартовал", st == 200 and hs.get("authoritative") is True, hs)
if not code:
    print("\nИТОГО: ЕСТЬ ПРОБЛЕМЫ (комната не создана)")
    sys.exit(1)
st, gs, _ = req("GET", "/api/state?code=" + code + "&since=0")
s0 = gs.get("state") or {}
pend = s0.get("pending") or {}
check("Движок ждёт бросок", st == 200 and pend.get("seat") == 0 and "Ваш ход" in pend.get("title", ""), pend.get("title"))
st, act, _ = req("POST", "/api/intent", {"code": code, "seat": 0, "pid": hpid,
                                         "intent": {"type": "decision", "decisionId": pend.get("id"), "value": "roll"}})
check("Серверный бросок принят", st == 200, act)
st, gs2, _ = req("GET", "/api/state?code=" + code + "&since=" + str(gs.get("version", 0)))
check("Кубики и события опубликованы", st == 200 and (gs2.get("state", {}).get("lastDice") or gs2.get("events")),
      {"dice": gs2.get("state", {}).get("lastDice"), "events": gs2.get("events")})
st, rj, _ = req("POST", "/api/rejoin", {"code": code, "pid": hpid})
check("Восстановление матча (rejoin)", st == 200 and rj.get("ok") and rj.get("phase") == "playing", rj.get("error"))

# Проверка мгновенной передачи хода второму игроку (без ожидания таймера 60 с)
t0 = time.time()
for _ in range(15):
    st, gs3, _ = req("GET", "/api/state?code=" + code + "&since=0")
    s3 = gs3.get("state") or {}
    p3 = s3.get("pending") or {}
    if s3.get("current") == 1 and p3.get("seat") == 1:
        break
    if p3.get("seat") == 0 and p3.get("id"):
        val = "roll" if any(b.get("value") == "roll" for b in p3.get("buttons", [])) else True
        for b in p3.get("buttons", []):
            if b.get("value") in ("buy", "skip", "paid", "surrender", "card", "pay", "pass", "no", "yes"):
                val = b["value"]
                break
        req("POST", "/api/intent", {"code": code, "seat": 0, "pid": hpid,
                                    "intent": {"type": "decision", "decisionId": p3["id"], "value": val}})
    time.sleep(0.25)
elapsed = time.time() - t0
check("Второй игрок получает ход сразу (<10с)", s3.get("current") == 1 and (s3.get("pending") or {}).get("seat") == 1 and elapsed < 10,
      round(elapsed, 2))
req("POST", "/api/leave", {"code": code, "seat": 0, "pid": hpid})

print("\nРучная проверка в Telegram (обязательно):")
print(" 1. Открыть Mini App кнопкой бота → профиль подставился из Telegram")
print(" 2. В профиле: «Использовать фото из Telegram» → «Сохранить»")
print(" 3. Создать комнату, зайти вторым игроком, сделать 2–3 хода")
print(" 4. Manual Deploy на Render посреди матча → перезагрузить игру → партия продолжается")
print("\nИТОГО:", "OK" if ok_all else "ЕСТЬ ПРОБЛЕМЫ")
sys.exit(0 if ok_all else 1)
