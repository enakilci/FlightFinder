import os
import hashlib
import json
import asyncio
import time
from typing import Any, Dict, List, Optional

import httpx
from fastapi import FastAPI, HTTPException, Query
from pydantic import Field
from pydantic_settings import BaseSettings
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from sqlalchemy import select, func

from jobs.aggregate_fares import recompute_aggregates
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends

from db.models import Base, Search, Offer, DailyDestinationAggregate

from apscheduler.schedulers.asyncio import AsyncIOScheduler
# from aioredis.exceptions import TimeoutError as RedisTimeoutError
from httpx import TimeoutException as HttpxTimeout

from redis import asyncio as aioredis

from redis.exceptions import TimeoutError as RedisTimeoutError


# ---------------- Config ----------------
class Settings(BaseSettings):
    amadeus_client_id: str = Field(alias="AMADEUS_CLIENT_ID")
    amadeus_client_secret: str = Field(alias="AMADEUS_CLIENT_SECRET")
    amadeus_env: str = Field(default="test", alias="AMADEUS_ENV")
    kiwi_api_key: Optional[str] = Field(default=None, alias="KIWI_API_KEY")
    redis_url: str = Field(alias="REDIS_URL")
    default_currency: str = Field(default="EUR", alias="DEFAULT_CURRENCY")
    database_url: str = Field(alias="DATABASE_URL")

    class Config:
        env_file = ".env"
        extra = "ignore"

settings = Settings()

# ---------------- Utils ----------------
def cache_key(prefix: str, payload: Dict[str, Any]) -> str:
    m = hashlib.sha256(json.dumps(payload, sort_keys=True).encode())
    return f"{prefix}:{m.hexdigest()}"

def itinerary_fingerprint(offer: Dict[str, Any]) -> str:
    segs = []
    for itin in offer.get("itineraries", []):
        for s in itin.get("segments", []):
            segs.append(f"{s.get('carrier')}{s.get('flightNumber')}{s.get('departure')}{s.get('arrival')}")
    return hashlib.md5("|".join(segs).encode()).hexdigest()

# ---------------- Rate limiting ----------------
async def token_bucket(redis, key: str, capacity: int, refill_rate: float) -> bool:
    now = int(time.time())
    bucket_key = f"ratelimit:{key}"
    last_key = f"{bucket_key}:last"
    tokens_key = f"{bucket_key}:tokens"

    async with redis.pipeline(transaction=True) as pipe:
        last, tokens = await redis.mget(last_key, tokens_key)
        last = int(last) if last else now
        tokens = float(tokens) if tokens else capacity

        elapsed = now - last
        tokens = min(capacity, tokens + elapsed * refill_rate)
        allowed = tokens >= 1
        if allowed:
            tokens -= 1

        await pipe.set(last_key, now)
        await pipe.set(tokens_key, tokens)
        await pipe.execute()

    return allowed

async def guarded_request(redis, provider: str, func, *args, **kwargs):
    if not await token_bucket(redis, provider, capacity=60, refill_rate=1):  # 60 req/min
        raise HTTPException(status_code=429, detail=f"Rate limit exceeded for {provider}")
    for attempt in range(3):
        try:
            return await func(*args, **kwargs)
        except httpx.HTTPStatusError as e:
            if e.response.status_code >= 500 and attempt < 2:
                await asyncio.sleep(2 ** attempt)
                continue
            raise

# ---------------- Providers ----------------
class AmadeusClient:
    def __init__(self, client_id: str, client_secret: str, env: str = "test"):
        self.client_id = client_id
        self.client_secret = client_secret
        self.base = "https://test.api.amadeus.com" if env != "production" else "https://api.amadeus.com"
        self._token: Optional[str] = None

    async def _get_token(self) -> str:
        if self._token:
            return self._token
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(
                f"{self.base}/v1/security/oauth2/token",
                data={"grant_type": "client_credentials",
                      "client_id": self.client_id,
                      "client_secret": self.client_secret},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            r.raise_for_status()
            self._token = r.json()["access_token"]
            return self._token

    async def inspiration(self, origin: str, departure_date: Optional[str] = None, currency: str = "EUR") -> List[Dict[str, Any]]:
        token = await self._get_token()
        params = {"origin": origin, "currencyCode": currency}
        if departure_date:
            params["departureDate"] = departure_date
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.get(
                f"{self.base}/v1/shopping/flight-destinations",
                params=params,
                headers={"Authorization": f"Bearer {token}"},
            )
            r.raise_for_status()
            data = r.json().get("data", [])
            out = []
            for d in data:
                out.append({
                    "provider": "amadeus-inspiration",
                    "destination": d.get("destination"),
                    "price": {"amount": float(d["price"]["total"]), "currency": d["price"]["currency"]},
                    "deeplink": d.get("links", {}).get("flightOffers", None)
                })
            return out

    async def offers(self, origin: str, destination: str, departure_date: str, adults: int = 1, currency: str = "EUR") -> List[Dict[str, Any]]:
        token = await self._get_token()
        params = {
            "originLocationCode": origin,
            "destinationLocationCode": destination,
            "departureDate": departure_date,
            "adults": adults,
            "currencyCode": currency,
            "max": 50
        }
        async with httpx.AsyncClient(timeout=40) as client:
            r = await client.get(
                f"{self.base}/v2/shopping/flight-offers",
                params=params,
                headers={"Authorization": f"Bearer {token}"},
            )
            r.raise_for_status()
            data = r.json().get("data", [])
            out = []
            for o in data:
                price = o["price"]["grandTotal"]
                itineraries = []
                for it in o.get("itineraries", []):
                    segments = []
                    for s in it.get("segments", []):
                        segments.append({
                            "carrier": s["carrierCode"],
                            "flightNumber": s["number"],
                            "from": s["departure"]["iataCode"],
                            "to": s["arrival"]["iataCode"],
                            "departure": s["departure"]["at"],
                            "arrival": s["arrival"]["at"]
                        })
                    itineraries.append({"segments": segments})
                out.append({
                    "provider": "amadeus",
                    "destination": destination,
                    "price": {"amount": float(price), "currency": currency},
                    "itineraries": itineraries,
                    "deeplink": None
                })
            return out

class KiwiClient:
    def __init__(self, api_key: str):
        self.api_key = api_key
        self.base = "https://tequila-api.kiwi.com"

    async def search_anywhere(self, origin: str, date_from: str, date_to: str, adults: int = 1, currency: str = "EUR") -> List[Dict[str, Any]]:
        headers = {"apikey": self.api_key}
        params = {
            "fly_from": origin,
            "fly_to": "anywhere",
            "date_from": date_from,
            "date_to": date_to,
            "adults": adults,
            "curr": currency,
            "limit": 200
        }
        async with httpx.AsyncClient(timeout=40, headers=headers) as client:
            r = await client.get(f"{self.base}/v2/search", params=params)
            r.raise_for_status()
            data = r.json().get("data", [])
            out = []
            for o in data:
                segments = []
                for route in o.get("route", []):
                    segments.append({
                        "carrier": route.get("airline"),
                        "flightNumber": route.get("flight_no"),
                        "from": route.get("flyFrom"),
                        "to": route.get("flyTo"),
                        "departure": route.get("local_departure"),
                        "arrival": route.get("local_arrival")
                    })
                out.append({
                    "provider": "kiwi",
                    "destination": o.get("cityCodeTo"),
                    "price": {"amount": float(o.get("price")), "currency": currency},
                    "itineraries": [{"segments": segments}],
                    "deeplink": o.get("deep_link")
                })
            return out

# ---------------- FastAPI ----------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Lifespan context: replaces startup/shutdown events.
    Sets up external services, DB, and background jobs.
    """
    # --- External services ---
    try:
        app.state.redis = await aioredis.from_url(settings.redis_url, timeout=10)
    except RedisTimeoutError:
        raise HTTPException(status_code=503, detail="Redis connection failed")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to connect to Redis: {str(e)}")
    app.state.amadeus = AmadeusClient(settings.amadeus_client_id, settings.amadeus_client_secret, settings.amadeus_env)
    app.state.kiwi = KiwiClient(settings.kiwi_api_key) if settings.kiwi_api_key else None

    # --- Database ---
    app.state.engine = create_async_engine(settings.database_url, future=True, echo=False)
    app.state.db = sessionmaker(app.state.engine, class_=AsyncSession, expire_on_commit=False)

    async with app.state.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # --- Background scheduler ---
    scheduler = AsyncIOScheduler()

    async def run_agg_job():
        async with app.state.db() as session:
            await recompute_aggregates(session)

    scheduler.add_job(lambda: asyncio.create_task(run_agg_job()), "interval", hours=6)
    scheduler.start()

    # yield → app is running
    yield

    # --- Teardown ---
    scheduler.shutdown()
    await app.state.redis.close()
    await app.state.engine.dispose()


app = FastAPI(lifespan=lifespan)

@app.get("/health")
async def health_check():
    return {"status": "ok"}

@app.get("/search/anywhere")
async def search_anywhere(
    origin: str = Query("HAM"),
    date_from: str = Query(..., description="DD/MM/YYYY"),
    date_to: str = Query(..., description="DD/MM/YYYY"),
    departure_date_iso: Optional[str] = Query(None, description="YYYY-MM-DD"),
    adults: int = 1,
    top_n_amadeus: int = 20,
    use_amadeus: bool = True,
    use_kiwi: bool = True,
    currency: str = Query(settings.default_currency)
):
    key = cache_key("anywhere", {
        "origin": origin, "date_from": date_from, "date_to": date_to,
        "departure_date_iso": departure_date_iso, "adults": adults,
        "use_amadeus": use_amadeus, "use_kiwi": use_kiwi, "currency": currency
    })
    cached = await app.state.redis.get(key)
    if cached:
        return json.loads(cached)

    tasks = []
    if use_amadeus:
        async def amadeus_task():
            insp = await guarded_request(app.state.redis, "amadeus", app.state.amadeus.inspiration, origin, departure_date_iso, currency)
            offers_all = []
            for d in sorted(insp, key=lambda x: x["price"]["amount"])[:top_n_amadeus]:
                if departure_date_iso:
                    offers = await guarded_request(app.state.redis, "amadeus", app.state.amadeus.offers, origin, d["destination"], departure_date_iso, adults, currency)
                    offers_all.extend(offers or [d])
                else:
                    offers_all.append(d)
            return offers_all
        tasks.append(amadeus_task())

    if use_kiwi and app.state.kiwi:
        async def kiwi_task():
            return await guarded_request(app.state.redis, "kiwi", app.state.kiwi.search_anywhere, origin, date_from, date_to, adults, currency)
        tasks.append(kiwi_task())

    results_nested = await asyncio.gather(*tasks, return_exceptions=True)
    results: List[Dict[str, Any]] = []
    for r in results_nested:
        if isinstance(r, Exception):
            continue
        results.extend(r)

    best_by_fp: Dict[str, Dict[str, Any]] = {}
    for o in results:
        fp = itinerary_fingerprint(o) or f"{o.get('provider')}:{o.get('destination')}:{o['price']['amount']}"
        if fp not in best_by_fp or o["price"]["amount"] < best_by_fp[fp]["price"]["amount"]:
            best_by_fp[fp] = o

    payload = {"origin": origin, "currency": currency, "count": len(best_by_fp), "results": list(best_by_fp.values())}
    await app.state.redis.setex(key, 60 * 15, json.dumps(payload))

    # Persist to DB
    async with app.state.db() as session:
        search = Search(origin=origin, date_from=date_from, date_to=date_to, adults=adults)
        session.add(search)
        await session.flush()
        for o in best_by_fp.values():
            session.add(Offer(
                search_id=search.id,
                provider=o["provider"],
                destination=o["destination"],
                price=o["price"]["amount"],
                currency=o["price"]["currency"],
                itineraries=o.get("itineraries"),
                deeplink=o.get("deeplink")
            ))
        await session.commit()

    return payload

@app.get("/search/grid")
async def search_grid(origin: str = Query("HAM")):
    async with app.state.db() as session:
        # Aggregation table: get cheapest per destination
        stmt = (
            select(
                DailyDestinationAggregate.destination,
                func.min(DailyDestinationAggregate.cheapest_price).label("min_price"),
                DailyDestinationAggregate.currency
            )
            .where(DailyDestinationAggregate.origin == origin)
            .group_by(DailyDestinationAggregate.destination, DailyDestinationAggregate.currency)
        )
        rows = (await session.execute(stmt)).all()
        return {"origin": origin, "grid": [{"destination": r[0], "price": {"amount": r[1], "currency": r[2]}} for r in rows]}