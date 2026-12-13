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


def test_analyze_sends_a_chosen_sheet_only_for_excel(fake_redis, monkeypatch, client):
    sent = []
    monkeypatch.setattr(main.celery_app, "send_task", lambda name, args, kwargs: sent.append(kwargs))
    question = {"problem": "Which month had the highest revenue?"}
    client.post("/analyze", files={"file": ("w.xlsx", b"x")}, data={**question, "sheet": " Monthly "})
    client.post("/analyze", files={"file": ("w.xlsx", b"x")}, data=question)
    client.post("/analyze", files={"file": ("d.csv", b"a,b\n1,2\n")}, data={**question, "sheet": "Monthly"})
    assert sent[0]["sheet"] == "Monthly"
    assert "sheet" not in sent[1] and "sheet" not in sent[2]   # older workers still accept these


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


class _Resp:
    def close(self):
        pass


@pytest.fixture
def wake_pings(monkeypatch):
    """Point WORKER_WAKE_URL at a fake worker and record the pings instead of sending them."""
    pings = []
    monkeypatch.setattr(main.config, "WORKER_WAKE_URL", "https://worker.example/")
    monkeypatch.setattr(main.urllib.request, "urlopen",
                        lambda url, timeout: pings.append(url) or _Resp())
    return pings


def test_healthz_wakes_the_worker_only_while_it_is_offline(fake_redis, wake_pings, client):
    body = client.get("/healthz").json()
    assert body["worker"]["online"] is False and body["worker"]["waking"] is True
    assert wake_pings == ["https://worker.example/"]

    storage.beat("celery@test", llm=False)
    body = client.get("/healthz").json()
    assert body["worker"]["online"] and body["worker"]["waking"] is False
    assert body["worker"]["llm"] is False
    assert len(wake_pings) == 1


def test_healthz_does_not_wake_without_a_wake_url(fake_redis, client):
    assert client.get("/healthz").json()["worker"]["waking"] is False


def test_a_failed_wake_ping_does_not_break_healthz(fake_redis, monkeypatch, client):
    monkeypatch.setattr(main.config, "WORKER_WAKE_URL", "https://worker.example/")

    def timeout(url, timeout):
        raise OSError("timed out")

    monkeypatch.setattr(main.urllib.request, "urlopen", timeout)
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["worker"]["waking"] is True


def test_analyze_wakes_the_worker_when_none_is_online(fake_redis, wake_pings, monkeypatch, client):
    monkeypatch.setattr(main.celery_app, "send_task", lambda *a, **k: None)
    r = client.post("/analyze", files={"file": ("l.csv", SAMPLE_LEDGER.read_bytes())},
                    data={"template": "ledger"})
    assert r.status_code == 202 and wake_pings == ["https://worker.example/"]


def test_worker_reads_the_ledger_from_the_chosen_excel_sheet(fake_redis, tmp_path):
    import openpyxl
    import pandas as pd
    from worker.tasks import run_analysis

    wb = openpyxl.Workbook()
    wb.active.title = "Notes"
    wb.active.append(["Exported from the accounts system"])
    ws = wb.create_sheet("June")
    ws.append(["Expenses, June 2026"])
    ws.append([])
    rows = pd.read_csv(SAMPLE_LEDGER)
    ws.append(list(rows.columns))
    for record in rows.itertuples(index=False):
        ws.append(list(record))
    path = tmp_path / "ledger.xlsx"
    wb.save(path)

    storage.save_blob("job4", "dataset.xlsx", path.read_bytes())
    storage.init_job("job4", problem="Monthly expense report", filename="ledger.xlsx")
    run_analysis("job4", ".xlsx", template="ledger", use_llm=False, sheet="june")

    state = storage.get_status("job4")
    assert state["status"] == "done", state.get("error")
    result = storage.get_json("job4", "result")
    assert result["dataset"]["sheet"] == "June" and result["dataset"]["skipped_count"] == 0
    assert "sheet <strong>June</strong>" in storage.get_blob("job4", "report_html").decode("utf-8")


def test_ledger_job_without_a_gemini_key_falls_back_to_rule_based(fake_redis, monkeypatch):
    from worker.tasks import run_analysis

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    job_id = _queue_ledger_job("job3")
    run_analysis(job_id, ".csv", template="ledger", use_llm=True)

    state = storage.get_status(job_id)
    assert state["status"] == "done", state.get("error")
    assert storage.get_json(job_id, "result")["commentary_source"] == "rule-based"
