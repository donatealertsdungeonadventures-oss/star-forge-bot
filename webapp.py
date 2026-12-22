"""Веб-сервер мини-приложения «Star Forge».

Отдаёт статику из webapp/ и JSON API. Авторизация — через Telegram WebApp initData
(проверка HMAC-SHA256 по токену бота). В DEV_MODE=1 разрешён заголовок X-Dev-User
для локальной отладки в обычном браузере.

Запуск вместе с ботом:  python bot.py
Отдельно (для вёрстки):  DEV_MODE=1 python webapp.py
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qsl

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import LabeledPrice
from aiohttp import web

import game

logger = logging.getLogger("stars_shop.webapp")

BASE_DIR = Path(__file__).resolve().parent
WEBAPP_DIR = BASE_DIR / "webapp"
INITDATA_MAX_AGE = 24 * 3600
GAME_PAYLOAD_PREFIX = "game:"

# Античит: лимит размера тела запроса и частоты запросов.
REQUEST_MAX_BYTES = 4096
MAX_REQUESTS_PER_SECOND = 40.0
MAX_REQUESTS_BURST = 60.0
_rate_buckets: dict[int, tuple[float, float]] = {}
BOT_KEY: web.AppKey[Any] = web.AppKey("bot", object)
BOT_USERNAME = ""


def set_bot_username(name: str) -> None:
    """Запоминает username бота, чтобы Mini App строил ссылки-приглашения."""
    global BOT_USERNAME
    BOT_USERNAME = str(name or "").strip().lstrip("@")


def dev_enabled() -> bool:
    return os.getenv("DEV_MODE", "").strip().lower() in ("1", "true", "yes", "on")


def load_env(path: Path) -> None:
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


# ---------------------------------------------------------------------------
# Авторизация
# ---------------------------------------------------------------------------


def validate_init_data(init_data: str, bot_token: str, max_age: int = INITDATA_MAX_AGE) -> dict[str, Any] | None:
    """Проверяет подпись initData и возвращает {id, first_name, username, auth_date} или None."""
    if not init_data or not bot_token:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    received_hash = pairs.pop("hash", None)
    if not received_hash:
        return None
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    calc = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, received_hash.lower()):
        return None
    try:
        user = json.loads(pairs.get("user", ""))
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(user, dict) or not isinstance(user.get("id"), int):
        return None
    auth_date_raw = pairs.get("auth_date", "0")
    try:
        auth_date = int(auth_date_raw)
    except ValueError:
        auth_date = 0
    if max_age and auth_date and (time.time() - auth_date) > max_age:
        return None
    return {
        "id": int(user["id"]),
        "first_name": str(user.get("first_name", ""))[:64],
        "username": str(user.get("username", ""))[:64],
        "auth_date": auth_date,
    }


def _get_user(request: web.Request) -> dict[str, Any]:
    bot: Bot | None = request.app.get(BOT_KEY)
    token = bot.token if bot is not None else os.getenv("BOT_TOKEN", "").strip()
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    user = validate_init_data(init_data, token) if (init_data and token) else None
    if user is None and dev_enabled():
        dev_uid = request.headers.get("X-Dev-User", "").strip()
        if dev_uid.isdigit():
            user = {"id": int(dev_uid), "first_name": "Тестер", "username": "dev_tester", "auth_date": 0}
    if user is None:
        raise web.HTTPUnauthorized(
            text=json.dumps({"ok": False, "error": "Открой игру через Telegram-бота"}),
            content_type="application/json",
        )
    return user


async def _read_json(request: web.Request) -> dict[str, Any]:
    if request.method != "POST":
        return {}
    try:
        raw = await request.read()
    except (ValueError, OSError):
        return {}
    if len(raw) > REQUEST_MAX_BYTES:
        raise web.HTTPRequestEntityTooLarge(
            text=json.dumps({"ok": False, "error": "Слишком большой запрос"}),
            content_type="application/json",
        )
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _ok(data: Any, status: int = 200) -> web.Response:
    return web.json_response(data, status=status)


# ---------------------------------------------------------------------------
# Античит: ограничение частоты запросов и защитные заголовки
# ---------------------------------------------------------------------------


def _rate_check(user_id: int, now: float) -> bool:
    """Token bucket на пользователя: не больше MAX_REQUESTS_PER_SECOND."""
    bucket, last = _rate_buckets.get(user_id, (MAX_REQUESTS_BURST, now))
    bucket = min(MAX_REQUESTS_BURST, bucket + MAX_REQUESTS_PER_SECOND * max(0.0, now - last))
    if bucket < 1.0:
        _rate_buckets[user_id] = (bucket, now)
        return False
    _rate_buckets[user_id] = (bucket - 1.0, now)
    return True


@web.middleware
async def anticheat_middleware(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> web.StreamResponse:
    # Защитные заголовки против кликджекинга и сниффинга.
    response: web.StreamResponse | None = None
    try:
        if request.path.startswith("/api/"):
            body_len = request.content_length
            if body_len is not None and body_len > REQUEST_MAX_BYTES:
                response = _ok({"ok": False, "error": "Слишком большой запрос"}, status=413)
            else:
                if request.method != "GET":
                    # Лёгкая проверка лимита до авторизации — по IP.
                    ip_key = 0
                    peer = request.remote or ""
                    ip_key = int(hashlib.sha1(peer.encode()).hexdigest()[:8], 16) or 1
                    if not _rate_check(ip_key + 10_000_000, time.time()):
                        response = _ok({"ok": False, "error": "Слишком много запросов — подожди секунду"}, status=429)
        if response is None:
            response = await handler(request)
    except web.HTTPException as exc:
        if exc.text and not exc.content_type:
            exc.content_type = "application/json"
        response = exc
    if response is not None:
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Cache-Control", "no-store")
    return response


# ---------------------------------------------------------------------------
# Обработчики
# ---------------------------------------------------------------------------


async def handle_index(request: web.Request) -> web.StreamResponse:
    resp = web.FileResponse(WEBAPP_DIR / "index.html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


async def handle_healthz(request: web.Request) -> web.Response:
    return _ok({"ok": True})


async def handle_state(request: web.Request) -> web.Response:
    user = _get_user(request)
    now = time.time()
    if not _rate_check(user["id"], now):
        return _ok({"ok": False, "error": "Слишком много запросов — подожди секунду"}, status=429)
    data = game.get_state(user["id"], first_name=user.get("first_name"), username=user.get("username"))
    data["bot_username"] = BOT_USERNAME
    return _ok(data)


async def handle_leaderboard(request: web.Request) -> web.Response:
    user = _get_user(request)
    return _ok(game.get_leaderboard(user["id"]))


async def handle_invoice(request: web.Request) -> web.Response:
    _get_user(request)  # проверка подписи initData: без неё 401
    body = await _read_json(request)
    pack_id = str(body.get("pack", ""))
    pack = game.STARS_PACKS.get(pack_id)
    if pack is None:
        return _ok({"ok": False, "error": "Набор не найден"}, status=400)
    bot: Bot | None = request.app.get(BOT_KEY)
    if bot is None or not getattr(bot, "token", ""):
        return _ok(
            {"ok": False, "error": "Оплата звёздами доступна только внутри Telegram"},
            status=400,
        )
    try:
        url = await bot.create_invoice_link(
            title=f"Star Forge: {pack['name']}"[:32],
            description=str(pack["desc"])[:255],
            payload=f"{GAME_PAYLOAD_PREFIX}{pack_id}",
            currency="XTR",
            prices=[LabeledPrice(label=str(pack["name"])[:32], amount=int(pack["price"]))],
        )
    except TelegramAPIError as exc:
        logger.exception("Не удалось создать ссылку-счёт (%s): %s", pack_id, exc)
        return _ok(
            {"ok": False, "error": "Не удалось создать счёт. Попробуй ещё раз чуть позже."},
            status=502,
        )
    return _ok({"ok": True, "url": url})


def _action(fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]) -> Callable[[web.Request], Awaitable[web.Response]]:
    async def handler(request: web.Request) -> web.Response:
        user = _get_user(request)
        now = time.time()
        if not _rate_check(user["id"], now):
            return _ok({"ok": False, "error": "Слишком много запросов — подожди секунду"}, status=429)
        body = await _read_json(request)
        try:
            data = fn(user, body)
        except game.GameError as exc:
            return _ok({"ok": False, "error": str(exc)}, status=400)
        return _ok(data)

    return handler


def _reset_action(user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    if not dev_enabled():
        raise game.GameError("Сброс доступен только в режиме разработки")
    game.reset_player(user["id"])
    return {"ok": True}


# ---------------------------------------------------------------------------
# Приложение
# ---------------------------------------------------------------------------


def create_web_app(bot: Bot | None = None) -> web.Application:
    app = web.Application(middlewares=[anticheat_middleware], client_max_size=REQUEST_MAX_BYTES)
    app[BOT_KEY] = bot
    app.router.add_get("/", handle_index)
    app.router.add_get("/healthz", handle_healthz)
    if WEBAPP_DIR.is_dir():
        app.router.add_static("/static/", WEBAPP_DIR, show_index=False)

    app.router.add_get("/api/state", handle_state)
    app.router.add_get("/api/leaderboard", handle_leaderboard)
    app.router.add_post("/api/invoice", handle_invoice)

    app.router.add_post(
        "/api/referral",
        _action(
            lambda u, b: game.apply_referral(
                u["id"],
                b.get("referrer_id"),
                first_name=u.get("first_name"),
                username=u.get("username"),
            )
        ),
    )
    app.router.add_post("/api/tap", _action(lambda u, b: game.perform_taps(u["id"], b.get("taps", 0), b.get("crits", 0))))
    app.router.add_post("/api/upgrade", _action(lambda u, b: game.buy_upgrade(u["id"], str(b.get("key", "")))))
    app.router.add_post("/api/meteor", _action(lambda u, b: game.catch_meteor(u["id"])))
    app.router.add_post("/api/chest", _action(lambda u, b: game.open_chest(u["id"], str(b.get("chest", "")))))
    app.router.add_post("/api/quest", _action(lambda u, b: game.claim_quest(u["id"], str(b.get("id", "")))))
    app.router.add_post("/api/daily", _action(lambda u, b: game.claim_daily(u["id"])))
    app.router.add_post("/api/refill", _action(lambda u, b: game.refill_energy(u["id"])))
    app.router.add_post("/api/prestige", _action(lambda u, b: game.do_prestige(u["id"])))
    app.router.add_post("/api/drops/seen", _action(lambda u, b: game.mark_drops_seen(u["id"])))
    app.router.add_post("/api/dev/reset", _action(_reset_action))
    return app


async def run_web_server(bot: Bot | None, host: str = "127.0.0.1", port: int = 8080) -> None:
    app = create_web_app(bot)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    logger.info("Веб-сервер «Star Forge» слушает http://%s:%s (DEV_MODE=%s)", host, port, dev_enabled())
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    load_env(BASE_DIR / ".env")
    # На Render данные лежат на диске: DATA_DIR=/data (или явный DB_PATH).
    _data_dir = os.getenv("DATA_DIR", "").strip()
    if _data_dir:
        try:
            Path(_data_dir).mkdir(parents=True, exist_ok=True)
            game.DB_PATH = Path(_data_dir) / "shop.db"
        except OSError:
            logger.warning("Не удалось использовать DATA_DIR=%s — база остаётся в %s", _data_dir, game.DB_PATH)
    _db_env = os.getenv("DB_PATH", "").strip()
    if _db_env:
        game.DB_PATH = Path(_db_env)
    set_bot_username(os.getenv("BOT_USERNAME", ""))
    game.init_game_db()
    # На Render/Heroku задают PORT, локально — WEB_HOST/WEB_PORT.
    _port_env = os.getenv("PORT", os.getenv("WEB_PORT", "8080")).strip() or "8080"
    try:
        _port = int(_port_env)
    except ValueError:
        _port = 8080
    _host = os.getenv("WEB_HOST", "127.0.0.1").strip() or "127.0.0.1"
    if os.getenv("PORT"):
        # В облаке слушаем все интерфейсы, иначе Render не достучится.
        _host = "0.0.0.0"
    if not dev_enabled():
        logger.info("Подсказка: для локальной отладки в браузере запусти с DEV_MODE=1")
    try:
        asyncio.run(run_web_server(None, _host, _port))
    except KeyboardInterrupt:
        pass
