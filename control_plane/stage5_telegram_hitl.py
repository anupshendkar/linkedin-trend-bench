import json
import os
from pathlib import Path
import sys
import time
import requests
from control_plane.db import get_pipeline_run
from schemas import BenchmarkCandidate, PostDraft

TG_API_BASE = "https://api.telegram.org/bot{token}/{method}"


def _tg_config() -> tuple[str, str]:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set in .env")
    return token, chat_id


def _tg_call(token: str, method: str, data: dict | None = None, files: dict | None = None) -> dict:
    url = TG_API_BASE.format(token=token, method=method)
    resp = requests.post(url, data=data, files=files, timeout=40)
    resp.raise_for_status()
    payload = resp.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error on {method}: {payload}")
    return payload["result"]


def send_approval_card(draft: PostDraft, candidate: BenchmarkCandidate) -> int:
    token, chat_id = _tg_config()

    chart_path = Path(draft.chart_path)
    if chart_path.exists():
        caption = (
            f"Benchmark Ready: {candidate.tool_name} (rev {draft.revision})\n"
            f"Thread: {draft.thread_id}\n"
            f"Source: {candidate.canonical_url or candidate.repo_or_url}"
        )
        with chart_path.open("rb") as img_fp:
            _tg_call(
                token,
                "sendPhoto",
                data={"chat_id": chat_id, "caption": caption[:1024]},
                files={"photo": img_fp},
            )

    text = (
        f"DRAFT PREVIEW (rev {draft.revision}) | {draft.thread_id}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{draft.hook}\n\n"
        f"{draft.body}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Verified numbers: {', '.join(draft.verified_numbers)}\n"
        f"Tap a button below, or reply to this message with rewrite instructions."
    )
    keyboard = {
        "inline_keyboard": [
            [
                {"text": "Approve & Publish", "callback_data": f"approve:{draft.thread_id}"},
                {"text": "Regenerate", "callback_data": f"regen:{draft.thread_id}"},
                {"text": "Reject", "callback_data": f"reject:{draft.thread_id}"},
            ]
        ]
    }
    msg = _tg_call(
        token,
        "sendMessage",
        data={
            "chat_id": chat_id,
            "text": text[:4096],
            "reply_markup": json.dumps(keyboard),
        },
    )
    return int(msg["message_id"])


def _resume_graph(thread_id: str, action: str, feedback: str | None = None) -> dict:
    from control_plane.graph import build_compiled_graph

    graph = build_compiled_graph()
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = graph.get_state(config)
    if not snapshot.values:
        raise RuntimeError(f"No LangGraph checkpoint found for thread_id={thread_id}")

    patch: dict = {"approval_status": action}
    if feedback:
        patch["user_feedback"] = feedback

    graph.update_state(config, patch, as_node="notify_hitl")
    for event in graph.stream(None, config=config):
        node_name = next(iter(event))
        print(f"[Graph Resume] Completed node: {node_name} (thread_id={thread_id})")

    return graph.get_state(config).values


def listen_for_callbacks() -> None:
    token, allowed_chat_id = _tg_config()
    offset = 0
    print(f"[Telegram HITL] Listening for approvals on chat_id={allowed_chat_id} (Ctrl+C to stop)...")

    while True:
        try:
            updates = _tg_call(
                token,
                "getUpdates",
                data={"offset": offset, "timeout": 30, "allowed_updates": '["callback_query","message"]'},
            )
        except Exception as exc:
            print(f"[Telegram HITL] Poll warning: {exc}")
            time.sleep(3)
            continue

        for upd in updates:
            offset = upd["update_id"] + 1

            # 1. Handle Inline Button Clicks
            cb = upd.get("callback_query")
            if cb:
                cb_chat_id = str(cb.get("message", {}).get("chat", {}).get("id", ""))
                if cb_chat_id != allowed_chat_id:
                    continue

                raw_data = cb.get("data", "")
                if ":" not in raw_data:
                    continue
                verb, thread_id = raw_data.split(":", 1)
                msg_id = cb["message"]["message_id"]

                _tg_call(token, "answerCallbackQuery", data={"callback_query_id": cb["id"], "text": f"Processing {verb}..."})
                _tg_call(token, "editMessageReplyMarkup", data={"chat_id": allowed_chat_id, "message_id": msg_id, "reply_markup": "{}"})

                try:
                    if verb == "approve":
                        final_state = _resume_graph(thread_id, "approved")
                        urn = final_state.get("linkedin_post_urn", "published")
                        _tg_call(token, "sendMessage", data={"chat_id": allowed_chat_id, "text": f"Published {thread_id}\nURN: {urn}"})
                    elif verb == "regen":
                        _resume_graph(thread_id, "regenerate", feedback="Sharpen the engineering hook and tighten phrasing.")
                    elif verb == "reject":
                        _resume_graph(thread_id, "rejected")
                        _tg_call(token, "sendMessage", data={"chat_id": allowed_chat_id, "text": f"Rejected {thread_id}"})
                except Exception as exc:
                    _tg_call(token, "sendMessage", data={"chat_id": allowed_chat_id, "text": f"Error on {thread_id}: {exc}"})
                continue

            # 2. Handle Custom Rewrite Feedback via Reply to a Draft Message
            msg = upd.get("message")
            if msg and str(msg.get("chat", {}).get("id", "")) == allowed_chat_id:
                reply_text = (msg.get("reply_to_message") or {}).get("text", "")
                feedback = (msg.get("text") or "").strip()
                if "DRAFT PREVIEW" in reply_text and "|" in reply_text and feedback:
                    header_line = reply_text.splitlines()[0]
                    thread_id = header_line.split("|")[-1].strip()
                    _tg_call(token, "sendMessage", data={"chat_id": allowed_chat_id, "text": f"Regenerating {thread_id} with your feedback..."})
                    try:
                        _resume_graph(thread_id, "regenerate", feedback=feedback)
                    except Exception as exc:
                        _tg_call(token, "sendMessage", data={"chat_id": allowed_chat_id, "text": f"Regenerate error on {thread_id}: {exc}"})


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "send":
        tid = sys.argv[2]
        row = get_pipeline_run(tid)
        if not row or not row.get("draft_json"):
            raise RuntimeError(f"No awaiting_approval draft found for thread_id={tid}")
        cand = BenchmarkCandidate.model_validate_json(row["candidate_json"])
        dr = PostDraft.model_validate_json(row["draft_json"])
        mid = send_approval_card(dr, cand)
        print(f"Sent Telegram approval card (message_id={mid}) for {tid}")
    else:
        listen_for_callbacks()
