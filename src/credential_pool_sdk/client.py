from __future__ import annotations

import json
from time import time
from typing import Any

from redis.asyncio import Redis

from .errors import CredentialLeaseError, CredentialNotFoundError
from .models import CredentialItem, PoolStats


class RedisCredentialPool:
    """Redis-backed credential pool with shared and exclusive fetch modes."""

    ACQUIRE_AVAILABLE_SCRIPT = """
local active_key = KEYS[1]
local available_key = KEYS[2]
local lease_owner_key = KEYS[3]
local lease_expiry_key = KEYS[4]
local owner = ARGV[1]
local expiry = tonumber(ARGV[2])
local exclude_json = ARGV[3]
local exclude = {}

if exclude_json and exclude_json ~= '' then
  local decoded = cjson.decode(exclude_json)
  for _, value in ipairs(decoded) do
    exclude[tostring(value)] = true
  end
end

for i = 1, 10 do
  local key = redis.call('SRANDMEMBER', available_key)
  if not key then
    return nil
  end
  if exclude[tostring(key)] ~= true and redis.call('SISMEMBER', active_key, key) == 1 and redis.call('SREM', available_key, key) == 1 then
    redis.call('HSET', lease_owner_key, key, owner)
    redis.call('ZADD', lease_expiry_key, expiry, key)
    return key
  end
end
return nil
"""

    RELEASE_SCRIPT = """
local active_key = KEYS[1]
local available_key = KEYS[2]
local lease_owner_key = KEYS[3]
local lease_expiry_key = KEYS[4]
local key = ARGV[1]
local owner = ARGV[2]

local current_owner = redis.call('HGET', lease_owner_key, key)
if current_owner == false then
  return 0
end
if owner ~= '' and current_owner ~= owner then
  return -1
end

redis.call('HDEL', lease_owner_key, key)
redis.call('ZREM', lease_expiry_key, key)
if redis.call('SISMEMBER', active_key, key) == 1 then
  redis.call('SADD', available_key, key)
end
return 1
"""

    def __init__(self, redis_client: Redis, pool_name: str) -> None:
        self.redis = redis_client
        self.pool_name = pool_name

    @classmethod
    def from_url(cls, redis_url: str, pool_name: str, **kwargs: Any) -> "RedisCredentialPool":
        return cls(Redis.from_url(redis_url, decode_responses=True, **kwargs), pool_name=pool_name)

    @property
    def items_key(self) -> str:
        return f"credential_pool:{self.pool_name}:items"

    @property
    def active_key(self) -> str:
        return f"credential_pool:{self.pool_name}:active"

    @property
    def available_key(self) -> str:
        return f"credential_pool:{self.pool_name}:available"

    @property
    def failures_key(self) -> str:
        return f"credential_pool:{self.pool_name}:failures"

    @property
    def lease_owner_key(self) -> str:
        return f"credential_pool:{self.pool_name}:lease_owner"

    @property
    def lease_expiry_key(self) -> str:
        return f"credential_pool:{self.pool_name}:lease_expiry"

    async def close(self) -> None:
        await self.redis.aclose()

    async def add(self, item: CredentialItem) -> None:
        payload = json.dumps(item.to_dict(), ensure_ascii=False, separators=(",", ":"))
        pipe = self.redis.pipeline()
        pipe.hset(self.items_key, item.key, payload)
        pipe.sadd(self.active_key, item.key)
        if item.status == "active":
            pipe.sadd(self.available_key, item.key)
        else:
            pipe.srem(self.available_key, item.key)
        await pipe.execute()

    async def add_many(self, items: list[CredentialItem]) -> None:
        if not items:
            return
        pipe = self.redis.pipeline()
        for item in items:
            payload = json.dumps(item.to_dict(), ensure_ascii=False, separators=(",", ":"))
            pipe.hset(self.items_key, item.key, payload)
            pipe.sadd(self.active_key, item.key)
            if item.status == "active":
                pipe.sadd(self.available_key, item.key)
            else:
                pipe.srem(self.available_key, item.key)
        await pipe.execute()

    async def get(self, key: str) -> CredentialItem | None:
        payload = await self.redis.hget(self.items_key, key)
        if not payload:
            return None
        return CredentialItem.from_dict(json.loads(payload))

    async def list(self, limit: int = 100) -> list[CredentialItem]:
        values = await self.redis.hvals(self.items_key)
        items = [CredentialItem.from_dict(json.loads(value)) for value in values[: max(0, limit)]]
        return items

    async def update(self, key: str, patch: dict[str, Any]) -> CredentialItem:
        item = await self.get(key)
        if item is None:
            raise CredentialNotFoundError(key)
        data = item.to_dict()
        data.update(patch)
        data["updated_at"] = int(time())
        updated = CredentialItem.from_dict(data)
        await self.add(updated)
        return updated

    async def remove(self, key: str) -> bool:
        pipe = self.redis.pipeline()
        pipe.hdel(self.items_key, key)
        pipe.srem(self.active_key, key)
        pipe.srem(self.available_key, key)
        pipe.hdel(self.failures_key, key)
        pipe.hdel(self.lease_owner_key, key)
        pipe.zrem(self.lease_expiry_key, key)
        result = await pipe.execute()
        return bool(result[0])

    async def random_get(self, exclude_keys: set[str] | None = None) -> CredentialItem | None:
        exclude_keys = exclude_keys or set()
        for _ in range(10):
            key = await self.redis.srandmember(self.active_key)
            if not key:
                return None
            key = str(key)
            if key not in exclude_keys:
                return await self.get(key)
        all_keys = await self.redis.smembers(self.active_key)
        for key in all_keys:
            key = str(key)
            if key not in exclude_keys:
                return await self.get(key)
        return None

    async def acquire_available(
        self,
        owner: str,
        lease_ttl: int = 60,
        exclude_keys: set[str] | None = None,
    ) -> CredentialItem | None:
        expiry = int(time()) + max(1, lease_ttl)
        exclude_json = json.dumps(sorted(exclude_keys or set()), ensure_ascii=False, separators=(",", ":"))
        key = await self.redis.eval(
            self.ACQUIRE_AVAILABLE_SCRIPT,
            4,
            self.active_key,
            self.available_key,
            self.lease_owner_key,
            self.lease_expiry_key,
            owner,
            expiry,
            exclude_json,
        )
        if not key:
            return None
        return await self.get(str(key))

    async def release(self, key: str, owner: str | None = None) -> bool:
        result = int(
            await self.redis.eval(
                self.RELEASE_SCRIPT,
                4,
                self.active_key,
                self.available_key,
                self.lease_owner_key,
                self.lease_expiry_key,
                key,
                owner or "",
            )
        )
        if result < 0:
            raise CredentialLeaseError(f"lease owner mismatch for key={key}")
        return result > 0

    async def reclaim_expired_leases(self, now_ts: int | None = None) -> int:
        now_ts = now_ts or int(time())
        expired_keys = await self.redis.zrangebyscore(self.lease_expiry_key, "-inf", now_ts)
        if not expired_keys:
            return 0
        pipe = self.redis.pipeline()
        for key in expired_keys:
            pipe.hdel(self.lease_owner_key, key)
            pipe.zrem(self.lease_expiry_key, key)
            pipe.sadd(self.available_key, key)
        await pipe.execute()
        return len(expired_keys)

    async def record_success(self, key: str) -> None:
        await self.redis.hdel(self.failures_key, key)

    async def record_failure(self, key: str, amount: int = 1) -> int:
        return int(await self.redis.hincrby(self.failures_key, key, amount))

    async def get_failure_count(self, key: str) -> int:
        return int(await self.redis.hget(self.failures_key, key) or 0)

    async def count(self) -> int:
        return int(await self.redis.scard(self.active_key))

    async def count_available(self) -> int:
        return int(await self.redis.scard(self.available_key))

    async def count_leased(self) -> int:
        return int(await self.redis.hlen(self.lease_owner_key))

    async def stats(self) -> PoolStats:
        total, available, leased, failures = await self.redis.pipeline()\
            .scard(self.active_key)\
            .scard(self.available_key)\
            .hlen(self.lease_owner_key)\
            .hlen(self.failures_key)\
            .execute()
        return PoolStats(
            total=int(total),
            available=int(available),
            leased=int(leased),
            failures=int(failures),
        )
