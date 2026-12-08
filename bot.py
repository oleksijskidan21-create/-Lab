import hashlib
import hmac
import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import parse_qsl

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("ijlab_bot")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
MINI_APP_URL = os.environ.get("MINI_APP_URL", "")
DATA_DIR = os.environ.get("DATA_DIR", "/data")
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "ijlab.db")

MAX_AUTH_AGE_SECONDS = int(os.environ.get("MAX_AUTH_AGE_SECONDS", "86400"))


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = get_db()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                telegram_user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                airfryer_model TEXT DEFAULT 'Standard Airfryer',
                is_premium INTEGER DEFAULT 0,
                premium_until TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS portions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_user_id INTEGER NOT NULL,
                label TEXT NOT NULL,
                grams REAL NOT NULL,
                calories REAL NOT NULL,
                protein REAL DEFAULT 0,
                fat REAL DEFAULT 0,
                carbs REAL DEFAULT 0,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (telegram_user_id) REFERENCES users(telegram_user_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS star_payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_user_id INTEGER NOT NULL,
                telegram_payment_charge_id TEXT UNIQUE NOT NULL,
                stars_amount INTEGER NOT NULL,
                days_added INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def verify_and_parse_init_data(init_data: str, bot_token: str) -> dict:
    if not init_data:
        raise HTTPException(status_code=401, detail="Missing initData")
    if not bot_token:
        raise HTTPException(status_code=500, detail="BOT_TOKEN is not configured")

    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        raise HTTPException(status_code=401, detail="Missing hash in initData")

    auth_date_raw = parsed.get("auth_date")
    if not auth_date_raw or not auth_date_raw.isdigit():
        raise HTTPException(status_code=401, detail="Invalid auth_date")
    if time.time() - int(auth_date_raw) > MAX_AUTH_AGE_SECONDS:
        raise HTTPException(status_code=401, detail="initData expired")

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))

    secret_key = hmac.new(
        key=b"WebAppData",
        msg=bot_token.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).digest()

    computed_hash = hmac.new(
        key=secret_key,
        msg=data_check_string.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(computed_hash, received_hash):
        raise HTTPException(status_code=401, detail="Invalid initData signature")

    user_raw = parsed.get("user")
    if not user_raw:
        raise HTTPException(status_code=401, detail="Missing user payload in initData")

    try:
        user_obj = json.loads(user_raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=401, detail="Invalid user JSON in initData") from exc

    if "id" not in user_obj:
        raise HTTPException(status_code=401, detail="Missing user.id in initData")

    return {
        "telegram_user_id": int(user_obj["id"]),
        "username": user_obj.get("username"),
        "first_name": user_obj.get("first_name"),
    }


def upsert_user_from_init(tg_user: dict) -> dict:
    now_iso = datetime.now(timezone.utc).isoformat()
    uid = tg_user["telegram_user_id"]
    conn = get_db()
    try:
        conn.execute(
            """
            INSERT INTO users (telegram_user_id, username, first_name, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(telegram_user_id) DO UPDATE SET
                username = excluded.username,
                first_name = excluded.first_name,
                updated_at = excluded.updated_at
            """,
            (uid, tg_user.get("username"), tg_user.get("first_name"), now_iso, now_iso),
        )
        row = conn.execute(
            "SELECT * FROM users WHERE telegram_user_id = ?",
            (uid,),
        ).fetchone()
        conn.commit()
    finally:
        conn.close()

    is_premium = bool(row["is_premium"])
    if is_premium and row["premium_until"]:
        try:
            until_dt = datetime.fromisoformat(row["premium_until"])
            if until_dt.tzinfo is None:
                until_dt = until_dt.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > until_dt:
                is_premium = False
        except ValueError:
            is_premium = False

    return {
        "telegram_user_id": row["telegram_user_id"],
        "username": row["username"],
        "first_name": row["first_name"],
        "airfryer_model": row["airfryer_model"],
        "is_premium": is_premium,
        "premium_until": row["premium_until"],
    }


def get_strict_user(
    x_telegram_init_data: str = Header(..., alias="X-Telegram-Init-Data"),
) -> dict:
    """
    Strictly resolves and authenticates telegram_user_id per request from HMAC-verified initData.
    Never falls back to cached user_id, cookies, or client request bodies.
    """
    tg_user = verify_and_parse_init_data(x_telegram_init_data, BOT_TOKEN)
    return upsert_user_from_init(tg_user)


app = FastAPI(title="ЇжLab Mini App Backend")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class AirfryerUpdate(BaseModel):
    airfryer_model: str


class PortionCreate(BaseModel):
    label: str
    grams: float
    calories: float
    protein: float = 0.0
    fat: float = 0.0
    carbs: float = 0.0


@app.on_event("startup")
def on_startup() -> None:
    init_db()


@app.get("/api/me")
def api_me(user: dict = Depends(get_strict_user)):
    return {
        "user": user,
        "cache_control": "no-store, no-cache, must-revalidate, private",
    }


@app.post("/api/airfryer")
def api_set_airfryer(payload: AirfryerUpdate, user: dict = Depends(get_strict_user)):
    uid = user["telegram_user_id"]
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_db()
    try:
        conn.execute(
            "UPDATE users SET airfryer_model = ?, updated_at = ? WHERE telegram_user_id = ?",
            (payload.airfryer_model.strip(), now_iso, uid),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "telegram_user_id": uid, "airfryer_model": payload.airfryer_model.strip()}


@app.get("/api/portions")
def api_list_portions(user: dict = Depends(get_strict_user)):
    uid = user["telegram_user_id"]
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT id, label, grams, calories, protein, fat, carbs, updated_at FROM portions WHERE telegram_user_id = ? ORDER BY id DESC",
            (uid,),
        ).fetchall()
    finally:
        conn.close()
    return {"telegram_user_id": uid, "portions": [dict(r) for r in rows]}


@app.post("/api/portions")
def api_add_portion(payload: PortionCreate, user: dict = Depends(get_strict_user)):
    uid = user["telegram_user_id"]
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_db()
    try:
        cur = conn.execute(
            """
            INSERT INTO portions (telegram_user_id, label, grams, calories, protein, fat, carbs, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                uid,
                payload.label.strip(),
                payload.grams,
                payload.calories,
                payload.protein,
                payload.fat,
                payload.carbs,
                now_iso,
            ),
        )
        conn.commit()
        portion_id = cur.lastrowid
    finally:
        conn.close()
    return {"ok": True, "id": portion_id, "telegram_user_id": uid}


@app.post("/webhook/telegram")
async def telegram_webhook(request: Request):
    """
    Handles Telegram Bot updates (commands, Stars pre_checkout_query, successful_payment)
    always scoped strictly to update.message.from.id or pre_checkout_query.from.id.
    """
    update = await request.json()

    if "pre_checkout_query" in update:
        pcq = update["pre_checkout_query"]
        return {"ok": True, "pre_checkout_query_id": pcq.get("id")}

    message = update.get("message") or update.get("edited_message")
    if not message:
        return {"ok": True}

    from_user = message.get("from") or {}
    tg_user_id = from_user.get("id")
    if not tg_user_id:
        return {"ok": True}

    upsert_user_from_init(
        {
            "telegram_user_id": int(tg_user_id),
            "username": from_user.get("username"),
            "first_name": from_user.get("first_name"),
        }
    )

    if "successful_payment" in message:
        sp = message["successful_payment"]
        charge_id = sp.get("telegram_payment_charge_id")
        total_amount = int(sp.get("total_amount", 0))
        days_added = 30
        now_iso = datetime.now(timezone.utc).isoformat()
        until_dt = datetime.fromtimestamp(time.time() + days_added * 86400, tz=timezone.utc).isoformat()
        conn = get_db()
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO star_payments
                    (telegram_user_id, telegram_payment_charge_id, stars_amount, days_added, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (int(tg_user_id), charge_id, total_amount, days_added, now_iso),
            )
            conn.execute(
                """
                UPDATE users
                SET is_premium = 1, premium_until = ?, updated_at = ?
                WHERE telegram_user_id = ?
                """,
                (until_dt, now_iso, int(tg_user_id)),
            )
            conn.commit()
        finally:
            conn.close()
        logger.info("Activated %d-day premium for telegram_user_id=%s", days_added, tg_user_id)

    return {"ok": True}
