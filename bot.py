"""Telegram-магазин, который продаёт цифровые товары за Telegram Stars.

Типы товаров (products.json):
  - invite : одноразовая ссылка-приглашение в закрытый канал (бот должен быть админом канала);
  - file   : отправка файла (гайд, пресет, архив и т.п.);
  - link   : выдача ссылки/доступа кнопкой.

Запуск:  python bot.py   (токен и админы — в .env, см. .env.example)
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    MenuButtonWebApp,
    Message,
    PreCheckoutQuery,
    WebAppInfo,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

import dbsync
import game
import webapp as game_webapp

logger = logging.getLogger("stars_shop")

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
PRODUCTS_PATH = BASE_DIR / "products.json"
DB_PATH = BASE_DIR / "shop.db"


def _resolve_data_dir(base: Path) -> Path:
    """Папка для изменяемых данных (SQLite). DATA_DIR=/data — например, диск на Render."""
    raw = os.getenv("DATA_DIR", "").strip()
    if not raw:
        return base
    data_dir = Path(raw)
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        logger.warning("Не удалось создать DATA_DIR=%s — данные сохраняются в %s", raw, base)
        return base
    return data_dir


DATA_DIR = _resolve_data_dir(BASE_DIR)


def _resolve_db_path(base: Path, data_dir: Path) -> Path:
    """Путь к SQLite: DB_PATH (файл) > DATA_DIR/shop.db > корень проекта."""
    raw = os.getenv("DB_PATH", "").strip()
    if raw:
        target = Path(raw)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return target
    return data_dir / "shop.db"


DB_PATH = _resolve_db_path(BASE_DIR, DATA_DIR)
# Игра и магазин живут в одной базе — подхватываем путь до первого запроса.
game.DB_PATH = DB_PATH

PAYLOAD_PREFIX = "shop:"
PRODUCT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------


def load_env(path: Path) -> None:
    """Минимальный загрузчик .env (без внешних зависимостей)."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_env(ENV_PATH)

ADMIN_CONTACT = os.getenv("ADMIN_CONTACT", "").strip()


def parse_admin_ids(raw: str) -> set[int]:
    result: set[int] = set()
    for chunk in raw.replace(";", ",").split(","):
        chunk = chunk.strip()
        if chunk.lstrip("-").isdigit():
            result.add(int(chunk))
    return result


ADMIN_IDS: set[int] = parse_admin_ids(os.getenv("ADMIN_IDS", ""))


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


# --- Мини-приложение «Star Forge» ------------------------------------
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
BOT_USERNAME = ""


def app_url(tab: str | None = None) -> str:
    """Ссылка на Mini App; tab открывает нужный экран/модалку."""
    if not WEBAPP_URL:
        return ""
    if not tab:
        return WEBAPP_URL
    return f"{WEBAPP_URL}/?tab={quote(tab)}"
# В облаке (Render и т.п.) порт приходит в PORT, локально — WEB_HOST/WEB_PORT.
_cloud_port = os.getenv("PORT", "").strip()
WEB_HOST = os.getenv("WEB_HOST", "0.0.0.0" if _cloud_port else "127.0.0.1").strip() or ("0.0.0.0" if _cloud_port else "127.0.0.1")
try:
    WEB_PORT = int(_cloud_port or os.getenv("WEB_PORT", "8080"))
except ValueError:
    WEB_PORT = 8080
GAME_PAYLOAD_PREFIX = game_webapp.GAME_PAYLOAD_PREFIX


# ---------------------------------------------------------------------------
# Товары
# ---------------------------------------------------------------------------


@dataclass
class Product:
    id: str
    title: str
    description: str
    price: int
    kind: str  # invite | file | link
    channel_id: int | None = None
    member_limit: int = 1
    path: str | None = None
    url: str | None = None
    caption: str = ""


def load_products(path: Path) -> dict[str, Product]:
    if not path.exists():
        logger.warning("Файл %s не найден — каталог будет пуст", path)
        return {}
    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"products.json содержит ошибку JSON: {exc}")
    if not isinstance(raw, list):
        raise SystemExit("products.json должен содержать список товаров: [ {...}, {...} ]")

    products: dict[str, Product] = {}
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            logger.warning("Товар #%d пропущен: ожидается объект {...}", index)
            continue
        pid = str(item.get("id", "")).strip()
        if not PRODUCT_ID_RE.match(pid):
            logger.warning("Товар #%d пропущен: id — только латиница/цифры/_/- (до 32 символов)", index)
            continue
        if pid in products:
            logger.warning("Товар #%d пропущен: id %r уже занят", index, pid)
            continue

        title = str(item.get("title", "")).strip()
        description = str(item.get("description", "")).strip()
        kind = str(item.get("kind", "")).strip().lower()
        try:
            price = int(item.get("price"))
        except (TypeError, ValueError):
            logger.warning("Товар %s пропущен: price должен быть целым числом (в звёздах)", pid)
            continue
        if not title or not description or price <= 0 or kind not in ("invite", "file", "link"):
            logger.warning(
                "Товар %s пропущен: нужны title, description, price > 0 и kind = invite|file|link",
                pid,
            )
            continue

        product = Product(id=pid, title=title, description=description, price=price, kind=kind)

        if kind == "invite":
            try:
                product.channel_id = int(item.get("channel_id"))
                product.member_limit = max(1, int(item.get("member_limit", 1)))
            except (TypeError, ValueError):
                logger.warning(
                    "Товар %s пропущен: для kind=invite нужен числовой channel_id (например -1001234567890)",
                    pid,
                )
                continue
        elif kind == "file":
            file_path = str(item.get("path", "")).strip()
            if not file_path:
                logger.warning("Товар %s пропущен: для kind=file нужен path (путь к файлу)", pid)
                continue
            product.path = file_path
            if not (BASE_DIR / file_path).is_file():
                logger.warning("Товар %s: файл %s не найден — выдача упадёт", pid, BASE_DIR / file_path)
        elif kind == "link":
            url = str(item.get("url", "")).strip()
            if not url.startswith(("http://", "https://")):
                logger.warning("Товар %s пропущен: для kind=link нужен url, начинающийся с http(s)://", pid)
                continue
            product.url = url
            product.caption = str(item.get("caption", "")).strip()

        products[pid] = product

    logger.info("Загружено товаров: %d (%s)", len(products), ", ".join(products) or "пусто")
    return products


PRODUCTS: dict[str, Product] = load_products(PRODUCTS_PATH)


# ---------------------------------------------------------------------------
# База данных (SQLite)
# ---------------------------------------------------------------------------


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
        if conn.total_changes:
            dbsync.mark_dirty()
    finally:
        conn.close()


def init_db() -> None:
    with db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS purchases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                product_id TEXT NOT NULL,
                product_title TEXT NOT NULL,
                amount INTEGER NOT NULL,
                charge_id TEXT NOT NULL UNIQUE,
                delivered INTEGER NOT NULL DEFAULT 0,
                refunded INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_purchases_user ON purchases(user_id)")


def add_purchase(user_id: int, product_id: str, title: str, amount: int, charge_id: str) -> bool:
    """Сохраняет покупку. False — если заказ с таким charge_id уже записан."""
    with db() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO purchases "
            "(user_id, product_id, product_title, amount, charge_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, product_id, title, amount, charge_id, int(time.time())),
        )
        return cur.rowcount > 0


def get_purchase_by_charge(charge_id: str) -> sqlite3.Row | None:
    with db() as conn:
        return conn.execute("SELECT * FROM purchases WHERE charge_id = ?", (charge_id,)).fetchone()


def get_purchase_by_id(purchase_id: int) -> sqlite3.Row | None:
    with db() as conn:
        return conn.execute("SELECT * FROM purchases WHERE id = ?", (purchase_id,)).fetchone()


def set_delivered(charge_id: str, delivered: bool) -> None:
    with db() as conn:
        conn.execute(
            "UPDATE purchases SET delivered = ? WHERE charge_id = ?",
            (1 if delivered else 0, charge_id),
        )


def mark_refunded(charge_id: str) -> None:
    with db() as conn:
        conn.execute("UPDATE purchases SET refunded = 1 WHERE charge_id = ?", (charge_id,))


def get_user_purchases(user_id: int, limit: int = 15) -> list[sqlite3.Row]:
    with db() as conn:
        return conn.execute(
            "SELECT * FROM purchases WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()


def get_recent_purchases(limit: int = 5) -> list[sqlite3.Row]:
    with db() as conn:
        return conn.execute("SELECT * FROM purchases ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def get_stats() -> sqlite3.Row:
    day_ago = int(time.time()) - 86400
    with db() as conn:
        return conn.execute(
            """
            SELECT
                COUNT(*) AS count,
                COALESCE(SUM(amount), 0) AS total,
                COALESCE(SUM(CASE WHEN refunded = 1 THEN 1 ELSE 0 END), 0) AS refunds,
                COALESCE(SUM(CASE WHEN refunded = 0 THEN amount ELSE 0 END), 0) AS net,
                COALESCE(SUM(CASE WHEN created_at >= ? AND refunded = 0 THEN 1 ELSE 0 END), 0) AS day_count,
                COALESCE(SUM(CASE WHEN created_at >= ? AND refunded = 0 THEN amount ELSE 0 END), 0) AS day_total
            FROM purchases
            """,
            (day_ago, day_ago),
        ).fetchone()


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------


def esc(value: Any) -> str:
    return html.escape(str(value), quote=False)


def truncate(value: str, limit: int) -> str:
    value = " ".join(str(value).split())
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def fmt_stars(amount: int) -> str:
    return f"{int(amount):,}".replace(",", " ")


def make_payload(product_id: str) -> str:
    return f"{PAYLOAD_PREFIX}{product_id}"


def parse_payload(payload: str | None) -> str | None:
    if payload and payload.startswith(PAYLOAD_PREFIX):
        return payload[len(PAYLOAD_PREFIX):]
    return None


def catalog_text() -> str:
    if not PRODUCTS:
        return "🛒 <b>Каталог</b>\n\nПока пусто — товары скоро появятся ✨"
    lines = ["🛒 <b>Каталог</b>", ""]
    for product in PRODUCTS.values():
        lines.append(f"• 🛍️ <b>{esc(product.title)}</b> — {fmt_stars(product.price)} ⭐")
    lines += ["", "Нажми на товар, чтобы посмотреть описание и купить."]
    return "\n".join(lines)


def product_text(product: Product) -> str:
    return (
        f"🛍️ <b>{esc(product.title)}</b>\n\n"
        f"{esc(product.description)}\n\n"
        f"💎 Цена: <b>{fmt_stars(product.price)} ⭐</b>\n"
        f"<i>Оплата проходит прямо в Telegram через Stars ⭐. Нажимая «Купить», "
        f"ты соглашаешься с условиями (/terms).</i>"
    )


# ---------------------------------------------------------------------------
# Клавиатуры
# ---------------------------------------------------------------------------


def main_menu_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if WEBAPP_URL:
        kb.button(text="🚀 Открыть Star Forge", web_app=WebAppInfo(url=WEBAPP_URL))
    kb.button(text="👤 Мой профиль", callback_data="profile")
    kb.button(text="🏆 Зал славы", callback_data="top")
    kb.button(text="🤝 Пригласить друга", callback_data="invite")
    kb.button(text="🛒 Каталог", callback_data="catalog")
    kb.button(text="📦 Мои покупки", callback_data="purchases")
    kb.button(text="💬 Помощь", callback_data="help")
    kb.adjust(1, 2, 2, 2) if WEBAPP_URL else kb.adjust(2, 2, 2)
    return kb.as_markup()


def game_kb(with_menu: bool = False) -> InlineKeyboardMarkup | None:
    rows: list[list[InlineKeyboardButton]] = []
    if WEBAPP_URL:
        rows.append([InlineKeyboardButton(text="🔥 Играть в Star Forge", web_app=WebAppInfo(url=app_url()))])
        rows.append(
            [
                InlineKeyboardButton(text="⚒️ Прокачка", web_app=WebAppInfo(url=app_url("upgrades"))),
                InlineKeyboardButton(text="🎁 Ларцы", web_app=WebAppInfo(url=app_url("shop"))),
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(text="📜 Задания", web_app=WebAppInfo(url=app_url("quests"))),
                InlineKeyboardButton(text="🏆 Зал славы", web_app=WebAppInfo(url=app_url("top"))),
            ]
        )
        rows.append([InlineKeyboardButton(text="👤 Профиль и приглашения", web_app=WebAppInfo(url=app_url("profile")))])
    if with_menu:
        rows.append([InlineKeyboardButton(text="↩️ В меню", callback_data="menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def game_text() -> str:
    text = (
        "🏆 <b>Star Forge</b> — космическая кузница прямо в Telegram!\n\n"
        "Куй звёздную пыль на наковальне, лови идеальные удары и входи в <b>Пекло 🔥 ×5</b>.\n"
        "Прокачивай Молот, Горнило, Наковальню и Меха — горнило кует, даже пока тебя нет.\n"
        "Открывай ларцы 🎁 за искры и собирай 12 уникальных артефактов.\n"
        "Совершай Сверхновые 🌠, лови метеоры ☄️ и поднимайся в Зале славы 🏆.\n\n"
    )
    if WEBAPP_URL:
        text += (
            "Внутри Mini App: тапы, прокачка, ларцы, задания, ежедневные награды, "
            "Зал славы и приглашения друзей.\n\n"
            "Жми кнопку ниже — игра откроется прямо в Telegram."
        )
    else:
        text += (
            "Игра ещё не подключена: администратору нужно указать <code>WEBAPP_URL</code> "
            "(HTTPS-адрес игрового сервера) в <code>.env</code> и перезапустить бота.\n"
            "Сервер игры запускается автоматически вместе с ботом на порту <code>WEB_PORT</code>."
        )
    return text


def catalog_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for product in PRODUCTS.values():
        kb.button(
            text=f"🛍️ {product.title} · {fmt_stars(product.price)} ⭐",
            callback_data=f"product:{product.id}",
        )
    kb.button(text="↩️ В меню", callback_data="menu")
    kb.adjust(1)
    return kb.as_markup()


def product_kb(product: Product) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=f"⭐ Купить за {fmt_stars(product.price)} ⭐", callback_data=f"buy:{product.id}")
    kb.button(text="📄 Условия покупки", callback_data="terms")
    kb.button(text="🛒 В каталог", callback_data="catalog")
    kb.adjust(1)
    return kb.as_markup()


def terms_text() -> str:
    contact = ADMIN_CONTACT or "администратор бота"
    return (
        "📄 <b>Условия использования</b>\n\n"
        "1. Бот продаёт цифровые товары и услуги (доступы, файлы, ссылки) за Telegram Stars ⭐.\n"
        "2. Товар считается доставленным в момент отправки ботом файла, ссылки или доступа в чат покупателя.\n"
        "3. После доставки цифровой товар обмену не подлежит. Если товар не пришёл или не работает — "
        "напиши в поддержку 💬, мы выдадим его заново или вернём Stars.\n"
        "4. Персональные ссылки и доступы нельзя передавать третьим лицам.\n"
        "5. Оплата товара означает согласие с этими условиями.\n\n"
        f"💬 Вопросы и поддержка: {esc(contact)}"
    )


def support_text() -> str:
    contact = ADMIN_CONTACT or "администратору бота"
    return (
        "💬 <b>Поддержка</b>\n\n"
        f"Вопросы по кузнице, игре и оплате — пиши: {esc(contact)}.\n\n"
        "• 🎁 Донат и покупки звёзд идут прямо в игре: «Лавка» → «Поддержи кузницу».\n"
        "• ↩️ Искры не пришли после доната — пришли номер заказа из «📦 Мои покупки».\n"
        "• 📄 Условия — /terms.\n\n"
        "<i>Поддержка Telegram не разбирает споры по платежам внутри ботов — "
        "это делает продавец.</i>"
    )


def pay_support_text() -> str:
    contact = ADMIN_CONTACT or "администратору бота"
    return (
        "⭐ <b>Платежи и звёзды</b>\n\n"
        "Все покупки и донаты идут через <b>Telegram Stars ⭐</b>. Если звёзды не зачислились "
        "или вышла ошибка:\n\n"
        f"1. Напиши {esc(contact)} и укажи номер заказа из «📦 Мои покупки».\n"
        "2. Мы проверим платёж и начислим звёзды или оформим возврат на твой баланс.\n\n"
        "Возврат оформляется через Telegram Payments API и приходит на баланс Stars покупателя."
    )


def welcome_text() -> str:
    return (
        "✨ <b>Star Forge</b> — космическая кузница звёзд в Telegram\n\n"
        "Добро пожаловать! Здесь ты выковываешь звёздную пыль из звездолётного лома, "
        "решаешь астро-ребусы и покупаешь звёзды за <b>Telegram Stars ⭐</b> — без карт и сторонних сайтов.\n\n"
        "Что внутри:\n"
        "• 🔥 <b>Кузня</b> — куй звёзды, собирай артефакты и взлетай к Сверхновой;\n"
        "• 🎁 <b>Донат в Мини-приложении</b> — «Лавка» → «Поддержи кузницу»: покупаешь звёзды и получаешь искры в подарок;\n"
        "• 👤 <b>Профиль</b> — твой ранг, статистика и приглашения;\n"
        "• 🏆 <b>Зал славы</b> — лучшие кузнецы вселенной;\n"
        "• 🤝 <b>Пригласить друга</b> — бонусные искры ✨ тебе и другу;\n"
        "• 📦 <b>Мои покупки</b> — все заказы и чеки.\n\n"
        "Жми «🚀 Открыть Star Forge» или выбери раздел ниже."
    )


def help_text() -> str:
    contact = ADMIN_CONTACT or "администратору бота"
    return (
        "💬 <b>Помощь</b>\n\n"
        "• 💳 Оплата идёт через <b>Telegram Stars ⭐</b> — внутреннюю валюту Telegram, карта не нужна.\n"
        "• 🎁 Донат и покупки звёзд — в игре: «Лавка» → «Поддержи кузницу», начисление приходит мгновенно.\n"
        "• 📦 Все свои заказы и чеки можно открыть в разделе «📦 Мои покупки».\n"
        "• ↩️ Возврат или проблема с оплатой — /paysupport, другие вопросы — /support.\n"
        "• 📄 Условия покупки — /terms.\n\n"
        "🔥 <b>Star Forge</b>\n"
        "• 🎮 /game — открыть игру; 👤 /profile — профиль, 🏆 /top — Зал славы, 🤝 /invite — пригласить друга.\n"
        "• ✨ Искры, 🎁 ларцы и бусты покупаются за Telegram Stars и зачисляются мгновенно.\n"
        "• 🤝 За каждого нового друга по ссылке: тебе <b>+150 искр</b>, другу <b>+100 искр</b>.\n"
        f"• 💬 Вопросы и проблемы с заказом — напиши {esc(contact)}."
    )


def _fmt_float(value: Any) -> str:
    try:
        return f"{float(value):,.1f}".replace(",", " ")
    except (TypeError, ValueError):
        return "0"


def profile_view(
    user_id: int, first_name: str | None = None, username: str | None = None
) -> tuple[str, InlineKeyboardMarkup]:
    state = game.get_state(user_id, first_name=first_name, username=username)
    board = game.get_leaderboard(user_id, limit=1)
    p = state["player"]
    stats = state["stats"]
    me = board.get("me") or {}
    total_players = int(board.get("total_players") or 0)
    name = esc(p.get("name") or first_name or "Безымянный кузнец")
    uname = str(p.get("username") or username or "").strip()
    rank = me.get("rank")
    rank_text = f"#{int(rank)} из {total_players}" if rank else "пока без ранга"
    artifacts_count = len(state.get("artifacts") or {})
    lines = [
        "👤 <b>Профиль кузнеца</b>",
        "",
        f"⭐ <b>{name}</b>" + (f" · @{esc(uname)}" if uname else ""),
        f"🏆 Место в Зале славы: <b>{rank_text}</b>",
        "",
        f"💨 Пыль: <b>{fmt_stars(p['dust'])}</b>",
        f"✨ Искры: <b>{fmt_stars(p['sparks'])}</b>",
        f"🌌 Всего пыли добыто: <b>{fmt_stars(p['total_dust'])}</b>",
        f"🌠 Сверхновых: <b>{int(p['prestige_count'])}</b>",
        f"🎁 Артефактов собрано: <b>{artifacts_count}</b>",
        f"🤝 Приглашено друзей: <b>{int(p.get('referral_count') or 0)}</b>",
        "",
        f"⚒️ Сила удара: <b>{_fmt_float(stats.get('tap_power'))}</b> · "
        f"пассивный доход: <b>{_fmt_float(stats.get('idle_rate'))}/с</b>",
        f"👊 Ударов: <b>{fmt_stars(p['taps'])}</b> · 💥 критов: <b>{fmt_stars(p['crits'])}</b> · "
        f"🎁 ларцов: <b>{int(p['chests_opened'])}</b>",
    ]
    rows: list[list[InlineKeyboardButton]] = []
    if WEBAPP_URL:
        rows.append([InlineKeyboardButton(text="🚀 Открыть профиль в игре", web_app=WebAppInfo(url=app_url("profile")))])
    rows.append(
        [
            InlineKeyboardButton(text="🤝 Пригласить друга", callback_data="invite"),
            InlineKeyboardButton(text="🏆 Зал славы", callback_data="top"),
        ]
    )
    rows.append([InlineKeyboardButton(text="↩️ В меню", callback_data="menu")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def top_view(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    board = game.get_leaderboard(user_id, limit=10)
    top = board.get("top") or []
    me = board.get("me")
    total_players = int(board.get("total_players") or 0)
    lines = ["🏆 <b>Зал славы</b>", "", f"Лучшие кузнецы вселенной 🌌 · игроков: <b>{total_players}</b>", ""]
    if not top:
        lines.append("Пока пусто — стань первым, кто зажжёт свою звезду! ✨")
    else:
        for row in top:
            mark = " ← ты 👈" if row.get("me") else ""
            name = esc(row.get("name") or "Безымянный кузнец")
            prestige = int(row.get("prestige_count") or 0)
            extra = f" · 🌠 {prestige}" if prestige else ""
            lines.append(
                f"{int(row['rank'])}. <b>{name}</b> — {fmt_stars(row['total_dust'])} пыли 💨{extra}{mark}"
            )
    if me and not any(row.get("me") for row in top):
        lines += ["", f"Ты: <b>#{int(me['rank'])}</b> · {fmt_stars(me['total_dust'])} пыли 💨"]
    elif not me:
        lines += ["", "Тебя пока нет в рейтинге — открой игру и сделай первый удар! 🔨"]
    rows: list[list[InlineKeyboardButton]] = []
    if WEBAPP_URL:
        rows.append([InlineKeyboardButton(text="🚀 Открыть Зал славы", web_app=WebAppInfo(url=app_url("top")))])
    rows.append(
        [
            InlineKeyboardButton(text="🔄 Обновить", callback_data="top"),
            InlineKeyboardButton(text="↩️ В меню", callback_data="menu"),
        ]
    )
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def invite_view(
    user_id: int, first_name: str | None = None, username: str | None = None
) -> tuple[str, InlineKeyboardMarkup]:
    state = game.get_state(user_id, first_name=first_name, username=username)
    invited = int(state["player"].get("referral_count") or 0)
    bot_username = (BOT_USERNAME or "startforgebot").lstrip("@")
    link = f"https://t.me/{bot_username}?start=ref_{user_id}"
    share_text = "Куй звёзды в Star Forge! Открывай игру по ссылке — бонусные искры новым игрокам."
    share_url = (
        f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(share_text, safe='')}"
    )
    lines = [
        "🤝 <b>Пригласи друга в Star Forge</b>",
        "",
        f"За каждого нового игрока по твоей ссылке ты получаешь <b>+{game.REFERRAL_REFERRER_BONUS} искр ✨</b>, "
        f"а друг — <b>+{game.REFERRAL_BONUS} искр ✨</b> на старт.",
        "",
        "🔗 Твоя ссылка:",
        f"<code>{esc(link)}</code>",
        "",
        f"👥 Уже приглашено друзей: <b>{invited}</b>",
        "",
        "<i>Бонус действует один раз и только для новых игроков.</i>",
    ]
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="📤 Поделиться ссылкой", url=share_url)],
    ]
    if WEBAPP_URL:
        rows.append([InlineKeyboardButton(text="🚀 Открыть игру", web_app=WebAppInfo(url=app_url("profile")))])
    rows.append(
        [
            InlineKeyboardButton(text="🔄 Обновить", callback_data="invite"),
            InlineKeyboardButton(text="↩️ В меню", callback_data="menu"),
        ]
    )
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def purchases_view(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    rows = get_user_purchases(user_id)
    kb = InlineKeyboardBuilder()
    if not rows:
        text = "📦 <b>Мои покупки</b>\n\nПока пусто. Загляни в каталог 🛒 — там всё самое интересное ✨"
    else:
        lines = ["📦 <b>Мои покупки</b>", ""]
        for index, row in enumerate(rows, 1):
            date = time.strftime("%d.%m.%Y %H:%M", time.localtime(row["created_at"]))
            status = " ↩️ возврат" if row["refunded"] else ""
            lines.append(
                f"{index}. <b>{esc(row['product_title'])}</b> — "
                f"{fmt_stars(row['amount'])} ⭐ · {date} {status} · заказ №{row['id']}"
            )
            if not row["refunded"] and row["product_id"] in PRODUCTS:
                kb.button(
                    text=f"📥 Получить: {truncate(row['product_title'], 24)}",
                    callback_data=f"redeliver:{row['id']}",
                )
        lines += ["", "Нажми на кнопку, чтобы получить товар повторно."]
        text = "\n".join(lines)

    kb.button(text="🛒 В каталог", callback_data="catalog")
    kb.button(text="↩️ В меню", callback_data="menu")
    kb.adjust(1)
    return text, kb.as_markup()


def build_stats_text() -> str:
    stats = get_stats()
    recent = get_recent_purchases()
    lines = [
        "📊 <b>Статистика магазина</b>",
        "",
        f"🛍️ Продаж: <b>{stats['count']}</b> (↩️ возвратов: {stats['refunds']})",
        f"💰 Заработано всего: <b>{fmt_stars(stats['total'])} ⭐</b>",
        f"✅ Чистыми (без возвратов): <b>{fmt_stars(stats['net'])} ⭐</b>",
        f"📅 За 24 часа: <b>{stats['day_count']}</b> продаж · {fmt_stars(stats['day_total'])} ⭐",
    ]
    if recent:
        lines += ["", "🧾 <b>Последние продажи</b>"]
        for row in recent:
            date = time.strftime("%d.%m %H:%M", time.localtime(row["created_at"]))
            delivered = "⚠️" if not row["delivered"] and not row["refunded"] else ""
            lines.append(
                f"• {date} — {esc(row['product_title'])} — {fmt_stars(row['amount'])} ⭐ "
                f"— <code>{esc(row['charge_id'])}</code>{delivered}"
            )
        lines += ["", "Возврат: <code>/refund &lt;charge_id&gt;</code>"]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Выдача товара и уведомления
# ---------------------------------------------------------------------------


async def deliver(bot: Bot, user_id: int, product: Product) -> None:
    """Выдаёт товар покупателю. Бросает исключение, если выдача не удалась."""
    if product.kind == "invite":
        if product.channel_id is None:
            raise ValueError("channel_id не настроен")
        link = await bot.create_chat_invite_link(
            chat_id=product.channel_id,
            member_limit=product.member_limit,
            name=f"shop-{user_id}"[:32],
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="🔑 Войти в закрытый канал", url=link.invite_link)]]
        )
        await bot.send_message(
            user_id,
            f"✅ <b>Оплата получена!</b>\n\n"
            f"🛍️ <b>{esc(product.title)}</b>\n\n"
            f"🔗 Твоя персональная ссылка для входа:\n{esc(link.invite_link)}\n\n"
            f"<i>⚠️ Ссылка одноразовая — не пересылай её другим.</i>",
            reply_markup=kb,
        )
    elif product.kind == "file":
        file_path = (BASE_DIR / str(product.path)).resolve()
        if not file_path.is_file():
            raise FileNotFoundError(f"файл не найден: {file_path}")
        await bot.send_document(
            user_id,
            FSInputFile(file_path),
            caption=(
                f"✅ <b>Оплата получена!</b>\n\n"
                f"🛍️ <b>{esc(product.title)}</b>\n\n"
                f"📎 Файл — во вложении. Спасибо за покупку! 💜"
            ),
        )
    elif product.kind == "link":
        if not product.url:
            raise ValueError("url не настроен")
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="🔗 Открыть доступ", url=product.url)]]
        )
        await bot.send_message(
            user_id,
            f"✅ <b>Оплата получена!</b>\n\n"
            f"🛍️ <b>{esc(product.title)}</b>\n\n"
            f"{esc(product.caption or 'Твой доступ готов — жми кнопку ниже: 🔗')}",
            reply_markup=kb,
        )
    else:
        raise ValueError(f"неизвестный тип товара: {product.kind}")


async def notify_admins(bot: Bot, text: str) -> None:
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, text)
        except TelegramAPIError:
            logger.warning("Не удалось уведомить админа %s", admin_id)


def sale_notification(
    *,
    customer: Any,
    product_title: str,
    amount: int,
    charge_id: str,
    delivered: bool,
    error: str = "",
) -> str:
    name = esc(customer.full_name) if customer else "—"
    username = f"@{customer.username}" if customer and customer.username else "без username"
    uid = customer.id if customer else 0
    if delivered:
        head = "💰 <b>Новая продажа!</b>"
        status = "✅ Выдача: автоматически"
    else:
        head = "⚠️ <b>Оплата прошла, но автовыдача не удалась!</b>"
        status = (
            f"📄 Причина: <code>{esc(truncate(error, 200))}</code>\n"
            f"🛠 Свяжись с покупателем и выдай товар вручную "
            f"(↩️ возврат: <code>/refund {esc(charge_id)}</code>)."
        )
    return (
        f"{head}\n\n"
        f"🛍️ {esc(product_title)}\n"
        f"⭐ {fmt_stars(amount)} ⭐\n"
        f"👤 {name} ({username}) · <code>{uid}</code>\n"
        f"🧾 <code>{esc(charge_id)}</code>\n"
        f"{status}"
    )


async def handle_game_payment(
    message: Message,
    bot: Bot,
    user: Any,
    payment: Any,
    charge_id: str,
) -> None:
    """Оплата набора в мини-приложении «Star Forge» (payload game:<pack_id>)."""
    payload = payment.invoice_payload or ""
    pack_id = payload[len(GAME_PAYLOAD_PREFIX):]
    pack = game.STARS_PACKS.get(pack_id)
    if pack is None:
        if not add_purchase(user.id, payload[:64], "❓ Игра: неизвестный набор", payment.total_amount, charge_id):
            return
        logger.error("Игровой платёж с неизвестным набором: payload=%r user=%s charge=%s", payload, user.id, charge_id)
        try:
            await message.answer("✅ Оплата получена ⭐, но набор не найден ⚠️. Администратор уже уведомлён и поможет вручную 🤝.")
        except TelegramAPIError:
            pass
        await notify_admins(
            bot,
            "⚠️ <b>Оплата игры с неизвестным набором!</b>\n\n"
            f"📦 payload: <code>{esc(payload)}</code>\n"
            f"⭐ {fmt_stars(payment.total_amount)} ⭐\n"
            f"👤 {esc(user.full_name)} · <code>{user.id}</code>\n"
            f"🧾 <code>{esc(charge_id)}</code>\n"
            f"↩️ Возврат: <code>/refund {esc(charge_id)}</code>",
        )
        return

    title = f"🎮 Игра: {pack['name']}"
    if not add_purchase(user.id, f"game:{pack_id}", title, payment.total_amount, charge_id):
        return  # заказ уже записан (защита от дублей)

    logger.info("Игровая покупка: %s | %s  | user=%s | charge=%s", pack_id, payment.total_amount, user.id, charge_id)

    try:
        result = game.apply_stars_pack(user.id, pack_id)
        summary = result.get("summary") or "Награда зачислена!"
    except Exception as exc:  # noqa: BLE001 — ошибка начисления не должна ронять хендлер
        logger.exception("Не удалось зачислить игровой набор: pack=%s user=%s charge=%s", pack_id, user.id, charge_id)
        try:
            await message.answer(
                "✅ Оплата получена ⭐, но начислить награду автоматически не вышло ⚠️. "
                "Администратор уже уведомлён и поможет вручную 🤝."
            )
        except TelegramAPIError:
            pass
        await notify_admins(
            bot,
            sale_notification(
                customer=user,
                product_title=title,
                amount=payment.total_amount,
                charge_id=charge_id,
                delivered=False,
                error=str(exc),
            ),
        )
        return

    set_delivered(charge_id, True)
    kb = None
    if WEBAPP_URL:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="🚀 Открыть Star Forge", web_app=WebAppInfo(url=app_url()))]]
        )
    try:
        if hasattr(message, "answer"):
            await message.answer(
                "✅ <b>Оплата получена!</b>\n\n"
                f"🔥 <b>Star Forge</b> · {esc(pack['name'])}\n"
                f"{esc(summary)}\n\n"
                "<i>✨ Награда уже в игре — загляни в Star Forge! 🌌</i>",
                reply_markup=kb,
            )
        else:
            await bot.send_message(user.id, "✅ <b>Оплата получена!</b>\n\n✨ Награда уже в игре — загляни в Star Forge! 🌌", reply_markup=kb)
    except TelegramAPIError:
        logger.warning("Не удалось отправить подтверждение покупки пользователю %s", user.id)
    await notify_admins(
        bot,
        sale_notification(
            customer=user,
            product_title=title,
            amount=payment.total_amount,
            charge_id=charge_id,
            delivered=True,
        ),
    )


# ---------------------------------------------------------------------------
# Роутер и хендлеры
# ---------------------------------------------------------------------------

router = Router()


async def show(callback: CallbackQuery, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> None:
    """Редактирует сообщение под кнопкой, игнорируя «message is not modified»."""
    msg = callback.message
    if not isinstance(msg, Message):
        return
    try:
        await msg.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc):
            raise


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject, bot: Bot) -> None:
    args = (command.args or "").strip()
    if args == "game":
        await message.answer(game_text(), reply_markup=game_kb())
        return
    if args.startswith("ref_") and message.from_user is not None:
        ref_raw = args[4:]
        if not ref_raw.isdigit():
            await message.answer(welcome_text(), reply_markup=main_menu_kb())
            return
        ref_id = int(ref_raw)
        try:
            result = game.apply_referral(
                message.from_user.id,
                ref_id,
                first_name=message.from_user.first_name,
                username=message.from_user.username,
            )
        except game.GameError as exc:
            await message.answer(
                f"<i>{esc(str(exc))}</i>\n\n" + game_text(), reply_markup=game_kb()
            )
            return
        await message.answer(
            "🎉 <b>Добро пожаловать в Star Forge!</b>\n\n"
            f"🤝 Тебя пригласил(а) <b>{esc(result['referrer_name'])}</b>.\n"
            f"🎁 За регистрацию по ссылке начислено <b>+{int(result['bonus'])} искр ✨</b>.\n\n"
            "🔥 Открывай игру, куй звёзды и поднимайся в Зале славы! 🏆",
            reply_markup=game_kb(),
        )
        try:
            await bot.send_message(
                ref_id,
                "✨ <b>Новый друг в Star Forge!</b>\n\n"
                f"🤝 По твоей ссылке пришёл(ла) <b>{esc(message.from_user.full_name)}</b>.\n"
                f"🎁 Тебе начислено <b>+{int(result['referrer_bonus'])} искр ✨</b>!",
            )
        except TelegramAPIError:
            pass
        return
    if args in ("profile", "top", "invite") and message.from_user is not None:
        u = message.from_user
        if args == "profile":
            text, kb = profile_view(u.id, u.first_name, u.username)
        elif args == "top":
            text, kb = top_view(u.id)
        else:
            text, kb = invite_view(u.id, u.first_name, u.username)
        await message.answer(text, reply_markup=kb)
        return
    if args.startswith("p_"):
        product = PRODUCTS.get(args[2:])
        if product is not None:
            await message.answer(product_text(product), reply_markup=product_kb(product))
            return
    await message.answer(welcome_text(), reply_markup=main_menu_kb())


@router.message(Command("game"))
async def cmd_game(message: Message) -> None:
    await message.answer(game_text(), reply_markup=game_kb())


@router.message(Command("catalog"))
async def cmd_catalog(message: Message) -> None:
    await message.answer(catalog_text(), reply_markup=catalog_kb())


@router.message(Command("purchases"))
async def cmd_purchases(message: Message) -> None:
    if message.from_user is None:
        return
    text, kb = purchases_view(message.from_user.id)
    await message.answer(text, reply_markup=kb)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(help_text())


@router.message(Command("terms"))
async def cmd_terms(message: Message) -> None:
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="↩️ В меню", callback_data="menu")]])
    await message.answer(terms_text(), reply_markup=kb)


@router.message(Command("support"))
async def cmd_support(message: Message) -> None:
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="↩️ В меню", callback_data="menu")]])
    await message.answer(support_text(), reply_markup=kb)


@router.message(Command("paysupport"))
async def cmd_pay_support(message: Message) -> None:
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="↩️ В меню", callback_data="menu")]])
    await message.answer(pay_support_text(), reply_markup=kb)


@router.message(Command("profile"))
async def cmd_profile(message: Message) -> None:
    if message.from_user is None:
        return
    u = message.from_user
    text, kb = profile_view(u.id, u.first_name, u.username)
    await message.answer(text, reply_markup=kb)


@router.message(Command("top"))
async def cmd_top(message: Message) -> None:
    if message.from_user is None:
        return
    text, kb = top_view(message.from_user.id)
    await message.answer(text, reply_markup=kb)


@router.message(Command("invite"))
async def cmd_invite(message: Message) -> None:
    if message.from_user is None:
        return
    u = message.from_user
    text, kb = invite_view(u.id, u.first_name, u.username)
    await message.answer(text, reply_markup=kb)


# --- Кнопки меню -----------------------------------------------------------


@router.callback_query(F.data == "menu")
async def cb_menu(callback: CallbackQuery) -> None:
    await callback.answer()
    await show(callback, welcome_text(), main_menu_kb())


@router.callback_query(F.data == "game")
async def cb_game(callback: CallbackQuery) -> None:
    await callback.answer()
    await show(callback, game_text(), game_kb(with_menu=True))


@router.callback_query(F.data == "catalog")
async def cb_catalog(callback: CallbackQuery) -> None:
    await callback.answer()
    await show(callback, catalog_text(), catalog_kb())


@router.callback_query(F.data == "purchases")
async def cb_purchases(callback: CallbackQuery) -> None:
    await callback.answer()
    text, kb = purchases_view(callback.from_user.id)
    await show(callback, text, kb)


@router.callback_query(F.data == "help")
async def cb_help(callback: CallbackQuery) -> None:
    await callback.answer()
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="↩️ В меню", callback_data="menu")]])
    await show(callback, help_text(), kb)


@router.callback_query(F.data == "profile")
async def cb_profile(callback: CallbackQuery) -> None:
    await callback.answer()
    u = callback.from_user
    text, kb = profile_view(u.id, u.first_name, u.username)
    await show(callback, text, kb)


@router.callback_query(F.data == "top")
async def cb_top(callback: CallbackQuery) -> None:
    await callback.answer()
    text, kb = top_view(callback.from_user.id)
    await show(callback, text, kb)


@router.callback_query(F.data == "invite")
async def cb_invite(callback: CallbackQuery) -> None:
    await callback.answer()
    u = callback.from_user
    text, kb = invite_view(u.id, u.first_name, u.username)
    await show(callback, text, kb)


@router.callback_query(F.data == "terms")
async def cb_terms(callback: CallbackQuery) -> None:
    await callback.answer()
    kb = InlineKeyboardBuilder()
    kb.button(text="🛒 В каталог", callback_data="catalog")
    kb.button(text="↩️ В меню", callback_data="menu")
    kb.adjust(2)
    await show(callback, terms_text(), kb.as_markup())


@router.callback_query(F.data.startswith("product:"))
async def cb_product(callback: CallbackQuery) -> None:
    product = PRODUCTS.get((callback.data or "").partition(":")[2])
    if product is None:
        await callback.answer("Товар не найден", show_alert=True)
        return
    await callback.answer()
    await show(callback, product_text(product), product_kb(product))


# --- Оплата Stars ----------------------------------------------------------


@router.callback_query(F.data.startswith("buy:"))
async def cb_buy(callback: CallbackQuery, bot: Bot) -> None:
    product = PRODUCTS.get((callback.data or "").partition(":")[2])
    if product is None:
        await callback.answer("Товар недоступен", show_alert=True)
        return
    await callback.answer()
    try:
        await bot.send_invoice(
            chat_id=callback.from_user.id,
            title=truncate(product.title, 32),
            description=truncate(product.description, 255),
            payload=make_payload(product.id),
            currency="XTR",
            prices=[LabeledPrice(label=truncate(product.title, 32), amount=product.price)],
        )
    except TelegramAPIError:
        logger.exception("Не удалось выставить счёт на товар %s", product.id)
        try:
            await bot.send_message(
                callback.from_user.id,
                "Не получилось выставить счёт. Попробуй ещё раз чуть позже ",
            )
        except TelegramAPIError:
            pass


@router.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery) -> None:
    raw_payload = query.invoice_payload or ""
    if raw_payload.startswith(GAME_PAYLOAD_PREFIX):
        pack_id = raw_payload[len(GAME_PAYLOAD_PREFIX):]
        pack = game.STARS_PACKS.get(pack_id)
        if pack is None or query.currency != "XTR" or query.total_amount != int(pack["price"]):
            await query.answer(
                ok=False,
                error_message="Набор уже недоступен или изменилась цена. Открой игру и попробуй снова.",
            )
            return
        await query.answer(ok=True)
        return
    pid = parse_payload(query.invoice_payload)
    product = PRODUCTS.get(pid) if pid else None
    if product is None or query.currency != "XTR" or query.total_amount != product.price:
        await query.answer(
            ok=False,
            error_message="Товар уже недоступен или изменилась цена. Вернись в каталог и попробуй снова.",
        )
        return
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def on_successful_payment(message: Message, bot: Bot) -> None:
    payment = message.successful_payment
    user = message.from_user
    if payment is None or user is None:
        return

    charge_id = payment.telegram_payment_charge_id
    if get_purchase_by_charge(charge_id) is not None:
        return  # повторный апдейт — уже обработано

    raw_payload = payment.invoice_payload or ""
    if raw_payload.startswith(GAME_PAYLOAD_PREFIX):
        await handle_game_payment(message, bot, user, payment, charge_id)
        return

    pid = parse_payload(payment.invoice_payload)
    product = PRODUCTS.get(pid) if pid else None

    if product is None or payment.currency != "XTR" or payment.total_amount != product.price:
        # Деньги пришли, а товар не найден/цена разошлась — фиксируем и зовём админов.
        if not add_purchase(user.id, pid or "unknown", "❓ Неизвестный товар", payment.total_amount, charge_id):
            return
        logger.error(
            "Оплата без валидного товара: payload=%r amount=%s user=%s charge=%s",
            payment.invoice_payload, payment.total_amount, user.id, charge_id,
        )
        await message.answer(
            "✅ Оплата получена ⭐! Администратор уже уведомлён и выдаст заказ вручную в ближайшее время 🤝."
        )
        await notify_admins(
            bot,
            f"⚠️ <b>Оплата получена, но товар не найден!</b>\n\n"
            f"📦 payload: <code>{esc(payment.invoice_payload)}</code>\n"
            f"⭐ {fmt_stars(payment.total_amount)} ⭐\n"
            f"👤 {esc(user.full_name)} · <code>{user.id}</code>\n"
            f"🧾 <code>{esc(charge_id)}</code>\n"
            f"↩️ Возврат: <code>/refund {esc(charge_id)}</code>",
        )
        return

    if not add_purchase(user.id, product.id, product.title, payment.total_amount, charge_id):
        return

    logger.info("Продажа: %s | %s  | user=%s | charge=%s", product.id, payment.total_amount, user.id, charge_id)

    try:
        await deliver(bot, user.id, product)
    except Exception as exc:  # noqa: BLE001 — любая ошибка выдачи важнее падения хендлера
        logger.exception("Автовыдача не удалась: product=%s charge=%s", product.id, charge_id)
        try:
            await bot.send_message(
                user.id,
                "✅ Оплата получена ⭐, но при автовыдаче что-то пошло не так ⚠️. "
                "Администратор уже уведомлён и выдаст заказ вручную в ближайшее время 🤝.",
            )
        except TelegramAPIError:
            pass
        await notify_admins(
            bot,
            sale_notification(
                customer=user,
                product_title=product.title,
                amount=payment.total_amount,
                charge_id=charge_id,
                delivered=False,
                error=str(exc),
            ),
        )
        return

    set_delivered(charge_id, True)
    await notify_admins(
        bot,
        sale_notification(
            customer=user,
            product_title=product.title,
            amount=payment.total_amount,
            charge_id=charge_id,
            delivered=True,
        ),
    )


@router.callback_query(F.data.startswith("redeliver:"))
async def cb_redeliver(callback: CallbackQuery, bot: Bot) -> None:
    raw_id = (callback.data or "").partition(":")[2]
    if not raw_id.isdigit():
        await callback.answer("Некорректный заказ", show_alert=True)
        return
    row = get_purchase_by_id(int(raw_id))
    if row is None or row["user_id"] != callback.from_user.id:
        await callback.answer("Заказ не найден", show_alert=True)
        return
    if row["refunded"]:
        await callback.answer("По этому заказу оформлен возврат", show_alert=True)
        return
    product = PRODUCTS.get(row["product_id"])
    if product is None:
        await callback.answer("🥲 Товар больше не продаётся — напиши администратору", show_alert=True)
        return

    await callback.answer()
    try:
        await deliver(bot, callback.from_user.id, product)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Повторная выдача не удалась: purchase=%s", row["id"])
        try:
            await bot.send_message(
                callback.from_user.id,
                "⚠️ Не получилось выдать товар повторно. Администратор уведомлён — он поможет вручную 🤝.",
            )
        except TelegramAPIError:
            pass
        await notify_admins(
            bot,
            f"⚠️ <b>Не удалась повторная выдача</b>\n\n"
            f"🛍️ {esc(row['product_title'])}\n"
            f"👤 <code>{row['user_id']}</code>\n"
            f"🧾 <code>{esc(row['charge_id'])}</code>\n"
            f"🐛 Ошибка: <code>{esc(truncate(str(exc), 200))}</code>",
        )


# --- Админ-команды ---------------------------------------------------------


@router.message(Command("stats"))
async def cmd_stats(message: Message) -> None:
    if message.from_user is None or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда только для администратора.")
        return
    await message.answer(build_stats_text())


@router.message(Command("refund"))
async def cmd_refund(message: Message, command: CommandObject, bot: Bot) -> None:
    if message.from_user is None or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда только для администратора.")
        return
    charge_id = (command.args or "").strip()
    if not charge_id:
        await message.answer(
            "Использование: <code>/refund &lt;charge_id&gt;</code>\n"
            "ID заказа есть в /stats и в уведомлении о продаже."
        )
        return
    row = get_purchase_by_charge(charge_id)
    if row is None:
        await message.answer("Заказ с таким charge_id не найден.")
        return
    if row["refunded"]:
        await message.answer("По этому заказу возврат уже сделан.")
        return
    try:
        await bot.refund_star_payment(user_id=row["user_id"], telegram_payment_charge_id=charge_id)
    except TelegramAPIError as exc:
        await message.answer(f"Не удалось сделать возврат: {esc(getattr(exc, 'message', str(exc)))}")
        return

    mark_refunded(charge_id)
    await message.answer(
        f"↩️ Возврат {fmt_stars(row['amount'])} ⭐ пользователю <code>{row['user_id']}</code> выполнен ✅."
    )
    try:
        await bot.send_message(
            row["user_id"],
            f"↩️ Возврат по заказу «{esc(row['product_title'])}» выполнен ✅. "
            f"{fmt_stars(row['amount'])} ⭐ вернулись на твой баланс.",
        )
    except TelegramAPIError:
        pass


@router.message()
async def on_other(message: Message) -> None:
    await message.answer("🤔 Я понимаю только кнопки и команды. Нажми /start, чтобы открыть меню 🏠.")


# ---------------------------------------------------------------------------
# Запуск
# ---------------------------------------------------------------------------

BOT_COMMANDS = [
    BotCommand(command="start", description="🏠 Главное меню"),
    BotCommand(command="game", description="Star Forge — играть"),
    BotCommand(command="profile", description="Мой профиль и статистика"),
    BotCommand(command="top", description="Зал славы"),
    BotCommand(command="invite", description="Пригласить друга"),
    BotCommand(command="catalog", description="Каталог товаров"),
    BotCommand(command="purchases", description="Мои покупки"),
    BotCommand(command="help", description="Помощь"),
    BotCommand(command="support", description="Поддержка"),
    BotCommand(command="paysupport", description="Возврат и споры по оплате"),
    BotCommand(command="terms", description="📄 Условия покупки"),
]


def _on_web_task_done(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning(
            "Веб-сервер игры не работает (%s: %s) — бот продолжает работать без мини-приложения",
            type(exc).__name__, exc,
        )


async def _keepalive_loop(url: str, interval: float = 600.0) -> None:
    """Пингует собственный /healthz, чтобы Render Free не засыпал."""
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        while True:
            await asyncio.sleep(interval)
            try:
                async with session.get(url) as resp:
                    await resp.read()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Автопинг %s не удался: %s", url, exc)


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token or ":" not in token:
        raise SystemExit(
            "Не задан BOT_TOKEN.\n"
            "Скопируй .env.example в .env и вставь токен, который выдаёт @BotFather."
        )
    if not ADMIN_IDS:
        logger.warning("ADMIN_IDS пуст — админ-команды (/stats, /refund) и уведомления о продажах отключены")

    restore_state = dbsync.restore(DB_PATH)
    if restore_state == "restored":
        logger.info("Данные магазина и игры загружены из облака (Upstash)")
    init_db()
    game.init_game_db()
    dbsync.start(DB_PATH, initial_upload=restore_state != "error")

    bot = Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)

    web_task: asyncio.Task | None = None
    keepalive_task: asyncio.Task | None = None
    try:
        await bot.set_my_commands(BOT_COMMANDS)
        me = await bot.get_me()
        global BOT_USERNAME
        BOT_USERNAME = (me.username or "").strip().lstrip("@")
        game_webapp.set_bot_username(BOT_USERNAME)
        logger.info("Бот запущен: @%s", me.username)

        if WEBAPP_URL:
            try:
                await bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(text="Играть в Star Forge", web_app=WebAppInfo(url=WEBAPP_URL))
                )
                logger.info("Кнопка меню ведёт в «Star Forge»: %s", WEBAPP_URL)
            except TelegramAPIError as exc:
                logger.warning("Не удалось установить кнопку меню WebApp: %s", exc)
        else:
            logger.warning(
                "WEBAPP_URL не задан — мини-приложение «Star Forge» не откроется из Telegram. "
                "Укажи HTTPS-адрес в .env (см. README)."
            )

        logger.info("Веб-сервер игры: http://%s:%s (DEV_MODE=%s)", WEB_HOST, WEB_PORT, game_webapp.dev_enabled())
        web_task = asyncio.create_task(game_webapp.run_web_server(bot, WEB_HOST, WEB_PORT))
        web_task.add_done_callback(_on_web_task_done)
        render_url = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
        if render_url:
            keepalive_task = asyncio.create_task(_keepalive_loop(f"{render_url}/healthz"))
            logger.info("Автопинг Render включён: %s/healthz каждые 10 минут", render_url)
        # В облаке (Render) ждём, пока платформа «прогреет» WEBAPP_URL, и
        # только тогда выставляем кнопку меню — если инстанс ещё не поднят,
        # Telegram не примет URL. Это не критично, просто повторяем пару раз.
        if WEBAPP_URL:
            for _attempt in range(3):
                await asyncio.sleep(3)
                try:
                    await bot.set_chat_menu_button(
                        menu_button=MenuButtonWebApp(text="Играть в Star Forge", web_app=WebAppInfo(url=WEBAPP_URL))
                    )
                    break
                except TelegramAPIError:
                    continue

        await dp.start_polling(bot)
    finally:
        if keepalive_task is not None:
            keepalive_task.cancel()
            try:
                await keepalive_task
            except (asyncio.CancelledError, Exception):
                pass
        if web_task is not None:
            web_task.cancel()
            try:
                await web_task
            except (asyncio.CancelledError, Exception):
                pass
        dbsync.stop()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Остановлено пользователем")
