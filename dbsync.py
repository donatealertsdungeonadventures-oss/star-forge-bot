"""Синхронизация SQLite-базы с Upstash Redis (REST).

На Render Free нет постоянного диска: файл shop.db исчезает при рестарте,
засыпании или новом деплое. Здесь храним снимок всей базы (base64) в Upstash
Redis: при старте восстанавливаем его до init_db(), а после каждой записи
в SQLite откладываем обновлённый снимок в фоновом потоке.

Если UPSTASH_REDIS_REST_URL/TOKEN не заданы, модуль работает как no-op, и
приложение использует обычный локальный файл SQLite.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

logger = logging.getLogger("stars_shop.dbsync")

DEFAULT_KEY = "starforge:db"
DEBOUNCE_SECONDS = 0.5
RETRY_SECONDS = 5.0
REQUEST_TIMEOUT = 8.0
ERROR_LOG_INTERVAL = 60.0

_cond = threading.Condition()
_worker: threading.Thread | None = None
_db_path: Path | None = None
_dirty = False
_stop = False
_last_error_log = 0.0
_uploaded_once = False


def _config() -> tuple[str, str, str] | None:
    """Возвращает (REST URL, токен, ключ) или None, если Upstash не настроен."""
    url = os.getenv("UPSTASH_REDIS_REST_URL", "").strip().rstrip("/")
    token = os.getenv("UPSTASH_REDIS_REST_TOKEN", "").strip()
    key = os.getenv("UPSTASH_DB_KEY", "").strip() or DEFAULT_KEY
    if not url or not token:
        return None
    return url, token, key


def configured() -> bool:
    return _config() is not None


def _request(method: str, command: str, payload: str | None = None) -> Any:
    cfg = _config()
    if cfg is None:
        raise RuntimeError("Upstash не настроен")
    url, token, key = cfg
    endpoint = f"{url}/{command}/{urllib.parse.quote(key, safe='')}"
    data = payload.encode("utf-8") if payload is not None else None
    req = urllib.request.Request(endpoint, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        req.add_header("Content-Type", "text/plain")
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:200]
        raise RuntimeError(f"HTTP {exc.code}: {body}") from exc
    parsed = json.loads(raw)
    if isinstance(parsed, dict) and parsed.get("error"):
        raise RuntimeError(f"Upstash: {parsed['error']}")
    if isinstance(parsed, dict):
        return parsed.get("result")
    return parsed


def restore(db_path: Path) -> str:
    """Восстанавливает базу из Upstash перед инициализацией таблиц.

    Возвращает: "restored" — снимок загружен, "missing" — снимка ещё нет,
    "error" — не удалось получить/проверить снимок, "disabled" — нет настроек.
    """
    if _config() is None:
        return "disabled"
    try:
        raw = _request("GET", "get")
    except Exception as exc:
        logger.warning("Не удалось получить снимок БД из Upstash: %s", exc)
        return "error"
    if not raw:
        logger.info("Снимка БД в Upstash ещё нет — используется локальная база")
        return "missing"
    if not isinstance(raw, str):
        logger.warning("Неожиданный формат снимка БД в Upstash (%s)", type(raw).__name__)
        return "error"
    try:
        data = base64.b64decode(raw, validate=True)
    except Exception as exc:
        logger.warning("Снимок БД в Upstash повреждён (base64): %s", exc)
        return "error"
    if not data.startswith(b"SQLite format 3\x00"):
        logger.warning("Снимок БД в Upstash не является SQLite-файлом")
        return "error"

    path = Path(db_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    tmp = path.with_name(path.name + ".restore.tmp")
    try:
        tmp.write_bytes(data)
        conn = sqlite3.connect(tmp)
        try:
            row_check = conn.execute("PRAGMA integrity_check").fetchone()
        finally:
            conn.close()
        if not row_check or row_check[0] != "ok":
            raise ValueError("integrity_check не пройден")
        for suffix in ("-wal", "-shm", "-journal"):
            Path(str(path) + suffix).unlink(missing_ok=True)
        os.replace(tmp, path)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        logger.warning("Не удалось восстановить БД из Upstash: %s", exc)
        return "error"
    logger.info("База восстановлена из Upstash (%d КБ)", max(1, len(data) // 1024))
    return "restored"


def _snapshot(db_path: Path) -> bytes:
    """Консистентный снимок SQLite-базы в памяти."""
    src = sqlite3.connect(str(db_path), timeout=15)
    dst = sqlite3.connect(":memory:")
    try:
        src.backup(dst)
        return dst.serialize()
    finally:
        dst.close()
        src.close()


def _upload_once(db_path: Path) -> bool:
    global _last_error_log, _uploaded_once
    try:
        data = _snapshot(db_path)
        payload = base64.b64encode(data).decode("ascii")
        _request("POST", "set", payload)
    except Exception as exc:
        now = time.monotonic()
        if now - _last_error_log >= ERROR_LOG_INTERVAL:
            _last_error_log = now
            logger.warning("Не удалось сохранить БД в Upstash: %s", exc)
        return False
    if not _uploaded_once:
        logger.info("Синхронизация БД с Upstash работает (%d КБ)", max(1, len(data) // 1024))
    _uploaded_once = True
    return True


def _worker_loop() -> None:
    global _dirty
    while True:
        with _cond:
            while not _dirty and not _stop:
                _cond.wait()
            if _stop and not _dirty:
                return
            if not _stop:
                # Склеиваем серию быстрых запросов (тапы, покупки) в один снимок.
                _cond.wait(timeout=DEBOUNCE_SECONDS)
            _dirty = False
            path = _db_path
        if path is None:
            return
        ok = _upload_once(path)
        with _cond:
            if not ok and not _stop:
                _dirty = True
                _cond.wait(timeout=RETRY_SECONDS)
            if _stop and not _dirty:
                return


def start(db_path: Path, initial_upload: bool = True) -> bool:
    """Запускает фоновый поток синхронизации. False — Upstash не настроен."""
    global _worker, _db_path, _dirty, _stop
    cfg = _config()
    if cfg is None:
        return False
    with _cond:
        _db_path = Path(db_path)
        _stop = False
        if initial_upload:
            _dirty = True
        if _worker is not None and _worker.is_alive():
            _cond.notify_all()
            return True
        _worker = threading.Thread(target=_worker_loop, name="dbsync", daemon=True)
        _worker.start()
    logger.info("Синхронизация БД с Upstash включена (ключ %s)", cfg[2])
    return True


def mark_dirty() -> None:
    """Сообщает фоновому потоку, что база изменилась."""
    global _dirty
    with _cond:
        if _worker is None or not _worker.is_alive() or _stop:
            return
        _dirty = True
        _cond.notify_all()


def stop(timeout: float = 10.0) -> None:
    """Останавливает поток, успев сохранить последние изменения."""
    global _worker, _stop
    with _cond:
        worker = _worker
        if worker is None:
            return
        _stop = True
        _cond.notify_all()
    if worker is not threading.current_thread():
        worker.join(timeout)
        if worker.is_alive():
            logger.warning("Синхронизация БД не завершилась за %.1f с", timeout)
    with _cond:
        if _worker is worker and not worker.is_alive():
            _worker = None
