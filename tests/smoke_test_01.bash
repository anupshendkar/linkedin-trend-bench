!#bin/bash

docker build -t linkedin-pi-sandbox:latest ./sandbox_worker

set -a && source .env && set +a
SMOKE_DIR="/opt/linkedin-trend-bench/workspace_runs/smoke_test_01"
rm -rf "$SMOKE_DIR" && mkdir -p "$SMOKE_DIR/.pi_home"
cp sandbox_worker/AGENTS.md "$SMOKE_DIR/AGENTS.md"

cat <<'EOF' > "$SMOKE_DIR/candidate.json"
{
  "thread_id": "smoke_test_01",
  "url_hash": "smoke000000000000000001",
  "canonical_url": "https://httpbin.org/get",
  "tool_name": "httpbin-endpoint-probe",
  "repo_or_url": "https://httpbin.org/get",
  "execution_mode": "public_api",
  "viability_score": 8,
  "trial_goal": "Compare HTTP GET p50/p95 latency, throughput, and peak RSS at concurrency=1 vs concurrency=10 over 30 requests.",
  "fallback_probe": "https://httpbin.org/get"
}
EOF

docker run --rm \
  --name pi-smoke-test-01 \
  --cpus=2.0 \
  --memory=2g \
  --memory-swap=2g \
  --pids-limit=256 \
  --security-opt=no-new-privileges \
  --user "$(id -u):$(id -g)" \
  -e HOME=/workspace/.pi_home \
  -e GEMINI_API_KEY="$GEMINI_API_KEY" \
  -v "$SMOKE_DIR:/workspace" \
  linkedin-pi-sandbox:latest \
  pi --provider "${PI_PROVIDER:-google}" \
     --model "${PI_MODEL:-gemini-3.5-flash-lite}" \
     --no-session \
     -p "Read /workspace/candidate.json and /workspace/AGENTS.md, run the benchmark, generate results.json, benchmark.png, and draft.json, and pass the Step 3 self-check before exiting."