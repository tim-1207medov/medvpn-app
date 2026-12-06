#!/usr/bin/env python3
"""
Med VPN — бэкенд корпоративного доступа.

FastAPI + SQLite, никаких внешних сервисов.
Модель: тарифы (компании / персональные), пилотные периоды, лимиты устройств,
одноразовые коды приглашения, ПК-устройства с генерацией конфига на сервере,
лиды из Telegram-бота, реферальная программа, публичная статус-страница.

Приватный ключ телефона-клиента всегда генерируется НА УСТРОЙСТВЕ; сервер
знает только публичный ключ. Исключение — ПК-устройства, которые создаёт
администратор в панели: для них сервер генерирует пару и выдаёт конфиг один раз.

Запуск:
    pip install -r requirements.txt
    MEDVPN_ADMIN_KEY=<секрет> uvicorn main:app --host 127.0.0.1 --port 8000

Если переменная не задана, ключ генерируется один раз и сохраняется в admin.key.

Панель администратора: http://<адрес>:8000/admin
Статус-страница:       http://<адрес>:8000/status
"""

import ipaddress
import os
import secrets
import sqlite3
import string
import threading
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel

DB_PATH = os.environ.get("MEDVPN_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "medvpn.db"))
LOCK = threading.Lock()
VERSION = "1.2"

# ------------------------------------------------------------------ ключи ---

def _load_admin_key() -> str:
    env = os.environ.get("MEDVPN_ADMIN_KEY")
    if env:
        return env
    if os.path.exists("admin.key"):
        with open("admin.key", encoding="utf-8") as f:
            k = f.read().strip()
        if k:
            return k
    k = "MEDADMIN-" + "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(24))
    with open("admin.key", "w", encoding="utf-8") as f:
        f.write(k + "\n")
    print("[Med VPN] Создан новый админ-ключ, сохранён в admin.key")
    return k


ADMIN_KEY = _load_admin_key()

# ------------------------------------------------------------------ база ---

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


DEFAULT_PLANS = [
    # name, kind, device_limit, duration_days, price_rub
    ("Пилот", "company", 3, 14, 0),
    ("Офис", "company", 10, 365, None),
    ("Компания", "company", None, 365, None),
    ("Персональный", "personal", 1, 30, None),
]


def _add_column(db: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    cols = [r["name"] for r in db.execute(f"PRAGMA table_info({table})")]
    if column not in cols:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def init_db() -> None:
    with get_db() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'company',
                device_limit INTEGER,
                duration_days INTEGER NOT NULL DEFAULT 365,
                price_rub INTEGER,
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS companies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                wg_public_key  TEXT NOT NULL,
                wg_private_key TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                listen_port INTEGER NOT NULL DEFAULT 51820,
                subnet TEXT NOT NULL,
                allowed_ips TEXT NOT NULL,
                dns TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS employees (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id INTEGER NOT NULL REFERENCES companies(id),
                name TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS invites (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id INTEGER NOT NULL REFERENCES companies(id),
                employee_id INTEGER NOT NULL REFERENCES employees(id),
                code TEXT NOT NULL UNIQUE,
                expires_at TEXT NOT NULL,
                used_by_device INTEGER,
                revoked INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS devices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id INTEGER NOT NULL REFERENCES companies(id),
                employee_id INTEGER NOT NULL REFERENCES employees(id),
                name TEXT NOT NULL,
                public_key TEXT NOT NULL,
                address TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS leads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                contact TEXT NOT NULL,
                employees TEXT,
                message TEXT,
                source TEXT NOT NULL DEFAULT 'site',
                created_at TEXT NOT NULL
            );
            """
        )
        # миграции для уже существующих баз
        _add_column(db, "companies", "plan_id", "INTEGER")
        _add_column(db, "companies", "referral_code", "TEXT")
        _add_column(db, "companies", "referred_by", "INTEGER")
        _add_column(db, "companies", "is_trial", "INTEGER NOT NULL DEFAULT 0")
        _add_column(db, "companies", "expires_at", "TEXT")
        _add_column(db, "devices", "private_key", "TEXT")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_companies_refcode ON companies(referral_code)")
        for name, kind, limit, days, price in DEFAULT_PLANS:
            if not db.execute("SELECT 1 FROM plans WHERE name = ?", (name,)).fetchone():
                db.execute(
                    "INSERT INTO plans (name, kind, device_limit, duration_days, price_rub) VALUES (?,?,?,?,?)",
                    (name, kind, limit, days, price),
                )


init_db()

app = FastAPI(title="Med VPN Corporate", docs_url=None, redoc_url=None)


def require_admin(key: Optional[str]) -> None:
    if not key or key.strip() != ADMIN_KEY:
        raise HTTPException(status_code=401, detail="Неверный админ-ключ")


def code8() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "MED-" + "".join(secrets.choice(alphabet) for _ in range(4)) + "-" + "".join(secrets.choice(alphabet) for _ in range(4))


def ref_code() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "REF-" + "".join(secrets.choice(alphabet) for _ in range(6))


def gen_keypair() -> tuple:
    key = X25519PrivateKey.generate()
    priv = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    import base64
    return base64.b64encode(priv).decode(), base64.b64encode(pub).decode()


def allocate_address(net: ipaddress.IPv4Network, company_id: int, db: sqlite3.Connection) -> str:
    used = set()
    for r in db.execute("SELECT address FROM devices WHERE company_id = ?", (company_id,)):
        used.add(str(ipaddress.ip_address(r["address"].split("/")[0])))
    server_addr = str(list(net.hosts())[0])
    for ip in net.hosts():
        s = str(ip)
        if s != server_addr and s not in used:
            return s
    raise HTTPException(status_code=500, detail="В подсети компании закончились свободные адреса")


def client_conf(private_key: str, address: str, dns: str, server_pub: str, endpoint: str, allowed_ips: str) -> str:
    lines = ["[Interface]", f"PrivateKey = {private_key}", f"Address = {address}/32"]
    if dns:
        lines.append(f"DNS = {dns}")
    lines += ["[Peer]", f"PublicKey = {server_pub}", f"Endpoint = {endpoint}",
              f"AllowedIPs = {allowed_ips}", "PersistentKeepalive = 25", ""]
    return "\n".join(lines)


def validate_wg_key(key: str, label: str) -> str:
    key = key.strip()
    if len(key) != 44 or not key.endswith("="):
        raise HTTPException(status_code=400, detail=f"Некорректный {label} WireGuard (44 символа base64)")
    return key

# ---------------------------------------------------------------- модели ---

class ActivateIn(BaseModel):
    code: str
    device_name: str = ""
    public_key: str


class CompanyIn(BaseModel):
    name: str
    wg_public_key: str
    wg_private_key: str
    endpoint: str
    listen_port: int = 51820
    subnet: str = "10.10.0.0/24"
    allowed_ips: str = ""
    dns: str = ""
    plan_id: int
    referred_by_code: str = ""


class PlanUpdate(BaseModel):
    plan_id: int
    name: Optional[str] = None
    device_limit: Optional[int] = None
    duration_days: Optional[int] = None
    price_rub: Optional[int] = None
    active: Optional[bool] = None


class EmployeeIn(BaseModel):
    company_id: int
    name: str


class InviteIn(BaseModel):
    employee_id: int
    ttl_days: int = 7


class DeviceIdIn(BaseModel):
    device_id: int


class PcDeviceIn(BaseModel):
    company_id: int
    employee_id: Optional[int] = None
    name: str = "Рабочий ПК"


class LeadIn(BaseModel):
    name: str
    contact: str
    employees: str = ""
    message: str = ""
    source: str = "site"


# ------------------------------------------------------------ активация ---

@app.post("/api/activate")
def activate(data: ActivateIn):
    code = data.code.strip().upper()
    device_name = (data.device_name or "").strip()[:64] or "Устройство"
    public_key = validate_wg_key(data.public_key, "публичный ключ")

    with LOCK, get_db() as db:
        row = db.execute(
            """
            SELECT i.id AS invite_id, i.employee_id, i.expires_at AS inv_expires, i.used_by_device,
                   c.id AS company_id, c.name AS company_name,
                   c.wg_public_key, c.endpoint, c.subnet, c.allowed_ips, c.dns,
                   c.expires_at AS company_expires,
                   p.name AS plan_name, p.device_limit
            FROM invites i
            JOIN companies c ON c.id = i.company_id
            LEFT JOIN plans p ON p.id = c.plan_id
            WHERE i.code = ?
            """,
            (code,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=400, detail="Код не найден")
        if row["used_by_device"] is not None:
            raise HTTPException(status_code=400, detail="Код уже использован")
        if row["inv_expires"] < now_iso():
            raise HTTPException(status_code=400, detail="Срок действия кода истёк")
        if row["company_expires"] and row["company_expires"] < now_iso():
            raise HTTPException(status_code=400, detail="Подписка компании истекла. Обратитесь к администратору Med VPN")
        if row["device_limit"] is not None:
            active_cnt = db.execute(
                "SELECT COUNT(*) AS c FROM devices WHERE company_id = ? AND active = 1",
                (row["company_id"],),
            ).fetchone()["c"]
            if active_cnt >= row["device_limit"]:
                raise HTTPException(status_code=400, detail=f"Лимит устройств тарифа «{row['plan_name']}» исчерпан")

        net = ipaddress.ip_network(row["subnet"], strict=False)
        address = allocate_address(net, row["company_id"], db)

        cur = db.execute(
            "INSERT INTO devices (company_id, employee_id, name, public_key, address, created_at) VALUES (?,?,?,?,?,?)",
            (row["company_id"], row["employee_id"], device_name, public_key, address, now_iso()),
        )
        device_id = cur.lastrowid
        db.execute("UPDATE invites SET used_by_device = ? WHERE id = ?", (device_id, row["invite_id"]))

    return {
        "company_name": row["company_name"],
        "server_public_key": row["wg_public_key"],
        "endpoint": row["endpoint"],
        "address": f"{address}/32",
        "dns": row["dns"] or "",
        "allowed_ips": row["allowed_ips"],
        "device_id": device_id,
    }

# ----------------------------------------------------------- лиды и статус ---

_LEAD_HITS = {}
_LEAD_LOCK = threading.Lock()


@app.post("/api/leads")
def create_lead(data: LeadIn):
    ip = None
    try:
        from fastapi import Request  # noqa
    except Exception:
        pass
    with _LEAD_LOCK:
        key = data.contact.strip().lower()[:120] or "anon"
        now = datetime.now(timezone.utc).timestamp()
        dq = _LEAD_HITS.setdefault(key, deque())
        while dq and now - dq[0] > 3600:
            dq.popleft()
        if len(dq) >= 5:
            raise HTTPException(status_code=429, detail="Слишком много заявок. Попробуйте позже")
        dq.append(now)
    name = (data.name or "").strip()[:120] or "Без названия"
    contact = (data.contact or "").strip()[:200]
    if not contact:
        raise HTTPException(status_code=400, detail="Укажите контакт для связи")
    with LOCK, get_db() as db:
        db.execute(
            "INSERT INTO leads (name, contact, employees, message, source, created_at) VALUES (?,?,?,?,?,?)",
            (name, contact, (data.employees or "").strip()[:40], (data.message or "").strip()[:2000],
             (data.source or "site")[:32], now_iso()),
        )
    return {"ok": True, "message": "Заявка принята. Мы свяжемся с вами в течение рабочего дня."}


@app.get("/api/status")
def api_status():
    with get_db() as db:
        companies = db.execute("SELECT COUNT(*) AS c FROM companies").fetchone()["c"]
        devices = db.execute("SELECT COUNT(*) AS c FROM devices WHERE active = 1").fetchone()["c"]
        invites = db.execute("SELECT COUNT(*) AS c FROM invites WHERE revoked = 0 AND used_by_device IS NULL").fetchone()["c"]
    return {
        "service": "Med VPN",
        "version": VERSION,
        "status": "ok",
        "time_utc": now_iso(),
        "companies": companies,
        "active_devices": devices,
        "active_invites": invites,
    }


STATUS_HTML = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Med VPN — статус сервиса</title>
<style>
 body { font-family: system-ui, sans-serif; background:#241608; color:#FFE9BF; max-width:640px; margin:48px auto; padding:0 20px; }
 h1 { color:#F7B32B; }
 .ok { color:#7CE38B; font-weight:700; }
 table { width:100%; border-collapse:collapse; margin-top:16px; }
 td { border:1px solid #5A3D16; padding:8px 12px; }
 .muted { color:#B08D5A; font-size:13px; }
</style></head><body>
<h1>🍯 Статус Med VPN</h1>
<p class="ok">● Сервис работает</p>
<table>
 <tr><td>Версия</td><td>{version}</td></tr>
 <tr><td>Компаний подключено</td><td>{companies}</td></tr>
 <tr><td>Активных устройств</td><td>{devices}</td></tr>
 <tr><td>Активных кодов</td><td>{invites}</td></tr>
 <tr><td>Время (UTC)</td><td>{time}</td></tr>
</table>
<p class="muted">Публичная страница статуса. Числа показывают масштаб сервиса и не содержат данных компаний.</p>
</body></html>
"""


@app.get("/status", response_class=HTMLResponse)
def status_page():
    s = api_status()
    html = STATUS_HTML
    html = html.replace("{version}", s["version"])
    html = html.replace("{companies}", str(s["companies"]))
    html = html.replace("{devices}", str(s["active_devices"]))
    html = html.replace("{invites}", str(s["active_invites"]))
    html = html.replace("{time}", s["time_utc"])
    return HTMLResponse(html)

# --------------------------------------------------------------- админка ---

@app.post("/api/admin/plans")
def admin_update_plan(data: PlanUpdate, x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with LOCK, get_db() as db:
        row = db.execute("SELECT * FROM plans WHERE id = ?", (data.plan_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Тариф не найден")
        name = data.name if data.name is not None else row["name"]
        limit = data.device_limit if data.device_limit is not None else row["device_limit"]
        days = data.duration_days if data.duration_days is not None else row["duration_days"]
        price = data.price_rub if data.price_rub is not None else row["price_rub"]
        active = int(data.active) if data.active is not None else row["active"]
        db.execute(
            "UPDATE plans SET name = ?, device_limit = ?, duration_days = ?, price_rub = ?, active = ? WHERE id = ?",
            (name, limit, days, price, active, data.plan_id),
        )
    return {"ok": True}


@app.get("/api/admin/plans")
def admin_list_plans(x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with get_db() as db:
        rows = db.execute("SELECT * FROM plans ORDER BY id").fetchall()
    return {"plans": [dict(r) for r in rows]}


@app.post("/api/admin/companies")
def admin_create_company(data: CompanyIn, x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    name = data.name.strip()[:80]
    if not name:
        raise HTTPException(status_code=400, detail="Укажи название компании")
    pub = validate_wg_key(data.wg_public_key, "публичный ключ")
    priv = validate_wg_key(data.wg_private_key, "приватный ключ")
    if not data.endpoint.strip() or ":" not in data.endpoint:
        raise HTTPException(status_code=400, detail="Endpoint должен быть вида vpn.company.ru:51820")
    try:
        subnet = ipaddress.ip_network(data.subnet.strip(), strict=False)
    except ValueError:
        raise HTTPException(status_code=400, detail="Некорректная подсеть, пример: 10.10.0.0/24")
    allowed = data.allowed_ips.strip() or str(subnet)
    for part in allowed.split(","):
        try:
            ipaddress.ip_network(part.strip(), strict=False)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Некорректная подсеть в AllowedIPs: {part.strip()}")

    with LOCK, get_db() as db:
        plan = db.execute("SELECT * FROM plans WHERE id = ?", (data.plan_id,)).fetchone()
        if plan is None or not plan["active"]:
            raise HTTPException(status_code=400, detail="Тариф не найден")
        referred_by = None
        if data.referred_by_code.strip():
            ref = db.execute("SELECT id FROM companies WHERE referral_code = ?", (data.referred_by_code.strip().upper(),)).fetchone()
            if ref:
                referred_by = ref["id"]
        code = ref_code()
        while db.execute("SELECT 1 FROM companies WHERE referral_code = ?", (code,)).fetchone():
            code = ref_code()
        expires = None
        is_trial = 0
        if plan["name"] == "Пилот":
            is_trial = 1
            expires = (datetime.now(timezone.utc) + timedelta(days=plan["duration_days"])).isoformat(timespec="seconds")
        cur = db.execute(
            """INSERT INTO companies
               (name, wg_public_key, wg_private_key, endpoint, listen_port, subnet, allowed_ips, dns,
                created_at, plan_id, referral_code, referred_by, is_trial, expires_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (name, pub, priv, data.endpoint.strip(), data.listen_port, str(subnet), allowed, data.dns.strip(),
             now_iso(), data.plan_id, code, referred_by, is_trial, expires),
        )
        cid = cur.lastrowid
    return {"ok": True, "company_id": cid, "referral_code": code, "expires_at": expires}


@app.get("/api/admin/companies")
def admin_list_companies(x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with get_db() as db:
        rows = db.execute(
            """
            SELECT c.id, c.name, c.endpoint, c.subnet, c.allowed_ips, c.dns, c.created_at,
                   c.plan_id, c.referral_code, c.referred_by, c.is_trial, c.expires_at,
                   p.name AS plan_name, p.device_limit,
                   (SELECT COUNT(*) FROM devices d WHERE d.company_id = c.id AND d.active = 1) AS active_devices
            FROM companies c LEFT JOIN plans p ON p.id = c.plan_id
            ORDER BY c.id
            """
        ).fetchall()
    return {"companies": [dict(r) for r in rows]}


@app.post("/api/admin/employees")
def admin_create_employee(data: EmployeeIn, x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    name = data.name.strip()[:80]
    if not name:
        raise HTTPException(status_code=400, detail="Укажи имя сотрудника")
    with LOCK, get_db() as db:
        if not db.execute("SELECT 1 FROM companies WHERE id = ?", (data.company_id,)).fetchone():
            raise HTTPException(status_code=400, detail="Компания не найдена")
        cur = db.execute("INSERT INTO employees (company_id, name, created_at) VALUES (?,?,?)", (data.company_id, name, now_iso()))
        eid = cur.lastrowid
    return {"ok": True, "employee_id": eid}


@app.get("/api/admin/employees")
def admin_list_employees(x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with get_db() as db:
        rows = db.execute("SELECT e.id, e.company_id, e.name, e.active, e.created_at FROM employees e ORDER BY e.id").fetchall()
    return {"employees": [dict(r) for r in rows]}


@app.post("/api/admin/invites")
def admin_create_invite(data: InviteIn, x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    ttl = max(1, min(int(data.ttl_days), 90))
    with LOCK, get_db() as db:
        if not db.execute("SELECT 1 FROM employees WHERE id = ?", (data.employee_id,)).fetchone():
            raise HTTPException(status_code=400, detail="Сотрудник не найден")
        code = code8()
        db.execute(
            "INSERT INTO invites (company_id, employee_id, code, expires_at, created_at) VALUES (?,?,?,?,?)",
            (_company_of(db, data.employee_id), data.employee_id, code,
             (datetime.now(timezone.utc) + timedelta(days=ttl)).isoformat(timespec="seconds"), now_iso()),
        )
    return {"ok": True, "code": code, "ttl_days": ttl}


def _company_of(db: sqlite3.Connection, employee_id: int) -> int:
    row = db.execute("SELECT company_id FROM employees WHERE id = ?", (employee_id,)).fetchone()
    return int(row["company_id"])


@app.get("/api/admin/invites")
def admin_list_invites(x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with get_db() as db:
        rows = db.execute(
            """
            SELECT i.id, i.code, i.expires_at, i.used_by_device, i.revoked, i.created_at,
                   e.name AS employee_name, c.name AS company_name
            FROM invites i
            JOIN employees e ON e.id = i.employee_id
            JOIN companies c ON c.id = i.company_id
            ORDER BY i.id DESC
            """
        ).fetchall()
    return {"invites": [dict(r) for r in rows]}


@app.get("/api/admin/devices")
def admin_list_devices(x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with get_db() as db:
        rows = db.execute(
            """
            SELECT d.id, d.company_id, d.employee_id, d.name, d.address, d.active, d.created_at,
                   d.private_key IS NOT NULL AS has_pc_conf,
                   e.name AS employee_name, c.name AS company_name
            FROM devices d
            JOIN employees e ON e.id = d.employee_id
            JOIN companies c ON c.id = d.company_id
            ORDER BY d.id DESC
            """
        ).fetchall()
    return {"devices": [dict(r) for r in rows]}


@app.post("/api/admin/devices/revoke")
def admin_revoke_device(data: DeviceIdIn, x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with LOCK, get_db() as db:
        if not db.execute("SELECT 1 FROM devices WHERE id = ?", (data.device_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Устройство не найдено")
        db.execute("UPDATE devices SET active = 0 WHERE id = ?", (data.device_id,))
    return {"ok": True}


@app.post("/api/admin/devices/create")
def admin_create_pc_device(data: PcDeviceIn, x_admin_key: Optional[str] = Header(default=None)):
    """Устройство, созданное админом (ПК): ключ генерирует сервер, конфиг выдаётся один раз."""
    require_admin(x_admin_key)
    with LOCK, get_db() as db:
        c = db.execute("SELECT * FROM companies WHERE id = ?", (data.company_id,)).fetchone()
        if c is None:
            raise HTTPException(status_code=400, detail="Компания не найдена")
        if c["expires_at"] and c["expires_at"] < now_iso():
            raise HTTPException(status_code=400, detail="Подписка компании истекла")
        plan = db.execute("SELECT * FROM plans WHERE id = ?", (c["plan_id"],)).fetchone()
        if plan and plan["device_limit"] is not None:
            cnt = db.execute("SELECT COUNT(*) AS c FROM devices WHERE company_id = ? AND active = 1", (data.company_id,)).fetchone()["c"]
            if cnt >= plan["device_limit"]:
                raise HTTPException(status_code=400, detail=f"Лимит устройств тарифа «{plan['name']}» исчерпан")
        eid = data.employee_id
        if eid is None:
            cur = db.execute("INSERT INTO employees (company_id, name, created_at) VALUES (?,?,?)",
                             (data.company_id, "Админ", now_iso()))
            eid = cur.lastrowid
        net = ipaddress.ip_network(c["subnet"], strict=False)
        address = allocate_address(net, data.company_id, db)
        priv, pub = gen_keypair()
        cur = db.execute(
            "INSERT INTO devices (company_id, employee_id, name, public_key, address, private_key, created_at) VALUES (?,?,?,?,?,?,?)",
            (data.company_id, eid, data.name.strip()[:64] or "Рабочий ПК", pub, address, priv, now_iso()),
        )
        device_id = cur.lastrowid
        conf = client_conf(priv, address, c["dns"], c["wg_public_key"], c["endpoint"], c["allowed_ips"])
    return {"ok": True, "device_id": device_id, "conf": conf,
            "note": "Конфиг показывается один раз. Храните его в защищённом месте."}


@app.get("/api/admin/devices/{device_id}/conf")
def admin_device_conf(device_id: int, x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with get_db() as db:
        d = db.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
        if d is None:
            raise HTTPException(status_code=404, detail="Устройство не найдено")
        if not d["private_key"]:
            raise HTTPException(status_code=404, detail="Приватный ключ этого устройства на телефоне сотрудника; конфиг нельзя пересобрать")
        c = db.execute("SELECT * FROM companies WHERE id = ?", (d["company_id"],)).fetchone()
        conf = client_conf(d["private_key"], d["address"], c["dns"], c["wg_public_key"], c["endpoint"], c["allowed_ips"])
    return PlainTextResponse(conf, media_type="text/plain",
                             headers={"Content-Disposition": f"attachment; filename=medvpn-pc-{device_id}.conf"})


@app.get("/api/admin/wgconf/{company_id}")
def admin_wgconf(company_id: int, x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with get_db() as db:
        c = db.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
        if c is None:
            raise HTTPException(status_code=404, detail="Компания не найдена")
        devices = db.execute(
            "SELECT public_key, address FROM devices WHERE company_id = ? AND active = 1 ORDER BY id",
            (company_id,),
        ).fetchall()
    net = ipaddress.ip_network(c["subnet"], strict=False)
    lines = [
        "# wg0.conf — сгенерировано Med VPN. Не публикуй этот файл: в нём приватный ключ сервера.",
        "",
        "[Interface]",
        f"PrivateKey = {c['wg_private_key']}",
        f"Address = {list(net.hosts())[0]}/{net.prefixlen}",
        f"ListenPort = {int(c['listen_port'])}",
        "",
    ]
    for d in devices:
        lines += ["[Peer]", f"PublicKey = {d['public_key']}", f"AllowedIPs = {d['address']}/32", ""]
    return PlainTextResponse("\n".join(lines), media_type="text/plain",
                             headers={"Content-Disposition": f"attachment; filename=wg0-{int(c['id'])}.conf"})


@app.get("/api/admin/leads")
def admin_list_leads(x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with get_db() as db:
        rows = db.execute("SELECT * FROM leads ORDER BY id DESC LIMIT 200").fetchall()
    return {"leads": [dict(r) for r in rows]}


@app.get("/api/admin/referrals")
def admin_referrals(x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with get_db() as db:
        rows = db.execute(
            """
            SELECT ref.referral_code, ref.name,
                   COUNT(c.id) AS companies_referred
            FROM companies ref
            LEFT JOIN companies c ON c.referred_by = ref.id
            GROUP BY ref.id
            HAVING COUNT(c.id) > 0
            ORDER BY companies_referred DESC
            """
        ).fetchall()
    return {"referrals": [dict(r) for r in rows]}

# ---------------------------------------------------------------- панель ---

ADMIN_HTML = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Med VPN — админ</title>
<style>
:root { --bg:#241608; --card:#34210C; --stroke:#5A3D16; --text:#FFE9BF; --muted:#B08D5A; --honey:#F7B32B; --ok:#7CE38B; }
body { font-family: system-ui, sans-serif; background:var(--bg); color:var(--text); margin:0; padding:24px; max-width:900px; margin-inline:auto; }
h1 { color:var(--honey); } h3 { color:var(--honey); margin-top:24px; }
input, select, button, textarea { background:var(--card); color:var(--text); border:1px solid var(--stroke); border-radius:10px; padding:10px; margin:4px 0; width:100%; box-sizing:border-box; }
button { cursor:pointer; background:var(--honey); color:#2B1B06; font-weight:700; }
button.mini { background:var(--card); color:var(--text); font-weight:400; padding:6px 10px; }
table { width:100%; border-collapse:collapse; margin-top:8px; }
td, th { border:1px solid var(--stroke); padding:6px; font-size:13px; text-align:left; }
.card { background:var(--card); border:1px solid var(--stroke); border-radius:16px; padding:16px; margin:16px 0; }
.code { font-size:20px; letter-spacing:2px; color:var(--ok); font-weight:700; }
.muted { color:var(--muted); font-size:12px; }
pre.conf { background:#1b1006; border:1px solid var(--stroke); border-radius:10px; padding:12px; white-space:pre-wrap; font-size:12px; }
</style></head><body>
<h1>🍯 Med VPN — панель администратора</h1>
<p class="muted"><a href="/status" style="color:var(--honey)">Публичная статус-страница</a></p>

<div class="card">
  <label class="muted">Админ-ключ</label>
  <input id="akey" placeholder="MEDADMIN-...">
  <button class="mini" onclick="pingKey()">Проверить ключ</button>
  <div id="msg" class="muted"></div>
</div>

<div class="card"><h3>Компании</h3>
<label class="muted">Название</label><input id="c_name">
<label class="muted">Публичный ключ WireGuard-сервера (wg pubkey)</label><input id="c_pub">
<label class="muted">Приватный ключ WireGuard-сервера (wg genkey)</label><input id="c_priv">
<label class="muted">Endpoint (домен:порт WireGuard)</label><input id="c_ep" placeholder="vpn.company.ru:51820">
<label class="muted">Порт</label><input id="c_port" value="51820">
<label class="muted">Подсеть компании</label><input id="c_sub" value="10.10.0.0/24">
<label class="muted">AllowedIPs для сотрудников (через запятую, только внутренние ресурсы!)</label><input id="c_aid" value="">
<label class="muted">DNS (необязательно)</label><input id="c_dns">
<label class="muted">Тариф</label><select id="c_plan"></select>
<label class="muted">Реф-код пригласившего (необязательно)</label><input id="c_ref">
<button onclick="addCompany()">Добавить компанию</button>
<div id="companies"></div>
</div>

<div class="card"><h3>Сотрудники</h3>
<label class="muted">Компания</label><select id="e_company"></select>
<label class="muted">Имя сотрудника</label><input id="e_name">
<button onclick="addEmployee()">Добавить сотрудника</button>
<div id="employees"></div>
</div>

<div class="card"><h3>Коды приглашения</h3>
<label class="muted">Сотрудник</label><select id="i_employee"></select>
<label class="muted">Срок действия (дней)</label><input id="i_ttl" value="7" type="number">
<button onclick="makeInvite()">Выдать код</button>
<div id="inviteOut" class="code"></div>
<div id="invites"></div>
</div>

<div class="card"><h3>Устройства</h3>
<label class="muted">Компания для ПК-устройства</label><select id="pc_company"></select>
<label class="muted">Название устройства</label><input id="pc_name" placeholder="Бухгалтерия-ПК-1">
<button class="mini" onclick="makePc()">＋ Создать ПК-устройство (конфиг .conf)</button>
<div id="pcOut"></div>
<button onclick="loadDevices()">Обновить список</button>
<div id="devices"></div>
</div>

<div class="card"><h3>Лиды (заявки с сайта и бота)</h3>
<button onclick="loadLeads()">Обновить</button>
<div id="leads"></div>
</div>

<div class="card"><h3>Рефералы</h3>
<button onclick="loadReferrals()">Обновить</button>
<div id="referrals"></div>
</div>

<div class="card"><h3>Тарифы</h3>
<div id="plans"></div>
</div>

<div class="card"><h3>Конфиг WireGuard-сервера (wg0.conf)</h3>
<label class="muted">Компания</label><select id="w_company"></select>
<button onclick="downloadConf()">Скачать wg0.conf</button>
<p class="muted">Положи файл на WireGuard-сервер компании в /etc/wireguard/wg0.conf и запусти: sudo wg-quick up wg0</p>
</div>

<script>
function key() { return document.getElementById('akey').value.trim(); }
async function api(path, opts = {}) {
  opts.headers = Object.assign({'X-Admin-Key': key()}, opts.headers || {});
  if (opts.body && typeof opts.body === 'object') {
    opts.body = JSON.stringify(opts.body);
    opts.headers['Content-Type'] = 'application/json';
  }
  const r = await fetch(path, opts);
  if (r.status === 401) { throw new Error('Неверный админ-ключ'); }
  if (!r.ok) { const t = await r.text(); throw new Error(t.slice(0, 300)); }
  return r.json();
}
function esc(s) { const d = document.createElement('div'); d.textContent = String(s ?? ''); return d.innerHTML; }
function say(m) { document.getElementById('msg').textContent = m; }
async function pingKey() { try { await api('/api/admin/companies'); say('Ключ верный ✓'); refreshAll(); } catch (e) { say(e.message); } }
function v(id) { return document.getElementById(id).value.trim(); }

async function addCompany() {
  try {
    const r = await api('/api/admin/companies', {method:'POST', body:{
      name:v('c_name'), wg_public_key:v('c_pub'), wg_private_key:v('c_priv'),
      endpoint:v('c_ep'), listen_port:parseInt(v('c_port')||'51820'),
      subnet:v('c_sub'), allowed_ips:v('c_aid'), dns:v('c_dns'),
      plan_id:parseInt(v('c_plan')||'0'), referred_by_code:v('c_ref')}});
    say('Компания добавлена ✓ Реф-код: ' + r.referral_code + (r.expires_at ? ' · пилот до ' + r.expires_at : ''));
    refreshAll();
  } catch (e) { say(e.message); }
}
async function addEmployee() {
  try {
    await api('/api/admin/employees', {method:'POST', body:{company_id:parseInt(v('e_company')||'0'), name:v('e_name')}});
    say('Сотрудник добавлен ✓'); refreshAll();
  } catch (e) { say(e.message); }
}
async function makeInvite() {
  try {
    const r = await api('/api/admin/invites', {method:'POST', body:{employee_id:parseInt(v('i_employee')||'0'), ttl_days:parseInt(v('i_ttl')||'7')}});
    document.getElementById('inviteOut').textContent = 'Код для сотрудника: ' + r.code;
    refreshAll();
  } catch (e) { say(e.message); }
}
async function makePc() {
  try {
    const r = await api('/api/admin/devices/create', {method:'POST', body:{company_id:parseInt(v('pc_company')||'0'), name:v('pc_name')||'Рабочий ПК'}});
    const box = document.getElementById('pcOut');
    box.innerHTML = '<p class="muted">Конфиг для ПК (показывается один раз, сохраните сразу):</p><pre class="conf" id="pcconf"></pre>' +
      '<button class="mini" onclick="copyConf()">Скопировать конфиг</button>';
    document.getElementById('pcconf').textContent = r.conf;
    refreshAll();
  } catch (e) { say(e.message); }
}
function copyConf() {
  const t = document.getElementById('pcconf').textContent;
  navigator.clipboard.writeText(t).then(() => say('Конфиг скопирован ✓'));
}
function downloadDeviceConf(id) {
  const r = new XMLHttpRequest();
  r.open('GET', '/api/admin/devices/' + id + '/conf');
  r.setRequestHeader('X-Admin-Key', key());
  r.onload = function () { if (r.status !== 200) { say('Ошибка: ' + r.responseText.slice(0,200)); return; }
    const blob = new Blob([r.responseText], {type:'text/plain'});
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = 'medvpn-pc-' + id + '.conf'; a.click(); };
  r.send();
}
async function revokeDevice(id) {
  try { await api('/api/admin/devices/revoke', {method:'POST', body:{device_id:id}}); loadDevices(); }
  catch (e) { say(e.message); }
}
async function loadDevices() {
  try {
    const r = await api('/api/admin/devices');
    let h = '<table><tr><th>Устройство</th><th>Сотрудник</th><th>Компания</th><th>IP</th><th>Статус</th><th>Конфиг</th><th></th></tr>';
    for (const d of r.devices) {
      h += '<tr><td>' + esc(d.name) + '</td><td>' + esc(d.employee_name) + '</td><td>' + esc(d.company_name) + '</td><td>' + esc(d.address) + '</td><td>' + (d.active ? 'активно' : 'отключено') + '</td><td>' +
        (d.has_pc_conf ? '<button class="mini" onclick="downloadDeviceConf(' + d.id + ')">.conf</button>' : '—') + '</td><td>' +
        (d.active ? '<button class="mini" onclick="revokeDevice(' + d.id + ')">Отозвать</button>' : '') + '</td></tr>';
    }
    document.getElementById('devices').innerHTML = h + '</table>';
  } catch (e) { say(e.message); }
}
async function loadLeads() {
  try {
    const r = await api('/api/admin/leads');
    let h = '<table><tr><th>Когда</th><th>Источник</th><th>Название</th><th>Контакт</th><th>Размер</th><th>Сообщение</th></tr>';
    for (const l of r.leads) h += '<tr><td>' + esc(l.created_at) + '</td><td>' + esc(l.source) + '</td><td>' + esc(l.name) + '</td><td>' + esc(l.contact) + '</td><td>' + esc(l.employees) + '</td><td>' + esc(l.message) + '</td></tr>';
    document.getElementById('leads').innerHTML = h + '</table>';
  } catch (e) { say(e.message); }
}
async function loadReferrals() {
  try {
    const r = await api('/api/admin/referrals');
    let h = '<table><tr><th>Реф-код</th><th>Компания</th><th>Привлечено компаний</th></tr>';
    for (const x of r.referrals) h += '<tr><td>' + esc(x.referral_code) + '</td><td>' + esc(x.name) + '</td><td>' + esc(x.companies_referred) + '</td></tr>';
    document.getElementById('referrals').innerHTML = h + '</table>';
  } catch (e) { say(e.message); }
}
async function refreshAll() {
  try {
    const ps = await api('/api/admin/plans');
    let h = '<table><tr><th>Тариф</th><th>Тип</th><th>Лимит устройств</th><th>Срок (дн.)</th><th>Цена ₽</th></tr>';
    let sel = '';
    for (const p of ps.plans) {
      h += '<tr><td>' + esc(p.name) + '</td><td>' + (p.kind === 'company' ? 'компании' : 'частные лица') + '</td><td>' + (p.device_limit ?? 'без лимита') + '</td><td>' + p.duration_days + '</td><td>' + (p.price_rub ?? 'уточняется') + '</td></tr>';
      sel += '<option value="' + p.id + '">' + esc(p.name) + '</option>';
    }
    document.getElementById('plans').innerHTML = h + '</table>';
    document.getElementById('c_plan').innerHTML = sel;

    const cs = await api('/api/admin/companies');
    let hc = '<table><tr><th>Компания</th><th>Тариф</th><th>Устройств</th><th>Endpoint</th><th>Реф-код</th><th>До</th></tr>';
    for (const c of cs.companies) hc += '<tr><td>' + esc(c.name) + '</td><td>' + esc(c.plan_name || '—') + '</td><td>' + c.active_devices + (c.device_limit ? '/' + c.device_limit : '') + '</td><td>' + esc(c.endpoint) + '</td><td>' + esc(c.referral_code || '') + '</td><td>' + esc(c.expires_at || '') + '</td></tr>';
    document.getElementById('companies').innerHTML = hc + '</table>';
    let selC = '';
    for (const c of cs.companies) selC += '<option value="' + c.id + '">' + esc(c.name) + '</option>';
    document.getElementById('e_company').innerHTML = selC;
    document.getElementById('pc_company').innerHTML = selC;
    document.getElementById('w_company').innerHTML = selC;

    const es = await api('/api/admin/employees');
    let selE = '';
    for (const e of es.employees) if (e.active) selE += '<option value="' + e.id + '">' + esc(e.name) + ' (компания ' + esc(e.company_id) + ')</option>';
    document.getElementById('i_employee').innerHTML = selE;
    let hE = '<table><tr><th>Сотрудник</th><th>Компания</th><th>Статус</th></tr>';
    for (const e of es.employees) hE += '<tr><td>' + esc(e.name) + '</td><td>' + esc(e.company_id) + '</td><td>' + (e.active ? 'активен' : 'отключен') + '</td></tr>';
    document.getElementById('employees').innerHTML = hE + '</table>';

    const inv = await api('/api/admin/invites');
    let hI = '<table><tr><th>Код</th><th>Сотрудник</th><th>Действует до</th><th>Статус</th></tr>';
    for (const i of inv.invites.slice(0, 20)) {
      let st = i.revoked ? 'отозван' : (i.used_by_device ? 'использован' : (i.expires_at < new Date().toISOString().slice(0,19) ? 'истёк' : 'активен'));
      hI += '<tr><td>' + esc(i.code) + '</td><td>' + esc(i.employee_name) + '</td><td>' + esc(i.expires_at) + '</td><td>' + st + '</td></tr>';
    }
    document.getElementById('invites').innerHTML = hI + '</table>';
    loadDevices(); loadLeads(); loadReferrals();
  } catch (e) { say(e.message); }
}
function downloadConf() {
  const id = v('w_company'); if (!id) return;
  const r = new XMLHttpRequest();
  r.open('GET', '/api/admin/wgconf/' + id);
  r.setRequestHeader('X-Admin-Key', key());
  r.onload = function () { if (r.status !== 200) { say('Ошибка: ' + r.responseText.slice(0,200)); return; }
    const blob = new Blob([r.responseText], {type:'text/plain'});
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = 'wg0.conf'; a.click(); };
  r.send();
}
</script>
</body></html>
"""


@app.get("/admin", response_class=HTMLResponse)
def admin_page():
    return HTMLResponse(ADMIN_HTML)
