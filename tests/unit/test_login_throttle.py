"""Sign-in throttling: guesses stop after the limit, even the right one."""
import uuid

import pytest
from redis.asyncio import Redis

from app.core import login_throttle
from app.core.config import settings


async def _register(client) -> str:
    email = f"throttle_{uuid.uuid4().hex[:10]}@example.test"
    reg = await client.post(
        "/v1/auth/register",
        json={"email": email, "password": "CorrectHorse9", "full_name": "Throttle Test"},
    )
    assert reg.status_code == 201
    return email


def _login(client, email, password):
    return client.post("/v1/auth/login", json={"email": email, "password": password})


@pytest.mark.asyncio
async def test_email_locked_after_five_failures_even_for_the_right_password(async_client):
    email = await _register(async_client)

    for _ in range(login_throttle.MAX_PER_EMAIL):
        assert (await _login(async_client, email, "wrong-guess")).status_code == 401

    blocked = await _login(async_client, email, "CorrectHorse9")
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0

    other = await _register(async_client)
    assert (await _login(async_client, other, "CorrectHorse9")).status_code == 200


@pytest.mark.asyncio
async def test_success_resets_the_email_count(async_client):
    email = await _register(async_client)
    for _ in range(login_throttle.MAX_PER_EMAIL - 1):
        await _login(async_client, email, "wrong-guess")
    assert (await _login(async_client, email, "CorrectHorse9")).status_code == 200
    for _ in range(login_throttle.MAX_PER_EMAIL - 1):
        assert (await _login(async_client, email, "wrong-guess")).status_code == 401


@pytest.mark.asyncio
async def test_ip_limit_only_when_the_proxy_is_trusted(async_client, monkeypatch):
    # Unknown emails count too: no account needed to be throttled, and none is revealed.
    spray = [f"spray_{uuid.uuid4().hex[:10]}@example.test" for _ in range(login_throttle.MAX_PER_IP)]

    for email in spray:  # no FORWARDED_ALLOW_IPS: IP not tracked
        await _login(async_client, email, "wrong-guess")
    assert (await _login(async_client, "fresh1@example.test", "wrong-guess")).status_code == 401

    monkeypatch.setattr(settings, "FORWARDED_ALLOW_IPS", "*")
    ip_key = "login_fail:ip:127.0.0.1"
    try:
        for email in spray:
            await _login(async_client, email.replace("spray", "spray2"), "wrong-guess")
        assert (await _login(async_client, f"fresh_{uuid.uuid4().hex}@example.test", "wrong-guess")).status_code == 429
    finally:
        login_throttle._local.pop(ip_key, None)
        try:
            conn = Redis.from_url(settings.REDIS_URL, socket_connect_timeout=0.5)
            await conn.delete(ip_key)
            await conn.aclose()
        except Exception:
            pass
