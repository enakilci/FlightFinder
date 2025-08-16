# syntax=docker/dockerfile:1

# 1. Base image with Python
FROM python:3.11-slim

# 2. Set workdir
WORKDIR /app

# 3. Install system dependencies (for asyncpg, psycopg2, etc.)
RUN apt-get update && apt-get install -y \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# 4. Copy requirements first (for caching)
COPY requirements.txt .

# 5. Install dependencies
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# 6. Copy the application code
COPY . /app
# COPY . .

# 7. Environment
ENV PYTHONUNBUFFERED=1

# 8. Expose port (FastAPI default)
EXPOSE 8000

# 9. Start server with Uvicorn
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
