from datetime import datetime
from typing import Literal
from pydantic import BaseModel, Field


class RawTrendItem(BaseModel):
    source: Literal["hackernews", "github_trending", "rss"]
    canonical_url: str
    url_hash: str
    title: str
    repo_slug: str | None = None
    stars: int = 0
    language: str | None = None
    summary: str = ""
    fetched_at: datetime


class BenchmarkCandidate(BaseModel):
    thread_id: str = ""
    url_hash: str
    canonical_url: str = ""
    tool_name: str
    repo_or_url: str
    execution_mode: Literal["repo_trial", "docker_image", "public_api"]
    viability_score: int = Field(ge=1, le=10)
    trial_goal: str = Field(
        description="Concrete config or workload comparison to test (e.g., c=1 vs c=20 latency & RSS)"
    )
    fallback_probe: str = "https://httpbin.org/get"


class MetricPoint(BaseModel):
    label: str
    p50_ms: float
    p95_ms: float
    peak_rss_mb: float
    throughput_ops_sec: float | None = None


class BenchmarkResult(BaseModel):
    tool_name: str
    version_or_sha: str
    environment_spec: str
    status: Literal["success", "partial", "failed"]
    metrics: list[MetricPoint]
    takeaway: str
    raw_log_tail: str


class WorkerDraft(BaseModel):
    """Emitted by the sandboxed Pi worker into /workspace/draft.json."""
    hook: str
    body: str
    verified_numbers: list[str]


class PostDraft(BaseModel):
    """Control-plane envelope used for Telegram HITL and idempotent LinkedIn publishing."""
    thread_id: str
    revision: int = 1
    idempotency_key: str
    hook: str
    body: str
    chart_path: str
    verified_numbers: list[str]
    user_feedback: str | None = None