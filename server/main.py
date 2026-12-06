#!/usr/bin/env python3
"""
Med VPN — бэкенд корпоративного доступа.

FastAPI + SQLite, никаких внешних сервисов.
Хранит: компании, их WireGuard-серверы, сотрудников, устройства и одноразовые
коды приглашения. По коду устройство получает параметры канала WireGuard,
при этом приватный ключ устройства генерируется НА ТЕЛЕФОНЕ и никогда
не покидает его — сервер знает только публичный ключ.

Запуск:
    pip install -r requirements.txt
    MEDVPN_ADMIN_KEY=<секрет> uvicorn main:app --host 0.0.0.0 --port 8000

Если переменная не задана, ключ генерируется один раз и сохраняется в admin.key.

Панель администратора: http://<адрес>:8000/admin
"""

import ipaddress
import os
import secrets
import sqlite3
import string
import threading
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel

DB_PATH = os.environ.get("MEDVPN_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "medvpn.db"))
LOCK = threading.Lock()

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


def init_db() -> None:
    with get_db() as db:
        db.executescript(
            """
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
            """
        )


init_db()

app = FastAPI(title="Med VPN Corporate", docs_url=None, redoc_url=None)


def require_admin(key: Optional[str]) -> None:
    if not key or key.strip() != ADMIN_KEY:
        raise HTTPException(status_code=401, detail="Неверный админ-ключ")


def code8() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "MED-" + "".join(secrets.choice(alphabet) for _ in range(4)) + "-" + "".join(secrets.choice(alphabet) for _ in range(4))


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


class EmployeeIn(BaseModel):
    company_id: int
    name: str


class InviteIn(BaseModel):
    employee_id: int
    ttl_days: int = 7


class DeviceIdIn(BaseModel):
    device_id: int


# ------------------------------------------------------------ активация ---

@app.post("/api/activate")
def activate(data: ActivateIn):
    code = data.code.strip().upper()
    device_name = (data.device_name or "").strip()[:64] or "Устройство"
    public_key = data.public_key.strip()
    if len(public_key) != 44 or not public_key.endswith("="):
        raise HTTPException(status_code=400, detail="public_key должен быть base64-ключом WireGuard (44 символа)")

    with LOCK, get_db() as db:
        row = db.execute(
            """
            SELECT i.id AS invite_id, i.employee_id, i.expires_at, i.used_by_device,
                   c.id AS company_id, c.name AS company_name,
                   c.wg_public_key, c.endpoint, c.subnet, c.allowed_ips, c.dns
            FROM invites i
            JOIN companies c ON c.id = i.company_id
            WHERE i.code = ?
            """,
            (code,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=400, detail="Код не найден")
        if row["used_by_device"] is not None:
            raise HTTPException(status_code=400, detail="Код уже использован")
        if row["expires_at"] < now_iso():
            raise HTTPException(status_code=400, detail="Срок действия кода истёк")

        net = ipaddress.ip_network(row["subnet"], strict=False)
        used = set()
        for r in db.execute("SELECT address FROM devices WHERE company_id = ?", (row["company_id"],)):
            used.add(str(ipaddress.ip_address(r["address"].split("/")[0])))
        address = None
        server_addr = str(list(net.hosts())[0])  # первый хост — адрес сервера, его не занимаем
        for ip in net.hosts():
            s = str(ip)
            if s != server_addr and s not in used:
                address = s
                break
        if address is None:
            raise HTTPException(status_code=500, detail="В подсети компании закончились свободные адреса")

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


# --------------------------------------------------------------- админка ---

@app.post("/api/admin/companies")
def admin_create_company(data: CompanyIn, x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    name = data.name.strip()[:80]
    if not name:
        raise HTTPException(status_code=400, detail="Укажи название компании")
    for k, label in ((data.wg_public_key, "публичный ключ"), (data.wg_private_key, "приватный ключ")):
        if len(k.strip()) != 44 or not k.strip().endswith("="):
            raise HTTPException(status_code=400, detail=f"Некорректный {label} WireGuard")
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
        cur = db.execute(
            "INSERT INTO companies (name, wg_public_key, wg_private_key, endpoint, listen_port, subnet, allowed_ips, dns, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (name, data.wg_public_key.strip(), data.wg_private_key.strip(), data.endpoint.strip(), data.listen_port, str(subnet), allowed, data.dns.strip(), now_iso()),
        )
        cid = cur.lastrowid
    return {"ok": True, "company_id": cid}


@app.get("/api/admin/companies")
def admin_list_companies(x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with get_db() as db:
        rows = db.execute("SELECT id, name, endpoint, subnet, allowed_ips, dns, created_at FROM companies ORDER BY id").fetchall()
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
        rows = db.execute(
            "SELECT e.id, e.company_id, e.name, e.active, e.created_at FROM employees e ORDER BY e.id"
        ).fetchall()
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


# ---------------------------------------------------------------- панель ---

ADMIN_HTML = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Med VPN — админ</title>
<style>
:root { --bg:#241608; --card:#34210C; --stroke:#5A3D16; --text:#FFE9BF; --muted:#B08D5A; --honey:#F7B32B; --ok:#7CE38B; }
body { font-family: sans-serif; background:var(--bg); color:var(--text); margin:0; padding:24px; max-width:860px; margin-inline:auto; }
h1 { color:var(--honey); } h3 { color:var(--honey); margin-top:24px; }
input, select, button, textarea { background:var(--card); color:var(--text); border:1px solid var(--stroke); border-radius:10px; padding:10px; margin:4px 0; width:100%; box-sizing:border-box; }
button { cursor:pointer; background:var(--honey); color:#2B1B06; font-weight:700; }
button.mini { background:var(--card); color:var(--text); font-weight:400; padding:6px 10px; }
table { width:100%; border-collapse:collapse; margin-top:8px; }
td, th { border:1px solid var(--stroke); padding:6px; font-size:13px; text-align:left; }
.card { background:var(--card); border:1px solid var(--stroke); border-radius:16px; padding:16px; margin:16px 0; }
.code { font-size:20px; letter-spacing:2px; color:var(--ok); font-weight:700; }
.muted { color:var(--muted); font-size:12px; }
</style></head><body>
<h1>🍯 Med VPN — панель администратора</h1>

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
<button onclick="loadDevices()">Обновить список</button>
<div id="devices"></div>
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

async function addCompany() {
  try {
    await api('/api/admin/companies', {method:'POST', body:{
      name:v('c_name'), wg_public_key:v('c_pub'), wg_private_key:v('c_priv'),
      endpoint:v('c_ep'), listen_port:parseInt(v('c_port')||'51820'),
      subnet:v('c_sub'), allowed_ips:v('c_aid'), dns:v('c_dns')}});
    say('Компания добавлена ✓');
    refreshAll();
  } catch (e) { say(e.message); }
}
function v(id) { return document.getElementById(id).value.trim(); }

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
async function revokeDevice(id) {
  try { await api('/api/admin/devices/revoke', {method:'POST', body:{device_id:id}}); loadDevices(); }
  catch (e) { say(e.message); }
}
async function loadDevices() {
  try {
    const r = await api('/api/admin/devices');
    let h = '<table><tr><th>Устройство</th><th>Сотрудник</th><th>Компания</th><th>IP</th><th>Статус</th><th></th></tr>';
    for (const d of r.devices) {
      h += '<tr><td>' + esc(d.name) + '</td><td>' + esc(d.employee_name) + '</td><td>' + esc(d.company_name) + '</td><td>' + esc(d.address) + '</td><td>' + (d.active ? 'активно' : 'отключено') + '</td><td>' + (d.active ? '<button class="mini" onclick="revokeDevice(' + d.id + ')">Отозвать</button>' : '') + '</td></tr>';
    }
    document.getElementById('devices').innerHTML = h + '</table>';
  } catch (e) { say(e.message); }
}
async function refreshAll() {
  try {
    const cs = await api('/api/admin/companies');
    let h = '<table><tr><th>Компания</th><th>Endpoint</th><th>Подсеть</th><th>AllowedIPs</th></tr>';
    for (const c of cs.companies) h += '<tr><td>' + esc(c.name) + '</td><td>' + esc(c.endpoint) + '</td><td>' + esc(c.subnet) + '</td><td>' + esc(c.allowed_ips) + '</td></tr>';
    document.getElementById('companies').innerHTML = h + '</table>';
    let selC = '';
    for (const c of cs.companies) selC += '<option value="' + c.id + '">' + esc(c.name) + '</option>';
    document.getElementById('e_company').innerHTML = selC;
    document.getElementById('w_company').innerHTML = selC;
    const es = await api('/api/admin/employees');
    let selE = '';
    for (const e of es.employees) if (e.active) selE += '<option value="' + e.id + '">' + esc(e.name) + ' (' + esc(e.company_id) + ')</option>';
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
    loadDevices();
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
