<p align="center">
  <img src="./data-analyst-agent-banner.svg" alt="AI Data-Analyst Agent" width="100%"/>
</p>

# AI Data-Analyst Agent

**Dataset + natural-language problem statement → grounded analytical report (HTML/PDF), where every number is traceable to real executed code — not LLM-hallucinated.**

Most "LLM writes an EDA summary" projects let the model invent statistics. This one doesn't: a critic agent cross-checks every numeric claim in the report against the actual stdout of sandboxed code execution before it's allowed in. Claims that can't be verified are regenerated; persistent offenders are visibly flagged in the report.

[![CI](https://github.com/Ritik650/Data-Analyst-Agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Ritik650/Data-Analyst-Agent/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**See the output without running anything:** a [sample monthly expense report (PDF)](examples/sample_expense_report.pdf) built from [`examples/sample_ledger.csv`](examples/sample_ledger.csv) with the expense-ledger template below.

<p align="center">
  <img src="./docs/sample-expense-report.gif" alt="Pages of the sample monthly expense report" width="640"/>
</p>

## 🖥️ Web UI

Open the API's root URL in a browser for an upload page, with no curl needed. Drop in a CSV or Excel file, then either ask a question or pick the monthly expense report. In an Excel workbook, the sheet to analyse is found automatically: the one whose name and columns match the question, or the one with the ledger columns. Title rows above a table, notes beside it and Total rows under it are skipped, and the page lets you pick the sheet yourself. The page shows each pipeline step live, the verification result (for example *132/132 table figures matched an independent recount*), an inline preview of the report, and HTML, PDF and JSON downloads. **Use the sample expense ledger** runs a full report in a few seconds, and the rule-based commentary option needs no Gemini key.

<p align="center">
  <img src="./docs/web-ui.png" alt="Web UI after a monthly expense report finished" width="560"/>
</p>

The page is a single static file ([api/web/index.html](api/web/index.html)) served by FastAPI from the API's own origin, so CORS isn't needed. A browser gets the page at `/`; `curl` and other clients still get the JSON service description there (also at `/api`). The header shows live status for the API, job storage (Redis) and the worker. Recent jobs are kept in the browser for 24 hours, matching the report TTL. To host the page elsewhere, open it with `?api=https://your-api.example.com` and set `CORS_ORIGINS` on the API.

---

## 🗺️ Architecture

```mermaid
graph TD
    Client["POST /analyze<br/>dataset + problem"] --> API

    API["FastAPI (Vercel serverless)<br/>GET /status/{job_id} &#183; GET /report/{job_id}"] -->|Celery send_task| Redis[("Upstash Redis<br/>broker + job state + report blobs (TTL)")]
    Redis --> Worker

    subgraph Worker["Celery worker (Render free web service / any Docker host)"]
        Planner["Planner<br/>plan (structured JSON, 3-5 questions)"] --> Coder
        Coder["Coder<br/>pandas/matplotlib code"] --> Sandbox
        Sandbox["Sandbox<br/>subprocess: rlimits, timeout,<br/>no network, import allowlist"] -->|error, retry &#8804;3| Coder
        Sandbox --> Critic
        Critic["Critic<br/>verify every number vs real stdout"] -->|ungrounded, regenerate &#8804;2| Coder
        Critic --> Report
        Report["Report<br/>Jinja2 &#8594; HTML &#8594; PDF (WeasyPrint)"]
    end
```

The orchestrator is a hand-rolled explicit state machine ([agents/orchestrator.py](agents/orchestrator.py)) — plan → code (retry loop) → ground-check (regenerate loop) → summarize (ground-check again) → render.

## 📒 Expense-ledger report template

Give it a ledger CSV with `date, vendor, category, amount` columns. It returns a monthly expense report as HTML and PDF, containing:

- **Totals by category and by vendor** for the month, next to the previous month, with change and share of spend. The top 10 vendors are listed, and the rest are rolled into one row so the table still adds up.
- **Month-on-month trend** for up to 12 months.
- **Largest transactions** of the month.
- **Commentary and a summary** with items for a finance team to review.

An expense report has a fixed shape, so the figures are not left to LLM-written code. A fixed, tested pandas script ([ledger/sandbox_analysis.py](ledger/sandbox_analysis.py)) computes them inside the same sandbox. Every figure is then checked three ways:

1. **Independent recomputation.** The critic recomputes every table figure from the ledger with Python's `csv` module and `Decimal` arithmetic, a separate code path from the pandas script. Each figure has to match to the cent ([`check_ledger_figures`](agents/critic.py)).
2. **Reconciliation.** Category totals and vendor totals (including the roll-up row) must add up to the monthly total, and the trend chart must show the same figure.
3. **Grounded commentary.** Every number in the commentary and summary must appear in the sandbox output, or it is regenerated and then flagged, the same as in the general pipeline.

The sample report ([PDF](examples/sample_expense_report.pdf)) covers June 2026 from 212 synthetic transactions. All 132 table figures match the recomputation, all 4 reconciliation checks pass, and all 22 commentary numbers trace back to the output. It was generated with `--no-llm` (rule-based commentary), so anyone can reproduce it without an API key.

```bash
python -m ledger examples/sample_ledger.csv --currency INR                 # latest month, Gemini commentary
python -m ledger my_ledger.csv --month 2026-05 --no-llm --out results/may  # rule-based commentary, no API key
python -m ledger.sample_data                                               # regenerate the sample ledger
```

The loader accepts common header variants (`payee`/`merchant` for vendor, `account` for category, `debit` for amount) and common date and amount formats, including `(120.00)` for refunds. Rows it can't read are listed in the report, not silently dropped. Through the API, send `template=ledger` (and optionally `month=YYYY-MM`, and `commentary=rule` to skip Gemini) instead of a problem statement:

```bash
curl -s -X POST http://localhost:8000/analyze -F "file=@examples/sample_ledger.csv" -F "template=ledger"
```

## Free deployment stack ($0)

| Component | Service | Notes |
|---|---|---|
| API (FastAPI) | **Vercel** serverless (Hobby) | Thin front door: enqueue / status / report. 4.5MB request body limit → 4MB dataset cap |
| Async worker | **Render** web service (free, Docker) | Long-running Celery worker + sandbox + WeasyPrint — things serverless can't run. Sleeps when idle; the API wakes it |
| Broker / state / blobs | **Upstash Redis** (free tier) | Celery broker, job status, and report bytes with TTL — nothing touches local disk |
| LLM | **Google Gemini API** (free tier) | `gemini-3.5-flash-lite` default, env-configurable (`GEMINI_MODEL`); free key at [aistudio.google.com/apikey](https://aistudio.google.com/apikey) |

**Why not everything on Vercel?** Serverless functions can't host a persistent Celery worker, can't run multi-minute jobs reliably, and don't ship WeasyPrint's system libraries (Pango/Cairo). Splitting the thin async API (Vercel) from the heavy worker (Render) keeps the whole thing free *and* honest about the async job pattern.

**Why Redis for report storage?** Both Vercel and free container hosts have ephemeral filesystems — anything on local disk is lost on restart. Reports/charts live in Redis with a 24h TTL (charts are embedded in the HTML as base64, so a report is a single blob).

---

## Quickstart (local)

```bash
git clone <this repo> && cd Data-Analyst-Agent
cp .env.example .env          # put your GEMINI_API_KEY in .env (free: aistudio.google.com/apikey)

docker-compose up --build     # redis + api (:8000) + worker
```

Submit a job:

```bash
# 1) enqueue
curl -s -X POST http://localhost:8000/analyze \
  -F "file=@eval/test_datasets/sales.csv" \
  -F "problem=Which regions and months drive revenue? Recommend where to focus."
# -> {"job_id": "abc123...", "poll": "/status/abc123...", ...}

# 2) poll
curl -s http://localhost:8000/status/<job_id>

# 3) fetch the report when status=done
curl -s "http://localhost:8000/report/<job_id>?format=html" -o report.html
curl -s "http://localhost:8000/report/<job_id>?format=pdf"  -o report.pdf
```

Or open `http://localhost:8000` in a browser for the web UI. Interactive API docs are at `http://localhost:8000/docs`.

### Local dev without Docker

```bash
python -m venv .venv && .venv/Scripts/activate   # or source .venv/bin/activate
pip install -r requirements-worker.txt            # full dependency set
# start redis (e.g. docker run -p 6379:6379 redis:7-alpine)
uvicorn api.main:app --reload                     # terminal 1
celery -A worker.tasks worker --loglevel=info --pool=solo   # terminal 2 (--pool=solo on Windows)
```

---

## Deployment (free tier)

### 1. Upstash Redis

Create a free database and keep its `rediss://default:...@....upstash.io:6379` URL. Either:
- at [upstash.com](https://upstash.com), or
- from the Vercel project: `vercel integration add upstash/upstash-kv`. This stores the URL as `KV_URL`; the app reads `REDIS_URL`, so add that too (step 3).

### 2. Worker → Render

[render.yaml](render.yaml) describes the worker as a free Docker web service built from `Dockerfile.worker`.

1. In Render, choose **New → Blueprint** and pick this repository.
2. Paste the Upstash URL as `REDIS_URL` when asked. Optionally add `GEMINI_API_KEY` under the service's **Environment** tab. Without it, questions fail with a clear message and expense reports use rule-based commentary.
3. The service serves a trivial health page on its port while the Celery worker runs in the foreground.

The free plan sleeps after 15 minutes without HTTP traffic and takes about a minute to wake. Set `WORKER_WAKE_URL` on the API (step 3) and the API pings the worker whenever none has checked in: when a job is queued, and on every `/healthz` call, which the web page makes every 30 seconds while it is open. A Hugging Face Docker Space also works (rename `Dockerfile.worker` to `Dockerfile`), but Docker Spaces on free CPU now need a PRO subscription.

### 3. API → Vercel

```bash
npm i -g vercel
vercel                        # from the repo root — vercel.json routes everything to api/index.py
vercel env add REDIS_URL      # the same Upstash URL (required: without it every job call returns 503)
vercel env add WORKER_WAKE_URL   # the worker's URL, e.g. https://<name>.onrender.com/
vercel --prod                 # env vars only apply to deployments made after they're added
```

The Vercel bundle installs only the slim [requirements.txt](requirements.txt); heavy pipeline deps never ship to serverless (the worker imports them lazily inside the task).

### 4. Check it

```bash
curl -s https://<your-app>.vercel.app/healthz
# {"ok": true, "redis": true, "worker": {"online": true, "last_seen_seconds": 12.3, "llm": true, "waking": false}, ...}
```

- `redis: false` (HTTP 503): the API can't reach Redis. `REDIS_URL` is missing or wrong on Vercel.
- `worker.online: false`: Redis is fine but no worker has checked in during the last 2 minutes. Jobs will wait in the queue. `waking: true` means the API has just pinged a sleeping worker; give it a minute. If it stays offline, check that the Render service is running and uses the same `REDIS_URL`.
- `worker.llm: false`: the worker has no `GEMINI_API_KEY`. Expense reports fall back to rule-based commentary; questions fail until a key is set.

The worker writes a heartbeat key every 30 seconds. It also polls the broker every 10 seconds instead of Celery's default of 1 second, and runs without gossip, mingle and heartbeat events. This keeps idle Redis traffic low on a metered free tier (tune with `BROKER_POLL_SECONDS`).

### 5. CI

GitHub Actions ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs the test suite on every push/PR. Vercel's GitHub integration can be set to deploy only on green checks.

---

## Evaluation

Reproducible at $0 — the 8 datasets are synthesized with a fixed seed (no Kaggle downloads needed):

```bash
python -m eval.generate_datasets           # writes eval/test_datasets/*.csv + problems.json
python -m eval.run_generalization_eval     # runs the full pipeline on all 8 (needs GEMINI_API_KEY)
python -m eval.grounding_audit             # independently re-verifies every claim vs execution logs
```

The eval runs the full pipeline on each dataset and records whether each step succeeded, how many coder attempts it took, grounding accuracy and wall time. It also reports the first-pass code-execution success rate with and without the error-feedback retry loop.

The **grounding audit** is deliberately independent: it re-extracts every number from the final report prose and re-verifies it against the recorded sandbox stdout — it audits the pipeline rather than trusting the pipeline's self-reported numbers.

---

## Security: the sandbox tradeoff (stated honestly)

Docker-per-run isolation is the correct production answer; it doesn't fit free-tier compute. The deployed version substitutes **subprocess sandboxing** ([sandbox/](sandbox)) with these layers:

1. **`resource.setrlimit`** memory (RLIMIT_AS) and CPU caps (POSIX; the worker always runs on Linux)
2. **Hard wall-clock timeout** enforced by the parent process
3. **No network** — socket creation is monkeypatched out before user code runs
4. **Import allowlist** (pandas/numpy/scipy/matplotlib + stdlib-math only) + restricted builtins (`eval`/`exec`/`compile`/`input` removed) for the executed code
5. **`open()` confined** to the scoped per-job temp directory
6. **Stripped environment** — the subprocess never sees `GEMINI_API_KEY` or any other secret
7. The worker container runs as an **unprivileged user**

**Known limitation:** a subprocess shares the OS user with the worker, so a determined adversary using library-internal file loaders (e.g. `pd.read_csv("/etc/passwd")`) can still read files readable by that user — subprocess sandboxing hardens against resource exhaustion, network exfiltration, and the obvious escape routes, not against a motivated attacker. That's exactly the gap Docker-per-run (or gVisor/Firecracker) closes, and it's the documented tradeoff, not an oversight.

---

## 🗂️ Project structure

```mermaid
graph TD
    Root["Data-Analyst-Agent/"]
    Root --> Agents["agents/"]
    Agents --> Planner["planner.py — problem + schema → structured JSON plan"]
    Agents --> Coder["coder.py — writes pandas/matplotlib code, retries on errors (&#8804;3)"]
    Agents --> Critic["critic.py — grounding: verify every number vs stdout, regenerate (&#8804;2)"]
    Agents --> Orchestrator["orchestrator.py — explicit state machine tying it together"]
    Agents --> LLM["llm.py — Gemini API wrapper (structured JSON, rate-limit backoff)"]

    Root --> Sandbox["sandbox/"]
    Sandbox --> Executor["executor.py — parent: subprocess spawn, timeout, chart collection"]
    Sandbox --> Runner["runner.py — child harness: rlimits, no-network, import allowlist"]

    Root --> Ledger["ledger/ — expense-ledger template: loader, fixed sandbox analysis, pipeline, CLI"]
    Root --> Report["report/ — Jinja2 &#8594; HTML &#8594; PDF (WeasyPrint)"]
    Root --> API["api/ — FastAPI + Celery producer + Redis storage + web UI (Vercel-deployable)"]
    Root --> WorkerDir["worker/ — Celery consumer task + container entrypoint"]
    Root --> Eval["eval/ — dataset generator, generalization eval, grounding audit"]
    Root --> Tests["tests/ — sandbox security, grounding logic, report rendering, ledger template"]
    Root --> Examples["examples/ — sample ledger CSV + the report generated from it"]
    Root --> Config["vercel.json, Dockerfile.api, Dockerfile.worker, docker-compose.yml"]
    Root --> CI[".github/workflows/ci.yml"]
```

## Known limitations & future work

- Subprocess sandbox vs. real per-run isolation (see above) — Docker-per-run/gVisor is the upgrade path.
- 4MB dataset cap (Vercel request body limit). Larger datasets → presigned uploads to Cloudflare R2 (free 10GB) and pass a URL instead.
- Render's free worker sleeps after 15 minutes idle, so the first job after a quiet spell waits about a minute while it wakes; Vercel Hobby functions cold-start. Both are cold-start, not correctness, issues.
- Grounding verification is numeric-only; qualitative claims ("strong correlation") are not machine-checked.
- One worker = serial reports. Celery makes horizontal scaling trivial when there's budget for it.
- Ledger template: amounts are summed as given, with no currency conversion, so use one currency per ledger. Ambiguous dates such as 03/04/2026 are read day-first. Categories are taken from the ledger, not re-classified.

## Contributing, security and licence

See [CONTRIBUTING.md](CONTRIBUTING.md) for the dev setup and PR checklist, and [SECURITY.md](SECURITY.md) for how to report sandbox escapes privately. Released under the [MIT licence](LICENSE).
