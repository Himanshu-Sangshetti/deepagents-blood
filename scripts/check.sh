#!/bin/sh
# Everything a commit must pass before it reaches main. CI and the merge queue run exactly this.
set -eu
cd "$(dirname "$0")/.."
export PATH="$HOME/.blood/bin:$HOME/.local/bin:$PATH"

[ "$(blood --version | grep -o '[0-9][0-9.]*' | head -1)" = "$(cat .blood-version)" ] ||
    { echo "check: this is not Blood $(cat .blood-version); run scripts/setup.sh" >&2; exit 1; }
blood check
blood lint
blood test
blood build
python3 conformance/lint_shim.py
python3 conformance/check_long_run.py
python3 conformance/scripted/test_e2e.py
python3 conformance/scripted/run.py
conformance/setup.sh
python3 conformance/check_mcp.py
.venv/bin/python conformance/check_run.py
python3 scripts/parity.py
.venv/bin/python -m pytest -q -p no:cacheprovider conformance/test_parity.py
.venv/bin/python conformance/check_rpc.py
.venv/bin/python conformance/check_shell.py
.venv/bin/python conformance/check_sandbox.py
.venv/bin/python conformance/check_containment.py
.venv/bin/python conformance/check_profiles.py
.venv/bin/python conformance/check_builtin_profiles.py
.venv/bin/python conformance/check_small_middleware.py
.venv/bin/python conformance/check_memory.py
.venv/bin/python conformance/check_skills.py
.venv/bin/python conformance/check_rubric.py
.venv/bin/python conformance/check_store.py
.venv/bin/python conformance/check_threads.py
.venv/bin/python conformance/check_composite.py
.venv/bin/python conformance/check_chat_models.py
.venv/bin/python conformance/check_summarization.py
.venv/bin/python conformance/check_async_subagents.py
PYTHONPATH=conformance/shim .venv/bin/python -m pytest -q conformance/test_summarization.py
PYTHONPATH=conformance/shim .venv/bin/python -m pytest -q conformance/test_kept_messages.py
PYTHONPATH=conformance/shim .venv/bin/python -m pytest -q conformance/test_runtime.py
.venv/bin/python conformance/check_filesystem.py
.venv/bin/python conformance/check_permissions.py
.venv/bin/python conformance/check_video.py
PYTHONPATH=conformance/shim .venv/bin/python -m pytest -q conformance/test_runtime.py conformance/test_agent_semantics.py \
    conformance/test_checkpoints.py conformance/test_structured_output.py
.venv/bin/python conformance/fuzz_glob.py
python3 conformance/run.py
