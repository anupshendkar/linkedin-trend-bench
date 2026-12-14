from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
from typing import Literal, TypedDict
import uuid
from google import genai
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from control_plane.db import (
    DEFAULT_DB_PATH,
    get_pipeline_run,
    init_db,
    record_tool_status,
    save_pipeline_run,
    transition_run_stage,
)
from control_plane.stage2_select import run_discovery
from control_plane.stage3_pi_runner import (
    build_post_draft,
    run_pi_sandbox,
    verify_numeric_grounding,
)
from schemas import BenchmarkCandidate, BenchmarkResult, PostDraft, WorkerDraft


class PipelineState(TypedDict, total=False):
    thread_id: str
    candidate: dict
    result: dict
    draft: dict
    approval_status: Literal["pending", "approved", "regenerate", "rejected"]
    user_feedback: str | None
    linkedin_post_urn: str | None


def discover_node(state: PipelineState) -> dict:
    candidate = run_discovery(thread_id=state.get("thread_id"))
    return {
        "thread_id": candidate.thread_id,
        "candidate": candidate.model_dump(mode="json"),
        "approval_status": "pending",
    }


def sandbox_benchmark_node(state: PipelineState) -> dict:
    candidate = BenchmarkCandidate.model_validate(state["candidate"])
    result, draft = run_pi_sandbox(candidate, user_feedback=state.get("user_feedback"))
    return {
        "result": result.model_dump(mode="json"),
        "draft": draft.model_dump(mode="json"),
        "approval_status": "pending",
    }


from control_plane.stage5_telegram_hitl import send_approval_card
def notify_hitl_node(state: PipelineState) -> dict:
    candidate = BenchmarkCandidate.model_validate(state["candidate"])
    draft = PostDraft.model_validate(state["draft"])
    msg_id = send_approval_card(draft, candidate)
    print(f"\n[HITL SENT] thread_id={draft.thread_id} | rev={draft.revision} | tg_msg_id={msg_id}")
    return {"approval_status": "pending"}


def route_after_approval(state: PipelineState) -> str:
    status = state.get("approval_status", "pending")
    if status == "approved":
        return "publish"
    if status == "regenerate":
        return "redraft"
    if status == "rejected":
        return "reject"
    return END


def redraft_node(state: PipelineState) -> dict:
    """Rewrites PostDraft on the host using existing BenchmarkResult + feedback (no Docker)."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is required for redraft")

    candidate = BenchmarkCandidate.model_validate(state["candidate"])
    result = BenchmarkResult.model_validate(state["result"])
    prev_draft = PostDraft.model_validate(state["draft"])
    feedback = state.get("user_feedback") or "Make the hook sharper and clearer for engineers."

    client = genai.Client(api_key=api_key)
    prompt = (
        "Rewrite this LinkedIn post draft incorporating the reviewer feedback.\n"
        "STRICT RULE: Every number in 'verified_numbers', 'hook', and 'body' MUST appear verbatim "
        "in the BenchmarkResult JSON below.\n\n"
        f"Reviewer feedback: {feedback}\n\n"
        f"BenchmarkResult JSON:\n{result.model_dump_json(indent=2)}"
    )
    resp = client.models.generate_content(
        model=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        contents=prompt,
        config={
            "response_mime_type": "application/json",
            "response_schema": WorkerDraft,
        },
    )
    worker_draft = WorkerDraft.model_validate_json(resp.text)
    verify_numeric_grounding(result, worker_draft)

    next_rev = prev_draft.revision + 1
    new_draft = build_post_draft(
        thread_id=candidate.thread_id,
        revision=next_rev,
        worker_draft=worker_draft,
        chart_path=Path(prev_draft.chart_path),
        user_feedback=feedback,
    )
    save_pipeline_run(
        thread_id=candidate.thread_id,
        url_hash=candidate.url_hash,
        stage="awaiting_approval",
        candidate_json=candidate.model_dump_json(),
        result_json=result.model_dump_json(),
        draft_json=new_draft.model_dump_json(),
        revision_count=next_rev,
    )
    return {
        "draft": new_draft.model_dump(mode="json"),
        "approval_status": "pending",
    }


def publish_node(state: PipelineState) -> dict:
    """Checkpoint 6 will replace this stub with live LinkedIn /rest/posts publishing."""
    candidate = BenchmarkCandidate.model_validate(state["candidate"])
    draft = PostDraft.model_validate(state["draft"])

    row = get_pipeline_run(candidate.thread_id)
    if row and row.get("linkedin_post_urn"):
        return {"linkedin_post_urn": row["linkedin_post_urn"]}

    transition_run_stage(candidate.thread_id, "awaiting_approval", "publishing")
    # Placeholder URN until Stage 6 LinkedIn API integration in Checkpoint 6
    urn = f"urn:li:share:dryrun_{draft.idempotency_key[:12]}"

    record_tool_status(
        url_hash=candidate.url_hash,
        canonical_url=candidate.canonical_url or candidate.repo_or_url,
        tool_name=candidate.tool_name,
        source="pipeline",
        status="published",
    )
    save_pipeline_run(
        thread_id=candidate.thread_id,
        url_hash=candidate.url_hash,
        stage="published",
        candidate_json=candidate.model_dump_json(),
    )
    return {"linkedin_post_urn": urn}


def reject_node(state: PipelineState) -> dict:
    candidate = BenchmarkCandidate.model_validate(state["candidate"])
    transition_run_stage(candidate.thread_id, "awaiting_approval", "rejected")
    record_tool_status(
        url_hash=candidate.url_hash,
        canonical_url=candidate.canonical_url or candidate.repo_or_url,
        tool_name=candidate.tool_name,
        source="pipeline",
        status="rejected",
    )
    return {"approval_status": "rejected"}


def build_compiled_graph():
    init_db(DEFAULT_DB_PATH)
    conn = sqlite3.connect(str(DEFAULT_DB_PATH), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    checkpointer = SqliteSaver(conn)
    checkpointer.setup()

    builder = StateGraph(PipelineState)
    builder.add_node("discover", discover_node)
    builder.add_node("sandbox_benchmark", sandbox_benchmark_node)
    builder.add_node("notify_hitl", notify_hitl_node)
    builder.add_node("redraft", redraft_node)
    builder.add_node("publish", publish_node)
    builder.add_node("reject", reject_node)

    builder.add_edge(START, "discover")
    builder.add_edge("discover", "sandbox_benchmark")
    builder.add_edge("sandbox_benchmark", "notify_hitl")
    builder.add_conditional_edges(
        "notify_hitl",
        route_after_approval,
        {
            "publish": "publish",
            "redraft": "redraft",
            "reject": "reject",
            END: END,
        },
    )
    builder.add_edge("redraft", "notify_hitl")
    builder.add_edge("publish", END)
    builder.add_edge("reject", END)

    return builder.compile(
        checkpointer=checkpointer,
        interrupt_after=["notify_hitl"],
    )


def run_until_hitl() -> dict:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    thread_id = f"run_{stamp}_{uuid.uuid4().hex[:6]}"
    graph = build_compiled_graph()
    config = {"configurable": {"thread_id": thread_id}}

    for event in graph.stream({"thread_id": thread_id}, config=config):
        for node_name in event:
            print(f"[Graph] Completed node: {node_name}")

    snapshot = graph.get_state(config)
    print(f"[Graph] Paused at checkpoint | thread_id={thread_id} | next={snapshot.next}")
    return snapshot.values


if __name__ == "__main__":
    run_until_hitl()
