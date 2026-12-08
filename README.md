# Autonomous Tech Trend Benchmarker & LinkedIn Publisher

An automated engineering pipeline that scans developer communities for trending open-source tools, spins up a disposable Linux container to run real performance benchmarks, drafts an insight-driven LinkedIn post with a custom chart, asks for human approval via Telegram, and publishes the final post automatically.

---

## 1. Why We Are Building This (The Motive)

Most automated social media bots simply summarize headlines or copy-paste documentation—which creates noise rather than real value for working engineers. 

Our goal is to build an **evidence-first content engine**:
1. **Find what engineers are actually talking about today** (from Hacker News and GitHub Trending).
2. **Test the software for real** inside an isolated sandbox—measuring actual response times (`p50`/`p95` latency) and memory usage (`RSS`) across different configurations.
3. **Turn hard telemetry into a concise post** where every number is programmatically verified against the raw benchmark logs (preventing fabricated statistics).
4. **Keep a human in the driver's seat** via a one-tap Telegram approval card before anything is posted publicly to LinkedIn.

---

## 2. How the System Works (Cloud & Software Architecture)

If you have built event-driven cloud backends or CI/CD runners, this architecture will feel familiar. Instead of relying on a single fragile script, we split the system into **two layers**:

1. **The Outer Control Plane (State Machine + Database):** Acts like a traditional workflow orchestrator. It handles scheduling, deduplication, database state tracking, human approval pauses, and API publishing.
2. **The Inner Sandbox Worker (Ephemeral Docker Container):** Acts like an isolated CI build runner. Whenever a new tool is chosen, the control plane spins up a resource-capped Docker container (`2 vCPU`, `2 GB RAM`) containing an autonomous coding agent (**Pi**). Inside that sandbox, the agent reads the repository, writes a benchmark script, fixes setup errors, generates a `matplotlib` chart, and writes the draft—then the container is destroyed.

```text
[Stage 1: stage1_ingest.py] ──▶ Pulls & normalizes links from Hacker News + GitHub Trending
        │
        ▼ (30-day SQLite dedup + Gemini Flash-Lite picks 1 testable tool)
[Stage 2: stage2_select.py] ──▶ Saves BenchmarkCandidate ──▶ data/pipeline.db
        │
        ▼ (Outer LangGraph workflow launches isolated Docker container)
[Stage 3 & 4: Pi Sandbox]   ──▶ results.json (Latency & RAM telemetry)
                            ──▶ benchmark.png (Comparison bar chart)
                            ──▶ draft.json (Post text grounded in results.json)
        │
        ▼ (Automated number-verification check + durable workflow pause)
[Stage 5: Telegram HITL]    ──▶ Sends preview + chart [Approve | Regenerate | Reject]
        │                       (Zero background processes running while waiting)
        ▼ (Atomic database state lock prevents duplicate posts)
[Stage 6: LinkedIn API]     ──▶ Uploads benchmark.png ──▶ Publishes via POST /rest/posts
```

### Core Engineering Safeguards
* **Strict Data Contracts (`schemas.py`):** Every stage passes validated JSON objects (`RawTrendItem`, `BenchmarkCandidate`, `BenchmarkResult`, `WorkerDraft`, `PostDraft`) using Pydantic v2—similar to strict protobuf/OpenAPI schemas in microservices.
* **Crash-Safe State & Idempotency (`control_plane/db.py`):** Uses SQLite in WAL (Write-Ahead Logging) mode to track which repositories were already tested in the last 30 days and uses unique `sha256` idempotency keys so double-tapping *Approve* in Telegram can never publish duplicate LinkedIn posts.
* **Zero-Idle-Cost Approval Pause:** Built on LangGraph checkpointing so the workflow saves its exact state to disk after sending the Telegram preview and exits completely—consuming zero RAM or CPU while waiting hours for human review.

---

## 3. Our Build Journey & Roadblocks Observed

We are building and verifying this system incrementally across six checkpoints on an **8 vCPU / 16 GB RAM Iotamine Linux VPS**, developing directly over VS Code Remote-SSH at `/opt/linkedin-trend-bench`.

### Checkpoint 1: Foundation, Contracts & State Store (Completed)
* **What we built:**
  * Designed the end-to-end directory layout separating the host control plane (`control_plane/`) from the isolated container worker (`sandbox_worker/`).
  * Locked all cross-stage JSON schemas in `schemas.py`.
  * Built `control_plane/db.py` with `seen_tools` (30-day cooldown deduplication) and `pipeline_runs` (atomic compare-and-swap stage transitions).

### Checkpoint 2: Multi-Source Ingestion & Candidate Selection (Completed)
* **What we built:**
  * `control_plane/stage1_ingest.py`: Fetches top stories from the Hacker News Firebase API and daily repositories from GitHub Trending, strips UTM tracking parameters, normalizes URLs, and generates `sha256` hashes.
  * `control_plane/stage2_select.py`: Filters out recently tested repos and calls the Gemini API with structured JSON output to pick one viable candidate (`BenchmarkCandidate`) along with a concrete configuration comparison goal.
* **Roadblocks We Observed & How We Solved Them:**
  1. **Model Deprecation (`404 Not Found`):** Our initial configuration targeted `gemini-2.5-flash`, which returned `404 Not Found` on newly created API keys. *Fix:* Replaced hardcoded model names with a configurable `GEMINI_MODEL` environment variable (`gemini-3.5-flash-lite`) in `.env` so model upgrades require zero code changes.
  2. **API Key Provisioning & Endpoint Mismatch (`401 UNAUTHENTICATED`):** Newer Google AI Studio keys (`AQ.` prefix) failed with `ACCESS_TOKEN_TYPE_UNSUPPORTED` when bound to pre-existing cloud projects or routed to Vertex AI endpoints. *Fix:* Provisioned a fresh project directly inside Google AI Studio, kept routing pointed at the standard Gemini Developer endpoint (`generativelanguage.googleapis.com`), and verified connectivity via a direct `curl` health check.
* **Cost & Token Usage Metrics (Checkpoint 2):**
  * **Live API Requests Executed:** `2` discovery/selection runs
  * **Total Input Tokens:** `2,045`
  * **Total Output Tokens:** `169`
  * **Total Tokens Consumed:** `2,214` (~1,107 tokens per run—keeping LLM overhead negligible)

---

## 4. Verification & Smoke Tests Performed

Before advancing to the next checkpoint, every completed module is verified with deterministic tests:

1. **Database Initialization & WAL Verification (`control_plane/db.py`):**
   * Executed `python3 -m control_plane.db` and confirmed `data/pipeline.db` initializes `seen_tools` and `pipeline_runs` with foreign-key constraints and WAL journaling active.
2. **Direct LLM Auth & Model Health Check:**
   * Verified HTTP `200` responses from `generativelanguage.googleapis.com` using `x-goog-api-key` and `gemini-3.5-flash-lite`.
3. **End-to-End Stage 1 + Stage 2 Discovery (`control_plane/stage2_select.py`):**
   * Executed `python3 -m control_plane.stage2_select` and confirmed live scraping/API ingestion from GitHub Trending and Hacker News, deduplication filtering, structured `BenchmarkCandidate` JSON output with a unique `thread_id`, and matching `'selected'` rows persisted in SQLite.
4. **Secret & Runtime Artifact Hygiene:**
   * Verified via `git status` that `.env`, `.venv/`, `data/*.db`, and `workspace_runs/` remain excluded from version control via `.gitignore`.

---

## 5. Project Roadmap & Checkpoints

| Checkpoint | Pipeline Stage(s) | Status | Key Deliverables |
| :--- | :--- | :--- | :--- |
| **Checkpoint 1** | Contracts & State Store | **Completed** | `schemas.py`, `control_plane/db.py`, `.gitignore` |
| **Checkpoint 2** | Stages 1 & 2 (Ingest & Select) | **Completed** | `stage1_ingest.py`, `stage2_select.py`, live Gemini API verification |
| **Checkpoint 3** | Sandbox Environment Build | **Next** | `sandbox_worker/Dockerfile`, `sandbox_worker/AGENTS.md`, Docker image build |
| **Checkpoint 4** | Stages 3 & 4 (Trial & Draft) | **Pending** | `stage3_pi_runner.py`, `control_plane/graph.py` (`results.json`, `benchmark.png`, `draft.json`) |
| **Checkpoint 5** | Stage 5 (Human Approval) | **Pending** | `stage5_telegram_hitl.py` (Telegram preview card + Approve/Regenerate/Reject buttons) |
| **Checkpoint 6** | Stage 6 (Publish & Cron) | **Pending** | `stage6_linkedin_pub.py` (LinkedIn `/rest/posts` upload + scheduled execution) |

---

## 6. Quickstart (Running Completed Stages on the VPS)

```bash
cd /opt/linkedin-trend-bench
source .venv/bin/activate
set -a && source .env && set +a

# 1. Initialize SQLite tables (safe to run multiple times)
python3 -m control_plane.db

# 2. Fetch live trends, deduplicate, and select today's benchmark candidate
python3 -m control_plane.stage2_select
```