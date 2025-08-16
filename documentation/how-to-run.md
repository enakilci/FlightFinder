# How to run it — step by step

You’ve got two clean options. If you’re already set up for Docker, Option A is the fastest. If not, use Option B (local venv).

## Option A) Run with Docker + Docker Compose (recommended)

1. **Create project structure** (minimal)

```
your-project/
  main.py
  db/
    models.py
    __init__.py
  jobs/
    aggregate_fares.py
    __init__.py
  clients/
    __init__.py
    amadeus.py
    kiwi.py
  config.py
  requirements.txt
  Dockerfile
  docker-compose.yml
  .env
```

> You already have `main.py`, `models.py`, the clients, and the scheduler snippets from our previous turns. If you’re missing `Dockerfile` / `docker-compose.yml`, let me know and I’ll paste complete versions.

2. **Fill `.env`** (put this in the project root)

```
APP_ENV=dev
DEFAULT_CURRENCY=EUR

# Providers
AMADEUS_CLIENT_ID=your_amadeus_id
AMADEUS_CLIENT_SECRET=your_amadeus_secret
AMADEUS_ENV=test   # or 'production'
KIWI_API_KEY=      # optional, leave empty if not using Kiwi yet

# Redis and Postgres (match docker-compose services)
REDIS_URL=redis://redis:6379/0
DATABASE_URL=postgresql+asyncpg://user:pass@db/ham
```

3. **Build & start**

```bash
docker compose up --build
```

4. **Verify health**

```bash
curl http://localhost:8000/health
# => {"status":"ok"}
```

5. **Try a search (Kiwi-style date format, if Kiwi configured)**

```bash
curl "http://localhost:8000/search/anywhere?origin=HAM&date_from=01/09/2025&date_to=30/09/2025&adults=1&use_kiwi=true&use_amadeus=false"
```

6. **Try the destinations grid** (reads the aggregate table; initially empty until your background job populates it)

```bash
curl "http://localhost:8000/search/grid?origin=HAM"
```

> Notes:
>
> * Tables are created automatically at app start (`Base.metadata.create_all`) — good for dev. For production, use Alembic migrations.
> * If you don’t have Kiwi/Amadeus keys yet, you can disable a provider via query params: `use_amadeus=false` or `use_kiwi=false`.

---

## Option B) Run locally (Python venv)

1. **Create and activate a virtualenv**

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
```

2. **Install dependencies**

```bash
pip install --upgrade pip
pip install -r requirements.txt
```

3. **Start Postgres & Redis (via Docker, even if the app runs locally)**

```bash
docker run -d --name ham-postgres -e POSTGRES_USER=user -e POSTGRES_PASSWORD=pass -e POSTGRES_DB=ham -p 5432:5432 postgres:15
docker run -d --name ham-redis -p 6379:6379 redis:7
```

4. **Create `.env`** (same content as Option A, but with local hostnames)

```
APP_ENV=dev
DEFAULT_CURRENCY=EUR

AMADEUS_CLIENT_ID=your_amadeus_id
AMADEUS_CLIENT_SECRET=your_amadeus_secret
AMADEUS_ENV=test
KIWI_API_KEY=

REDIS_URL=redis://localhost:6379/0
DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/ham
```

5. **Run the API**

```bash
uvicorn main:app --reload
```

6. **Smoke test**

```bash
curl http://127.0.0.1:8000/health
curl "http://127.0.0.1:8000/search/anywhere?origin=HAM&date_from=01/09/2025&date_to=30/09/2025&adults=1&use_amadeus=false&use_kiwi=false"
```

> The second call will return an empty list when both providers are disabled — that’s expected. Enable at least one provider and set its keys in `.env`.

---

## Tips & gotchas (short and practical)

* **Date formats**

  * Amadeus “Inspiration”/“Offers” uses `YYYY-MM-DD` (your endpoint param: `departure_date_iso`).
  * Kiwi uses `DD/MM/YYYY` (`date_from`, `date_to`).

* **Background job**

  * We moved to **FastAPI lifespan**; the APScheduler job is started before `yield` and shut down after `yield`.
  * The job uses your **shared session factory** (`app.state.db`) so it doesn’t create its own engines.

* **Provider throttling**

  * Our **token bucket** rate limiter protects you from 429s. Tweak the capacity/refill to match your contract.

* **Schema bootstrap**

  * In dev, `create_all` is fine. In prod, wire **Alembic** and drop `create_all`.

* **Environment parity**

  * Keep `.env` values for **production** in your secret manager (Vault/KMS), not in files.