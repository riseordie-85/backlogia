FROM python:3.11-slim

WORKDIR /app

# Install system dependencies for legendary-gl (Epic Games) and Nile
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements first for better layer caching
COPY requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Install Nile (Amazon Games client) from GitHub, pinned to v1.2.0
# (Nile's newest commits don't install cleanly). Patch pyproject.toml for packaging.
ARG NILE_REF=1ed408a
RUN pip install --no-cache-dir pycryptodome zstandard requests protobuf json5 \
    && git clone https://github.com/imLinguin/nile.git /opt/nile \
    && cd /opt/nile \
    && git checkout ${NILE_REF} \
    && sed -i 's/dynamic = \["version"\]/version = "1.2.0"/' pyproject.toml \
    && (grep -q '^\[tool.setuptools.packages.find\]' pyproject.toml \
        || printf '[tool.setuptools.packages.find]\ninclude = ["nile*"]\n' >> pyproject.toml) \
    && pip install --no-cache-dir . \
    && nile --version

# Copy application code
COPY web/ ./web/

# Create data directory for the database
RUN mkdir -p /data

# Set environment variables
ENV PYTHONUNBUFFERED=1
ENV DATABASE_PATH=/data/game_library.db

EXPOSE 5050

# Run the FastAPI application
CMD ["uvicorn", "web.main:app", "--host", "0.0.0.0", "--port", "5050"]
