"""Игровая логика мини-приложения «Star Forge» (Telegram Mini App).

Сервер авторитетен: все начисления, покупки, ларцы и престиж считаются здесь.
Таблицы game_* живут в той же SQLite-базе shop.db, что и магазин.
"""

from __future__ import annotations

import math
import random
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import dbsync

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "shop.db"


class GameError(Exception):
    """Ошибка игрового действия: текст показывается игроку."""


# ---------------------------------------------------------------------------
# Константы баланса
# ---------------------------------------------------------------------------

START_ENERGY = 30.0
BASE_MAX_ENERGY = 30
ENERGY_PER_BELLOWS = 10
BLESSING_ENERGY_BONUS = 25
BASE_REGEN = 1.0
REGEN_PER_BELLOWS = 0.25

INFERNO_DURATION = 8.0
INFERNO_MULT = 5.0
HEAT_PER_TAP = 4.0
HEAT_PER_CRIT_BONUS = 6.0

RING_PERIOD_MS = 1700
CRIT_ZONE_BASE_DEG = 22.0
CRIT_ZONE_PER_ANVIL = 4.0
CRIT_ZONE_MAX = 70.0
CRIT_MULT_BASE = 2.0
CRIT_MULT_PER_ANVIL = 0.5

DM_BONUS = 0.10
PRESTIGE_DIVISOR = 50_000.0
PRESTIGE_EXP = 0.6

OFFLINE_CAP = 8 * 3600
OFFLINE_POPUP_MIN = 120.0

DAILY_MIN_GAP = 20 * 3600
DAILY_RESET_GAP = 48 * 3600

METEOR_COOLDOWN = 15.0
METEOR_TAP_MULT = 15.0
METEOR_HEAT = 12.0
METEOR_ENERGY = 10.0

MAX_ARTIFACT_LEVEL = 5
BOOST_DURATION = 24 * 3600
ENERGY_REFILL_SPARKS = 40
BLESSING_DUP_SPARKS = 750
MAX_TAPS_PER_REQUEST = 50

# Бонусы за приглашение друзей (искры — премиальная валюта).
REFERRAL_BONUS = 100
REFERRAL_REFERRER_BONUS = 150

# ---------------------------------------------------------------------------
# Античит: серверная проверка критов, частоты ударов и темпа фарма
# ---------------------------------------------------------------------------
RING_PERIOD_S = RING_PERIOD_MS / 1000.0
CRIT_MAX_MISS_DEG = 13.0  # допуск задержки сети (чем идёт бегунок, ~8° за 38 мс, с запасом)
CRIT_MIN_WINDOW_S = 0.18  # минимальное окно проверки одиночного крита
CRIT_MAX_PER_SECOND = 5.0  # теоретический максимум критов в секунду
MAX_TAPS_PER_SECOND = 35.0  # чисто физический предел тапов человеком
TAP_RATE_BURST = 40.0  # запас ударов, который можно сделать после паузы
MAX_TAPS_BURST_WINDOW = 1.0  # сколько секунд накапливается «запас» темпа
MIN_TAPS_PER_REQUEST = 1  # минимум ударов, которые сервер принимает за запрос
MAX_CRITS_PER_PACK = 2  # больше двух критов в одной пачке запроса — отсекаем
HARD_TAPS_PER_MINUTE = 2000  # абсолютный предел ударов в минуту
TAP_BUCKET_CAP = 200.0  # максимум накопленных ударов «в запасе» в минуту
TAP_BURST_GRACE = 1.0  # запасной бак на первые секунды после простоя
SPAM_WINDOW_SECONDS = 60.0

# ---------------------------------------------------------------------------
# Улучшения
# ---------------------------------------------------------------------------

UPGRADES: dict[str, dict[str, Any]] = {
    "hammer": {
        "name": "Молот",
        "icon": "",
        "base_cost": 10,
        "growth": 1.18,
        "effect": "+1 к силе удара за уровень",
    },
    "crucible": {
        "name": "Горнило",
        "icon": "",
        "base_cost": 25,
        "growth": 1.17,
        "effect": "+1 пыли в секунду за уровень",
    },
    "anvil": {
        "name": "Наковальня",
        "icon": "",
        "base_cost": 60,
        "growth": 1.30,
        "effect": "Шире золотая зона и выше множитель крита",
    },
    "bellows": {
        "name": "Меха",
        "icon": "",
        "base_cost": 40,
        "growth": 1.22,
        "effect": "+10 к максимуму энергии и +0.25 к восстановлению в сек.",
    },
}
UPGRADE_ORDER = ["hammer", "crucible", "anvil", "bellows"]


def upgrade_cost(key: str, level: int) -> int:
    info = UPGRADES[key]
    return int(math.ceil(float(info["base_cost"]) * float(info["growth"]) ** max(0, int(level))))


# ---------------------------------------------------------------------------
# Артефакты, редкости, ларцы
# ---------------------------------------------------------------------------

RARITIES = ["common", "rare", "epic", "legendary"]
RARITY_INFO: dict[str, dict[str, Any]] = {
    "common": {"name": "Обычный", "color": "#9fb0d8"},
    "rare": {"name": "Редкий", "color": "#4aa8ff"},
    "epic": {"name": "Эпический", "color": "#c77dff"},
    "legendary": {"name": "Легендарный", "color": "#ffb52e"},
}
RARITY_DUP_SPARKS = {"common": 40, "rare": 90, "epic": 220, "legendary": 600}

ARTIFACTS: dict[str, dict[str, Any]] = {
    "coal": {
        "name": "Уголёк Вечности", "icon": "", "rarity": "common",
        "bonus": {"tap": 0.06}, "desc": "+6% к силе удара за уровень",
    },
    "copper_ring": {
        "name": "Медный обод", "icon": "", "rarity": "common",
        "bonus": {"idle": 0.06}, "desc": "+6% к пассиву за уровень",
    },
    "phoenix_feather": {
        "name": "Перо Феникса", "icon": "", "rarity": "common",
        "bonus": {"regen": 0.05}, "desc": "+5% к восстановлению энергии за уровень",
    },
    "comet_shard": {
        "name": "Осколок Кометы", "icon": "", "rarity": "rare",
        "bonus": {"tap": 0.12}, "desc": "+12% к силе удара за уровень",
    },
    "moon_crucible": {
        "name": "Лунный тигель", "icon": "", "rarity": "rare",
        "bonus": {"idle": 0.12}, "desc": "+12% к пассиву за уровень",
    },
    "hound_stars": {
        "name": "Созвездие Гончих", "icon": "", "rarity": "rare",
        "bonus": {"crit": 0.10}, "desc": "+10% к множителю крита за уровень",
    },
    "dwarf_heart": {
        "name": "Сердце Карлика", "icon": "", "rarity": "epic",
        "bonus": {"all": 0.12}, "desc": "+12% ко всему доходу за уровень",
    },
    "nova_crown": {
        "name": "Корона Новой", "icon": "", "rarity": "epic",
        "bonus": {"crit": 0.20}, "desc": "+20% к множителю крита за уровень",
    },
    "nebula_pollen": {
        "name": "Пыльца Туманности", "icon": "", "rarity": "epic",
        "bonus": {"all": 0.10, "regen": 0.15}, "desc": "+10% ко всему доходу и +15% к регену энергии за уровень",
    },
    "creator_hammer": {
        "name": "Молот Первого Творца", "icon": "", "rarity": "legendary",
        "bonus": {"all": 0.30, "tap": 0.15}, "desc": "+30% ко всему доходу и +15% к силе удара за уровень",
    },
    "creator_ladle": {
        "name": "Ковш Создателя", "icon": "", "rarity": "legendary",
        "bonus": {"idle": 0.25}, "desc": "+25% к пассиву за уровень",
    },
    "diamond_core": {
        "name": "Алмазное Ядро", "icon": "", "rarity": "legendary",
        "bonus": {"all": 0.25, "crit": 0.15, "regen": 0.15}, "desc": "+25% ко всему доходу, +15% к криту и регену за уровень",
    },
}
ARTIFACT_ORDER = list(ARTIFACTS)

CHESTS: dict[str, dict[str, Any]] = {
    "star": {
        "name": "Звёздный ларец", "icon": "", "sparks": 250,
        "weights": {"common": 55, "rare": 30, "epic": 12, "legendary": 3},
    },
    "royal": {
        "name": "Королевский ларец", "icon": "", "sparks": 600,
        "weights": {"rare": 55, "epic": 35, "legendary": 10},
    },
    "creator": {
        "name": "Сундук Творца", "icon": "", "sparks": 1500,
        "weights": {"legendary": 100},
    },
}

# Наборы за Telegram Stars (цена в звёздах). payload: game:<id>
STARS_PACKS: dict[str, dict[str, Any]] = {
    "sparks_s": {
        "kind": "sparks", "amount": 300, "price": 39,
        "name": "Горсть искр", "icon": "", "desc": "300 искр на ларцы и энергию",
    },
    "sparks_m": {
        "kind": "sparks", "amount": 1000, "price": 99,
        "name": "Мешок искр", "icon": "", "desc": "1000 искр — хватит на 4 звёздных ларца",
    },
    "sparks_l": {
        "kind": "sparks", "amount": 3500, "price": 299,
        "name": "Сундук искр", "icon": "", "desc": "3500 искр — выгоднее на 17%",
    },
    "sparks_xl": {
        "kind": "sparks", "amount": 12000, "price": 899,
        "name": "Гора искр", "icon": "", "desc": "12 000 искр — максимальная выгода",
    },
    "chest_star": {
        "kind": "chest", "chest": "star", "price": 39,
        "name": "Звёздный ларец", "icon": "", "desc": "Случайный артефакт: шанс на эпик и легендарку",
    },
    "chest_royal": {
        "kind": "chest", "chest": "royal", "price": 99,
        "name": "Королевский ларец", "icon": "", "desc": "Без обычных: редкий, эпический или легендарный артефакт",
    },
    "chest_creator": {
        "kind": "chest", "chest": "creator", "price": 259,
        "name": "Сундук Творца", "icon": "", "desc": "Гарантированный легендарный артефакт",
    },
    "blessing": {
        "kind": "blessing", "price": 249,
        "name": "Благословение Кузнеца", "icon": "",
        "desc": "Навсегда: ×2 ко всей пыли и +25 к максимуму энергии. Если уже активно — 750 искр",
    },
    "boost_x2": {
        "kind": "boost", "hours": 24, "price": 59,
        "name": "Двойной жар", "icon": "", "desc": "×2 ко всей пыли на 24 часа",
    },
    "full_energy": {
        "kind": "energy", "price": 19,
        "name": "Полный заряд", "icon": "", "desc": "Мгновенно восстановить энергию",
    },
    "donate_small": {
        "kind": "donate", "amount": 300, "price": 50,
        "name": "Звёздный причал", "icon": "", "desc": "Поддержи кузницу и получи 300 искр в подарок",
    },
    "donate_big": {
        "kind": "donate", "amount": 1500, "price": 150,
        "name": "Созвездие Творца", "icon": "", "desc": "Большой вклад в кузницу и 1500 искр в подарок",
    },
}

# ---------------------------------------------------------------------------
# Задания
# ---------------------------------------------------------------------------

QUESTS: list[dict[str, Any]] = [
    {"id": "q_taps_50", "title": "Первые удары", "desc": "Сделай 50 ударов молотом", "metric": "taps", "target": 50, "reward": 20, "icon": ""},
    {"id": "q_crits_15", "title": "Точный глаз", "desc": "Выкуй 15 идеальных ударов", "metric": "crits", "target": 15, "reward": 25, "icon": ""},
    {"id": "q_dust_500", "title": "Первая пыль", "desc": "Заработай 500 пыли за всё время", "metric": "total_dust", "target": 500, "reward": 20, "icon": ""},
    {"id": "q_upg_5", "title": "Мастерская растёт", "desc": "Купи 5 улучшений", "metric": "upgrades_bought", "target": 5, "reward": 30, "icon": ""},
    {"id": "q_meteors_3", "title": "Ловец комет", "desc": "Поймай 3 метеора", "metric": "meteors_caught", "target": 3, "reward": 25, "icon": ""},
    {"id": "q_taps_500", "title": "Кузнец-любитель", "desc": "Сделай 500 ударов молотом", "metric": "taps", "target": 500, "reward": 60, "icon": ""},
    {"id": "q_chests_3", "title": "Открыватель ларцов", "desc": "Открой 3 ларца", "metric": "chests_opened", "target": 3, "reward": 60, "icon": ""},
    {"id": "q_dust_20k", "title": "Пыль в глаза", "desc": "Заработай 20 000 пыли за всё время", "metric": "total_dust", "target": 20000, "reward": 80, "icon": ""},
    {"id": "q_prestige_1", "title": "Рождение Сверхновой", "desc": "Соверши 1 Сверхновую", "metric": "prestige_count", "target": 1, "reward": 150, "icon": ""},
    {"id": "q_dust_250k", "title": "Звёздный масштаб", "desc": "Заработай 250 000 пыли за всё время", "metric": "total_dust", "target": 250000, "reward": 150, "icon": ""},
    {"id": "q_taps_5000", "title": "Творец звёзд", "desc": "Сделай 5 000 ударов молотом", "metric": "taps", "target": 5000, "reward": 200, "icon": ""},
    {"id": "q_prestige_5", "title": "Властелин Сверхновых", "desc": "Соверши 5 Сверхновых", "metric": "prestige_count", "target": 5, "reward": 400, "icon": ""},
]


# ---------------------------------------------------------------------------
# База данных
# ---------------------------------------------------------------------------


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
        if conn.total_changes:
            dbsync.mark_dirty()
    finally:
        conn.close()


def init_game_db() -> None:
    with db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS game_players (
                user_id INTEGER PRIMARY KEY,
                first_name TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                dust REAL NOT NULL DEFAULT 0,
                sparks INTEGER NOT NULL DEFAULT 0,
                dm INTEGER NOT NULL DEFAULT 0,
                total_dust REAL NOT NULL DEFAULT 0,
                run_dust REAL NOT NULL DEFAULT 0,
                energy REAL NOT NULL DEFAULT 30,
                heat REAL NOT NULL DEFAULT 0,
                inferno_until REAL NOT NULL DEFAULT 0,
                lvl_hammer INTEGER NOT NULL DEFAULT 0,
                lvl_crucible INTEGER NOT NULL DEFAULT 0,
                lvl_anvil INTEGER NOT NULL DEFAULT 0,
                lvl_bellows INTEGER NOT NULL DEFAULT 0,
                blessing INTEGER NOT NULL DEFAULT 0,
                boost_until REAL NOT NULL DEFAULT 0,
                daily_last REAL NOT NULL DEFAULT 0,
                daily_streak INTEGER NOT NULL DEFAULT 0,
                prestige_count INTEGER NOT NULL DEFAULT 0,
                taps INTEGER NOT NULL DEFAULT 0,
                crits INTEGER NOT NULL DEFAULT 0,
                upgrades_bought INTEGER NOT NULL DEFAULT 0,
                chests_opened INTEGER NOT NULL DEFAULT 0,
                meteors_caught INTEGER NOT NULL DEFAULT 0,
                last_meteor REAL NOT NULL DEFAULT 0,
                last_tick REAL NOT NULL DEFAULT 0,
                tap_bucket REAL NOT NULL DEFAULT 40.0,
                created_at REAL NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS game_artifacts (
                user_id INTEGER NOT NULL,
                artifact_id TEXT NOT NULL,
                level INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (user_id, artifact_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS game_drops (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                artifact_id TEXT NOT NULL,
                rarity TEXT NOT NULL,
                is_new INTEGER NOT NULL DEFAULT 0,
                level INTEGER NOT NULL DEFAULT 1,
                compensation INTEGER NOT NULL DEFAULT 0,
                source TEXT NOT NULL DEFAULT '',
                seen INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_game_drops_user ON game_drops(user_id, seen)")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS game_quests (
                user_id INTEGER NOT NULL,
                quest_id TEXT NOT NULL,
                claimed INTEGER NOT NULL DEFAULT 1,
                claimed_at REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, quest_id)
            )
            """
        )
        # Миграция для существующих БД: добавить колонку tap_bucket (античит).
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(game_players)").fetchall()}
        if "tap_bucket" not in cols:
            conn.execute("ALTER TABLE game_players ADD COLUMN tap_bucket REAL NOT NULL DEFAULT 40.0")
        # Журнал античита: когда игрок делал то или иное действие.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS game_anticheat (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                created_at REAL NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_game_anticheat ON game_anticheat(user_id, action, created_at)"
        )
        # Приглашения: новый игрок — один раз, награда обоим.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS game_referrals (
                new_user_id INTEGER PRIMARY KEY,
                referrer_id INTEGER NOT NULL,
                created_at REAL NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_game_referrals_referrer ON game_referrals(referrer_id)"
        )


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------


def fmt_int(value: float | int) -> str:
    return f"{int(round(float(value))):,}".replace(",", " ")


def fmt_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours} ч {minutes} мин"
    if minutes:
        return f"{minutes} мин"
    return f"{secs} сек"


def prestige_gain(run_dust: float) -> int:
    if run_dust < PRESTIGE_DIVISOR:
        return 0
    return int((run_dust / PRESTIGE_DIVISOR) ** PRESTIGE_EXP + 1e-9)


def artifact_multipliers(artifacts: dict[str, int]) -> dict[str, float]:
    mult = {"tap": 1.0, "idle": 1.0, "all": 1.0, "crit": 1.0, "regen": 1.0}
    for aid, level in artifacts.items():
        art = ARTIFACTS.get(aid)
        if art is None or level <= 0:
            continue
        for key, value in art["bonus"].items():
            mult[key] = mult.get(key, 1.0) * (1.0 + float(value) * int(level))
    return mult


def _compute_stats(p: dict[str, Any], artifacts: dict[str, int], now: float) -> dict[str, Any]:
    am = artifact_multipliers(artifacts)
    dm_mult = 1.0 + DM_BONUS * int(p["dm"])
    bless = 2.0 if p["blessing"] else 1.0
    boost_active = float(p["boost_until"]) > now
    boost = 2.0 if boost_active else 1.0
    common = dm_mult * bless * boost

    tap_power = (1.0 + int(p["lvl_hammer"])) * am["tap"] * am["all"] * common
    idle_rate = int(p["lvl_crucible"]) * 1.0 * am["idle"] * am["all"] * common
    max_energy = (
        BASE_MAX_ENERGY
        + ENERGY_PER_BELLOWS * int(p["lvl_bellows"])
        + (BLESSING_ENERGY_BONUS if p["blessing"] else 0)
    )
    energy_regen = (BASE_REGEN + REGEN_PER_BELLOWS * int(p["lvl_bellows"])) * am["regen"]
    crit_mult = (CRIT_MULT_BASE + CRIT_MULT_PER_ANVIL * int(p["lvl_anvil"])) * am["crit"]
    crit_zone_deg = min(CRIT_ZONE_MAX, CRIT_ZONE_BASE_DEG + CRIT_ZONE_PER_ANVIL * int(p["lvl_anvil"]))

    return {
        "tap_power": tap_power,
        "idle_rate": idle_rate,
        "crit_mult": crit_mult,
        "crit_zone_deg": crit_zone_deg,
        "energy_regen": energy_regen,
        "max_energy": float(max_energy),
        "dm_mult": dm_mult,
        "inferno_active": float(p["inferno_until"]) > now,
        "inferno_mult": INFERNO_MULT if float(p["inferno_until"]) > now else 1.0,
        "ring_period_ms": RING_PERIOD_MS,
        "inferno_duration_ms": int(INFERNO_DURATION * 1000),
        "boost_active": boost_active,
        "boost_remaining": max(0.0, float(p["boost_until"]) - now),
        "inferno_remaining": max(0.0, float(p["inferno_until"]) - now),
    }


def _ensure_player(
    conn: sqlite3.Connection,
    user_id: int,
    now: float,
    first_name: str | None = None,
    username: str | None = None,
) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM game_players WHERE user_id = ?", (user_id,)).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO game_players (user_id, first_name, username, energy, last_tick, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                user_id,
                str(first_name or "")[:64],
                str(username or "")[:64],
                START_ENERGY,
                now,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM game_players WHERE user_id = ?", (user_id,)).fetchone()
    elif first_name is not None or username is not None:
        new_first = (first_name if first_name is not None else row["first_name"])
        new_user = (username if username is not None else row["username"])
        new_first = str(new_first)[:64]
        new_user = str(new_user)[:64]
        if new_first != row["first_name"] or new_user != row["username"]:
            conn.execute(
                "UPDATE game_players SET first_name = ?, username = ? WHERE user_id = ?",
                (new_first, new_user, user_id),
            )
            row = conn.execute("SELECT * FROM game_players WHERE user_id = ?", (user_id,)).fetchone()
    return dict(row)


def _load_artifacts(conn: sqlite3.Connection, user_id: int) -> dict[str, int]:
    rows = conn.execute(
        "SELECT artifact_id, level FROM game_artifacts WHERE user_id = ?", (user_id,)
    ).fetchall()
    return {str(r["artifact_id"]): int(r["level"]) for r in rows}


def _save_player(conn: sqlite3.Connection, p: dict[str, Any]) -> None:
    conn.execute(
        """
        UPDATE game_players SET
            first_name = ?, username = ?, dust = ?, sparks = ?, dm = ?,
            total_dust = ?, run_dust = ?, energy = ?, heat = ?, inferno_until = ?,
            lvl_hammer = ?, lvl_crucible = ?, lvl_anvil = ?, lvl_bellows = ?,
            blessing = ?, boost_until = ?, daily_last = ?, daily_streak = ?,
            prestige_count = ?, taps = ?, crits = ?, upgrades_bought = ?,
            chests_opened = ?, meteors_caught = ?, last_meteor = ?, tap_bucket = ?, last_tick = ?, updated_at = ?
        WHERE user_id = ?
        """,
        (
            p["first_name"], p["username"], float(p["dust"]), int(p["sparks"]), int(p["dm"]),
            float(p["total_dust"]), float(p["run_dust"]), float(p["energy"]), float(p["heat"]),
            float(p["inferno_until"]), int(p["lvl_hammer"]), int(p["lvl_crucible"]),
            int(p["lvl_anvil"]), int(p["lvl_bellows"]), int(p["blessing"]),
            float(p["boost_until"]), float(p["daily_last"]), int(p["daily_streak"]),
            int(p["prestige_count"]), int(p["taps"]), int(p["crits"]), int(p["upgrades_bought"]),
            int(p["chests_opened"]), int(p["meteors_caught"]), float(p["last_meteor"]),
            float(p.get("tap_bucket", TAP_RATE_BURST)),
            float(p["last_tick"]), float(p["updated_at"]), int(p["user_id"]),
        ),
    )


def _tick(p: dict[str, Any], artifacts: dict[str, int], now: float) -> tuple[float, float]:
    """Начисляет пассивный доход и регенерацию энергии за прошедшее время.

    Возвращает (прошло_секунд, начислено_пассивом).
    """
    last = float(p["last_tick"]) or now
    dt = now - last
    if dt <= 0:
        p["last_tick"] = now
        return 0.0, 0.0

    stats = _compute_stats(p, artifacts, now)
    offline_dt = min(dt, float(OFFLINE_CAP))
    gain = stats["idle_rate"] * offline_dt
    if gain > 0:
        p["dust"] = float(p["dust"]) + gain
        p["run_dust"] = float(p["run_dust"]) + gain
        p["total_dust"] = float(p["total_dust"]) + gain
    p["energy"] = min(stats["max_energy"], float(p["energy"]) + stats["energy_regen"] * dt)
    if float(p["inferno_until"]) and float(p["inferno_until"]) <= now:
        p["inferno_until"] = 0.0
    p["last_tick"] = now
    return dt, gain


def _quest_progress(p: dict[str, Any], metric: str) -> float:
    return float(p.get(metric, 0) or 0)


def _daily_preview(p: dict[str, Any], now: float) -> dict[str, Any]:
    last = float(p["daily_last"] or 0)
    available = last <= 0 or (now - last) >= DAILY_MIN_GAP
    next_in = 0.0 if available else DAILY_MIN_GAP - (now - last)
    if last > 0 and (now - last) <= DAILY_RESET_GAP:
        next_streak = int(p["daily_streak"]) + 1
    else:
        next_streak = 1
    sparks = 10 + 5 * min(next_streak, 7)
    if next_streak % 7 == 0:
        sparks += 50
    return {
        "available": available,
        "streak": int(p["daily_streak"]),
        "next_streak": next_streak,
        "next_in": next_in,
        "sparks": sparks,
    }


def _unseen_drops(conn: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, artifact_id, rarity, is_new, level, compensation, source, created_at "
        "FROM game_drops WHERE user_id = ? AND seen = 0 ORDER BY id ASC",
        (user_id,),
    ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "artifact_id": r["artifact_id"],
            "rarity": r["rarity"],
            "is_new": bool(r["is_new"]),
            "level": int(r["level"]),
            "compensation": int(r["compensation"]),
            "source": r["source"],
        }
        for r in rows
    ]


def catalog() -> dict[str, Any]:
    chest_pack = {
        pk["chest"]: (pid, pk) for pid, pk in STARS_PACKS.items() if pk["kind"] == "chest"
    }
    chests = []
    for cid, chest in CHESTS.items():
        total = sum(chest["weights"].values())
        pid, pack = chest_pack[cid]
        chests.append(
            {
                "id": cid,
                "name": chest["name"],
                "icon": chest["icon"],
                "sparks": chest["sparks"],
                "stars_pack": pid,
                "stars": pack["price"],
                "weights": [
                    {"rarity": r, "chance": round(w * 100.0 / total, 1)}
                    for r, w in chest["weights"].items()
                ],
            }
        )
    packs = []
    for pid, pk in STARS_PACKS.items():
        item: dict[str, Any] = {
            "id": pid, "kind": pk["kind"], "name": pk["name"],
            "icon": pk["icon"], "desc": pk["desc"], "price": pk["price"],
        }
        for extra in ("amount", "chest", "hours"):
            if extra in pk:
                item[extra] = pk[extra]
        packs.append(item)
    return {
        "artifacts": [
            {
                "id": aid, "name": a["name"], "icon": a["icon"],
                "rarity": a["rarity"], "desc": a["desc"],
            }
            for aid, a in ARTIFACTS.items()
        ],
        "rarities": {k: {"name": v["name"], "color": v["color"]} for k, v in RARITY_INFO.items()},
        "chests": chests,
        "packs": packs,
        "upgrades": [
            {"key": k, "name": UPGRADES[k]["name"], "icon": UPGRADES[k]["icon"], "effect": UPGRADES[k]["effect"]}
            for k in UPGRADE_ORDER
        ],
        "constants": {
            "dm_bonus_percent": int(round(DM_BONUS * 100)),
            "max_artifact_level": MAX_ARTIFACT_LEVEL,
            "dup_sparks": RARITY_DUP_SPARKS,
            "energy_refill_sparks": ENERGY_REFILL_SPARKS,
            "offline_cap_hours": OFFLINE_CAP // 3600,
            "meteor_cooldown": METEOR_COOLDOWN,
            "ring_period_ms": RING_PERIOD_MS,
            "inferno_mult": INFERNO_MULT,
            "inferno_seconds": INFERNO_DURATION,
            "blessing_energy_bonus": BLESSING_ENERGY_BONUS,
            "referral_bonus": REFERRAL_BONUS,
            "referral_referrer_bonus": REFERRAL_REFERRER_BONUS,
        },
    }


def _state_payload(
    conn: sqlite3.Connection,
    user_id: int,
    p: dict[str, Any],
    now: float,
    offline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    artifacts = _load_artifacts(conn, user_id)
    stats = _compute_stats(p, artifacts, now)
    levels = {k: int(p["lvl_" + k]) for k in UPGRADE_ORDER}
    costs = {k: upgrade_cost(k, levels[k]) for k in UPGRADE_ORDER}

    claimed_rows = conn.execute(
        "SELECT quest_id FROM game_quests WHERE user_id = ? AND claimed = 1", (user_id,)
    ).fetchall()
    claimed = {str(r["quest_id"]) for r in claimed_rows}
    quests = []
    for q in QUESTS:
        raw = _quest_progress(p, q["metric"])
        is_claimed = q["id"] in claimed
        done = raw >= q["target"]
        quests.append(
            {
                "id": q["id"], "title": q["title"], "desc": q["desc"], "icon": q["icon"],
                "metric": q["metric"], "target": q["target"],
                "progress": min(raw, float(q["target"])),
                "done": done, "claimed": is_claimed, "claimable": done and not is_claimed,
                "reward": q["reward"],
            }
        )

    daily = _daily_preview(p, now)
    daily["reward"] = {"sparks": daily.pop("sparks"), "dust": 30.0 * stats["tap_power"]}

    gain = prestige_gain(float(p["run_dust"]))
    previews: dict[str, dict[str, Any]] = {}
    for key in UPGRADE_ORDER:
        p_next = dict(p)
        p_next["lvl_" + key] = int(p["lvl_" + key]) + 1
        ns = _compute_stats(p_next, artifacts, now)
        if key == "hammer":
            previews[key] = {"now": stats["tap_power"], "next": ns["tap_power"], "unit": "/удар"}
        elif key == "crucible":
            previews[key] = {"now": stats["idle_rate"], "next": ns["idle_rate"], "unit": "/с"}
        elif key == "anvil":
            previews[key] = {
                "now": stats["crit_mult"], "next": ns["crit_mult"],
                "zone_now": stats["crit_zone_deg"], "zone_next": ns["crit_zone_deg"], "unit": "×крит",
            }
        else:
            previews[key] = {
                "now": stats["max_energy"], "next": ns["max_energy"],
                "regen_now": stats["energy_regen"], "regen_next": ns["energy_regen"], "unit": "",
            }
    stats_out = dict(stats)
    stats_out.update(
        {
            "prestige_gain": gain,
            "next_prestige_at": PRESTIGE_DIVISOR,
            "dm_bonus": DM_BONUS,
            "energy_refill_sparks": ENERGY_REFILL_SPARKS,
            "offline_cap_seconds": OFFLINE_CAP,
            "previews": previews,
        }
    )

    referral_count = int(
        conn.execute(
            "SELECT COUNT(*) FROM game_referrals WHERE referrer_id = ?", (user_id,)
        ).fetchone()[0]
    )
    player = {
        "id": int(p["user_id"]),
        "referral_count": referral_count,
        "name": p["first_name"],
        "username": p["username"],
        "dust": float(p["dust"]),
        "sparks": int(p["sparks"]),
        "dm": int(p["dm"]),
        "total_dust": float(p["total_dust"]),
        "run_dust": float(p["run_dust"]),
        "energy": float(p["energy"]),
        "heat": float(p["heat"]),
        "inferno_until": float(p["inferno_until"]),
        "blessing": bool(p["blessing"]),
        "boost_until": float(p["boost_until"]),
        "daily_last": float(p["daily_last"]),
        "daily_streak": int(p["daily_streak"]),
        "prestige_count": int(p["prestige_count"]),
        "taps": int(p["taps"]),
        "crits": int(p["crits"]),
        "upgrades_bought": int(p["upgrades_bought"]),
        "chests_opened": int(p["chests_opened"]),
        "meteors_caught": int(p["meteors_caught"]),
    }

    return {
        "ok": True,
        "server_time": now,
        "player": player,
        "levels": levels,
        "costs": costs,
        "stats": stats_out,
        "artifacts": artifacts,
        "drops": _unseen_drops(conn, user_id),
        "quests": quests,
        "daily": daily,
        "offline": offline,
        "config": catalog(),
    }


# ---------------------------------------------------------------------------
# Публичные игровые действия
# ---------------------------------------------------------------------------


def apply_referral(
    user_id: int,
    referrer_id: int | str | None,
    first_name: str | None = None,
    username: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Начисляет бонусы за приглашение: новому игроку и пригласившему.

    Срабатывает только один раз и только для нового игрока. Бросает GameError,
    если приглашение недействительно или уже использовано.
    """
    now = time.time() if now is None else now
    try:
        ref_id = int(referrer_id)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise GameError("Некорректная ссылка приглашения") from None
    if ref_id <= 0:
        raise GameError("Некорректная ссылка приглашения")
    if ref_id == int(user_id):
        raise GameError("Нельзя пригласить самого себя")

    with db() as conn:
        existing = conn.execute(
            "SELECT 1 FROM game_players WHERE user_id = ?", (user_id,)
        ).fetchone()
        if existing is not None:
            raise GameError("Приглашение доступно только новым игрокам")
        used = conn.execute(
            "SELECT 1 FROM game_referrals WHERE new_user_id = ?", (user_id,)
        ).fetchone()
        if used is not None:
            raise GameError("Приглашение уже использовано")
        ref_row = conn.execute(
            "SELECT * FROM game_players WHERE user_id = ?", (ref_id,)
        ).fetchone()
        if ref_row is None:
            raise GameError("Пригласивший игрок не найден")

        conn.execute(
            "INSERT INTO game_referrals (new_user_id, referrer_id, created_at) VALUES (?, ?, ?)",
            (int(user_id), ref_id, now),
        )

        # Новому игроку — стартовые искры за регистрацию по ссылке.
        p = _ensure_player(conn, int(user_id), now, first_name, username)
        p["sparks"] = int(p["sparks"]) + REFERRAL_BONUS
        p["updated_at"] = now
        _save_player(conn, p)

        # Пригласившему — награда (с учётом накопленного пассивного дохода).
        ref_p = dict(ref_row)
        ref_artifacts = _load_artifacts(conn, ref_id)
        _tick(ref_p, ref_artifacts, now)
        ref_p["sparks"] = int(ref_p["sparks"]) + REFERRAL_REFERRER_BONUS
        ref_p["updated_at"] = now
        _save_player(conn, ref_p)

        referrer_name = str(ref_p.get("first_name") or "кузнец")
        state = _state_payload(conn, int(user_id), p, now)
        return {
            "ok": True,
            "bonus": REFERRAL_BONUS,
            "referrer_bonus": REFERRAL_REFERRER_BONUS,
            "referrer_name": referrer_name,
            "state": state,
        }


def get_state(
    user_id: int,
    first_name: str | None = None,
    username: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    now = time.time() if now is None else now
    with db() as conn:
        p = _ensure_player(conn, user_id, now, first_name, username)
        artifacts = _load_artifacts(conn, user_id)
        dt, gain = _tick(p, artifacts, now)
        offline = None
        if dt >= OFFLINE_POPUP_MIN and gain > 0:
            offline = {"seconds": min(dt, float(OFFLINE_CAP)), "gain": gain}
        p["updated_at"] = now
        _save_player(conn, p)
        return _state_payload(conn, user_id, p, now, offline)


def _in_ring_zone(phase_deg: float, zone_deg: float, tolerance_deg: float = 0.0) -> bool:
    """Проверка, попадает ли фаза кольца в золотую зону (с допуском)."""
    half = (zone_deg + 2.0 * tolerance_deg) / 2.0
    if half <= 0:
        return False
    p = phase_deg % 360.0
    return min(p, 360.0 - p) <= half


def _tap_rate_bucket_update(p: dict[str, Any], now: float, elapsed: float) -> float:
    """Пропускная способность ударов с учётом «бака» (token bucket).

    Бак хранит накопленный с прошлого удара потенциал (в ударах). Полный бак
    = TAP_RATE_BURST (честный залп после паузы), пополняется со скоростью
    MAX_TAPS_PER_SECOND. Длинный поток «50 ударов каждые 50 мс» быстро
    упирается в предел и обрезается — но не ниже нескольких ударов в
    секунду, чтобы честная энергия всё равно расходовалась.
    """
    bucket = float(p.get("tap_bucket", TAP_RATE_BURST))
    bucket = min(TAP_RATE_BURST, bucket + MAX_TAPS_PER_SECOND * min(elapsed, MAX_TAPS_BURST_WINDOW))
    return max(0.0, bucket)


def _tap_rate_consume(p: dict[str, Any], now: float, elapsed: float, taps: int) -> int:
    """Сколько ударов из запроса пропустить (остаток хранится в баке)."""
    if taps <= 0:
        return 0
    bucket = _tap_rate_bucket_update(p, now, elapsed)
    # Не позволяем полностью «высохнуть» баку: честный игрок после паузы
    # получает всплеск, а макрос в любом случае может прокликать хотя бы
    # MIN_TAPS_PER_REQUEST ударов за запрос (это ~4 удара в секунду при
    # клиентском пакете 120 мс).
    allowed = int(bucket)
    if allowed < MIN_TAPS_PER_REQUEST:
        allowed = MIN_TAPS_PER_REQUEST
    used = min(taps, allowed)
    # Если ударов пришло больше, чем пропускает бак, «остаток» запроса сгорает:
    # бак обнуляется, чтобы следующий запрос сразу после спама не проходил
    # с накопленным запасом.
    if used < taps:
        p["tap_bucket"] = 0.0
    else:
        p["tap_bucket"] = max(0.0, bucket - used)
    return used


def _plausible_crits(
    now: float,
    crits: int,
    inferno_active: bool,
    stats: dict[str, Any],
    window: float,
) -> int:
    """Сколько заявленных критов сервер реально подтверждает.

    Клиент шлёт криты пакетами раз в 120 мс; в пачке за время простоя
    может быть накоплено несколько секунд ударов. Сервер проверяет, что
    доля критов не выше физически возможной (золотая дуга кольца + запас
    на сетевой лаг) и что критов не слишком много за окно (не больше
    одного прохода зоны на оборот кольца), остальные удары считаются
    обычными. Это не мешает честной игре, но отсекает накрутку «100% критов».
    """
    if crits <= 0:
        return 0
    zone = float(stats["crit_zone_deg"])
    span = max(window, 0.25)
    # Сколько раз кольцо физически успевает пройти золотую дугу за окно.
    expected = (span / RING_PERIOD_S) * (zone / 360.0)
    # Доля критов среди ударов не может быть выше физически возможной
    # (золотая зона + допуск на лаг сети), но не больше 60%.
    share = min(0.6, expected + 0.25)
    # Дополнительно: за пару секунд нельзя набить больше, чем проходит кольцо.
    by_ring = max(MAX_CRITS_PER_PACK, int(math.ceil(expected + 1.0)))
    by_share = max(MAX_CRITS_PER_PACK, int(math.ceil(crits * share)))
    limit = min(by_ring, by_share) if expected > 0 else by_share
    if crits > limit:
        return limit
    return crits


def _crit_in_zone_now(now: float, stats: dict[str, Any], window: float) -> bool:
    """Мог ли бегунок быть в золотой зоне в пределах окна [now-window, now]."""
    zone = float(stats["crit_zone_deg"])
    span = max(0.15, min(window, 0.4))
    samples = max(2, int(span / 0.04) + 1)
    for i in range(samples):
        t = now - span * i / (samples - 1)
        phase = ((t % RING_PERIOD_S) / RING_PERIOD_S) * 360.0
        if _in_ring_zone(phase, zone, CRIT_MAX_MISS_DEG):
            return True
    return False


def _allowed_count(seconds: float) -> float:
    if seconds <= 0:
        return 0.0
    elapsed = max(0.0, float(seconds))
    return TAP_RATE_BURST + MAX_TAPS_PER_SECOND * elapsed


# Античит для действий с искрами: не чаще одного ларца за 2 секунды.
ANTICHEAT_TABLE = "game_anticheat"
CHEST_COOLDOWN_SECONDS = 2.0


def _check_rate_limit(
    user_id: int, min_gap: float, key: str, now: float, conn: sqlite3.Connection | None = None
) -> None:
    """Не чаще одного действия за min_gap секунд (по журналу античита)."""
    cutoff = now - min_gap
    sql = (
        f"SELECT id FROM {ANTICHEAT_TABLE} "
        "WHERE user_id = ? AND action = ? AND created_at > ? ORDER BY id DESC LIMIT 1"
    )
    if conn is not None:
        row = conn.execute(sql, (user_id, key, cutoff)).fetchone()
    else:
        with db() as c:
            row = c.execute(sql, (user_id, key, cutoff)).fetchone()
    if row is not None:
        raise GameError(f"Слишком часто! Подожди {fmt_duration(min_gap)}")


def _record_rate_event(
    user_id: int, key: str, now: float, conn: sqlite3.Connection | None = None
) -> None:
    def _write(c: sqlite3.Connection) -> None:
        c.execute(
            f"INSERT INTO {ANTICHEAT_TABLE} (user_id, action, created_at) VALUES (?, ?, ?)",
            (user_id, key, now),
        )
        c.execute(f"DELETE FROM {ANTICHEAT_TABLE} WHERE created_at < ?", (now - 3600.0,))

    if conn is not None:
        _write(conn)
    else:
        with db() as c:
            _write(c)


def perform_taps(
    user_id: int, taps: Any, crits: Any, now: float | None = None
) -> dict[str, Any]:
    now = time.time() if now is None else now
    try:
        tap_count = int(taps)
        crit_count = int(crits)
    except (TypeError, ValueError):
        raise GameError("Некорректный запрос")
    if tap_count <= 0:
        raise GameError("Некорректный запрос")
    if tap_count > MAX_TAPS_PER_REQUEST:
        tap_count = MAX_TAPS_PER_REQUEST
    if crit_count < 0:
        crit_count = 0
    if crit_count > tap_count:
        crit_count = tap_count

    with db() as conn:
        p = _ensure_player(conn, user_id, now)
        artifacts = _load_artifacts(conn, user_id)
        # Для античита важна разница во времени с прошлым запросом
        # (именно реальные часы сервера, а не last_tick, который _tick
        # передвигает на now).
        prev_req = float(p.get("last_tap_at") or 0.0)
        if prev_req <= 0:
            prev_req = float(p["last_tick"] or p["updated_at"] or now)
        elapsed = max(0.0, now - prev_req)
        _tick(p, artifacts, now)
        stats = _compute_stats(p, artifacts, now)
        inferno_active = stats["inferno_active"]

        # Антиспам: token bucket — короткий залп после паузы проходит,
        # длинный поток «50 ударов каждые 50 мс» обрезается до MAX_TAPS_PER_SECOND.
        tap_count = _tap_rate_consume(p, now, elapsed, tap_count)
        # Обновляем «последний тап» только когда реально был удар.
        if tap_count > 0:
            p["last_tick"] = now
            p["last_tap_at"] = now

        if inferno_active:
            performed = tap_count
            crit_count = min(crit_count, performed)
        else:
            available = int(math.floor(float(p["energy"]) + 1e-9))
            performed = min(tap_count, available)
            crit_count = min(crit_count, performed)
            p["energy"] = max(0.0, float(p["energy"]) - performed)

        # Античит по критам: только заявки, которые не противоречат кольцу.
        if performed > 0 and crit_count > 0:
            crit_window = (max(0.1, float(stats["inferno_remaining"])) if inferno_active else 1.0)
            confirmed = _plausible_crits(now, crit_count, inferno_active, stats, crit_window)
            # Всё сверх лимита считаем обычными ударами (пыль начисляется,
            # множитель крита — нет).
            crit_count = min(confirmed, performed)

        gained = 0.0
        inferno_started = False
        if performed > 0:
            per = stats["tap_power"]
            gained = (performed - crit_count) * per + crit_count * per * stats["crit_mult"]
            if inferno_active:
                gained *= INFERNO_MULT
            p["dust"] = float(p["dust"]) + gained
            p["run_dust"] = float(p["run_dust"]) + gained
            p["total_dust"] = float(p["total_dust"]) + gained
            p["taps"] = int(p["taps"]) + performed
            p["crits"] = int(p["crits"]) + crit_count
            if not inferno_active:
                p["heat"] = float(p["heat"]) + HEAT_PER_TAP * performed + HEAT_PER_CRIT_BONUS * crit_count
                if float(p["heat"]) >= 100.0:
                    p["heat"] = 0.0
                    p["inferno_until"] = now + INFERNO_DURATION
                    inferno_started = True

        p["updated_at"] = now
        _save_player(conn, p)
        stats_after = _compute_stats(p, artifacts, now)

        compact_p = {
            k: p[k]
            for k in (
                "dust", "sparks", "energy", "heat", "inferno_until", "total_dust",
                "run_dust", "taps", "crits", "upgrades_bought", "chests_opened",
                "meteors_caught", "boost_until", "blessing", "dm",
            )
        }
        return {
            "ok": True,
            "server_time": now,
            "p": compact_p,
            "stats": {
                k: stats_after[k]
                for k in (
                    "tap_power", "idle_rate", "crit_mult", "crit_zone_deg",
                    "energy_regen", "max_energy", "inferno_active", "dm_mult",
                )
            },
            "tap": {
                "performed": performed,
                "crits": crit_count,
                "gained": gained,
                "inferno_started": inferno_started,
            },
        }


def buy_upgrade(user_id: int, key: str, now: float | None = None) -> dict[str, Any]:
    if key not in UPGRADES:
        raise GameError("Неизвестное улучшение")
    now = time.time() if now is None else now
    with db() as conn:
        p = _ensure_player(conn, user_id, now)
        artifacts = _load_artifacts(conn, user_id)
        _tick(p, artifacts, now)
        level = int(p["lvl_" + key])
        cost = upgrade_cost(key, level)
        if float(p["dust"]) + 1e-9 < cost:
            raise GameError(f"Не хватает пыли: нужно {fmt_int(cost)} ")
        p["dust"] = float(p["dust"]) - cost
        p["lvl_" + key] = level + 1
        p["upgrades_bought"] = int(p["upgrades_bought"]) + 1
        p["updated_at"] = now
        _save_player(conn, p)
        return {
            "ok": True,
            "result": {"key": key, "level": level + 1, "cost": cost},
            "state": _state_payload(conn, user_id, p, now),
        }


def catch_meteor(user_id: int, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    with db() as conn:
        p = _ensure_player(conn, user_id, now)
        artifacts = _load_artifacts(conn, user_id)
        _tick(p, artifacts, now)
        if now - float(p["last_meteor"]) < METEOR_COOLDOWN:
            raise GameError("Метеор ещё не долетел — лови следующий!")
        stats = _compute_stats(p, artifacts, now)
        inferno_active = stats["inferno_active"]
        gained = METEOR_TAP_MULT * stats["tap_power"] * (INFERNO_MULT if inferno_active else 1.0)
        p["dust"] = float(p["dust"]) + gained
        p["run_dust"] = float(p["run_dust"]) + gained
        p["total_dust"] = float(p["total_dust"]) + gained
        p["energy"] = min(stats["max_energy"], float(p["energy"]) + METEOR_ENERGY)
        p["meteors_caught"] = int(p["meteors_caught"]) + 1
        p["last_meteor"] = now
        inferno_started = False
        if not inferno_active:
            p["heat"] = float(p["heat"]) + METEOR_HEAT
            if float(p["heat"]) >= 100.0:
                p["heat"] = 0.0
                p["inferno_until"] = now + INFERNO_DURATION
                inferno_started = True
        p["updated_at"] = now
        _save_player(conn, p)
        return {
            "ok": True,
            "result": {
                "gained": gained,
                "energy_bonus": METEOR_ENERGY,
                "inferno_started": inferno_started,
            },
            "state": _state_payload(conn, user_id, p, now),
        }


def _roll_artifact(
    conn: sqlite3.Connection,
    p: dict[str, Any],
    chest_id: str,
    source: str,
    now: float,
    rng: random.Random | Any,
) -> dict[str, Any]:
    chest = CHESTS[chest_id]
    weights: dict[str, float] = chest["weights"]
    total = float(sum(weights.values()))
    roll = rng.random() * total
    acc = 0.0
    rarity = None
    for rar in RARITIES:
        w = float(weights.get(rar, 0))
        if w <= 0:
            continue
        acc += w
        if roll < acc:
            rarity = rar
            break
    if rarity is None:
        rarity = next(r for r in reversed(RARITIES) if weights.get(r, 0) > 0)

    candidates = [aid for aid in ARTIFACT_ORDER if ARTIFACTS[aid]["rarity"] == rarity]
    aid = rng.choice(candidates)

    row = conn.execute(
        "SELECT level FROM game_artifacts WHERE user_id = ? AND artifact_id = ?",
        (p["user_id"], aid),
    ).fetchone()
    is_new = False
    compensation = 0
    if row is None:
        conn.execute(
            "INSERT INTO game_artifacts (user_id, artifact_id, level) VALUES (?, ?, 1)",
            (p["user_id"], aid),
        )
        level = 1
        is_new = True
    elif int(row["level"]) < MAX_ARTIFACT_LEVEL:
        level = int(row["level"]) + 1
        conn.execute(
            "UPDATE game_artifacts SET level = ? WHERE user_id = ? AND artifact_id = ?",
            (level, p["user_id"], aid),
        )
    else:
        level = MAX_ARTIFACT_LEVEL
        compensation = RARITY_DUP_SPARKS[rarity]
        p["sparks"] = int(p["sparks"]) + compensation

    cur = conn.execute(
        "INSERT INTO game_drops (user_id, artifact_id, rarity, is_new, level, compensation, source, seen, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)",
        (p["user_id"], aid, rarity, 1 if is_new else 0, level, compensation, source, now),
    )
    return {
        "id": int(cur.lastrowid),
        "artifact_id": aid,
        "rarity": rarity,
        "is_new": is_new,
        "level": level,
        "compensation": compensation,
        "source": source,
        "created_at": now,
    }


def _describe_drop(chest_id: str, drop: dict[str, Any]) -> str:
    chest = CHESTS[chest_id]
    art = ARTIFACTS[drop["artifact_id"]]
    rarity_name = RARITY_INFO[drop["rarity"]]["name"]
    if drop["compensation"]:
        return (
            f"{chest['icon']} {chest['name']}: {art['icon']} «{art['name']}» уже максимального "
            f"уровня  +{drop['compensation']} "
        )
    if drop["is_new"]:
        return f"{chest['icon']} {chest['name']}: новый артефакт {art['icon']} «{art['name']}» ({rarity_name})!"
    return f"{chest['icon']} {chest['name']}: {art['icon']} «{art['name']}» повышен до уровня {drop['level']}!"


def open_chest(
    user_id: int, chest_id: str, now: float | None = None, rng: Any | None = None
) -> dict[str, Any]:
    if chest_id not in CHESTS:
        raise GameError("Такого ларца нет")
    now = time.time() if now is None else now
    rng = rng or random
    # Античит: не больше одного ларца в 2 секунды (спам-открытия бесполезны,
    # но защищаем БД и отсекаем скрипты).
    with db() as conn:
        _check_rate_limit(user_id, CHEST_COOLDOWN_SECONDS, "chest", now, conn)
        p = _ensure_player(conn, user_id, now)
        artifacts = _load_artifacts(conn, user_id)
        _tick(p, artifacts, now)
        cost = int(CHESTS[chest_id]["sparks"])
        if int(p["sparks"]) < cost:
            raise GameError(f"Не хватает искр: нужно {cost}  (у тебя {int(p['sparks'])})")
        p["sparks"] = int(p["sparks"]) - cost
        p["chests_opened"] = int(p["chests_opened"]) + 1
        drop = _roll_artifact(conn, p, chest_id, "sparks", now, rng)
        p["updated_at"] = now
        _save_player(conn, p)
        _record_rate_event(user_id, "chest", now, conn)
        return {
            "ok": True,
            "drop": drop,
            "summary": _describe_drop(chest_id, drop),
            "state": _state_payload(conn, user_id, p, now),
        }


def apply_stars_pack(
    user_id: int, pack_id: str, now: float | None = None, rng: Any | None = None
) -> dict[str, Any]:
    """Зачисляет купленный за Telegram Stars набор. Вызывается из обработчика оплаты бота."""
    pack = STARS_PACKS.get(pack_id)
    if pack is None:
        raise GameError("Неизвестный набор")
    now = time.time() if now is None else now
    rng = rng or random
    with db() as conn:
        p = _ensure_player(conn, user_id, now)
        artifacts = _load_artifacts(conn, user_id)
        _tick(p, artifacts, now)
        kind = pack["kind"]
        drop: dict[str, Any] | None = None
        summary = ""

        if kind == "sparks":
            amount = int(pack["amount"])
            p["sparks"] = int(p["sparks"]) + amount
            summary = f" +{amount} искр зачислено!"
        elif kind == "chest":
            chest_id = pack["chest"]
            p["chests_opened"] = int(p["chests_opened"]) + 1
            drop = _roll_artifact(conn, p, chest_id, "stars", now, rng)
            summary = _describe_drop(chest_id, drop)
        elif kind == "blessing":
            if p["blessing"]:
                p["sparks"] = int(p["sparks"]) + BLESSING_DUP_SPARKS
                summary = f" Благословение уже активно  +{BLESSING_DUP_SPARKS} "
            else:
                p["blessing"] = 1
                p["energy"] = min(
                    float(BASE_MAX_ENERGY + BLESSING_ENERGY_BONUS),
                    float(p["energy"]) + BLESSING_ENERGY_BONUS,
                )
                summary = (
                    " Благословение Кузнеца активировано навсегда! "
                    "×2 ко всей пыли и +25  к максимуму энергии."
                )
        elif kind == "boost":
            duration = int(pack.get("hours", 24)) * 3600
            p["boost_until"] = max(float(p["boost_until"]), now) + duration
            hours_left = (float(p["boost_until"]) - now) / 3600.0
            summary = f" Двойной жар активирован! ×2 ко всей пыли ещё на {hours_left:.0f} ч."
        elif kind == "energy":
            stats = _compute_stats(p, artifacts, now)
            p["energy"] = stats["max_energy"]
            summary = f" Энергия восстановлена полностью ({stats['max_energy']:.0f} )!"
        elif kind == "donate":
            amount = int(pack.get("amount", 0))
            p["sparks"] = int(p["sparks"]) + amount
            summary = f" Пожертвование получено — +{amount} искр!"
        else:
            raise GameError("Неизвестный тип набора")

        p["updated_at"] = now
        _save_player(conn, p)
        return {
            "ok": True,
            "summary": summary,
            "drop": drop,
            "state": _state_payload(conn, user_id, p, now),
        }


def refill_energy(user_id: int, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    with db() as conn:
        p = _ensure_player(conn, user_id, now)
        artifacts = _load_artifacts(conn, user_id)
        _tick(p, artifacts, now)
        stats = _compute_stats(p, artifacts, now)
        if float(p["energy"]) >= stats["max_energy"] - 0.5:
            raise GameError("Энергия уже полная ")
        if int(p["sparks"]) < ENERGY_REFILL_SPARKS:
            raise GameError(
                f"Не хватает искр: нужно {ENERGY_REFILL_SPARKS}  (у тебя {int(p['sparks'])})"
            )
        p["sparks"] = int(p["sparks"]) - ENERGY_REFILL_SPARKS
        p["energy"] = stats["max_energy"]
        p["updated_at"] = now
        _save_player(conn, p)
        return {
            "ok": True,
            "result": {"cost": ENERGY_REFILL_SPARKS},
            "state": _state_payload(conn, user_id, p, now),
        }


def claim_daily(user_id: int, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    with db() as conn:
        p = _ensure_player(conn, user_id, now)
        artifacts = _load_artifacts(conn, user_id)
        _tick(p, artifacts, now)
        last = float(p["daily_last"] or 0)
        if last > 0 and now - last < DAILY_MIN_GAP:
            remaining = DAILY_MIN_GAP - (now - last)
            raise GameError(f"Дар уже получен! Следующий будет через {fmt_duration(remaining)}")
        if last > 0 and now - last <= DAILY_RESET_GAP:
            streak = int(p["daily_streak"]) + 1
        else:
            streak = 1
        sparks_reward = 10 + 5 * min(streak, 7)
        if streak % 7 == 0:
            sparks_reward += 50
        stats = _compute_stats(p, artifacts, now)
        dust_reward = 30.0 * stats["tap_power"]

        p["sparks"] = int(p["sparks"]) + sparks_reward
        p["dust"] = float(p["dust"]) + dust_reward
        p["run_dust"] = float(p["run_dust"]) + dust_reward
        p["total_dust"] = float(p["total_dust"]) + dust_reward
        p["daily_last"] = now
        p["daily_streak"] = streak
        p["updated_at"] = now
        _save_player(conn, p)
        return {
            "ok": True,
            "result": {"streak": streak, "sparks": sparks_reward, "dust": dust_reward},
            "state": _state_payload(conn, user_id, p, now),
        }


def claim_quest(user_id: int, quest_id: str, now: float | None = None) -> dict[str, Any]:
    quest = next((q for q in QUESTS if q["id"] == quest_id), None)
    if quest is None:
        raise GameError("Такого задания нет")
    now = time.time() if now is None else now
    with db() as conn:
        p = _ensure_player(conn, user_id, now)
        artifacts = _load_artifacts(conn, user_id)
        _tick(p, artifacts, now)
        row = conn.execute(
            "SELECT claimed FROM game_quests WHERE user_id = ? AND quest_id = ?",
            (user_id, quest_id),
        ).fetchone()
        if row is not None and int(row["claimed"]) == 1:
            raise GameError("Награда за это задание уже получена")
        if _quest_progress(p, quest["metric"]) < quest["target"]:
            raise GameError("Задание ещё не выполнено")
        conn.execute(
            "INSERT INTO game_quests (user_id, quest_id, claimed, claimed_at) VALUES (?, ?, 1, ?) "
            "ON CONFLICT(user_id, quest_id) DO UPDATE SET claimed = 1, claimed_at = excluded.claimed_at",
            (user_id, quest_id, now),
        )
        p["sparks"] = int(p["sparks"]) + int(quest["reward"])
        p["updated_at"] = now
        _save_player(conn, p)
        return {
            "ok": True,
            "result": {"reward": int(quest["reward"]), "title": quest["title"]},
            "state": _state_payload(conn, user_id, p, now),
        }


def do_prestige(user_id: int, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    with db() as conn:
        p = _ensure_player(conn, user_id, now)
        artifacts = _load_artifacts(conn, user_id)
        _tick(p, artifacts, now)
        gain = prestige_gain(float(p["run_dust"]))
        if gain < 1:
            raise GameError(
                f"Для Сверхновой нужно минимум {fmt_int(PRESTIGE_DIVISOR)} пыли за заход "
                f"(сейчас {fmt_int(float(p['run_dust']))})"
            )
        p["dm"] = int(p["dm"]) + gain
        p["prestige_count"] = int(p["prestige_count"]) + 1
        p["dust"] = 0.0
        p["run_dust"] = 0.0
        for key in UPGRADE_ORDER:
            p["lvl_" + key] = 0
        p["heat"] = 0.0
        p["inferno_until"] = 0.0
        p["energy"] = float(BASE_MAX_ENERGY + (BLESSING_ENERGY_BONUS if p["blessing"] else 0))
        p["updated_at"] = now
        _save_player(conn, p)
        return {
            "ok": True,
            "result": {"gain": gain, "dm_total": int(p["dm"])},
            "state": _state_payload(conn, user_id, p, now),
        }


def mark_drops_seen(user_id: int) -> dict[str, Any]:
    with db() as conn:
        cur = conn.execute("UPDATE game_drops SET seen = 1 WHERE user_id = ? AND seen = 0", (user_id,))
        return {"ok": True, "marked": int(cur.rowcount)}


def get_leaderboard(user_id: int | None = None, limit: int = 20) -> dict[str, Any]:
    limit = max(1, min(int(limit), 100))
    with db() as conn:
        total_players = int(conn.execute("SELECT COUNT(*) FROM game_players").fetchone()[0])
        rows = conn.execute(
            "SELECT user_id, first_name, username, total_dust, prestige_count FROM game_players "
            "ORDER BY total_dust DESC, user_id ASC LIMIT ?",
            (limit,),
        ).fetchall()
        top = [
            {
                "rank": i + 1,
                "name": r["first_name"] or "Безымянный кузнец",
                "username": r["username"],
                "total_dust": float(r["total_dust"]),
                "prestige_count": int(r["prestige_count"]),
                "me": user_id is not None and int(r["user_id"]) == int(user_id),
            }
            for i, r in enumerate(rows)
        ]
        me = None
        if user_id is not None:
            row = conn.execute(
                "SELECT user_id, first_name, username, total_dust, prestige_count FROM game_players WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if row is not None:
                rank = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM game_players WHERE total_dust > ? OR (total_dust = ? AND user_id < ?)",
                        (row["total_dust"], row["total_dust"], user_id),
                    ).fetchone()[0]
                ) + 1
                me = {
                    "rank": rank,
                    "name": row["first_name"] or "Безымянный кузнец",
                    "username": row["username"],
                    "total_dust": float(row["total_dust"]),
                    "prestige_count": int(row["prestige_count"]),
                    "me": True,
                }
        return {"ok": True, "top": top, "me": me, "total_players": total_players}


def reset_player(user_id: int) -> dict[str, Any]:
    """Сброс прогресса (только для локальной разработки / DEV_MODE)."""
    with db() as conn:
        for table in ("game_players", "game_artifacts", "game_drops", "game_quests"):
            conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
        conn.execute(
            "DELETE FROM game_referrals WHERE new_user_id = ? OR referrer_id = ?",
            (user_id, user_id),
        )
    return {"ok": True}
