"""The Temporal worker must not start on the SQLite fallback.

The API degrading to a local SQLite file is deliberate: one process, one file, still usable.
A worker doing the same is silent data loss. It runs in its own container, so its SQLite file
is private: every workflow result it writes lands where no API instance will ever read it.
Found in a local run of docker-compose.prod.yml with an unreachable DATABASE_URL — the API's
file held 1 deal diagnosis, the worker's held 3, for a deal its own file didn't even contain.
"""
import pytest

from app import worker


@pytest.mark.asyncio
async def test_worker_refuses_to_start_on_sqlite_fallback(monkeypatch):
    async def fallback_active():
        return True

    monkeypatch.setattr(worker, "using_sqlite_fallback", fallback_active)

    with pytest.raises(SystemExit) as exc:
        await worker.require_shared_database()
    assert exc.value.code != 0


@pytest.mark.asyncio
async def test_worker_starts_when_postgres_is_reachable(monkeypatch):
    async def postgres_reachable():
        return False

    monkeypatch.setattr(worker, "using_sqlite_fallback", postgres_reachable)

    await worker.require_shared_database()
