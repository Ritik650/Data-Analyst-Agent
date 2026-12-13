#!/bin/sh
# Worker container entrypoint.
# Container hosts (Render web services, Hugging Face Docker Spaces) expect an HTTP
# listener on $PORT to consider the service healthy, and Render's free tier wakes a
# sleeping service when that port gets a request. Serve a trivial page alongside Celery.
mkdir -p /tmp/health && echo "worker alive" > /tmp/health/index.html
python -m http.server "${PORT:-7860}" --directory /tmp/health &

# gossip/mingle/heartbeat are worker-to-worker chatter: useless with one worker and
# each costs Redis commands on a metered free tier.
exec celery -A worker.tasks worker \
  --loglevel=info \
  --concurrency="${CELERY_CONCURRENCY:-2}" \
  --without-gossip --without-mingle --without-heartbeat
