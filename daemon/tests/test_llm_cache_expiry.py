"""The model reply cache: old replies are neither kept nor served, and its size is capped when it opens."""

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pilot.models import cache as cache_module
from pilot.models.cache import CACHE_MAX_AGE, LLMCache

NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    moment = [NOW]
    monkeypatch.setattr(cache_module, "_now", lambda: moment[0])
    return moment


def _insert(db: Path, rows: list[tuple[str, datetime]]) -> None:
    with sqlite3.connect(db) as conn:
        conn.executemany(
            "INSERT INTO llm_cache (prompt_hash, model, provider, temperature, response, created_at) "
            "VALUES (?, 'model-a', 'provider-a', 0.0, ?, ?)",
            [(key, f"reply {key}", cache_module._stamp(when)) for key, when in rows],
        )
    conn.close()


def _keys(db: Path) -> set[str]:
    conn = sqlite3.connect(db)
    try:
        return {row[0] for row in conn.execute("SELECT prompt_hash FROM llm_cache")}
    finally:
        conn.close()


async def _create(db: Path) -> None:
    cache = LLMCache(db)
    await cache.initialize()
    await cache.close()


async def test_old_rows_are_deleted_when_the_cache_opens(tmp_path: Path, clock) -> None:
    db = tmp_path / "cache.db"
    await _create(db)
    _insert(db, [("old", NOW - CACHE_MAX_AGE - timedelta(hours=1)), ("recent", NOW - timedelta(days=2))])

    cache = LLMCache(db)
    await cache.initialize()
    await cache.close()

    assert _keys(db) == {"recent"}


async def test_a_row_that_ages_past_the_limit_is_not_served(tmp_path: Path, clock) -> None:
    cache = LLMCache(tmp_path / "cache.db")
    await cache.initialize()
    try:
        assert await cache.set("invented prompt", "model-a", "provider-a", 0.0, False, "invented reply")
        assert await cache.get("invented prompt", "model-a", "provider-a", 0.0, False) == "invented reply"

        clock[0] = NOW + CACHE_MAX_AGE + timedelta(minutes=1)

        assert await cache.get("invented prompt", "model-a", "provider-a", 0.0, False) is None
    finally:
        await cache.close()


async def test_only_the_newest_rows_are_kept(tmp_path: Path, clock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_module, "CACHE_MAX_ROWS", 3)
    db = tmp_path / "cache.db"
    await _create(db)
    _insert(db, [(f"row-{n}", NOW - timedelta(hours=n)) for n in range(6)])

    await _create(db)

    assert _keys(db) == {"row-0", "row-1", "row-2"}


async def test_the_default_size_limit_is_twenty_thousand() -> None:
    assert cache_module.CACHE_MAX_ROWS == 20_000
    assert timedelta(days=30) == CACHE_MAX_AGE
