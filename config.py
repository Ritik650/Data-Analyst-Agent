"""Central configuration — everything is overridable via environment variables."""
import os

# LLM (Google Gemini — free tier at https://aistudio.google.com/apikey)
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "16000"))

# Redis (local: redis://localhost:6379/0, Upstash: rediss://default:<pass>@<host>:6379)
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

# Seconds the worker blocks on each broker poll. Celery's default (1s) issues a Redis
# command every second even when idle, which eats a free Upstash quota fast.
BROKER_POLL_SECONDS = int(os.getenv("BROKER_POLL_SECONDS", "10"))

# The worker writes a heartbeat key so the API (and the web UI) can tell whether a worker
# is actually consuming jobs. It counts as offline after WORKER_STALE_SECONDS of silence.
WORKER_HEARTBEAT_SECONDS = int(os.getenv("WORKER_HEARTBEAT_SECONDS", "30"))
WORKER_STALE_SECONDS = int(os.getenv("WORKER_STALE_SECONDS", "120"))

# Comma-separated origins allowed to call the API from a browser on another domain.
# Not needed for the built-in web UI, which is served from the API's own origin.
CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]

# Job / report lifecycle
REPORT_TTL_SECONDS = int(os.getenv("REPORT_TTL_SECONDS", "86400"))  # 24h
MAX_DATASET_BYTES = int(os.getenv("MAX_DATASET_BYTES", str(4 * 1024 * 1024)))  # Vercel body limit is 4.5MB

# Sandbox limits
SANDBOX_TIMEOUT_SECONDS = int(os.getenv("SANDBOX_TIMEOUT_SECONDS", "90"))
SANDBOX_MEMORY_MB = int(os.getenv("SANDBOX_MEMORY_MB", "1536"))  # RLIMIT_AS; must fit pandas+matplotlib imports
SANDBOX_CPU_SECONDS = int(os.getenv("SANDBOX_CPU_SECONDS", "60"))

# Agent loop caps
MAX_CODER_RETRIES = int(os.getenv("MAX_CODER_RETRIES", "3"))   # total attempts per plan step
MAX_CRITIC_RETRIES = int(os.getenv("MAX_CRITIC_RETRIES", "2"))  # insight regenerations on ungrounded claims
MAX_PLAN_QUESTIONS = int(os.getenv("MAX_PLAN_QUESTIONS", "5"))
