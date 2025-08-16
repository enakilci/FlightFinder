import time
import asyncio
import aioredis

async def token_bucket(redis, key: str, capacity: int, refill_rate: int) -> bool:
    """
    Token bucket: capacity = max tokens,
    refill_rate = tokens per second.
    """
    now = int(time.time())
    bucket_key = f"ratelimit:{key}"
    last_key = f"{bucket_key}:last"
    tokens_key = f"{bucket_key}:tokens"

    async with redis.pipeline(transaction=True) as pipe:
        # read last refill time & tokens
        last, tokens = await redis.mget(last_key, tokens_key)
        last = int(last) if last else now
        tokens = float(tokens) if tokens else capacity

        # refill
        elapsed = now - last
        tokens = min(capacity, tokens + elapsed * refill_rate)
        allowed = tokens >= 1

        if allowed:
            tokens -= 1

        await pipe.set(last_key, now)
        await pipe.set(tokens_key, tokens)
        await pipe.execute()

    return allowed
