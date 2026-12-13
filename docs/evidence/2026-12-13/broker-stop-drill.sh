#!/bin/bash
# Redpanda broker-stop drill against a running local Compose stack (see ../2026-12-13.md).
# Usage: ENV=env_... docs/evidence/2026-12-13/broker-stop-drill.sh
set -u
cd "$(git rev-parse --show-toplevel)"
ENV=${ENV:?set ENV to the Northstar TEST environment public id}
J=$(mktemp -d)
Q(){ docker compose exec -T postgres psql -U postgres -d relaypay -Atc "$1"; }
ts(){ date -u +%H:%M:%S; }
curl -sS -c $J/c -H 'Content-Type: application/json' -d '{"email":"admin@northstar.test","password":"RelayPay-Northstar-2026!"}' http://localhost:8000/api/session/login > $J/login.json
CSRF=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["csrfToken"])' $J/login.json)
review(){ curl -sS -o /dev/null -w '%{http_code}' -b $J/c -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' -d "{\"siteRef\":\"$1\"}" http://localhost:8000/api/admin/v1/environments/$ENV/risk-reviews; }
offsets(){ docker compose exec -T redpanda rpk topic describe relaypay.risk-review.escalated.v1 -p 2>/dev/null | awk 'NR>1{print $NF}'; }
echo "$(ts) baseline outbox(total|unpublished)=$(Q "select count(*), count(*) filter (where published_at is null) from business_event_outbox") topic_hwm=$(offsets)"
echo "$(ts) broker up: risk review -> $(review COMPLETE_CLEAN)"; sleep 5
echo "$(ts) after 5s outbox=$(Q "select count(*), count(*) filter (where published_at is null) from business_event_outbox") topic_hwm=$(offsets)"
docker compose stop redpanda >/dev/null 2>&1; echo "$(ts) redpanda stopped: $(docker compose ps -a redpanda --format '{{.State}}')"
SINCE=$(date -u +%Y-%m-%dT%H:%M:%SZ)
for k in COMPLETE_CLEAN YOUNG_DOMAIN PROHIBITED_CATEGORY; do echo "$(ts) broker down: risk review $k -> $(review $k)"; done
echo "$(ts) broker down: lost-response scenario -> $(curl -sS -b $J/c -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' -d '{"scenarioType":"LOST_CAPTURE_RESPONSE"}' http://localhost:8000/api/demo/scenarios | python3 -c 'import json,sys;print(json.load(sys.stdin)["status"])')"
sleep 20
echo "$(ts) after 20s down outbox=$(Q "select count(*), count(*) filter (where published_at is null) from business_event_outbox")"
echo "$(ts) poller log while down: iteration_failed=$(docker compose logs --since $SINCE poller 2>&1 | grep -c postgres_poller_iteration_failed) task_failed=$(docker compose logs --since $SINCE poller 2>&1 | grep -c postgres_poller_task_failed) poller_state=$(docker compose ps poller --format '{{.State}}')"
docker compose start redpanda >/dev/null 2>&1; START=$(date +%s); echo "$(ts) redpanda started"
while :; do U=$(Q "select count(*) filter (where published_at is null) from business_event_outbox"); [ "$U" = "0" ] && break; [ $(( $(date +%s) - START )) -gt 300 ] && { echo "$(ts) TIMEOUT unpublished=$U"; break; }; sleep 2; done
echo "$(ts) drained in $(( $(date +%s) - START ))s outbox=$(Q "select count(*), count(*) filter (where published_at is null) from business_event_outbox") topic_hwm=$(offsets)"
echo "max publish_attempts among drill rows: $(Q "select max(publish_attempts) from business_event_outbox where created_at >= '$SINCE'")"
