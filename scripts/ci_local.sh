#!/usr/bin/env bash
# Run the backend release and proof checks against the local Compose infrastructure.
# Use a fresh disposable database for the M1 upgrade proof.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
isolated_steps=$(mktemp) || exit 1
trap 'rm -f "$isolated_steps"' EXIT
fail=0
step() { echo "== $1"; shift; if ! "$@"; then echo "!! FAILED: $*"; fail=1; fi; }
for m in {1..8} {10..18}; do
  step "verify-m$m" uv run python -m "scripts.verify_m${m}_upgrade"
done
step verify-request-log uv run python -m scripts.verify_request_log_upgrade
step verify-fewer-states uv run python -m scripts.verify_fewer_states_upgrade
step verify-kept-reports uv run python -m scripts.verify_kept_reports_upgrade
step migrate-check bash -c 'make migrate seed >/dev/null && for t in relaypay provider receiver bank commerce; do uv run alembic -c "migrations/$t/alembic.ini" check || exit 1; done'
step dependency-audit uv audit --frozen
step lint make lint
step format make format-check
step types make typecheck
step contract make api-contract
step sdk make sdk-drift
step sdk-example make sdk-example
step release-tests make test PYTEST_MARK="not core_spec and not proof and not chaos and not live_psp"
step demo make merchant-balance-demo
if uv run python - <<'PY' > "$isolated_steps"
import re, yaml
wf = yaml.safe_load(open(".github/workflows/ci.yml"))
commands = []
for st in wf["jobs"]["evidence-gate"]["steps"]:
    for line in re.sub(r"\\\n\s*", " ", st.get("run", "")).splitlines():
        line = line.strip()
        if line.startswith("uv run pytest"):
            commands.append(re.sub(r"--junitxml=\S+", "", line) + " -q -p no:cacheprovider")
if not commands:
    raise SystemExit("No isolated pytest commands found in the evidence gate")
print("\n".join(commands))
PY
then
  while IFS= read -r cmd; do step "isolated: ${cmd:0:70}" bash -c "$cmd"; done < "$isolated_steps"
else
  echo "!! FAILED: Could not read the isolated release-gate tests"
  fail=1
fi
step evaluations make evaluations
step core-spec make core-spec
step proof-tests uv run pytest -q -p no:cacheprovider -m "(proof or chaos) and not core_spec and not live_psp"
step chaos make chaos
echo "== RESULT: $([ $fail = 0 ] && echo ALL PASS || echo FAILURES)"
exit $fail
