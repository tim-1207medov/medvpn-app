#!/usr/bin/env python3
"""
Med VPN — Telegram-бот-приёмная.

Зависимостей не требуется: общается с Telegram API напрямую через HTTPS.
Бот собирает заявки на пилот и отправляет их в бэкенд (/api/leads).
Приватность: бот не запрашивает ничего, кроме имени компании, контакта
и примерной численности команды.

Запуск:
    TELEGRAM_BOT_TOKEN=<токен бота> MEDVPN_API=http://127.0.0.1:8000 python3 tgbot.py
Токен создаётся у @BotFather. Никогда не публикуйте его в репозитории.
"""

import json
import os
import time
import urllib.parse
import urllib.request

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
API = os.environ.get("MEDVPN_API", "http://127.0.0.1:8000")
TG = "https://api.telegram.org/bot" + TOKEN

STATE = {}  # chat_id -> {"step": ..., "data": {...}}


def call(method: str, params: dict = None, timeout: int = 30) -> dict:
    url = TG + "/" + method
    data = urllib.parse.urlencode(params or {}).encode()
    req = urllib.request.Request(url, data=data)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def send(chat_id: int, text: str, keyboard: list = None) -> None:
    params = {"chat_id": chat_id, "text": text[:4000]}
    if keyboard:
        params["reply_markup"] = json.dumps({"keyboard": keyboard, "resize_keyboard": True})
    try:
        call("sendMessage", params)
    except Exception as e:
        print("[tgbot] sendMessage error:", e)


MENU = [["🍯 Оставить заявку", "📊 Статус сервиса"], ["💬 Поддержка"]]

WELCOME = (
    "🍯 Med VPN — корпоративный доступ к внутренним системам компании.\n\n"
    "Подключаем сотрудников к 1С, CRM, документообороту и камерам —"
    " из офиса, дома и в командировке.\n\n"
    "Мы не про обход блокировок. Мы про доступ к вашей работе.\n\n"
    "Нажмите «Оставить заявку», и мы подключим пилот бесплатно."
)

QUESTIONS = [
    ("ask_name", "Как называется ваша компания?"),
    ("ask_contact", "Как с вами связаться? (Telegram, телефон или почта)"),
    ("ask_employees", "Сколько сотрудников нужно подключить? (примерно)"),
]


def handle_update(update: dict) -> None:
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return
    chat_id = msg["chat"]["id"]
    text = (msg.get("text") or "").strip()
    state = STATE.get(chat_id, {})

    if text in ("/start", "🍯 Оставить заявку", "/заявка"):
        STATE[chat_id] = {"step": "ask_name", "data": {}}
        send(chat_id, WELCOME, MENU)
        send(chat_id, "Шаг 1 из 3. " + QUESTIONS[0][1])
        return
    if text in ("/status", "📊 Статус сервиса"):
        try:
            with urllib.request.urlopen(API + "/api/status", timeout=10) as r:
                s = json.loads(r.read().decode())
            send(chat_id, "✅ Сервис работает. Компаний: %s, активных устройств: %s." % (s["companies"], s["active_devices"]))
        except Exception:
            send(chat_id, "Не удалось получить статус, попробуйте позже.")
        return
    if text in ("/help", "💬 Поддержка"):
        send(chat_id, "Напишите нам на почту поддержки или просто опишите проблему здесь — ответим в течение рабочего дня. Контакты публикуются на сайте Med VPN.")
        return
    if text == "/cancel":
        STATE.pop(chat_id, None)
        send(chat_id, "Заявка отменена. Начните заново через «Оставить заявку».", MENU)
        return

    step = state.get("step")
    if not step:
        send(chat_id, "Выберите действие в меню 👇", MENU)
        return

    idx = [q[0] for q in QUESTIONS].index(step)
    state["data"][step] = text
    if step == "ask_employees":
        data = state["data"]
        payload = {
            "name": data.get("ask_name", ""),
            "contact": data.get("ask_contact", ""),
            "employees": text,
            "message": "Заявка из Telegram-бота",
            "source": "telegram-bot",
        }
        req = urllib.request.Request(
            API + "/api/leads",
            json.dumps(payload).encode(),
            {"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                json.loads(r.read().decode())
            send(chat_id, "✅ Заявка принята! Мы свяжемся с вами в течение рабочего дня и выдадим пилотный доступ.")
        except Exception:
            send(chat_id, "Не получилось передать заявку. Попробуйте позже или напишите напрямую в поддержку.", MENU)
        STATE.pop(chat_id, None)
        send(chat_id, "Чем ещё помочь?", MENU)
        return

    next_step = QUESTIONS[idx + 1][0]
    state["step"] = next_step
    STATE[chat_id] = state
    send(chat_id, "Шаг %d из 3. %s" % (idx + 2, QUESTIONS[idx + 1][1]))


def main() -> None:
    if not TOKEN:
        raise SystemExit("Задайте TELEGRAM_BOT_TOKEN (получите у @BotFather)")
    print("[tgbot] Запуск. Жду обновлений...")
    offset = 0
    while True:
        try:
            resp = call("getUpdates", {"offset": offset, "timeout": 25}, timeout=30)
            for u in resp.get("result", []):
                offset = u["update_id"] + 1
                handle_update(u)
        except Exception as e:
            print("[tgbot] ошибка цикла:", e)
            time.sleep(5)


if __name__ == "__main__":
    main()
