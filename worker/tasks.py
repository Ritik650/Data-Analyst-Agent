"""Celery worker task: runs the full analysis pipeline for a queued job.

Start the worker with:
    celery -A worker.tasks worker --loglevel=info --concurrency=2
(add --pool=solo on Windows dev machines)
"""
from __future__ import annotations

import logging
import socket
import sys
import tempfile
import threading
import traceback
from pathlib import Path

# `celery -A worker.tasks` puts the working directory on sys.path only while it loads the
# app, then takes it off again. The pipeline modules are imported lazily inside the task,
# so without this they fail with "No module named 'agents'" and every job stays queued.
# Insert unconditionally: when the cwd *is* the repo root, Celery's own entry is already
# there and gets removed right after this module loads, so a guarded insert would be lost.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celery.signals import worker_ready  # noqa: E402

import config
from api.celery_app import TASK_RUN_ANALYSIS, celery_app
from api import storage

log = logging.getLogger(__name__)


def _heartbeat_loop(name: str, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            storage.beat(name, llm=config.llm_configured())
        except Exception as exc:  # Redis blip: keep the worker alive, try again next tick
            log.warning("heartbeat failed: %s", exc)
        stop.wait(config.WORKER_HEARTBEAT_SECONDS)


@worker_ready.connect
def _start_heartbeat(sender=None, **_kwargs) -> None:
    """Let the API report whether a worker is online (GET /healthz, web UI status)."""
    name = getattr(sender, "hostname", None) or socket.gethostname()
    threading.Thread(target=_heartbeat_loop, args=(name, threading.Event()),
                     name="heartbeat", daemon=True).start()


@celery_app.task(name=TASK_RUN_ANALYSIS, bind=True)
def run_analysis(self, job_id: str, suffix: str, template: str | None = None,
                 month: str | None = None, use_llm: bool = True,
                 sheet: str | None = None) -> None:
    state = storage.get_status(job_id)
    if state is None:
        return  # job expired before a worker picked it up

    def notify(stage: str, progress: int) -> None:
        storage.update_status(job_id, status="running", stage=stage, progress=progress)

    dataset = storage.get_blob(job_id, f"dataset{suffix}")
    if dataset is None:
        storage.update_status(job_id, status="failed", error="Dataset blob expired.",
                              error_summary="The uploaded file expired before a worker picked the job up.")
        return

    tmpdir = tempfile.mkdtemp(prefix=f"job_{job_id}_")
    dataset_path = Path(tmpdir) / f"dataset{suffix}"
    dataset_path.write_bytes(dataset)

    try:
        notify("Starting pipeline", 2)
        # Heavy imports stay inside the task so producer-side imports remain slim. They sit
        # inside the try so an import error marks the job failed instead of leaving it queued.
        from agents.orchestrator import run_pipeline
        from ledger.pipeline import run_ledger_report
        from report.generate_report import render_html, render_ledger_html, render_pdf

        if template == "ledger":
            if use_llm and not config.llm_configured():
                # No Gemini key on this worker: the ledger template has a rule-based writer,
                # so use it rather than fail the whole report.
                use_llm = False
                notify("No Gemini key on the worker: using rule-based commentary", 3)
            payload = run_ledger_report(
                dataset_path, month, use_llm=use_llm,
                dataset_name=state.get("filename", f"dataset{suffix}"),
                status_cb=notify, sheet=sheet,
            )
            html = render_ledger_html(payload)
        else:
            payload = run_pipeline(
                dataset_path=dataset_path,
                problem_statement=state["problem"],
                dataset_name=state.get("filename", f"dataset{suffix}"),
                status_cb=notify, sheet=sheet,
            )
            html = render_html(payload)
        storage.save_blob(job_id, "report_html", html.encode("utf-8"))
        pdf = render_pdf(html)
        if pdf:
            storage.save_blob(job_id, "report_pdf", pdf)
        storage.save_json(job_id, "result", payload)

        storage.update_status(
            job_id, status="done", stage="Report ready", progress=100,
            metrics=payload["metrics"], pdf_available=bool(pdf),
        )
    except Exception as exc:
        storage.update_status(
            job_id, status="failed", stage="Pipeline error",
            error=traceback.format_exc(limit=6)[-3000:],
            error_summary=f"{type(exc).__name__}: {exc}"[:500],
        )
        raise
    finally:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)
