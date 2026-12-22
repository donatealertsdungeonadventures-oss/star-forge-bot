# -*- coding: utf-8 -*-
"""Собирает webapp/sounds/sfx/*.mp3 из набора ElevenLabs-озвучек и манифест sounds.js.

Исходники лежат в webapp/sounds/*.mp3 (с именами от ElevenLabs). Кидаем их сюда,
чтобы прогнать один раз и не таскать 30 «сырых» файлов в продакшен.
"""
from __future__ import annotations

import shutil
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
RAW = BASE / "webapp" / "sounds"
OUT = RAW / "sfx"

# Имя файла в webapp/sounds -> короткий id в приложении.
SOURCES = {
    "sfx_singl_20261222_143500.mp3": "tap1",
    "sfx_singl_20261222_143502.mp3": "tap2",
    "sfx_power_20261222_143503.mp3": "crit",
    "sfx_spark_20261222_143610.mp3": "crit2",
    "sfx_fast__20261222_143504.mp3": "meteor",
    "sfx_forge_20261222_143505.mp3": "upgrade",
    "sfx_heavy_20261222_143611.mp3": "upgrade2",
    "sfx_heavy_20261222_143648.mp3": "upgrade3",
    "sfx_woode_20261222_143506.mp3": "chest",
    "sfx_rare__20261222_143515.mp3": "drop",
    "sfx_daily_20261222_143517.mp3": "daily",
    "sfx_quest_20261222_143518.mp3": "quest",
    "sfx_super_20261222_143520.mp3": "prestige",
    "sfx_deep__20261222_143612.mp3": "prestige_low",
    "sfx_deep__20261222_143643.mp3": "gong",
    "sfx_energ_20261222_143521.mp3": "refill",
    "sfx_fire__20261222_143522.mp3": "inferno",
    "sfx_soft__20261222_143523.mp3": "click",
    "sfx_soft__20261222_143524.mp3": "error",
    "sfx_very__20261222_143638.mp3": "tick",
    "sfx_soft__20261222_143639.mp3": "error2",
    "sfx_soft__20261222_143640.mp3": "fill",
    "sfx_brigh_20261222_143641.mp3": "sparkle",
    "sfx_soft__20261222_143642.mp3": "miss",
    "sfx_crisp_20261222_143644.mp3": "pierce",
    "sfx_soft__20261222_143645.mp3": "page",
    "sfx_smoot_20261222_143646.mp3": "whoosh",
    "sfx_rocke_20261222_143647.mp3": "rocket",
    "sfx_brigh_20261222_143649.mp3": "bell",
    "sfx_tiny__20261222_143614.mp3": "coin",
}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for src, name in SOURCES.items():
        path = RAW / src
        if not path.exists():
            print("skip", src)
            continue
        shutil.copyfile(path, OUT / f"{name}.mp3")
        print("ok", name)
    manifest = "\n".join(f"  {name}: {src!r}," for src, name in SOURCES.items())
    (OUT / "manifest.txt").write_text(manifest, encoding="utf-8")


if __name__ == "__main__":
    main()
