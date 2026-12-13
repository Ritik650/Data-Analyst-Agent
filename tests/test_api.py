"""API + worker wiring: health reporting, Redis-down handling, the web UI route, and a full
rule-based ledger job run through the Celery task function against an in-memory Redis."""
from pathlib import Path

import pytest
import redis
from fastapi.testclient import TestClient

from api import main, storage

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_LEDGER = ROOT / "examples" / "sample_ledger.csv"


class FakeRedis:
    """The handful of Redis calls api/storage.py makes, held in a dict."""

    def __init__(self):
        self.data = {}

    def ping(self):
        return True

    def set(self, key, value, ex=None):
        self.data[key] = value if isinstance(value, bytes) else str(value).encode()

    def get(self, key):
        return self.data.get(key)


class DownRedis:
    def __getattr__(self, _name):
        def fail(*_a, **_k):
            raise redis.exceptions.ConnectionError("Error 111 connecting to localhost:6379.")
        return fail


@pytest.fixture
def fake_redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(storage, "_r", fake)
    return fake


@pytest.fixture
def client():
    return TestClient(main.app)


def test_root_serves_ui_to_browsers_and_json_to_clients(client):
    html = client.get("/", headers={"accept": "text/html,application/xhtml+xml"})
    assert html.status_code == 200 and "<form" in html.text
    js = client.get("/", headers={"accept": "*/*"})
    assert js.json()["service"] == "AI Data-Analyst Agent"


def test_sample_ledger_is_served(client):
    r = client.get("/samples/ledger.csv")
    assert r.status_code == 200 and r.text.splitlines()[0].lower().startswith("date")


def test_healthz_reports_redis_down(monkeypatch, client):
    monkeypatch.setattr(storage, "_r", DownRedis())
    r = client.get("/healthz")
    assert r.status_code == 503
    assert r.json()["ok"] is False and r.json()["redis"] is False


def test_healthz_reports_worker_heartbeat(fake_redis, client):
    assert client.get("/healthz").json()["worker"]["online"] is False
    storage.beat("celery@test")
    body = client.get("/healthz").json()
    assert body["ok"] and body["worker"]["online"] and body["worker"]["last_seen_seconds"] < 5


def test_redis_down_gives_503_with_reason_not_500(monkeypatch, client):
    monkeypatch.setattr(storage, "_r", DownRedis())
    r = client.get("/status/abc")
    assert r.status_code == 503 and "Redis" in r.json()["detail"]
    up = client.post("/analyze", files={"file": ("l.csv", b"date,vendor\n")}, data={"template": "ledger"})
    assert up.status_code == 503


def test_analyze_rule_commentary_reaches_the_worker(fake_redis, monkeypatch, client):
    sent = {}
    monkeypatch.setattr(main.celery_app, "send_task",
                        lambda name, args, kwargs: sent.update(name=name, args=args, kwargs=kwargs))
    r = client.post("/analyze", files={"file": ("l.csv", SAMPLE_LEDGER.read_bytes())},
                    data={"template": "ledger", "commentary": "rule"})
    assert r.status_code == 202
    assert sent["kwargs"]["use_llm"] is False and sent["kwargs"]["template"] == "ledger"
    assert client.get(f"/status/{r.json()['job_id']}").json()["status"] == "queued"


def test_analyze_rejects_unknown_commentary(fake_redis, client):
    r = client.post("/analyze", files={"file": ("l.csv", b"a,b\n1,2\n")},
                    data={"template": "ledger", "commentary": "poetry"})
    assert r.status_code == 400


def _queue_ledger_job(job_id="job1"):
    storage.save_blob(job_id, "dataset.csv", SAMPLE_LEDGER.read_bytes())
    storage.init_job(job_id, problem="Monthly expense report", filename="sample_ledger.csv")
    return job_id


def test_worker_runs_rule_based_ledger_job_to_done(fake_redis, client):
    from worker.tasks import run_analysis

    job_id = _queue_ledger_job()
    run_analysis(job_id, ".csv", template="ledger", use_llm=False)

    state = storage.get_status(job_id)
    assert state["status"] == "done", state.get("error")
    m = state["metrics"]
    assert m["figures_verified"] == m["figures_total"] > 0
    assert m["claims_grounded"] == m["claims_total"]
    report = client.get(f"/report/{job_id}?format=html&download=true")
    assert report.status_code == 200 and "attachment" in report.headers["content-disposition"]


def test_worker_records_pipeline_failure_instead_of_leaving_job_queued(fake_redis, monkeypatch):
    import ledger.pipeline
    from worker.tasks import run_analysis

    def boom(*_a, **_k):
        raise RuntimeError("ledger exploded")

    monkeypatch.setattr(ledger.pipeline, "run_ledger_report", boom)
    job_id = _queue_ledger_job("job2")
    with pytest.raises(RuntimeError):
        run_analysis(job_id, ".csv", template="ledger", use_llm=False)
    state = storage.get_status(job_id)
    assert state["status"] == "failed"
    assert state["error_summary"] == "RuntimeError: ledger exploded"
