#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Монополия для Telegram: бот + сервер игры (только стандартная библиотека Python).

Запуск:
    python bot.py

Что делает:
  1) Поднимает HTTP-сервер с игрой на порту 8080 (http://localhost:8080)
  2) Если задан токен бота — опрашивает Telegram (long polling) и отвечает
     на /start кнопкой, открывающей игру как Telegram Web App.

Токен бота (любой из способов):
  - переменная окружения TELEGRAM_BOT_TOKEN
  - файл token.txt рядом с bot.py (одна строка — токен от @BotFather)

WEBAPP_URL (переменная окружения) — публичный HTTPS-адрес, который Telegram
откроет на телефоне. Для локальной проверки в браузере не нужен.
Пример для ngrok:  ngrok http 8080  ->  WEBAPP_URL=https://xxxx.ngrok-free.app
"""
import json
import os
import sys
import hashlib
import threading
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", "8080"))
WEBAPP_URL = os.environ.get("WEBAPP_URL", f"https://sienna-comet-afe4.htmlkin.ru")


def load_token() -> str:
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if tok:
        return tok
    path = os.path.join(BASE_DIR, "token.txt")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    return ""


TOKEN = load_token()


def api(method: str, payload: dict):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as resp:
        return json.load(resp)


def send_message(chat_id, text, reply_markup=None):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    try:
        api("sendMessage", payload)
    except Exception as e:
        print(f"[bot] не смог отправить сообщение: {e}", flush=True)


def webapp_url():
    """Версионируем URL по хэшу index.html, чтобы Telegram WebView не показывал кэш старой сборки."""
    try:
        with open(os.path.join(BASE_DIR, "index.html"), "rb") as f:
            ver = hashlib.sha1(f.read()).hexdigest()[:8]
    except Exception:
        ver = "1"
    return WEBAPP_URL + ("&" if "?" in WEBAPP_URL else "?") + "v=" + ver


def webapp_keyboard():
    return {
        "keyboard": [[{"text": "🎲 Играть в Монополию", "web_app": {"url": webapp_url()}}]],
        "resize_keyboard": True,
    }


def handle_message(msg: dict):
    chat_id = msg.get("chat", {}).get("id")
    if chat_id is None:
        return
    name = msg.get("from", {}).get("first_name", "друг")
    text = (msg.get("text") or "").strip()

    # Результат из Web App (sendData при окончании игры)
    if "web_app_data" in msg:
        try:
            data = json.loads(msg["web_app_data"].get("data", "{}"))
            result = data.get("result", "")
            rounds = data.get("round", "")
            if result.startswith("win:"):
                winner = result[4:]
                send_message(chat_id, f"🏆 Партия окончена! Победитель: <b>{winner}</b> (раундов: {rounds})")
            else:
                send_message(chat_id, "🏁 Игра завершена.")
        except Exception:
            pass
        return

    if text.startswith("/start") or "Монопол" in text or text == "🎲 Играть в Монополию":
        send_message(
            chat_id,
            f"Привет, <b>{name}</b>! 👋\n\n"
            "Это <b>Монополия</b> — 40 полей, бренды CHANEL, Apple, Nokia, KFC, "
            "шанс, казна, тюрьма и джекпот 🎰\n\n"
            "Нажми кнопку ниже, чтобы открыть игру. Брось кубики 🎲",
            reply_markup=webapp_keyboard(),
        )
    elif text.startswith("/play"):
        send_message(chat_id, "Открывай игру 👇", reply_markup=webapp_keyboard())
    elif text.startswith("/terms"):
        send_message(chat_id,
            "Условия покупки монет: это виртуальная валюта только вне игровых партий. "
            "Монеты не дают игровых денег, недвижимости или преимуществ внутри партии. "
            "Баланс единый для Web и Telegram, привязан к аккаунту и не выводится в деньги.")
    elif text.startswith("/paysupport"):
        send_message(chat_id,
            "Поддержка платежей: по вопросам оплаты, Stars и возвратов напишите администратору проекта.")
    elif text.startswith("/help"):
        send_message(chat_id, "Команды: /start — открыть игру, /play — играть, /terms — условия, /paysupport — поддержка оплат. 🎲")
    else:
        send_message(chat_id, "Набери /start, чтобы начать игру 🎲", reply_markup=webapp_keyboard())


def bot_loop():
    if not TOKEN:
        print("[bot] Токен не найден: задай TELEGRAM_BOT_TOKEN или создай token.txt рядом с bot.py.", flush=True)
        print("[bot] Сервер игры всё равно работает — открой http://localhost:8080 в браузере.", flush=True)
        while True:
            threading.Event().wait()
    print("[bot] Бот запущен (long polling).", flush=True)
    offset = 0
    while True:
        try:
            resp = api("getUpdates", {"offset": offset, "timeout": 30,
                                      "allowed_updates": ["message", "pre_checkout_query"]})
            for upd in resp.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message")
                if msg:
                    handle_message(msg)
        except Exception as e:
            print(f"[bot] Ошибка polling: {e}. Повтор через 5 сек…", flush=True)
            threading.Event().wait(5)


class Handler(SimpleHTTPRequestHandler):
    BLOCKED_NAMES = {"token.txt", "profiles.json", "avatars.json", "matches.json", ".env", ".gitignore"}
    BLOCKED_DIRS = {"__pycache__", "avatars_cache", ".git"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    def handle(self):
        try:
            super().handle()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass

    def _is_blocked(self):
        rel = os.path.relpath(self.translate_path(self.path), BASE_DIR)
        parts = rel.split(os.sep)
        if any(p in self.BLOCKED_DIRS for p in parts):
            return True
        name = parts[-1] if parts else ""
        return name in self.BLOCKED_NAMES or name.endswith(".py")

    def send_head(self):
        if self._is_blocked():
            self.send_error(404, "File not found")
            return None
        return super().send_head()

    def list_directory(self, path):
        self.send_error(404, "File not found")
        return None

    def log_message(self, fmt, *args):  # тише в консоли
        sys.stderr.write("[http] %s - %s\n" % (self.address_string(), fmt % args))


def main():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    print(f"[http] Игра доступна: http://localhost:{PORT}/index.html", flush=True)
    print(f"[http] WebApp URL для Telegram: {webapp_url()}", flush=True)
    hook_url = os.environ.get("TELEGRAM_WEBHOOK_URL", "").strip()
    hook_secret = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "").strip()
    if TOKEN and hook_url:
        try:
            api("setWebhook", {"url": hook_url, "secret_token": hook_secret,
                               "allowed_updates": ["message", "pre_checkout_query"]})
            print(f"[bot] Webhook установлен: {hook_url}", flush=True)
        except Exception as e:
            print(f"[bot] Не удалось установить webhook: {e}", flush=True)
        try:
            while True:
                threading.Event().wait(60)
        except KeyboardInterrupt:
            pass
        server.shutdown()
        return
    try:
        bot_loop()
    except KeyboardInterrupt:
        print("\nОстановка…")
        server.shutdown()


if __name__ == "__main__":
    main()
