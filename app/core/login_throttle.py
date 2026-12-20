"""Failed sign-in throttling, so passwords can't be guessed at network speed.

Counts failures per email (5 per 15 minutes) and, where the client IP can be trusted, per IP
(20 per 15 minutes, against one IP spraying many accounts). Once a key is over its limit,
every attempt on it is refused until the window ends, the correct password included;
otherwise a 200 among the 429s would still tell an attacker which guess was right.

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

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

WINDOW_SECONDS = 15 * 60
MAX_PER_EMAIL = 5
MAX_PER_IP = 20

_REDIS_DOWN = (RedisError, OSError, TimeoutError, ConnectionError)
# After a failed connect, skip Redis for a minute instead of paying the connect timeout on
# every sign-in.
_redis_down_until = 0.0
_local: Dict[str, Tuple[float, int]] = {}  # key -> (window ends at, failures)


def _keys(email: str, ip: Optional[str]) -> List[Tuple[str, int]]:
    digest = hashlib.sha256(email.encode("utf-8")).hexdigest()
    keys = [(f"login_fail:email:{digest}", MAX_PER_EMAIL)]
    if ip:
        keys.append((f"login_fail:ip:{ip}", MAX_PER_IP))
    return keys


async def _redis() -> Optional[Redis]:
    if time.monotonic() < _redis_down_until:
        return None
    return Redis.from_url(
        settings.REDIS_URL, decode_responses=True, socket_connect_timeout=0.5, socket_timeout=1.0
    )


def _mark_redis_down(error: Exception) -> None:
    global _redis_down_until
    _redis_down_until = time.monotonic() + 60
    logger.warning("login_throttle_redis_unavailable_using_process_local", error=str(error))


async def retry_after(email: str, ip: Optional[str]) -> int:
    """Seconds until this email/IP may try again; 0 when it may try now."""
    keys = _keys(email, ip)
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
        ends_at, failures = _local.get(key, (0.0, 0))
        if ends_at > now and failures >= limit:
            wait = max(wait, int(ends_at - now) + 1)
    return wait


async def record_failure(email: str, ip: Optional[str]) -> None:
    keys = _keys(email, ip)
    conn = await _redis()
    if conn is not None:
        try:
            for key, _ in keys:
                if await conn.incr(key) == 1:
                    await conn.expire(key, WINDOW_SECONDS)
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
        ends_at, failures = _local.get(key, (now + WINDOW_SECONDS, 0))
        _local[key] = (ends_at, failures + 1)


async def clear(email: str) -> None:
    """A correct password resets that email's count. The IP count is left alone, so a
    sprayer can't reset it by logging into its own account between guesses."""
    key = _keys(email, None)[0][0]
    _local.pop(key, None)
    conn = await _redis()
    if conn is not None:
        try:
            await conn.delete(key)
        except _REDIS_DOWN as e:
            _mark_redis_down(e)
        finally:
            await conn.aclose()
