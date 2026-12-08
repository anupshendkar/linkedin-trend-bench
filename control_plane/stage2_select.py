from datetime import datetime, timezone
import uuid

import json
import os
from google import genai
from control_plane.db import init_db, is_recently_processed, record_tool_status
from control_plane.stage1_ingest import collect_all_trends
from schemas import BenchmarkCandidate, RawTrendItem

from control_plane.db import init_db, is_recently_processed, record_tool_status, save_pipeline_run


def filter_fresh_candidates(items: list[RawTrendItem]) -> list[RawTrendItem]:
    fresh: list[RawTrendItem] = []
    for item in items:
        if is_recently_processed(item.url_hash, cooldown_days=30):
            continue
        # Prefer GitHub repos or clear developer tool endpoints
        if item.repo_slug or any(
            kw in item.title.lower()
            for kw in ("api", "cli", "server", "db", "engine", "agent", "benchmark", "proxy", "docker")
        ):
            fresh.append(item)
    return fresh[:15]


def pick_best_candidate(items: list[RawTrendItem]) -> BenchmarkCandidate:
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY environment variable is required")

    client = genai.Client(api_key=api_key)
    compact_payload = [
        {
            "url_hash": i.url_hash,
            "source": i.source,
            "title": i.title,
            "url": i.canonical_url,
            "language": i.language,
            "stars": i.stars,
            "summary": i.summary[:240],
        }
        for i in items
    ]

    prompt = (
        "You are a senior systems engineer selecting ONE trending developer tool to benchmark "
        "inside an isolated Linux Docker container (1.5 vCPU, 1 GB RAM, 5-minute timeout).\n"
        "Rules:\n"
        "1. Pick a tool that can be cloned and run locally ('repo_trial'), pulled as an official container "
        "('docker_image'), or probed via a free public API ('public_api') without paid credentials.\n"
        "2. Skip awesome-lists, static markdown tutorials, GUI-only desktop apps, or tools needing GPUs.\n"
        "3. Specify a concrete 'trial_goal' comparing two realistic configs or concurrency levels.\n"
        "4. Return the exact 'url_hash' from the candidate list.\n\n"
        f"Candidates:\n{json.dumps(compact_payload, indent=2)}"
    )

    response = client.models.generate_content(
        model=os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
        contents=prompt,
        config={
            "response_mime_type": "application/json",
            "response_schema": BenchmarkCandidate,
        },
    )
    return BenchmarkCandidate.model_validate_json(response.text)


def run_discovery() -> BenchmarkCandidate:
    init_db()
    raw_items = collect_all_trends()
    fresh_items = filter_fresh_candidates(raw_items)
    if not fresh_items:
        raise RuntimeError("No fresh benchmarkable candidates found today.")

    candidate = pick_best_candidate(fresh_items)
    matched = next((i for i in fresh_items if i.url_hash == candidate.url_hash), fresh_items[0])
    record_tool_status(
        url_hash=matched.url_hash,
        canonical_url=matched.canonical_url,
        tool_name=candidate.tool_name,
        source=matched.source,
        status="selected",
    )
    return candidate


def run_discovery() -> BenchmarkCandidate:
    init_db()
    raw_items = collect_all_trends()
    fresh_items = filter_fresh_candidates(raw_items)
    if not fresh_items:
        raise RuntimeError("No fresh benchmarkable candidates found today.")

    candidate = pick_best_candidate(fresh_items)
    matched = next((i for i in fresh_items if i.url_hash == candidate.url_hash), fresh_items[0])

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    candidate.thread_id = f"run_{stamp}_{uuid.uuid4().hex[:6]}"
    candidate.canonical_url = matched.canonical_url

    record_tool_status(
        url_hash=matched.url_hash,
        canonical_url=matched.canonical_url,
        tool_name=candidate.tool_name,
        source=matched.source,
        status="selected",
    )
    save_pipeline_run(
        thread_id=candidate.thread_id,
        url_hash=matched.url_hash,
        stage="selected",
        candidate_json=candidate.model_dump_json(),
    )
    return candidate


if __name__ == "__main__":
    selected = run_discovery()
    print(selected.model_dump_json(indent=2))