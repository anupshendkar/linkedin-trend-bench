from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
from control_plane.db import (
    get_connection,
    get_pipeline_run,
    record_tool_status,
    save_pipeline_run,
)
from schemas import BenchmarkCandidate, BenchmarkResult, PostDraft, WorkerDraft

SANDBOX_IMAGE = os.environ.get("PI_SANDBOX_IMAGE", "linkedin-pi-sandbox:latest")
PI_PROVIDER = os.environ.get("PI_PROVIDER", "google")
PI_MODEL = os.environ.get("PI_MODEL", "gemini-3.5-flash-lite")
SANDBOX_TIMEOUT_SEC = int(os.environ.get("PI_SANDBOX_TIMEOUT_SEC", "360"))

ROOT_DIR = Path(__file__).resolve().parent.parent
AGENTS_MD_SOURCE = ROOT_DIR / "sandbox_worker" / "AGENTS.md"
RUNS_BASE_DIR = ROOT_DIR / "workspace_runs"


def _record_failure(candidate: BenchmarkCandidate, error_message: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    record_tool_status(
        url_hash=candidate.url_hash,
        canonical_url=candidate.canonical_url or candidate.repo_or_url,
        tool_name=candidate.tool_name,
        source="pipeline",
        status="failed",
    )
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE pipeline_runs
            SET stage = 'failed', error_message = ?, updated_at = ?
            WHERE thread_id = ?
            """,
            (error_message[:2000], now, candidate.thread_id),
        )


def verify_numeric_grounding(result: BenchmarkResult, draft: WorkerDraft) -> None:
    result_blob = result.model_dump_json()
    missing = [num for num in draft.verified_numbers if str(num) not in result_blob]
    if missing:
        raise ValueError(f"Ungrounded numbers in draft.json not found in results.json: {missing}")


def build_post_draft(
    thread_id: str,
    revision: int,
    worker_draft: WorkerDraft,
    chart_path: Path,
    user_feedback: str | None = None,
) -> PostDraft:
    raw_key = f"{thread_id}:rev{revision}:{worker_draft.hook}:{worker_draft.body}".encode("utf-8")
    idem_key = hashlib.sha256(raw_key).hexdigest()[:32]
    return PostDraft(
        thread_id=thread_id,
        revision=revision,
        idempotency_key=idem_key,
        hook=worker_draft.hook.strip(),
        body=worker_draft.body.strip(),
        chart_path=str(chart_path.resolve()),
        verified_numbers=worker_draft.verified_numbers,
        user_feedback=user_feedback,
    )


def run_pi_sandbox(
    candidate: BenchmarkCandidate, user_feedback: str | None = None
) -> tuple[BenchmarkResult, PostDraft]:
    
    run_dir = RUNS_BASE_DIR / candidate.thread_id
    (run_dir / ".pi_home").mkdir(parents=True, exist_ok=True)

    (run_dir / "candidate.json").write_text(candidate.model_dump_json(indent=2), encoding="utf-8")
    shutil.copy2(AGENTS_MD_SOURCE, run_dir / "AGENTS.md")

    save_pipeline_run(
        thread_id=candidate.thread_id,
        url_hash=candidate.url_hash,
        stage="benchmarking",
        candidate_json=candidate.model_dump_json(),
    )

    task_prompt = (
        "Read /workspace/candidate.json and /workspace/AGENTS.md, run the benchmark, "
        "generate results.json, benchmark.png, and draft.json, and pass the Step 3 self-check before exiting."
    )

    if user_feedback:
        task_prompt += f"\n\nIncorporate this reviewer feedback into draft.json: {user_feedback}"

    container_name = f"pi-bench-{candidate.thread_id}"
    uid_gid = f"{os.getuid()}:{os.getgid()}"
    cmd = [
        "docker",
        "run",
        "--rm",
        "--name",
        container_name,
        "--cpus=2.0",
        "--memory=2g",
        "--memory-swap=2g",
        "--pids-limit=256",
        "--security-opt=no-new-privileges",
        "--user",
        uid_gid,
        "-e",
        "HOME=/workspace/.pi_home",
        "-e",
        f"GEMINI_API_KEY={os.environ.get('GEMINI_API_KEY', '')}",
        "-e",
        f"OPENROUTER_API_KEY={os.environ.get('OPENROUTER_API_KEY', '')}",
        "-v",
        f"{run_dir.resolve()}:/workspace",
        SANDBOX_IMAGE,
        "pi",
        "--provider",
        PI_PROVIDER,
        "--model",
        PI_MODEL,
        "--no-session",
        "-p",
        task_prompt,
    ]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=SANDBOX_TIMEOUT_SEC,
            check=False,
        )
        (run_dir / "pi_stdout.log").write_text(proc.stdout or "", encoding="utf-8")
        (run_dir / "pi_stderr.log").write_text(proc.stderr or "", encoding="utf-8")
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, check=False)
        err = f"Pi sandbox timed out after {SANDBOX_TIMEOUT_SEC}s"
        _record_failure(candidate, err)
        raise RuntimeError(err)

    results_file = run_dir / "results.json"
    draft_file = run_dir / "draft.json"
    chart_file = run_dir / "benchmark.png"

    if not results_file.exists() or not draft_file.exists():
        stderr_tail = (run_dir / "pi_stderr.log").read_text(encoding="utf-8")[-800:]
        err = f"Sandbox exited (code={proc.returncode}) without required JSON artifacts:\n{stderr_tail}"
        _record_failure(candidate, err)
        raise RuntimeError(err)

    result = BenchmarkResult.model_validate_json(results_file.read_text(encoding="utf-8"))
    worker_draft = WorkerDraft.model_validate_json(draft_file.read_text(encoding="utf-8"))

    if not chart_file.exists() or chart_file.stat().st_size < 2048:
        err = "Missing or invalid /workspace/benchmark.png chart"
        _record_failure(candidate, err)
        raise RuntimeError(err)

    verify_numeric_grounding(result, worker_draft)

    existing = get_pipeline_run(candidate.thread_id)
    next_rev = (existing["revision_count"] if existing else 0) + 1

    post_draft = build_post_draft(
        thread_id=candidate.thread_id,
        revision=next_rev,
        worker_draft=worker_draft,
        chart_path=chart_file,
        user_feedback=user_feedback,
    )

    record_tool_status(
        url_hash=candidate.url_hash,
        canonical_url=candidate.canonical_url or candidate.repo_or_url,
        tool_name=candidate.tool_name,
        source="pipeline",
        status="benchmarked" if result.status != "failed" else "failed",
    )
    
    save_pipeline_run(
        thread_id=candidate.thread_id,
        url_hash=candidate.url_hash,
        stage="awaiting_approval",
        candidate_json=candidate.model_dump_json(),
        result_json=result.model_dump_json(),
        draft_json=post_draft.model_dump_json(),
        revision_count=next_rev,
    )
    return result, post_draft


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("Usage: python3 -m control_plane.stage3_pi_runner <thread_id>")
        sys.exit(1)

    tid = sys.argv[1]
    row = get_pipeline_run(tid)
    if not row:
        raise RuntimeError(f"No pipeline_runs row found for thread_id={tid}")

    cand = BenchmarkCandidate.model_validate_json(row["candidate_json"])
    res, draft = run_pi_sandbox(cand)
    print("=== BenchmarkResult ===")
    print(res.model_dump_json(indent=2))
    print("\n=== PostDraft ===")
    print(draft.model_dump_json(indent=2))
