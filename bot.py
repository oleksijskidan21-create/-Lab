import asyncio
import hashlib
import hmac
import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qsl

import uvicorn
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart
from aiogram.types import (
    KeyboardButton,
    MenuButtonWebApp,
    Message,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("ijlab_bot")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
PORT = int(os.environ.get("PORT", "8000"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").strip() or os.environ.get("RAILWAY_STATIC_URL", "").strip()
if PUBLIC_URL and not PUBLIC_URL.startswith("http"):
    PUBLIC_URL = f"https://{PUBLIC_URL}"

MINI_APP_URL = os.environ.get("MINI_APP_URL", "").strip()
if not MINI_APP_URL and PUBLIC_URL:
    MINI_APP_URL = f"{PUBLIC_URL}/webapp"

DATA_DIR = os.environ.get("DATA_DIR", "/data")
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "ijlab.db")

MAX_AUTH_AGE_SECONDS = int(os.environ.get("MAX_AUTH_AGE_SECONDS", "86400"))

BASE_DIR = Path(__file__).resolve().parent


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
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
    tg_user = verify_and_parse_init_data(x_telegram_init_data, BOT_TOKEN)
    return upsert_user_from_init(tg_user)


def load_webapp_html() -> str:
    for candidate in ("webapp.html", "index.html"):
        p = BASE_DIR / candidate
        if p.exists():
            return p.read_text(encoding="utf-8")

    app_url_js = json.dumps(MINI_APP_URL)
    return f"""<!doctype html>
<html lang="uk">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>ЇжLab Mini App</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background: #121214; color: #f4f4f6; margin: 0; padding: 20px; }}
    .card {{ max-width: 520px; margin: 0 auto; background: #1c1c21; border-radius: 14px; padding: 18px; border: 1px solid #2b2b33; }}
    .muted {{ color: #9ea0ad; font-size: 14px; }}
    button {{ background: #4f46e5; color: #fff; border: 0; border-radius: 10px; padding: 10px 14px; cursor: pointer; font-size: 14px; }}
    pre {{ background: #121214; padding: 12px; border-radius: 10px; overflow: auto; font-size: 12px; }}
  </style>
</head>
<body>
  <div class="card">
    <h2>ЇжLab App</h2>
    <p class="muted">Перевірка сесії за актуальним Telegram <code>initData</code>...</p>
    <button onclick="refreshProfile()">Оновити профіль</button>
    <pre id="out">Завантаження...</pre>
  </div>
  <script>
    const tg = window.Telegram && window.Telegram.WebApp;
    if (tg) {{ tg.ready(); tg.expand(); }}
    const FALLBACK_URL = {app_url_js};
    async function refreshProfile() {{
      const out = document.getElementById("out");
      const initData = (tg && tg.initData) || "";
      const activeUserId = tg && tg.initDataUnsafe && tg.initDataUnsafe.user ? String(tg.initDataUnsafe.user.id) : "";
      const prevUserId = sessionStorage.getItem("ijlab_active_uid") || "";
      if (activeUserId && prevUserId && activeUserId !== prevUserId) {{
        sessionStorage.clear();
      }}
      if (activeUserId) {{
        sessionStorage.setItem("ijlab_active_uid", activeUserId);
      }}
      try {{
        const res = await fetch("/api/me", {{
          headers: {{ "X-Telegram-Init-Data": initData }},
          cache: "no-store"
        }});
        const data = await res.json();
        out.textContent = JSON.stringify(data, null, 2);
      }} catch (e) {{
        out.textContent = "Помилка: " + e.message + (FALLBACK_URL ? "\nURL: " + FALLBACK_URL : "");
      }}
    }}
    refreshProfile();
  </script>
</body>
</html>"""


app = FastAPI(title="ЇжLab Bot & Mini App")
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


@app.get("/")
@app.get("/webapp", response_class=HTMLResponse)
async def serve_webapp():
    return HTMLResponse(
        content=load_webapp_html(),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, private"},
    )


@app.get("/health")
async def health():
    return {"ok": True}


@app.get("/api/me")
def api_me(user: dict = Depends(get_strict_user)):
    return JSONResponse(
        content={"user": user},
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, private"},
    )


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
    return JSONResponse(
        content={"telegram_user_id": uid, "portions": [dict(r) for r in rows]},
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, private"},
    )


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


router = Router()


def build_main_keyboard() -> Optional[ReplyKeyboardMarkup]:
    rows = []
    if MINI_APP_URL:
        rows.append([KeyboardButton(text="Відкрити ЇжLab App", web_app=WebAppInfo(url=MINI_APP_URL))])
    rows.append([KeyboardButton(text="Профіль / Преміум"), KeyboardButton(text="Допомога")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


@router.message(CommandStart())
async def cmd_start(message: Message):
    if message.from_user:
        upsert_user_from_init(
            {
                "telegram_user_id": message.from_user.id,
                "username": message.from_user.username,
                "first_name": message.from_user.first_name,
            }
        )
    await message.answer(
        "Вітаю в <b>ЇжLab</b>! Надішліть посилання на рецепт або відкрийте Mini App.",
        parse_mode="HTML",
        reply_markup=build_main_keyboard(),
    )


@router.message(F.text == "Профіль / Преміум")
async def cmd_profile(message: Message):
    if not message.from_user:
        return
    u = upsert_user_from_init(
        {
            "telegram_user_id": message.from_user.id,
            "username": message.from_user.username,
            "first_name": message.from_user.first_name,
        }
    )
    status = "Активний" if u["is_premium"] else "Базовий"
    await message.answer(
        f"ID: <code>{u['telegram_user_id']}</code>\nСтатус: <b>{status}</b>\nАерогриль: <b>{u['airfryer_model']}</b>",
        parse_mode="HTML",
    )


@router.message(F.text == "Допомога")
async def cmd_help(message: Message):
    await message.answer(
        "Бот та Mini App працюють. Для коректної роботи Mini App переконайтеся, що задано <code>MINI_APP_URL</code> або <code>RAILWAY_STATIC_URL</code>.",
        parse_mode="HTML",
    )


@router.message(F.successful_payment)
async def on_successful_payment(message: Message):
    if not message.from_user or not message.successful_payment:
        return
    sp = message.successful_payment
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
            (
                message.from_user.id,
                sp.telegram_payment_charge_id,
                int(sp.total_amount),
                days_added,
                now_iso,
            ),
        )
        conn.execute(
            """
            UPDATE users
            SET is_premium = 1, premium_until = ?, updated_at = ?
            WHERE telegram_user_id = ?
            """,
            (until_dt, now_iso, message.from_user.id),
        )
        conn.commit()
    finally:
        conn.close()
    await message.answer("Преміум-підписку активовано на 30 днів для вашого акаунта.")


async def run_all() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is required")

    init_db()

    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)

    if MINI_APP_URL:
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="ЇжLab App", web_app=WebAppInfo(url=MINI_APP_URL))
            )
        except Exception as exc:
            logger.warning("Failed to set menu button: %s", exc)

    config = uvicorn.Config(app=app, host="0.0.0.0", port=PORT, log_level="info")
    server = uvicorn.Server(config)

    polling_task = asyncio.create_task(dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types()))
    server_task = asyncio.create_task(server.serve())

    try:
        await asyncio.gather(polling_task, server_task)
    finally:
        polling_task.cancel()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(run_all())
