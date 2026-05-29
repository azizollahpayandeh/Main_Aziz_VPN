import asyncio
import json
import logging
import os
import re
import secrets
import string
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from dotenv import load_dotenv
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Text,
    select,
    update,
    delete,
    func,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import declarative_base

# =============================
# Load config
# =============================
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))

XUI_BASE_URL = os.getenv("XUI_BASE_URL", "").rstrip("/")
XUI_API_TOKEN = os.getenv("XUI_API_TOKEN", "").strip()
INBOUND_ID = int(os.getenv("INBOUND_ID", "1"))
PUBLIC_HOST = os.getenv("PUBLIC_HOST", "").strip()  # e.g. gy.rahyab.top

BOT_BRAND = os.getenv("BOT_BRAND", "LHS")
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/AzizVPN")
TUTORIAL_URL = os.getenv("TUTORIAL_URL", CHANNEL_URL)
SUPPORT_URL = os.getenv("SUPPORT_URL", "tg://user?id=995380371")

CARD_NUMBER = os.getenv("CARD_NUMBER", "6037-0000-0000-0000")
CARD_HOLDER = os.getenv("CARD_HOLDER", "Azizollah")
BANK_NAME = os.getenv("BANK_NAME", "بانک")

MIN_WALLET_CHARGE = int(os.getenv("MIN_WALLET_CHARGE", "200000"))
MAX_WALLET_CHARGE = int(os.getenv("MAX_WALLET_CHARGE", "5000000"))

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///azizvpn_bot.db")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+asyncpg://", 1)
elif DATABASE_URL.startswith("postgresql://") and "+asyncpg" not in DATABASE_URL:
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)
elif DATABASE_URL.startswith("sqlite:///") and "+aiosqlite" not in DATABASE_URL:
    DATABASE_URL = DATABASE_URL.replace("sqlite:///", "sqlite+aiosqlite:///", 1)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("azizvpn-bot")

# =============================
# Plans and prices
# =============================
# Prices are in Toman.
PLAN_DEFS = [
    {"key": "mini", "emoji": "🌱", "name": "Mini", "gb": 15, "prices": {30: 229_000, 60: 319_000}},
    {"key": "starter", "emoji": "⭐️", "name": "Starter", "gb": 30, "prices": {30: 439_000, 60: 619_000}},
    {"key": "standard", "emoji": "💫", "name": "Standard", "gb": 50, "prices": {30: 719_000, 60: 999_000}},
    {"key": "pro", "emoji": "💥", "name": "Pro", "gb": 75, "prices": {30: 1_049_000, 60: 1_469_000}},
    {"key": "max", "emoji": "☄️", "name": "Max", "gb": 100, "prices": {30: 1_349_000, 60: 1_899_000}},
    {"key": "ultra", "emoji": "🚀", "name": "Ultra", "gb": 150, "prices": {30: 1_999_000, 60: 2_799_000}},
    {"key": "beast", "emoji": "⚡️", "name": "Beast", "gb": 200, "prices": {30: 2_599_000, 60: 3_639_000}},
]
PLANS_BY_CALLBACK: Dict[str, Dict[str, Any]] = {}
for p in PLAN_DEFS:
    for days, price in p["prices"].items():
        cb = f"{p['key']}:{days}"
        PLANS_BY_CALLBACK[cb] = {**p, "days": days, "price": price, "callback": cb}

RENEW_TIME_PRICES = {10: 99_000, 20: 179_000, 30: 249_000}
PRICE_PER_GB_RENEW = int(os.getenv("PRICE_PER_GB_RENEW", "15000"))
RENEW_VOLUME_OPTIONS = [15, 30, 50, 75, 100, 150, 200]

FREE_TRIAL_BYTES = 200 * 1024 * 1024
FREE_TRIAL_DAYS = 1

# =============================
# DB
# =============================
metadata = MetaData()
Base = declarative_base(metadata=metadata)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"
    id = Column(BigInteger, primary_key=True)  # Telegram ID
    username = Column(String(255), nullable=True)
    first_name = Column(String(255), nullable=True)
    balance = Column(BigInteger, default=0, nullable=False)
    free_trial_used = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), default=now_utc, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=now_utc, nullable=False)


class UserState(Base):
    __tablename__ = "user_states"
    user_id = Column(BigInteger, primary_key=True)
    state = Column(String(100), nullable=False)
    data = Column(Text, default="{}", nullable=False)
    updated_at = Column(DateTime(timezone=True), default=now_utc, nullable=False)


class Order(Base):
    __tablename__ = "orders"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    kind = Column(String(50), nullable=False)  # purchase, wallet_charge, renew_time, renew_volume
    status = Column(String(50), default="draft", nullable=False)  # pending_receipt, pending_admin, approved, rejected, cancelled
    amount = Column(BigInteger, default=0, nullable=False)
    payment_method = Column(String(50), nullable=True)  # card, wallet
    sub_name = Column(String(255), nullable=True)
    plan_key = Column(String(100), nullable=True)
    duration_days = Column(Integer, nullable=True)
    volume_gb = Column(Integer, nullable=True)
    subscription_id = Column(Integer, nullable=True)
    auto_renew = Column(Boolean, default=False, nullable=False)
    receipt_file_id = Column(Text, nullable=True)
    receipt_file_type = Column(String(20), nullable=True)  # photo, document
    reject_reason = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=now_utc, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=now_utc, nullable=False)


class Subscription(Base):
    __tablename__ = "subscriptions"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    name = Column(String(255), nullable=False)
    xui_email = Column(String(255), nullable=False, unique=True, index=True)
    uuid = Column(String(255), nullable=True)
    sub_id = Column(String(255), nullable=True)
    link = Column(Text, nullable=True)
    plan_key = Column(String(100), nullable=True)
    duration_days = Column(Integer, nullable=False)
    volume_gb = Column(Integer, nullable=False)
    total_bytes = Column(BigInteger, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    status = Column(String(50), default="active", nullable=False)  # active, expired, deleted
    is_trial = Column(Boolean, default=False, nullable=False)
    auto_renew = Column(Boolean, default=False, nullable=False)
    order_id = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=now_utc, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=now_utc, nullable=False)


class WalletTransaction(Base):
    __tablename__ = "wallet_transactions"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    amount = Column(BigInteger, nullable=False)  # positive charge, negative spend/transfer
    type = Column(String(50), nullable=False)
    status = Column(String(50), default="done", nullable=False)
    order_id = Column(Integer, nullable=True)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=now_utc, nullable=False)


engine = create_async_engine(DATABASE_URL, future=True, echo=False)
SessionMaker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_user(session: AsyncSession, tg_user) -> User:
    user = await session.get(User, tg_user.id)
    if not user:
        user = User(
            id=tg_user.id,
            username=tg_user.username,
            first_name=tg_user.first_name,
            balance=0,
            free_trial_used=False,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
    else:
        user.username = tg_user.username
        user.first_name = tg_user.first_name
        user.updated_at = now_utc()
        await session.commit()
    return user


async def set_state(session: AsyncSession, user_id: int, state: str, data: Optional[Dict[str, Any]] = None) -> None:
    row = await session.get(UserState, user_id)
    payload = json.dumps(data or {}, ensure_ascii=False)
    if row:
        row.state = state
        row.data = payload
        row.updated_at = now_utc()
    else:
        session.add(UserState(user_id=user_id, state=state, data=payload, updated_at=now_utc()))
    await session.commit()


async def get_state(session: AsyncSession, user_id: int) -> Tuple[Optional[str], Dict[str, Any]]:
    row = await session.get(UserState, user_id)
    if not row:
        return None, {}
    try:
        data = json.loads(row.data or "{}")
    except json.JSONDecodeError:
        data = {}
    return row.state, data


async def clear_state(session: AsyncSession, user_id: int) -> None:
    row = await session.get(UserState, user_id)
    if row:
        await session.delete(row)
        await session.commit()


# =============================
# Helpers
# =============================
def fmt_money(amount: int) -> str:
    return f"{amount:,}".replace(",", ",") + " تومان"


def fmt_gb(gb: int) -> str:
    return f"{gb} گیگ"


def bytes_to_gb_text(n: int) -> str:
    if n <= 0:
        return "0"
    gb = n / (1024 ** 3)
    if gb >= 1:
        return f"{gb:.2f} GB"
    mb = n / (1024 ** 2)
    return f"{mb:.0f} MB"


def dt_to_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def ms_to_dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def fmt_dt(dt: Optional[datetime]) -> str:
    if not dt:
        return "-"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime("%Y-%m-%d %H:%M")


def random_string(length: int = 8) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


SUB_NAME_RE = re.compile(r"^[A-Za-z0-9]{3,32}$")


def clean_sub_name(name: str) -> str:
    return name.strip()


def make_xui_email(sub_name: str, user_id: int) -> str:
    safe = re.sub(r"[^A-Za-z0-9]", "", sub_name)[:24].lower() or "user"
    return f"{safe}-{str(user_id)[-4:]}-{random_string(5)}"


def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛍 خرید اشتراک", callback_data="main:buy")],
        [InlineKeyboardButton(text="♻️ تمدید اشتراک", callback_data="main:renew"), InlineKeyboardButton(text="⚡️ اشتراک‌ها", callback_data="main:subs")],
        [InlineKeyboardButton(text="🎟 تعرفه‌ها", callback_data="main:prices"), InlineKeyboardButton(text="💳 کیف پول", callback_data="main:wallet")],
        [InlineKeyboardButton(text="📙 آموزش اتصال", url=TUTORIAL_URL), InlineKeyboardButton(text="🛰 تست رایگان", callback_data="main:trial")],
        [InlineKeyboardButton(text="👨‍💼 پشتیبانی", url=SUPPORT_URL), InlineKeyboardButton(text="🔔 اطلاع‌رسانی", url=CHANNEL_URL)],
    ])


def back_main_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ بازگشت", callback_data="back:main")]])


def buy_name_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ بازگشت", callback_data="back:main")]])


def duration_kb(auto_renew: bool = False) -> InlineKeyboardMarkup:
    auto = "🎗 تمدید خودکار: روشن" if auto_renew else "🎗 تمدید خودکار: خاموش"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏰ 30 روز", callback_data="buy:duration:30"), InlineKeyboardButton(text="⏰ 60 روز", callback_data="buy:duration:60")],
        [InlineKeyboardButton(text=auto, callback_data="buy:toggle_auto")],
        [InlineKeyboardButton(text="⬅️ بازگشت", callback_data="back:buy_name")],
    ])


def plan_kb(days: int) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    for p in PLAN_DEFS:
        price = p["prices"][days]
        text = f"{p['emoji']} {p['name']} · {days} روز · {p['gb']} گیگ · {fmt_money(price)}"
        rows.append([InlineKeyboardButton(text=text, callback_data=f"buy:plan:{p['key']}:{days}")])
    rows.append([InlineKeyboardButton(text="⬅️ بازگشت", callback_data="back:duration")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def payment_kb(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💳 کیف پول", callback_data=f"pay:wallet:{order_id}"), InlineKeyboardButton(text="💸 کارت به کارت", callback_data=f"pay:card:{order_id}")],
        [InlineKeyboardButton(text="⬅️ بازگشت", callback_data=f"back:plan:{order_id}")],
    ])


def send_receipt_kb(order_id: int, back_cb: str = "back:main") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📤 ارسال رسید", callback_data=f"receipt:send:{order_id}")],
        [InlineKeyboardButton(text="⬅️ بازگشت", callback_data=back_cb)],
    ])


def admin_order_kb(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ تایید", callback_data=f"admin:approve:{order_id}"), InlineKeyboardButton(text="❌ رد", callback_data=f"admin:reject:{order_id}")]
    ])


def wallet_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💳 افزایش موجودی", callback_data="wallet:charge"), InlineKeyboardButton(text="💸 انتقال موجودی", callback_data="wallet:transfer")],
        [InlineKeyboardButton(text="⬅️ بازگشت", callback_data="back:main")],
    ])


def charge_amount_back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ بازگشت", callback_data="main:wallet")]])


def renew_root_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏳ تمدید زمانی", callback_data="renew:type:time"), InlineKeyboardButton(text="📦 تمدید حجمی", callback_data="renew:type:volume")],
        [InlineKeyboardButton(text="⬅️ بازگشت", callback_data="back:main")],
    ])


def renew_days_kb(sub_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"10 روز · {fmt_money(RENEW_TIME_PRICES[10])}", callback_data=f"renew:time:{sub_id}:10")],
        [InlineKeyboardButton(text=f"20 روز · {fmt_money(RENEW_TIME_PRICES[20])}", callback_data=f"renew:time:{sub_id}:20")],
        [InlineKeyboardButton(text=f"30 روز · {fmt_money(RENEW_TIME_PRICES[30])}", callback_data=f"renew:time:{sub_id}:30")],
        [InlineKeyboardButton(text="⬅️ بازگشت", callback_data="main:renew")],
    ])


def renew_volume_kb(sub_id: int) -> InlineKeyboardMarkup:
    rows = []
    for gb in RENEW_VOLUME_OPTIONS:
        rows.append([InlineKeyboardButton(text=f"{gb} گیگ · {fmt_money(gb * PRICE_PER_GB_RENEW)}", callback_data=f"renew:volume:{sub_id}:{gb}")])
    rows.append([InlineKeyboardButton(text="⬅️ بازگشت", callback_data="main:renew")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_reason_kb(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="لغو رد کردن", callback_data=f"admin:cancel_reject:{order_id}")]])


# =============================
# 3X-UI API
# =============================
class XUIClient:
    def __init__(self, base_url: str, api_token: str):
        self.base_url = base_url.rstrip("/")
        self.headers = {
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def request(self, method: str, path: str, *, json_body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        async with aiohttp.ClientSession(headers=self.headers) as session:
            async with session.request(method, url, json=json_body, timeout=45) as resp:
                text = await resp.text()
                if resp.status >= 400:
                    raise RuntimeError(f"XUI API error {resp.status}: {text[:500]}")
                try:
                    data = json.loads(text) if text else {}
                except json.JSONDecodeError:
                    raise RuntimeError(f"XUI invalid JSON: {text[:500]}")
                if data and data.get("success") is False:
                    raise RuntimeError(f"XUI failed: {data.get('msg') or data}")
                return data

    async def get_inbound(self, inbound_id: int) -> Dict[str, Any]:
        data = await self.request("GET", f"/panel/api/inbounds/get/{inbound_id}")
        obj = data.get("obj")
        if not obj:
            data = await self.request("GET", "/panel/api/inbounds/list")
            obj = next((x for x in data.get("obj", []) if int(x.get("id")) == inbound_id), None)
        if not obj:
            raise RuntimeError(f"Inbound {inbound_id} not found")
        return obj

    async def add_client(self, *, email: str, total_bytes: int, expiry_ms: int, tg_id: int, comment: str, inbound_id: int) -> Dict[str, Any]:
        client_uuid = str(uuid.uuid4())
        sub_id = random_string(16)
        client = {
            "email": email,
            "id": client_uuid,
            "totalGB": int(total_bytes),
            "expiryTime": int(expiry_ms),
            "tgId": int(tg_id),
            "limitIp": 0,
            "enable": True,
            "subId": sub_id,
            "reset": 0,
            "security": "auto",
            "comment": comment,
        }
        payload = {"client": client, "inboundIds": [int(inbound_id)]}
        await self.request("POST", "/panel/api/clients/add", json_body=payload)
        links = await self.get_links(email)
        return {"uuid": client_uuid, "sub_id": sub_id, "link": links[0] if links else ""}

    async def get_links(self, email: str) -> List[str]:
        data = await self.request("GET", f"/panel/api/clients/links/{quote(email, safe='')}")
        return data.get("obj") or []

    async def get_client(self, email: str) -> Dict[str, Any]:
        data = await self.request("GET", f"/panel/api/clients/get/{quote(email, safe='')}")
        return data.get("obj") or {}

    async def update_client(self, email: str, patch: Dict[str, Any]) -> None:
        obj = await self.get_client(email)
        client = obj.get("client") if isinstance(obj, dict) else None
        if not client:
            raise RuntimeError(f"Client {email} not found")
        # The update endpoint replaces the row, so keep every existing field.
        client.update(patch)
        await self.request("POST", f"/panel/api/clients/update/{quote(email, safe='')}", json_body=client)

    async def bulk_adjust(self, emails: List[str], add_days: int = 0, add_bytes: int = 0) -> None:
        payload = {"emails": emails, "addDays": int(add_days), "addBytes": int(add_bytes)}
        await self.request("POST", "/panel/api/clients/bulkAdjust", json_body=payload)

    async def delete_client(self, email: str, keep_traffic: bool = False) -> None:
        keep = "?keepTraffic=1" if keep_traffic else ""
        await self.request("POST", f"/panel/api/clients/del/{quote(email, safe='')}{keep}")

    async def traffic(self, email: str) -> Optional[Dict[str, Any]]:
        try:
            data = await self.request("GET", f"/panel/api/clients/traffic/{quote(email, safe='')}")
            return data.get("obj")
        except Exception as exc:
            logger.warning("traffic failed for %s: %s", email, exc)
            return None


xui = XUIClient(XUI_BASE_URL, XUI_API_TOKEN)


# =============================
# Bot init
# =============================
bot = Bot(BOT_TOKEN)
dp = Dispatcher()


async def safe_edit_or_answer(message: Message, text: str, reply_markup: Optional[InlineKeyboardMarkup] = None) -> None:
    try:
        await message.edit_text(text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True)
    except Exception:
        await message.answer(text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True)


async def show_main(message: Message, user: User) -> None:
    name = user.first_name or user.username or str(user.id)
    text = (
        f"🌹 کاربر عزیز <b>{name}</b> خوش اومدی\n\n"
        "🔸 جهت خرید اشتراک روی دکمه «🛍 خرید اشتراک» ضربه بزنید."
    )
    await safe_edit_or_answer(message, text, main_menu_kb())


async def send_main_to_message(message: Message) -> None:
    async with SessionMaker() as session:
        user = await get_user(session, message.from_user)
        await clear_state(session, user.id)
        await show_main(message, user)


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await send_main_to_message(message)


@dp.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    if message.from_user.id != ADMIN_ID:
        return await message.answer("دسترسی ندارید.")
    try:
        inbound = await xui.get_inbound(INBOUND_ID)
        async with SessionMaker() as session:
            users_count = (await session.execute(select(func.count(User.id)))).scalar_one()
            active_subs = (await session.execute(select(func.count(Subscription.id)).where(Subscription.status == "active"))).scalar_one()
            pending_orders = (await session.execute(select(func.count(Order.id)).where(Order.status == "pending_admin"))).scalar_one()
        await message.answer(
            "✅ وضعیت ربات و پنل\n\n"
            f"Inbound: <code>{inbound.get('remark')}</code>\n"
            f"Port: <code>{inbound.get('port')}</code>\n"
            f"Protocol: <code>{inbound.get('protocol')}</code>\n"
            f"Users: <code>{users_count}</code>\n"
            f"Active subs: <code>{active_subs}</code>\n"
            f"Pending orders: <code>{pending_orders}</code>",
            parse_mode="HTML",
        )
    except Exception as exc:
        await message.answer(f"خطا: <code>{exc}</code>", parse_mode="HTML")


# =============================
# UI actions
# =============================
@dp.callback_query(F.data == "back:main")
async def cb_back_main(callback: CallbackQuery) -> None:
    async with SessionMaker() as session:
        user = await get_user(session, callback.from_user)
        await clear_state(session, user.id)
        await show_main(callback.message, user)
    await callback.answer()


@dp.callback_query(F.data == "main:buy")
async def cb_buy(callback: CallbackQuery) -> None:
    async with SessionMaker() as session:
        await get_user(session, callback.from_user)
        await set_state(session, callback.from_user.id, "buy_wait_name", {})
    text = (
        "🖋 لطفا نام اشتراک خود را وارد کنید:\n\n"
        "💡 نام اشتراک در تشخیص و مدیریت اشتراک‌ها به شما کمک خواهد کرد.\n\n"
        "🔻 هنگام وارد کردن نام اشتراک دقت فرمایید که نام مورد نظر شما نباید کمتر از 3 کاراکتر و فقط شامل حروف و اعداد انگلیسی باشد.\n\n"
        "مثال: <code>Aziz01</code>"
    )
    await callback.message.edit_text(text, reply_markup=buy_name_kb(), parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data == "back:buy_name")
async def cb_back_buy_name(callback: CallbackQuery) -> None:
    await cb_buy(callback)


async def show_duration_step(message: Message, data: Dict[str, Any]) -> None:
    text = (
        "🖋 مدت زمان اشتراک خود را انتخاب کنید:\n\n"
        "💡 با فعال کردن «🎗 تمدید خودکار» پس از خرید اشتراک، مدت زمان و ترافیک اشتراک به صورت خودکار تمدید خواهد شد."
    )
    await safe_edit_or_answer(message, text, duration_kb(bool(data.get("auto_renew"))))


@dp.callback_query(F.data == "back:duration")
async def cb_back_duration(callback: CallbackQuery) -> None:
    async with SessionMaker() as session:
        state, data = await get_state(session, callback.from_user.id)
        if not data.get("sub_name"):
            return await cb_buy(callback)
        await set_state(session, callback.from_user.id, "buy_wait_duration", data)
    await show_duration_step(callback.message, data)
    await callback.answer()


@dp.callback_query(F.data == "buy:toggle_auto")
async def cb_toggle_auto(callback: CallbackQuery) -> None:
    async with SessionMaker() as session:
        state, data = await get_state(session, callback.from_user.id)
        data["auto_renew"] = not bool(data.get("auto_renew"))
        await set_state(session, callback.from_user.id, "buy_wait_duration", data)
    await show_duration_step(callback.message, data)
    await callback.answer("وضعیت تمدید خودکار تغییر کرد")


@dp.callback_query(F.data.startswith("buy:duration:"))
async def cb_buy_duration(callback: CallbackQuery) -> None:
    days = int(callback.data.split(":")[-1])
    async with SessionMaker() as session:
        state, data = await get_state(session, callback.from_user.id)
        if not data.get("sub_name"):
            return await cb_buy(callback)
        data["duration_days"] = days
        await set_state(session, callback.from_user.id, "buy_wait_plan", data)
    text = (
        "🖋 لطفا اشتراک مورد نظر خود را انتخاب کنید:\n\n"
        "💡 تمامی اشتراک‌ها دارای تعداد کاربر نامحدود برای اتصال هستند."
    )
    await callback.message.edit_text(text, reply_markup=plan_kb(days), parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data.startswith("buy:plan:"))
async def cb_buy_plan(callback: CallbackQuery) -> None:
    _, _, key, days_s = callback.data.split(":")
    cb = f"{key}:{days_s}"
    plan = PLANS_BY_CALLBACK.get(cb)
    if not plan:
        return await callback.answer("پلن نامعتبر است", show_alert=True)

    async with SessionMaker() as session:
        user = await get_user(session, callback.from_user)
        state, data = await get_state(session, user.id)
        sub_name = data.get("sub_name")
        if not sub_name:
            return await cb_buy(callback)
        order = Order(
            user_id=user.id,
            kind="purchase",
            status="draft",
            amount=plan["price"],
            sub_name=sub_name,
            plan_key=plan["callback"],
            duration_days=plan["days"],
            volume_gb=plan["gb"],
            auto_renew=bool(data.get("auto_renew")),
        )
        session.add(order)
        await session.commit()
        await session.refresh(order)
        await clear_state(session, user.id)

    text = (
        "🖋 روش پرداخت مورد نظر خود را انتخاب کنید:\n\n"
        f"📌 نام اشتراک: <code>{sub_name}</code>\n"
        f"📦 پلن: {plan['emoji']} {plan['name']} · {plan['gb']} گیگ · {plan['days']} روز\n"
        f"💰 مبلغ: <b>{fmt_money(plan['price'])}</b>"
    )
    await callback.message.edit_text(text, reply_markup=payment_kb(order.id), parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data.startswith("back:plan:"))
async def cb_back_plan(callback: CallbackQuery) -> None:
    order_id = int(callback.data.split(":")[-1])
    async with SessionMaker() as session:
        order = await session.get(Order, order_id)
        if not order or order.user_id != callback.from_user.id:
            return await callback.answer("سفارش پیدا نشد", show_alert=True)

        # Purchase orders go back to the plan list. Renewal orders go back to renewal menu.
        if order.kind != "purchase":
            await session.delete(order)
            await session.commit()
            return await cb_renew(callback)

        data = {"sub_name": order.sub_name, "duration_days": order.duration_days, "auto_renew": order.auto_renew}
        await set_state(session, callback.from_user.id, "buy_wait_plan", data)
        await session.delete(order)
        await session.commit()
    await callback.message.edit_text(
        "🖋 لطفا اشتراک مورد نظر خود را انتخاب کنید:\n\n"
        "💡 تمامی اشتراک‌ها دارای تعداد کاربر نامحدود برای اتصال هستند.",
        reply_markup=plan_kb(data["duration_days"]),
        parse_mode="HTML",
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("pay:wallet:"))
async def cb_pay_wallet(callback: CallbackQuery) -> None:
    order_id = int(callback.data.split(":")[-1])
    async with SessionMaker() as session:
        user = await get_user(session, callback.from_user)
        order = await session.get(Order, order_id)
        if not order or order.user_id != user.id:
            return await callback.answer("سفارش پیدا نشد", show_alert=True)
        if user.balance < order.amount:
            text = (
                "❌ موجودی کیف پول شما کافی نیست.\n\n"
                f"💰 مبلغ سفارش: <b>{fmt_money(order.amount)}</b>\n"
                f"💳 موجودی شما: <b>{fmt_money(user.balance)}</b>\n\n"
                "برای شارژ حساب روی دکمه زیر بزنید."
            )
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="💳 شارژ حساب", callback_data="wallet:charge")],
                [InlineKeyboardButton(text="⬅️ بازگشت", callback_data=f"back:pay:{order_id}")],
            ])
            await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
            return await callback.answer()

    await callback.answer("در حال ساخت کانفیگ...", show_alert=False)
    try:
        result_text = await approve_order_and_fulfill(order_id, approved_by=callback.from_user.id, paid_by_wallet=True)
        await callback.message.edit_text(result_text, reply_markup=back_main_kb(), parse_mode="HTML", disable_web_page_preview=True)
    except Exception as exc:
        logger.exception("wallet purchase failed")
        await callback.message.answer(f"❌ خطا در ساخت کانفیگ: <code>{exc}</code>", parse_mode="HTML")


@dp.callback_query(F.data.startswith("back:pay:"))
async def cb_back_pay(callback: CallbackQuery) -> None:
    order_id = int(callback.data.split(":")[-1])
    async with SessionMaker() as session:
        order = await session.get(Order, order_id)
        if not order or order.user_id != callback.from_user.id:
            return await callback.answer("سفارش پیدا نشد", show_alert=True)
        plan = PLANS_BY_CALLBACK.get(order.plan_key or "")
        sub = await session.get(Subscription, order.subscription_id) if order.subscription_id else None

    details = ""
    if order.kind == "purchase":
        details = (
            f"📌 نام اشتراک: <code>{order.sub_name}</code>\n"
            f"📦 پلن: {plan['emoji'] if plan else ''} {plan['name'] if plan else ''} · {order.volume_gb} گیگ · {order.duration_days} روز\n"
        )
    elif order.kind == "renew_time":
        details = f"♻️ تمدید زمانی اشتراک <code>{sub.name if sub else order.subscription_id}</code> · {order.duration_days} روز\n"
    elif order.kind == "renew_volume":
        details = f"♻️ تمدید حجمی اشتراک <code>{sub.name if sub else order.subscription_id}</code> · {order.volume_gb} گیگ\n"

    text = (
        "🖋 روش پرداخت مورد نظر خود را انتخاب کنید:\n\n"
        f"{details}"
        f"💰 مبلغ: <b>{fmt_money(order.amount)}</b>"
    )
    await callback.message.edit_text(text, reply_markup=payment_kb(order.id), parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data.startswith("pay:card:"))
async def cb_pay_card(callback: CallbackQuery) -> None:
    order_id = int(callback.data.split(":")[-1])
    async with SessionMaker() as session:
        order = await session.get(Order, order_id)
        if not order or order.user_id != callback.from_user.id:
            return await callback.answer("سفارش پیدا نشد", show_alert=True)
        order.payment_method = "card"
        order.status = "pending_receipt"
        order.updated_at = now_utc()
        await session.commit()
    await show_card_payment(callback.message, order)
    await callback.answer()


async def show_card_payment(message: Message, order: Order) -> None:
    extra = ""
    if order.kind == "purchase":
        extra = (
            f"📌 نام اشتراک: <code>{order.sub_name}</code>\n"
            f"📦 حجم: <b>{order.volume_gb} گیگ</b>\n"
            f"⏳ مدت: <b>{order.duration_days} روز</b>\n"
        )
    elif order.kind == "wallet_charge":
        extra = "🔋 نوع درخواست: <b>شارژ کیف پول</b>\n"
    elif order.kind.startswith("renew"):
        extra = "♻️ نوع درخواست: <b>تمدید اشتراک</b>\n"

    text = (
        "💸 <b>پرداخت کارت به کارت</b>\n\n"
        f"{extra}"
        f"💰 مبلغ قابل پرداخت: <b>{fmt_money(order.amount)}</b>\n\n"
        f"🏦 بانک: <b>{BANK_NAME}</b>\n"
        f"💳 شماره کارت:\n<code>{CARD_NUMBER}</code>\n"
        f"👤 صاحب کارت: <b>{CARD_HOLDER}</b>\n\n"
        "⚠️ لطفاً مبلغ را دقیق واریز کنید. سپس روی «📤 ارسال رسید» بزنید و تصویر رسید را ارسال کنید."
    )
    if order.kind == "purchase":
        back_cb = f"back:pay:{order.id}"
    elif order.kind == "wallet_charge":
        back_cb = "main:wallet"
    else:
        back_cb = f"back:pay:{order.id}"
    await safe_edit_or_answer(message, text, send_receipt_kb(order.id, back_cb=back_cb))


@dp.callback_query(F.data.startswith("receipt:send:"))
async def cb_receipt_send(callback: CallbackQuery) -> None:
    order_id = int(callback.data.split(":")[-1])
    async with SessionMaker() as session:
        order = await session.get(Order, order_id)
        if not order or order.user_id != callback.from_user.id:
            return await callback.answer("سفارش پیدا نشد", show_alert=True)
        await set_state(session, callback.from_user.id, "wait_receipt", {"order_id": order_id})
    await callback.message.edit_text(
        "📤 لطفاً تصویر رسید پرداخت را ارسال کنید.\n\n"
        "می‌توانید عکس یا فایل ارسال کنید.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ بازگشت", callback_data=f"pay:card:{order_id}" if order.kind == "purchase" else "main:wallet")]]),
    )
    await callback.answer()


async def handle_receipt(message: Message, data: Dict[str, Any]) -> None:
    order_id = int(data.get("order_id"))
    file_id = None
    file_type = None
    if message.photo:
        file_id = message.photo[-1].file_id
        file_type = "photo"
    elif message.document:
        file_id = message.document.file_id
        file_type = "document"
    else:
        return await message.answer("❌ لطفاً رسید را به صورت عکس یا فایل ارسال کنید.")

    async with SessionMaker() as session:
        order = await session.get(Order, order_id)
        if not order or order.user_id != message.from_user.id:
            await clear_state(session, message.from_user.id)
            return await message.answer("سفارش پیدا نشد.", reply_markup=back_main_kb())
        order.receipt_file_id = file_id
        order.receipt_file_type = file_type
        order.status = "pending_admin"
        order.updated_at = now_utc()
        await session.commit()
        await clear_state(session, message.from_user.id)
        user = await session.get(User, order.user_id)

    caption = admin_order_caption(order, user)
    if file_type == "photo":
        await bot.send_photo(ADMIN_ID, file_id, caption=caption, reply_markup=admin_order_kb(order.id), parse_mode="HTML")
    else:
        await bot.send_document(ADMIN_ID, file_id, caption=caption, reply_markup=admin_order_kb(order.id), parse_mode="HTML")

    await message.answer(
        "✅ رسید شما ثبت شد و برای ادمین ارسال شد.\n"
        "پس از تایید، نتیجه همینجا اعلام می‌شود.",
        reply_markup=back_main_kb(),
    )


def admin_order_caption(order: Order, user: Optional[User]) -> str:
    uname = f"@{user.username}" if user and user.username else "-"
    parts = [
        "🧾 <b>رسید جدید برای بررسی</b>",
        f"🆔 سفارش: <code>{order.id}</code>",
        f"👤 کاربر: <code>{order.user_id}</code> {uname}",
        f"🔖 نوع: <code>{order.kind}</code>",
        f"💰 مبلغ: <b>{fmt_money(order.amount)}</b>",
    ]
    if order.kind == "purchase":
        parts += [
            f"📌 نام اشتراک: <code>{order.sub_name}</code>",
            f"📦 حجم: <b>{order.volume_gb} گیگ</b>",
            f"⏳ مدت: <b>{order.duration_days} روز</b>",
        ]
    elif order.kind == "wallet_charge":
        parts.append("🔋 درخواست: شارژ کیف پول")
    elif order.kind.startswith("renew"):
        parts.append(f"♻️ تمدید اشتراک ID: <code>{order.subscription_id}</code>")
        if order.kind == "renew_time":
            parts.append(f"⏳ افزایش زمان: <b>{order.duration_days} روز</b>")
        else:
            parts.append(f"📦 افزایش حجم: <b>{order.volume_gb} گیگ</b>")
    return "\n".join(parts)


# =============================
# Order fulfilment
# =============================
async def create_subscription_from_order(session: AsyncSession, order: Order) -> Subscription:
    email = make_xui_email(order.sub_name or "sub", order.user_id)
    expires_at = now_utc() + timedelta(days=int(order.duration_days or 30))
    total_bytes = int(order.volume_gb or 0) * 1024 * 1024 * 1024
    res = await xui.add_client(
        email=email,
        total_bytes=total_bytes,
        expiry_ms=dt_to_ms(expires_at),
        tg_id=order.user_id,
        comment=f"order:{order.id} user:{order.user_id}",
        inbound_id=INBOUND_ID,
    )
    link = res.get("link") or ""
    sub = Subscription(
        user_id=order.user_id,
        name=order.sub_name or email,
        xui_email=email,
        uuid=res.get("uuid"),
        sub_id=res.get("sub_id"),
        link=link,
        plan_key=order.plan_key,
        duration_days=int(order.duration_days or 30),
        volume_gb=int(order.volume_gb or 0),
        total_bytes=total_bytes,
        expires_at=expires_at,
        status="active",
        is_trial=False,
        auto_renew=order.auto_renew,
        order_id=order.id,
    )
    session.add(sub)
    await session.flush()
    return sub


async def approve_order_and_fulfill(order_id: int, approved_by: int, paid_by_wallet: bool = False) -> str:
    async with SessionMaker() as session:
        order = await session.get(Order, order_id)
        if not order:
            raise RuntimeError("Order not found")
        if order.status == "approved":
            return "این سفارش قبلاً تایید شده است."
        user = await session.get(User, order.user_id)
        if not user:
            raise RuntimeError("User not found")

        if paid_by_wallet:
            if user.balance < order.amount:
                raise RuntimeError("Wallet balance is not enough")

        if order.kind == "wallet_charge":
            user.balance += order.amount
            order.status = "approved"
            order.updated_at = now_utc()
            session.add(WalletTransaction(
                user_id=user.id,
                amount=order.amount,
                type="charge",
                status="done",
                order_id=order.id,
                description="شارژ کیف پول با تایید ادمین",
            ))
            await session.commit()
            await bot.send_message(user.id, f"✅ شارژ کیف پول شما تایید شد.\n💰 موجودی جدید: <b>{fmt_money(user.balance)}</b>", parse_mode="HTML")
            return "✅ شارژ کیف پول تایید شد."

        if paid_by_wallet:
            user.balance -= order.amount
            session.add(WalletTransaction(
                user_id=user.id,
                amount=-order.amount,
                type="purchase" if order.kind == "purchase" else "renew",
                status="done",
                order_id=order.id,
                description="پرداخت از کیف پول",
            ))

        if order.kind == "purchase":
            sub = await create_subscription_from_order(session, order)
            order.status = "approved"
            order.updated_at = now_utc()
            await session.commit()
            text = subscription_created_text(sub, order)
            await bot.send_message(order.user_id, text, parse_mode="HTML", disable_web_page_preview=True)
            return text

        if order.kind in ("renew_time", "renew_volume"):
            sub = await session.get(Subscription, order.subscription_id)
            if not sub or sub.user_id != order.user_id:
                raise RuntimeError("Subscription not found")
            if order.kind == "renew_time":
                add_days = int(order.duration_days or 0)
                await xui.bulk_adjust([sub.xui_email], add_days=add_days, add_bytes=0)
                base = sub.expires_at if sub.expires_at and sub.expires_at > now_utc() else now_utc()
                sub.expires_at = base + timedelta(days=add_days)
                sub.duration_days += add_days
            else:
                add_bytes = int(order.volume_gb or 0) * 1024 * 1024 * 1024
                await xui.bulk_adjust([sub.xui_email], add_days=0, add_bytes=add_bytes)
                sub.total_bytes += add_bytes
                sub.volume_gb += int(order.volume_gb or 0)
            sub.status = "active"
            sub.ended_at = None
            sub.updated_at = now_utc()
            order.status = "approved"
            order.updated_at = now_utc()
            await session.commit()
            text = (
                "✅ تمدید اشتراک شما تایید شد.\n\n"
                f"📌 اشتراک: <code>{sub.name}</code>\n"
                f"📦 حجم کل: <b>{sub.volume_gb} گیگ</b>\n"
                f"⏳ تاریخ انقضا: <code>{fmt_dt(sub.expires_at)}</code>"
            )
            await bot.send_message(order.user_id, text, parse_mode="HTML")
            return text

        raise RuntimeError(f"Unknown order kind: {order.kind}")


def subscription_created_text(sub: Subscription, order: Optional[Order] = None) -> str:
    header = "✅ پرداخت شما تایید شد. این هم کانفیگ شما:" if order else "✅ کانفیگ شما ساخته شد:"
    return (
        f"{header}\n\n"
        f"📌 نام اشتراک: <code>{sub.name}</code>\n"
        f"📦 حجم: <b>{bytes_to_gb_text(sub.total_bytes)}</b>\n"
        f"⏳ اعتبار تا: <code>{fmt_dt(sub.expires_at)}</code>\n\n"
        "🔗 لینک اتصال:\n"
        f"<code>{sub.link}</code>"
    )


@dp.callback_query(F.data.startswith("admin:approve:"))
async def cb_admin_approve(callback: CallbackQuery) -> None:
    if callback.from_user.id != ADMIN_ID:
        return await callback.answer("دسترسی ندارید", show_alert=True)
    order_id = int(callback.data.split(":")[-1])
    await callback.answer("در حال تایید...")
    try:
        result = await approve_order_and_fulfill(order_id, approved_by=callback.from_user.id)
        await callback.message.edit_caption((callback.message.caption or "") + "\n\n✅ تایید شد", reply_markup=None, parse_mode="HTML")
    except TelegramBadRequest:
        await callback.message.edit_text((callback.message.text or "") + "\n\n✅ تایید شد", reply_markup=None, parse_mode="HTML")
    except Exception as exc:
        logger.exception("admin approve failed")
        await callback.message.answer(f"❌ خطا در تایید: <code>{exc}</code>", parse_mode="HTML")


@dp.callback_query(F.data.startswith("admin:reject:"))
async def cb_admin_reject(callback: CallbackQuery) -> None:
    if callback.from_user.id != ADMIN_ID:
        return await callback.answer("دسترسی ندارید", show_alert=True)
    order_id = int(callback.data.split(":")[-1])
    async with SessionMaker() as session:
        await set_state(session, callback.from_user.id, "admin_wait_reject_reason", {"order_id": order_id})
    await callback.message.answer("📝 دلیل رد شدن این سفارش را ارسال کنید:", reply_markup=admin_reason_kb(order_id))
    await callback.answer()


@dp.callback_query(F.data.startswith("admin:cancel_reject:"))
async def cb_admin_cancel_reject(callback: CallbackQuery) -> None:
    if callback.from_user.id != ADMIN_ID:
        return await callback.answer("دسترسی ندارید", show_alert=True)
    async with SessionMaker() as session:
        await clear_state(session, callback.from_user.id)
    await callback.message.edit_text("لغو شد.")
    await callback.answer()


async def handle_admin_reject_reason(message: Message, data: Dict[str, Any]) -> None:
    if message.from_user.id != ADMIN_ID:
        return
    reason = message.text.strip() if message.text else "بدون توضیح"
    order_id = int(data.get("order_id"))
    async with SessionMaker() as session:
        order = await session.get(Order, order_id)
        if not order:
            await clear_state(session, ADMIN_ID)
            return await message.answer("سفارش پیدا نشد.")
        order.status = "rejected"
        order.reject_reason = reason
        order.updated_at = now_utc()
        await session.commit()
        await clear_state(session, ADMIN_ID)
    await bot.send_message(order.user_id, f"❌ درخواست شما رد شد.\n\n📝 دلیل رد شدن:\n{reason}")
    await message.answer("✅ دلیل رد شدن برای کاربر ارسال شد.")


# =============================
# Wallet
# =============================
@dp.callback_query(F.data == "main:wallet")
async def cb_wallet(callback: CallbackQuery) -> None:
    async with SessionMaker() as session:
        user = await get_user(session, callback.from_user)
        await clear_state(session, user.id)
    text = (
        f"💎 شناسه کاربری: <code>{user.id}</code>\n\n"
        f"💰 موجودی کیف پول: <b>{fmt_money(user.balance)}</b>\n\n"
        f"❗️ حداقل مبلغ مجاز برای افزایش موجودی <b>{fmt_money(MIN_WALLET_CHARGE)}</b> و حداکثر مبلغ مجاز <b>{fmt_money(MAX_WALLET_CHARGE)}</b> است\n\n"
        "💠 جهت افزایش موجودی کیف پول خود روی دکمه «💳 افزایش موجودی» کلیک کنید.\n\n"
        "💠 جهت انتقال موجودی کیف پول خود به یک اکانت تلگرامی دیگر روی دکمه «💸 انتقال موجودی» کلیک کنید."
    )
    await callback.message.edit_text(text, reply_markup=wallet_kb(), parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data == "wallet:charge")
async def cb_wallet_charge(callback: CallbackQuery) -> None:
    async with SessionMaker() as session:
        await get_user(session, callback.from_user)
        await set_state(session, callback.from_user.id, "wallet_wait_amount", {})
    await callback.message.edit_text(
        "💳 لطفاً مبلغ شارژ کیف پول را به تومان وارد کنید:\n\n"
        f"حداقل: <b>{fmt_money(MIN_WALLET_CHARGE)}</b>\n"
        f"حداکثر: <b>{fmt_money(MAX_WALLET_CHARGE)}</b>\n\n"
        "مثال: <code>200000</code>",
        reply_markup=charge_amount_back_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


async def handle_wallet_amount(message: Message) -> None:
    raw = (message.text or "").replace(",", "").strip()
    if not raw.isdigit():
        return await message.answer("❌ مبلغ باید عدد باشد. مثال: <code>200000</code>", parse_mode="HTML")
    amount = int(raw)
    if amount < MIN_WALLET_CHARGE or amount > MAX_WALLET_CHARGE:
        return await message.answer(f"❌ مبلغ باید بین {fmt_money(MIN_WALLET_CHARGE)} تا {fmt_money(MAX_WALLET_CHARGE)} باشد.")
    async with SessionMaker() as session:
        user = await get_user(session, message.from_user)
        order = Order(
            user_id=user.id,
            kind="wallet_charge",
            status="pending_receipt",
            amount=amount,
            payment_method="card",
        )
        session.add(order)
        await session.commit()
        await session.refresh(order)
        await clear_state(session, user.id)
    await show_card_payment(message, order)


@dp.callback_query(F.data == "wallet:transfer")
async def cb_wallet_transfer(callback: CallbackQuery) -> None:
    async with SessionMaker() as session:
        user = await get_user(session, callback.from_user)
        await set_state(session, user.id, "transfer_wait_user", {})
    await callback.message.edit_text(
        "💸 شناسه عددی کاربری که می‌خواهید به او انتقال بدهید را وارد کنید.\n\n"
        "توجه: آن کاربر باید حداقل یک بار ربات را /start کرده باشد.",
        reply_markup=wallet_kb(),
    )
    await callback.answer()


async def handle_transfer_user(message: Message) -> None:
    raw = (message.text or "").strip()
    if not raw.isdigit():
        return await message.answer("❌ شناسه کاربری باید عدد باشد.")
    target_id = int(raw)
    async with SessionMaker() as session:
        target = await session.get(User, target_id)
        if not target:
            return await message.answer("❌ این کاربر در ربات ثبت نشده. باید اول /start بزند.")
        await set_state(session, message.from_user.id, "transfer_wait_amount", {"target_id": target_id})
    await message.answer("💰 مبلغ انتقال را وارد کنید:")


async def handle_transfer_amount(message: Message, data: Dict[str, Any]) -> None:
    raw = (message.text or "").replace(",", "").strip()
    if not raw.isdigit():
        return await message.answer("❌ مبلغ باید عدد باشد.")
    amount = int(raw)
    if amount <= 0:
        return await message.answer("❌ مبلغ نامعتبر است.")
    target_id = int(data.get("target_id"))
    async with SessionMaker() as session:
        sender = await get_user(session, message.from_user)
        target = await session.get(User, target_id)
        if not target:
            return await message.answer("کاربر مقصد پیدا نشد.")
        if sender.balance < amount:
            return await message.answer("❌ موجودی شما کافی نیست.")
        sender.balance -= amount
        target.balance += amount
        session.add(WalletTransaction(user_id=sender.id, amount=-amount, type="transfer_out", description=f"to:{target_id}"))
        session.add(WalletTransaction(user_id=target.id, amount=amount, type="transfer_in", description=f"from:{sender.id}"))
        await clear_state(session, sender.id)
        await session.commit()
    await message.answer(f"✅ انتقال انجام شد.\n💰 مبلغ: <b>{fmt_money(amount)}</b>", parse_mode="HTML", reply_markup=back_main_kb())
    try:
        await bot.send_message(target_id, f"💸 مبلغ <b>{fmt_money(amount)}</b> از طرف کاربر <code>{sender.id}</code> به کیف پول شما اضافه شد.", parse_mode="HTML")
    except Exception:
        pass


# =============================
# Prices, subscriptions, renewals
# =============================
@dp.callback_query(F.data == "main:prices")
async def cb_prices(callback: CallbackQuery) -> None:
    lines = [f"🎟 <b>تعرفه‌های ربات {BOT_BRAND}:</b>", ""]
    for days in (30, 60):
        for p in PLAN_DEFS:
            lines.append(f"{p['emoji']} <b>{p['name']}</b> · {days} روزه · {p['gb']} گیگ · <b>{fmt_money(p['prices'][days])}</b>")
        if days == 30:
            lines.append("")
    await callback.message.edit_text("\n".join(lines), reply_markup=back_main_kb(), parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data == "main:subs")
async def cb_subs(callback: CallbackQuery) -> None:
    async with SessionMaker() as session:
        user = await get_user(session, callback.from_user)
        res = await session.execute(select(Subscription).where(Subscription.user_id == user.id, Subscription.status == "active").order_by(Subscription.created_at.desc()))
        subs = list(res.scalars())
    if not subs:
        await callback.message.edit_text("❌ در حال حاضر اکانت فعالی ندارید ابتدا یک اشتراک از بخش اشتراک‌ها تهیه کنید", reply_markup=back_main_kb())
        return await callback.answer()
    lines = ["⚡️ <b>اشتراک‌های فعال شما:</b>", ""]
    for i, sub in enumerate(subs, start=1):
        lines.append(
            f"{i}) 📌 <b>{sub.name}</b>\n"
            f"   📦 حجم: {bytes_to_gb_text(sub.total_bytes)}\n"
            f"   ⏳ انقضا: <code>{fmt_dt(sub.expires_at)}</code>\n"
            f"   🔗 لینک:\n<code>{sub.link}</code>\n"
        )
    await callback.message.edit_text("\n".join(lines), reply_markup=back_main_kb(), parse_mode="HTML", disable_web_page_preview=True)
    await callback.answer()


async def eligible_subs(session: AsyncSession, user_id: int) -> List[Subscription]:
    cutoff = now_utc() - timedelta(days=7)
    res = await session.execute(
        select(Subscription).where(
            Subscription.user_id == user_id,
            Subscription.status.in_(["active", "expired"]),
            Subscription.is_trial == False,  # noqa: E712
            Subscription.expires_at >= cutoff,
        ).order_by(Subscription.created_at.desc())
    )
    return list(res.scalars())


@dp.callback_query(F.data == "main:renew")
async def cb_renew(callback: CallbackQuery) -> None:
    async with SessionMaker() as session:
        user = await get_user(session, callback.from_user)
        subs = await eligible_subs(session, user.id)
    if not subs:
        text = (
            "❌ شما اشتراکی که واجد شرایط تمدید باشد ندارید.\n\n"
            "❕ توجه داشته باشید که اگر اشتراک فعالی دارید و در لیست تمدید اشتراک‌ها نیست به این معنی است که طبق الگوی مصرف اشتراک شما شرایط تمدید را ندارد.\n\n"
            "⚠️ اشتراک‌های منقضی شده فقط تا 7 روز پس از انقضا قابل تمدید می‌باشند."
        )
        await callback.message.edit_text(text, reply_markup=back_main_kb())
        return await callback.answer()
    rows = []
    for sub in subs:
        rows.append([InlineKeyboardButton(text=f"{sub.name} · {bytes_to_gb_text(sub.total_bytes)} · تا {fmt_dt(sub.expires_at)}", callback_data=f"renew:select:{sub.id}")])
    rows.append([InlineKeyboardButton(text="⬅️ بازگشت", callback_data="back:main")])
    await callback.message.edit_text("♻️ اشتراک مورد نظر برای تمدید را انتخاب کنید:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


@dp.callback_query(F.data.startswith("renew:select:"))
async def cb_renew_select(callback: CallbackQuery) -> None:
    sub_id = int(callback.data.split(":")[-1])
    await callback.message.edit_text("نوع تمدید را انتخاب کنید:", reply_markup=renew_root_for_sub_kb(sub_id))
    await callback.answer()


def renew_root_for_sub_kb(sub_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏳ تمدید زمانی", callback_data=f"renew:choose_time:{sub_id}"), InlineKeyboardButton(text="📦 تمدید حجمی", callback_data=f"renew:choose_volume:{sub_id}")],
        [InlineKeyboardButton(text="⬅️ بازگشت", callback_data="main:renew")],
    ])


@dp.callback_query(F.data.startswith("renew:choose_time:"))
async def cb_renew_choose_time(callback: CallbackQuery) -> None:
    sub_id = int(callback.data.split(":")[-1])
    await callback.message.edit_text("⏳ مدت تمدید را انتخاب کنید:", reply_markup=renew_days_kb(sub_id))
    await callback.answer()


@dp.callback_query(F.data.startswith("renew:choose_volume:"))
async def cb_renew_choose_volume(callback: CallbackQuery) -> None:
    sub_id = int(callback.data.split(":")[-1])
    await callback.message.edit_text("📦 حجم تمدید را انتخاب کنید:", reply_markup=renew_volume_kb(sub_id))
    await callback.answer()


@dp.callback_query(F.data.startswith("renew:time:") | F.data.startswith("renew:volume:"))
async def cb_renew_make_order(callback: CallbackQuery) -> None:
    parts = callback.data.split(":")
    typ = parts[1]
    sub_id = int(parts[2])
    value = int(parts[3])
    async with SessionMaker() as session:
        user = await get_user(session, callback.from_user)
        sub = await session.get(Subscription, sub_id)
        if not sub or sub.user_id != user.id:
            return await callback.answer("اشتراک پیدا نشد", show_alert=True)
        if typ == "time":
            amount = RENEW_TIME_PRICES[value]
            kind = "renew_time"
            order = Order(user_id=user.id, kind=kind, status="draft", amount=amount, duration_days=value, subscription_id=sub.id, payment_method=None)
            desc = f"⏳ تمدید زمانی {value} روز"
        else:
            amount = value * PRICE_PER_GB_RENEW
            kind = "renew_volume"
            order = Order(user_id=user.id, kind=kind, status="draft", amount=amount, volume_gb=value, subscription_id=sub.id, payment_method=None)
            desc = f"📦 تمدید حجمی {value} گیگ"
        session.add(order)
        await session.commit()
        await session.refresh(order)
    text = (
        "🖋 روش پرداخت مورد نظر خود را انتخاب کنید:\n\n"
        f"📌 اشتراک: <code>{sub.name}</code>\n"
        f"{desc}\n"
        f"💰 مبلغ: <b>{fmt_money(amount)}</b>"
    )
    await callback.message.edit_text(text, reply_markup=payment_kb(order.id), parse_mode="HTML")
    await callback.answer()


# =============================
# Free trial
# =============================
@dp.callback_query(F.data == "main:trial")
async def cb_trial(callback: CallbackQuery) -> None:
    async with SessionMaker() as session:
        user = await get_user(session, callback.from_user)
        if user.free_trial_used:
            await callback.message.edit_text("❌ شما قبلاً تست رایگان خود را دریافت کرده‌اید. هر کاربر فقط یک بار می‌تواند تست رایگان بگیرد.", reply_markup=back_main_kb())
            return await callback.answer()
        user.free_trial_used = True
        user.updated_at = now_utc()
        await session.commit()

    await callback.answer("در حال ساخت تست رایگان...")
    try:
        expires_at = now_utc() + timedelta(days=FREE_TRIAL_DAYS)
        sub_name = f"test{callback.from_user.id}"
        email = make_xui_email(sub_name, callback.from_user.id)
        res = await xui.add_client(
            email=email,
            total_bytes=FREE_TRIAL_BYTES,
            expiry_ms=dt_to_ms(expires_at),
            tg_id=callback.from_user.id,
            comment=f"free_trial user:{callback.from_user.id}",
            inbound_id=INBOUND_ID,
        )
        async with SessionMaker() as session:
            sub = Subscription(
                user_id=callback.from_user.id,
                name="FreeTest",
                xui_email=email,
                uuid=res.get("uuid"),
                sub_id=res.get("sub_id"),
                link=res.get("link"),
                plan_key="trial",
                duration_days=FREE_TRIAL_DAYS,
                volume_gb=0,
                total_bytes=FREE_TRIAL_BYTES,
                expires_at=expires_at,
                status="active",
                is_trial=True,
            )
            session.add(sub)
            await session.commit()
            await session.refresh(sub)
        text = (
            "🛰 <b>تست رایگان شما ساخته شد</b>\n\n"
            "📦 حجم: <b>200 مگ</b>\n"
            "⏳ مدت: <b>1 روز</b>\n\n"
            "🔗 لینک اتصال:\n"
            f"<code>{res.get('link')}</code>"
        )
        await callback.message.edit_text(text, reply_markup=back_main_kb(), parse_mode="HTML", disable_web_page_preview=True)
    except Exception as exc:
        logger.exception("trial creation failed")
        # Roll back free-trial flag if creation failed.
        async with SessionMaker() as session:
            user = await session.get(User, callback.from_user.id)
            if user:
                user.free_trial_used = False
                await session.commit()
        await callback.message.edit_text(f"❌ خطا در ساخت تست رایگان: <code>{exc}</code>", reply_markup=back_main_kb(), parse_mode="HTML")


# =============================
# State message handler
# =============================
@dp.message()
async def message_router(message: Message) -> None:
    if not message.from_user:
        return
    async with SessionMaker() as session:
        await get_user(session, message.from_user)
        state, data = await get_state(session, message.from_user.id)
    if state == "buy_wait_name":
        return await handle_buy_name(message)
    if state == "wait_receipt":
        return await handle_receipt(message, data)
    if state == "wallet_wait_amount":
        return await handle_wallet_amount(message)
    if state == "transfer_wait_user":
        return await handle_transfer_user(message)
    if state == "transfer_wait_amount":
        return await handle_transfer_amount(message, data)
    if state == "admin_wait_reject_reason":
        return await handle_admin_reject_reason(message, data)
    await message.answer("از منوی زیر انتخاب کنید:", reply_markup=main_menu_kb())


async def handle_buy_name(message: Message) -> None:
    name = clean_sub_name(message.text or "")
    if not SUB_NAME_RE.match(name):
        return await message.answer(
            "❌ نام اشتراک معتبر نیست.\n\n"
            "نام باید حداقل 3 کاراکتر باشد و فقط شامل حروف و اعداد انگلیسی باشد.\n"
            "مثال: <code>Aziz01</code>",
            parse_mode="HTML",
        )
    async with SessionMaker() as session:
        await set_state(session, message.from_user.id, "buy_wait_duration", {"sub_name": name, "auto_renew": False})
    await show_duration_step(message, {"sub_name": name, "auto_renew": False})


# =============================
# Cleanup task
# =============================
async def cleanup_loop() -> None:
    await asyncio.sleep(20)
    while True:
        try:
            await cleanup_subscriptions()
        except Exception:
            logger.exception("cleanup failed")
        await asyncio.sleep(3600)


async def cleanup_subscriptions() -> None:
    async with SessionMaker() as session:
        res = await session.execute(select(Subscription).where(Subscription.status.in_(["active", "expired"])))
        subs = list(res.scalars())
        for sub in subs:
            traffic = await xui.traffic(sub.xui_email)
            used = 0
            if traffic:
                used = int(traffic.get("up") or 0) + int(traffic.get("down") or 0)
            ended = False
            if now_utc() >= sub.expires_at:
                ended = True
            if sub.total_bytes > 0 and used >= sub.total_bytes:
                ended = True
            if ended and not sub.ended_at:
                sub.ended_at = now_utc()
                sub.status = "expired"
                sub.updated_at = now_utc()
                await session.flush()
            if ended:
                should_delete = False
                if sub.is_trial:
                    should_delete = True
                elif sub.ended_at and now_utc() >= sub.ended_at + timedelta(days=10):
                    should_delete = True
                if should_delete:
                    try:
                        await xui.delete_client(sub.xui_email, keep_traffic=False)
                    except Exception as exc:
                        logger.warning("delete client failed %s: %s", sub.xui_email, exc)
                    sub.status = "deleted"
                    sub.updated_at = now_utc()
        await session.commit()


# =============================
# Startup
# =============================
async def validate_config() -> None:
    missing = []
    for k, v in {
        "BOT_TOKEN": BOT_TOKEN,
        "ADMIN_ID": ADMIN_ID,
        "XUI_BASE_URL": XUI_BASE_URL,
        "XUI_API_TOKEN": XUI_API_TOKEN,
        "PUBLIC_HOST": PUBLIC_HOST,
    }.items():
        if not v:
            missing.append(k)
    if missing:
        raise RuntimeError("Missing env vars: " + ", ".join(missing))
    inbound = await xui.get_inbound(INBOUND_ID)
    logger.info("Connected to 3X-UI inbound=%s port=%s", inbound.get("remark"), inbound.get("port"))


async def main() -> None:
    await init_db()
    await validate_config()
    asyncio.create_task(cleanup_loop())
    logger.info("Bot started")
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped")
