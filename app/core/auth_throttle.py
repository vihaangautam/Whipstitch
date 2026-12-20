"""Throttles for the two unauthenticated auth routes: sign-in and sign-up.

Sign-in: failures per email (5 per 15 minutes) and, where the client IP can be trusted, per
IP (20 per 15 minutes, against one IP spraying many accounts). Once a key is over its limit,
every attempt on it is refused until the window ends, the correct password included;
otherwise a 200 among the 429s would still tell an attacker which guess was right.

Sign-up: new accounts per trusted IP (5 per hour) plus a site-wide ceiling (30 per hour).
The ceiling is the only control on a host without a trustworthy client IP (Render). It stops
mass account creation, at the cost that a flood can also hold real sign-ups off until the
hour ends.

The client IP is only used when FORWARDED_ALLOW_IPS is set, the same variable uvicorn reads to
trust X-Forwarded-For. Behind Caddy (docker-compose.prod.yml) that header is the real client.
On Render the proxy passes through whatever the client sent, so a per-IP limit there would
either be spoofable or lump every user onto one proxy address.

Redis holds the counters when reachable; otherwise they live in this process, which is
correct for a single instance and resets on restart.
"""
import hashlib
import time
from typing import Dict, List, Optional, Tuple

from fastapi import Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

WINDOW_SECONDS = 15 * 60
MAX_PER_EMAIL = 5
MAX_PER_IP = 20

SIGNUP_WINDOW_SECONDS = 60 * 60
MAX_SIGNUPS_PER_IP = 5
MAX_SIGNUPS_TOTAL = 30
SIGNUP_TOTAL_KEY = "signup:total"

_REDIS_DOWN = (RedisError, OSError, TimeoutError, ConnectionError)
# After a failed connect, skip Redis for a minute instead of paying the connect timeout on
# every request.
_redis_down_until = 0.0
_local: Dict[str, Tuple[float, int]] = {}  # key -> (window ends at, count)

Keys = List[Tuple[str, int]]  # (counter key, limit)


def client_ip(request: Request) -> Optional[str]:
    """The caller's IP, or None where the proxy in front can't vouch for it."""
    return request.client.host if settings.FORWARDED_ALLOW_IPS and request.client else None


async def _redis() -> Optional[Redis]:
    if time.monotonic() < _redis_down_until:
        return None
    return Redis.from_url(
        settings.REDIS_URL, decode_responses=True, socket_connect_timeout=0.5, socket_timeout=1.0
    )


def _mark_redis_down(error: Exception) -> None:
    global _redis_down_until
    _redis_down_until = time.monotonic() + 60
    logger.warning("auth_throttle_redis_unavailable_using_process_local", error=str(error))


async def _wait(keys: Keys) -> int:
    """Seconds until every key is under its limit; 0 when the caller may go now."""
    conn = await _redis()
    if conn is not None:
        try:
            wait = 0
            for key, limit in keys:
                if int(await conn.get(key) or 0) >= limit:
                    wait = max(wait, await conn.ttl(key), 1)
            return wait
        except _REDIS_DOWN as e:
            _mark_redis_down(e)
        finally:
            await conn.aclose()

    now = time.monotonic()
    wait = 0
    for key, limit in keys:
        ends_at, count = _local.get(key, (0.0, 0))
        if ends_at > now and count >= limit:
            wait = max(wait, int(ends_at - now) + 1)
    return wait


async def _hit(keys: Keys, window: int) -> None:
    conn = await _redis()
    if conn is not None:
        try:
            for key, _ in keys:
                if await conn.incr(key) == 1:
                    await conn.expire(key, window)
            return
        except _REDIS_DOWN as e:
            _mark_redis_down(e)
        finally:
            await conn.aclose()

    now = time.monotonic()
    for key, (ends_at, _) in list(_local.items()):
        if ends_at <= now:
            del _local[key]
    for key, _ in keys:
        ends_at, count = _local.get(key, (now + window, 0))
        _local[key] = (ends_at, count + 1)


def _login_keys(email: str, ip: Optional[str]) -> Keys:
    digest = hashlib.sha256(email.encode("utf-8")).hexdigest()
    keys = [(f"login_fail:email:{digest}", MAX_PER_EMAIL)]
    if ip:
        keys.append((f"login_fail:ip:{ip}", MAX_PER_IP))
    return keys


def _signup_keys(ip: Optional[str]) -> Keys:
    keys = [(SIGNUP_TOTAL_KEY, MAX_SIGNUPS_TOTAL)]
    if ip:
        keys.append((f"signup:ip:{ip}", MAX_SIGNUPS_PER_IP))
    return keys


async def retry_after(email: str, ip: Optional[str]) -> int:
    return await _wait(_login_keys(email, ip))


async def record_failure(email: str, ip: Optional[str]) -> None:
    await _hit(_login_keys(email, ip), WINDOW_SECONDS)


async def clear(email: str) -> None:
    """A correct password resets that email's count. The IP count is left alone, so a
    sprayer can't reset it by logging into its own account between guesses."""
    key = _login_keys(email, None)[0][0]
    _local.pop(key, None)
    conn = await _redis()
    if conn is not None:
        try:
            await conn.delete(key)
        except _REDIS_DOWN as e:
            _mark_redis_down(e)
        finally:
            await conn.aclose()


async def signup_retry_after(ip: Optional[str]) -> int:
    return await _wait(_signup_keys(ip))


async def record_signup(ip: Optional[str]) -> None:
    await _hit(_signup_keys(ip), SIGNUP_WINDOW_SECONDS)
