"""FastAPI app — the thin async front door.

GET  /                 web UI in a browser; service description (JSON) otherwise
POST /analyze          enqueue a job, return job_id immediately
                       (template=ledger: monthly expense report from a ledger CSV)
GET  /status/{job_id}  poll job state
GET  /report/{job_id}  fetch the finished report (html | pdf | json)
GET  /healthz          API, Redis and worker health (and wakes a sleeping worker)

Deployable to Vercel serverless (see api/index.py) or run with uvicorn locally.
"""
from __future__ import annotations

import os
import urllib.request
import uuid
from pathlib import Path

import kombu.exceptions
import redis
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

import config
from api import storage
from api.celery_app import TASK_RUN_ANALYSIS, celery_app

ALLOWED_EXTENSIONS = {".csv", ".xlsx", ".xls"}
TEMPLATES = {"", "ledger"}
COMMENTARY = {"ai", "rule"}
LEDGER_PROBLEM = "Monthly expense report (ledger template)"

ROOT = Path(__file__).resolve().parent.parent
WEB_INDEX = Path(__file__).resolve().parent / "web" / "index.html"
SAMPLES = {"ledger.csv": ROOT / "examples" / "sample_ledger.csv"}

app = FastAPI(
    title="AI Data-Analyst Agent",
    description="Dataset + natural-language problem statement -> grounded analytical report. "
                "Every number in the report is traceable to real executed code output.",
    version="1.1.0",
)

if config.CORS_ORIGINS:
    app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS,
                       allow_methods=["GET", "POST"], allow_headers=["*"])


@app.exception_handler(redis.exceptions.RedisError)
@app.exception_handler(kombu.exceptions.OperationalError)
async def redis_unavailable(_request: Request, exc: Exception):
    # Without Redis the API can neither queue nor look up jobs. Say so plainly instead of a bare 500.
    target = ("localhost (REDIS_URL is not set)" if not os.getenv("REDIS_URL")
              else "the configured REDIS_URL")
    return JSONResponse(status_code=503, content={
        "detail": f"Job storage is unreachable: could not connect to Redis at {target}.",
        "error": type(exc).__name__,
    })


SERVICE_INFO = {
    "service": "AI Data-Analyst Agent",
    "endpoints": {
        "GET /": "web UI (in a browser)",
        "POST /analyze": "multipart form: file=<csv/xlsx>, problem=<text> -> {job_id}; "
                         "or template=ledger (+ optional month=YYYY-MM, commentary=ai|rule) "
                         "for a monthly expense report. Optional sheet=<name> picks an Excel "
                         "sheet; by default the one matching the question or ledger is used",
        "GET /status/{job_id}": "job state + progress",
        "GET /report/{job_id}?format=html|pdf|json": "finished report",
        "GET /healthz": "API, Redis and worker health",
        "GET /docs": "interactive OpenAPI docs",
    },
}


@app.get("/", include_in_schema=False)
def root(request: Request):
    if "text/html" in request.headers.get("accept", "") and WEB_INDEX.exists():
        return HTMLResponse(WEB_INDEX.read_text(encoding="utf-8"))
    return SERVICE_INFO


@app.get("/api")
def api_info():
    return SERVICE_INFO


def wake_worker() -> bool:
    """Ping a sleeping free-tier worker at config.WORKER_WAKE_URL. Returns whether a ping was sent.

    The timeout is short on purpose: the request reaching the host is what starts the worker,
    so there is no need to wait the minute or so it takes to boot."""
    if not config.WORKER_WAKE_URL:
        return False
    try:
        urllib.request.urlopen(config.WORKER_WAKE_URL, timeout=1.5).close()
    except Exception:
        pass
    return True


@app.get("/healthz")
def healthz():
    """ok is true only when jobs can be queued (Redis reachable). worker.online says whether
    anything will pick them up; worker.llm whether it has a Gemini key; worker.waking that the
    worker was offline and has just been pinged awake."""
    redis_ok = storage.ping()
    hb = storage.worker_heartbeat() if redis_ok else None
    body = {
        "ok": redis_ok,
        "api": True,
        "redis": redis_ok,
        "worker": {
            "online": hb is not None,
            "last_seen_seconds": round(hb["age"], 1) if hb else None,
            "llm": hb.get("llm") if hb else None,
            "waking": bool(redis_ok and hb is None and wake_worker()),
        },
        "limits": {"max_upload_bytes": config.MAX_DATASET_BYTES,
                   "file_types": sorted(ALLOWED_EXTENSIONS)},
    }
    return JSONResponse(status_code=200 if redis_ok else 503, content=body)


@app.get("/samples/{name}", include_in_schema=False)
def sample(name: str):
    path = SAMPLES.get(name)
    if path is None or not path.exists():
        raise HTTPException(404, "No such sample.")
    return FileResponse(path, media_type="text/csv", filename=f"sample_{name}")


@app.post("/analyze", status_code=202)
async def analyze(file: UploadFile = File(...), problem: str = Form(""),
                  template: str = Form(""), month: str = Form(""),
                  commentary: str = Form("ai"), sheet: str = Form("")):
    suffix = Path(file.filename or "upload.csv").suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, f"Unsupported file type '{suffix}'. Use CSV or Excel.")
    template = template.strip().lower()
    if template not in TEMPLATES:
        raise HTTPException(400, f"Unknown template '{template}'. Available: ledger.")
    commentary = commentary.strip().lower() or "ai"
    if commentary not in COMMENTARY:
        raise HTTPException(400, "commentary must be 'ai' or 'rule'.")
    if template == "ledger":
        problem = problem.strip() or LEDGER_PROBLEM
    elif not problem.strip():
        raise HTTPException(400, "A problem statement is required.")

    data = await file.read()
    if len(data) > config.MAX_DATASET_BYTES:
        raise HTTPException(413, f"Dataset exceeds {config.MAX_DATASET_BYTES // (1024*1024)}MB limit.")
    if not data:
        raise HTTPException(400, "Uploaded file is empty.")

    job_id = uuid.uuid4().hex
    storage.save_blob(job_id, f"dataset{suffix}", data)
    storage.init_job(job_id, problem=problem.strip(), filename=file.filename or f"upload{suffix}")
    kwargs = {"template": template or None, "month": month.strip() or None}
    if commentary == "rule":
        kwargs["use_llm"] = False  # only sent when needed, so older workers still accept the task
    if sheet.strip() and suffix in (".xlsx", ".xls"):
        kwargs["sheet"] = sheet.strip()[:100]  # likewise
    celery_app.send_task(TASK_RUN_ANALYSIS, args=[job_id, suffix], kwargs=kwargs)
    if storage.worker_last_seen() is None:
        wake_worker()

    return {"job_id": job_id, "status": "queued",
            "poll": f"/status/{job_id}", "report": f"/report/{job_id}"}


@app.get("/status/{job_id}")
def status(job_id: str):
    state = storage.get_status(job_id)
    if state is None:
        raise HTTPException(404, "Unknown job_id (jobs expire after the report TTL).")
    return state


@app.get("/report/{job_id}")
def report(job_id: str, format: str = "html", download: bool = False):
    state = storage.get_status(job_id)
    if state is None:
        raise HTTPException(404, "Unknown job_id (jobs expire after the report TTL).")
    if state["status"] == "failed":
        raise HTTPException(422, f"Job failed: {state.get('error_summary') or state.get('error')}")
    if state["status"] != "done":
        return JSONResponse(status_code=409, content={
            "detail": "Report not ready yet.", "status": state["status"],
            "stage": state.get("stage"), "progress": state.get("progress"),
        })

    disposition = "attachment" if download else "inline"
    if format == "json":
        payload = storage.get_json(job_id, "result")
        if payload is None:
            raise HTTPException(404, "Result payload expired.")
        if download:
            return JSONResponse(payload, headers={
                "Content-Disposition": f'attachment; filename="report_{job_id}.json"'})
        return payload
    if format == "pdf":
        pdf = storage.get_blob(job_id, "report_pdf")
        if pdf is None:
            raise HTTPException(404, "PDF was not generated for this job (HTML is available).")
        return Response(pdf, media_type="application/pdf", headers={
            "Content-Disposition": f'{disposition}; filename="report_{job_id}.pdf"'})
    html = storage.get_blob(job_id, "report_html")
    if html is None:
        raise HTTPException(404, "Report expired.")
    headers = {"Content-Disposition": f'attachment; filename="report_{job_id}.html"'} if download else {}
    return Response(html, media_type="text/html", headers=headers)
