# -*- coding: utf-8 -*-
"""pytest-набор «Звёздной Кузницы»: логика, античит, HTTP API, платежи бота.

База — во временной папке, реальный shop.db не трогается.
"""
from __future__ import annotations

import hashlib
import hmac
import importlib
import json
import os
import random
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest

from aiogram.types import Chat, Message, User as AuthUser

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BOT_TOKEN = "123456:TEST_TOKEN_abcdef"
T0 = 1_700_000_000.0

os.environ.setdefault("BOT_TOKEN", BOT_TOKEN)
os.environ.setdefault("ADMIN_IDS", "42")
os.environ["DEV_MODE"] = "0"

import game  # noqa: E402
import webapp  # noqa: E402

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def tmp_db(tmp_path):
    old = game.DB_PATH
    game.DB_PATH = tmp_path / "test.db"
    game.init_game_db()
    webapp._rate_buckets.clear()
    yield game.DB_PATH
    game.DB_PATH = old


def sign_init_data(user: dict, token: str = BOT_TOKEN, auth_date: int | None = None) -> str:
    pairs = {
        "auth_date": str(int(auth_date if auth_date is not None else time.time())),
        "query_id": "AAE_test",
        "user": json.dumps(user, ensure_ascii=False, separators=(",", ":")),
    }
    dcs = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest()
    return urlencode(pairs)


AUTH = {"X-Telegram-Init-Data": sign_init_data({"id": 777, "first_name": "Аня", "username": "anya"})}


async def _client(app):
    from aiohttp.test_utils import TestClient, TestServer

    return TestClient(TestServer(app))


# ---------------------------------------------------------------------------
# Логика игры
# ---------------------------------------------------------------------------


async def test_initial_state():
    st = game.get_state(1, "Иван", "ivan", now=T0)
    assert st["ok"]
    assert st["player"]["energy"] == 30 and st["player"]["dust"] == 0
    assert st["stats"]["tap_power"] == 1 and st["stats"]["idle_rate"] == 0
    assert st["daily"]["available"]
    assert len(st["config"]["artifacts"]) == 12
    assert len(st["config"]["chests"]) == 3
    assert len(st["config"]["packs"]) == 12
    assert len([p for p in st["config"]["packs"] if p["kind"] == "donate"]) == 2
    assert len(st["quests"]) == 12
    assert st["offline"] is None


async def test_donate_pack_grants_sparks():
    game.reset_player(901)
    res = game.apply_stars_pack(901, "donate_small", now=T0)
    assert res["ok"] and "Пожертвование" in res["summary"]
    assert game.get_state(901, now=T0 + 1)["player"]["sparks"] == 300
    game.apply_stars_pack(901, "donate_big", now=T0 + 2)
    assert game.get_state(901, now=T0 + 3)["player"]["sparks"] == 1800


async def test_taps_upgrade_inferno():
    game.get_state(1, now=T0)
    r = game.perform_taps(1, 10, 2, now=T0 + 0.1)
    assert r["tap"]["performed"] == 10 and r["tap"]["crits"] == 2
    assert abs(r["tap"]["gained"] - (8 * 1 + 2 * 2)) < 1e-6
    assert abs(r["p"]["heat"] - (10 * 4 + 2 * 6)) < 1e-6
    assert "tap_power" in r["stats"] and "daily" not in r

    st = game.buy_upgrade(1, "hammer", now=T0 + 0.2)
    assert st["result"]["level"] == 1 and st["state"]["stats"]["tap_power"] == 2.0
    with pytest.raises(game.GameError):
        game.buy_upgrade(1, "crucible", now=T0 + 0.3)

    with game.db() as conn:
        conn.execute(
            "UPDATE game_players SET heat = 96, energy = 10, inferno_until = 0, lvl_hammer = 1 WHERE user_id = 1"
        )
    r4 = game.perform_taps(1, 5, 1, now=T0 + 1.0)
    assert r4["tap"]["inferno_started"]
    assert abs(r4["tap"]["gained"] - (4 * 2.0 + 1 * 2.0 * 2.0)) < 1e-6
    r5 = game.perform_taps(1, 3, 0, now=T0 + 5.0)
    assert r5["tap"]["performed"] == 3 and abs(r5["tap"]["gained"] - 3 * 2.0 * 5.0) < 1e-6


async def test_daily_and_quests():
    game.get_state(1, now=T0)
    d = game.claim_daily(1, now=T0 + 10.0)
    assert d["result"]["streak"] == 1 and d["result"]["sparks"] == 15
    with pytest.raises(game.GameError):
        game.claim_daily(1, now=T0 + 11.0)
    d2 = game.claim_daily(1, now=T0 + 10.0 + 21 * 3600)
    assert d2["result"]["streak"] == 2 and d2["result"]["sparks"] == 20
    q = {x["id"]: x for x in d2["state"]["quests"]}
    since = T0 + 10.0
    for i in range(6):
        game.catch_meteor(1, now=since + i * 60.0 + 20.0)
    q = {x["id"]: x for x in game.get_state(1, now=since + 400.0)["quests"]}
    assert q["q_meteors_3"]["claimable"]
    res = game.claim_quest(1, "q_meteors_3", now=since + 401.0)
    assert res["result"]["reward"] == 25


async def test_chests_and_prestige():
    game.reset_player(2)
    st = game.get_state(2, now=T0)
    assert st["player"]["sparks"] == 0
    with pytest.raises(game.GameError):
        game.open_chest(2, "star", now=T0 + 1.0)
    game.apply_stars_pack(2, "sparks_l", now=T0 + 2.0)
    drop = game.open_chest(2, "star", now=T0 + 3.0, rng=random.Random(4))
    assert drop["drop"]["artifact_id"] in game.ARTIFACTS
    # Кулдаун ларцов
    with pytest.raises(game.GameError):
        game.open_chest(2, "star", now=T0 + 3.5, rng=random.Random(5))

    # Престиж: мало пыли — нельзя
    with pytest.raises(game.GameError):
        game.do_prestige(2, now=T0 + 10.0)
    with game.db() as conn:
        conn.execute("UPDATE game_players SET run_dust = 200000 WHERE user_id = 2")
    pr = game.do_prestige(2, now=T0 + 20.0)
    expected = int((200000 / game.PRESTIGE_DIVISOR) ** game.PRESTIGE_EXP)
    assert pr["result"]["gain"] == expected
    assert pr["state"]["player"]["dust"] == 0 and pr["state"]["player"]["dm"] == expected


# ---------------------------------------------------------------------------
# Античит: криты, темп ударов, лимиты
# ---------------------------------------------------------------------------


async def test_anticheat_crits_are_server_verified():
    game.reset_player(3)
    r = game.perform_taps(3, 10, 10, now=T0 + 0.1)
    assert 0 < r["tap"]["crits"] < 10
    assert r["tap"]["crits"] <= 6
    for bad in (-5, "abc", None, 0):
        with pytest.raises(game.GameError):
            game.perform_taps(3, bad, 0, now=T0 + 0.2)
    with pytest.raises(game.GameError):
        game.perform_taps(3, {"a": 1}, [], now=T0 + 0.3)


async def test_anticheat_tap_rate_limited():
    game.reset_player(4)
    total = 0
    t = T0
    for _ in range(40):
        t += 0.05
        try:
            total += game.perform_taps(4, 50, 0, now=t)["tap"]["performed"]
        except game.GameError:
            pass
    limit = (game.TAP_RATE_BURST + game.MAX_TAPS_PER_SECOND) * 2.0
    assert 0 < total <= limit


async def test_anticheat_time_travel_and_negative_crits():
    game.reset_player(5)
    game.get_state(5, now=T0)
    game.perform_taps(5, 30, 0, now=T0 + 1.0)
    before = game.get_state(5, now=T0 + 1.0)["player"]["dust"]
    game.get_state(5, now=T0 - 500.0)
    after = game.get_state(5, now=T0 + 1.2)["player"]["dust"]
    assert after >= before - 1e-6
    r = game.perform_taps(5, 5, -10, now=T0 + 2.0)
    assert r["tap"]["crits"] == 0 and r["tap"]["performed"] > 0


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------


async def test_init_data_validation():
    assert webapp.validate_init_data(AUTH["X-Telegram-Init-Data"], BOT_TOKEN)["id"] == 777
    assert webapp.validate_init_data(AUTH["X-Telegram-Init-Data"], "999:OTHER") is None
    tampered = AUTH["X-Telegram-Init-Data"].replace("777", "778")
    assert webapp.validate_init_data(tampered, BOT_TOKEN) is None
    old = sign_init_data({"id": 778, "first_name": "Old"}, auth_date=int(time.time()) - 90000)
    assert webapp.validate_init_data(old, BOT_TOKEN) is None
    assert webapp.validate_init_data("garbage", BOT_TOKEN) is None


async def test_api_requires_auth_and_dev_off():
    app = webapp.create_web_app(None)
    async with await _client(app) as client:
        assert (await client.get("/api/state")).status == 401
        assert (await client.get("/api/state", headers={"X-Dev-User": "777"})).status == 401
        assert (await client.get("/")).status == 200
        assert (await client.get("/healthz")).status == 200
        resp = await client.post("/api/state", data="x" * 10000, headers=AUTH)
        assert resp.status == 413


async def test_api_dev_mode_and_taps():
    os.environ["DEV_MODE"] = "1"
    try:
        game.reset_player(778)
        game.reset_player(779)
        app = webapp.create_web_app(None)
        async with await _client(app) as client:
            r = await client.get("/api/state", headers=AUTH)
            j = await r.json()
            assert r.status == 200 and j["player"]["id"] == 777
            r = await client.get("/api/state", headers={"X-Dev-User": "778"})
            assert (await r.json())["player"]["id"] == 778
            assert (await client.get("/api/state", headers={"X-Telegram-Init-Data": "broken"})).status == 401
            # /api/dev/reset в DEV_MODE работает и возвращает пустого игрока.
            assert (await client.post("/api/dev/reset", headers=AUTH)).status == 200
            j = await (await client.get("/api/state", headers=AUTH)).json()
            assert j["player"]["dust"] == 0 and j["player"]["sparks"] == 0
    finally:
        os.environ["DEV_MODE"] = "0"


async def test_api_dev_reset_blocked_when_prod():
    os.environ["DEV_MODE"] = "0"
    app = webapp.create_web_app(None)
    async with await _client(app) as client:
        r = await client.post("/api/dev/reset", headers=AUTH)
        assert r.status == 400


async def test_api_actions_and_invoice():
    class FakePrice:
        def __init__(self, label, amount):
            self.label, self.amount = label, amount

    class FakeBot:
        token = BOT_TOKEN

        def __init__(self):
            self.calls = []

        async def create_invoice_link(self, **kwargs):
            self.calls.append(kwargs)
            return "https://t.me/$fake_invoice_link"

    fake = FakeBot()
    orig = webapp.LabeledPrice
    webapp.LabeledPrice = FakePrice
    try:
        game.reset_player(777)
        game.apply_stars_pack(777, "sparks_l")
        os.environ["DEV_MODE"] = "1"
        app = webapp.create_web_app(fake)
        async with await _client(app) as client:
            r = await client.post("/api/tap", json={"taps": 5, "crits": 1}, headers=AUTH)
            assert (await r.json())["tap"]["performed"] == 5
            r = await client.post("/api/chest", json={"chest": "star"}, headers=AUTH)
            j = await r.json()
            assert j["ok"] and j["drop"]["artifact_id"]
            r = await client.post("/api/invoice", json={"pack": "sparks_m"}, headers=AUTH)
            j = await r.json()
            assert j["ok"] and j["url"].startswith("https://t.me/")
            call = fake.calls[0]
            assert call["payload"] == "game:sparks_m" and call["currency"] == "XTR"
            assert call["prices"][0].amount == 99
            assert len(call["title"]) <= 32 and len(call["description"]) <= 255
            r = await client.get("/api/leaderboard", headers=AUTH)
            assert r.status == 200
    finally:
        webapp.LabeledPrice = orig
        os.environ["DEV_MODE"] = "0"


# ---------------------------------------------------------------------------
# Платежи бота
# ---------------------------------------------------------------------------


async def test_bot_payment_credits_pack(tmp_db):
    bot = importlib.import_module("bot")
    # И магазин, и игра должны смотреть в тестовую базу.
    bot.DB_PATH = tmp_db
    bot.init_db()
    game.init_game_db()
    payment = type(
        "P",
        (),
        {
            "invoice_payload": "game:sparks_s",
            "total_amount": 39,
            "telegram_payment_charge_id": "chg_from_gitlab",
            "currency": "XTR",
        },
    )()
    sent = []

    class Msg(Message):
        def __init__(self):
            # Не вызываем Message.__init__: проверяем только наши ветки.
            object.__setattr__(self, "successful_payment", payment)
            object.__setattr__(self, "from_user", AuthUser(id=777, is_bot=False, first_name="Аня", username="anya"))
            object.__setattr__(self, "chat", Chat(id=1, type="private"))

        async def answer(self, text, **kw):
            sent.append(text)
            return self

    class Bot:
        token = BOT_TOKEN

        async def send_message(self, chat_id, text, **kw):
            sent.append(text)
            return True

    await bot.on_successful_payment(Msg(), Bot())
    assert game.get_state(777)["player"]["sparks"] >= 300
    # Покупателю — подтверждение, админам — уведомление о продаже.
    assert sent, "нет сообщений после оплаты"
    assert any("Оплата получена" in t for t in sent), sent
    row = bot.get_purchase_by_charge("chg_from_gitlab")
    assert row is not None and row["product_id"] == "game:sparks_s" and row["delivered"] == 1
    # Повторный webhook с тем же charge_id ничего не начисляет.
    before = game.get_state(777)["player"]["sparks"]
    count = len(sent)
    await bot.on_successful_payment(Msg(), Bot())
    assert game.get_state(777)["player"]["sparks"] == before
    assert len(sent) == count


# ---------------------------------------------------------------------------
# Рефералы, профиль и Mini App
# ---------------------------------------------------------------------------


async def test_referral_bonuses_and_limits():
    game.get_state(500, "Мастер", "master", now=T0)
    res = game.apply_referral(501, 500, "Новичок", "newbie", now=T0 + 1.0)
    assert res["ok"] and res["bonus"] == game.REFERRAL_BONUS
    assert res["referrer_bonus"] == game.REFERRAL_REFERRER_BONUS
    assert res["state"]["player"]["sparks"] == game.REFERRAL_BONUS
    assert res["state"]["player"]["referral_count"] == 0
    ref = game.get_state(500, now=T0 + 2.0)
    assert ref["player"]["sparks"] == game.REFERRAL_REFERRER_BONUS
    assert ref["player"]["referral_count"] == 1

    with pytest.raises(game.GameError):
        game.apply_referral(501, 500, now=T0 + 3.0)  # повторно
    with pytest.raises(game.GameError):
        game.apply_referral(502, 502, now=T0 + 3.0)  # сам себя
    with pytest.raises(game.GameError):
        game.apply_referral(500, 501, now=T0 + 3.0)  # уже играет
    with pytest.raises(game.GameError):
        game.apply_referral(503, 999999, now=T0 + 3.0)  # нет пригласившего
    with pytest.raises(game.GameError):
        game.apply_referral(504, "abc", now=T0 + 3.0)

    # Сброс игрока убирает и его реферальные связи.
    game.reset_player(500)
    with game.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM game_referrals").fetchone()[0] == 0


async def test_api_state_bot_username_referral_and_messages():
    old_username = webapp.BOT_USERNAME
    webapp.set_bot_username("@startforgebot")
    try:
        game.get_state(600, "Друг", "friend", now=T0)
        app = webapp.create_web_app(None)
        async with await _client(app) as client:
            # Реферал применяется до первого /api/state, пока игрок новый.
            r = await client.post("/api/referral", json={"referrer_id": 600}, headers=AUTH)
            j = await r.json()
            assert r.status == 200 and j["ok"] and j["bonus"] == game.REFERRAL_BONUS
            assert j["state"]["player"]["sparks"] == game.REFERRAL_BONUS
            r = await client.post("/api/referral", json={"referrer_id": 600}, headers=AUTH)
            assert r.status == 400

            r = await client.get("/api/state", headers=AUTH)
            j = await r.json()
            assert r.status == 200 and j["bot_username"] == "startforgebot"
            assert j["player"]["sparks"] == game.REFERRAL_BONUS
            assert j["player"]["referral_count"] == 0
            assert game.get_state(600)["player"]["referral_count"] == 1

        bot = importlib.import_module("bot")
        old_url, old_name = bot.WEBAPP_URL, bot.BOT_USERNAME
        bot.WEBAPP_URL, bot.BOT_USERNAME = "https://star-forge-bot.onrender.com", "startforgebot"
        try:
            profile_text, profile_kb = bot.profile_view(777, "Аня", "anya")
            assert "Профиль кузнеца" in profile_text
            assert "Приглашено друзей: <b>0</b>" in profile_text
            assert any(
                getattr(btn, "web_app", None) is not None for row in profile_kb.inline_keyboard for btn in row
            )
            top_text, _ = bot.top_view(777)
            assert "Зал славы" in top_text
            invite_text, invite_kb = bot.invite_view(777, "Аня", "anya")
            assert "start=ref_777" in invite_text
            assert any(
                getattr(btn, "url", "") and "t.me/share/url" in btn.url
                for row in invite_kb.inline_keyboard
                for btn in row
            )
        finally:
            bot.WEBAPP_URL, bot.BOT_USERNAME = old_url, old_name
    finally:
        webapp.set_bot_username(old_username)
