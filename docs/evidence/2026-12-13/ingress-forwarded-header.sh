#!/bin/bash
# Forwarded-header ingress check (see ../2026-12-13.md). Start the fixture first:
#   docker compose -f compose.yaml -f docs/evidence/2026-12-13/compose.ingress-fixture.yaml \
#     --profile probe up -d --wait api console receiver caddy probe
# Tear down afterwards:
#   docker compose -f compose.yaml -f docs/evidence/2026-12-13/compose.ingress-fixture.yaml \
#     --profile probe rm -sf caddy probe && docker compose up -d --wait api console receiver
#   docker network rm relaypay_ingress
cd "$(git rev-parse --show-toplevel)"
DC="docker compose -f compose.yaml -f docs/evidence/2026-12-13/compose.ingress-fixture.yaml"
BODY='{"email":"admin@northstar.test","password":"wrong-password-for-ingress-test"}'
host(){ curl -s -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' "${@:2}" -d "$BODY" "$1"; }
probe(){ $DC exec -T probe sh -c "wget -q -S -O /dev/null --header 'Content-Type: application/json' $2 --post-data '$BODY' $1 2>&1 | grep -o 'HTTP/1.1 [0-9]*' | tail -1 | cut -d' ' -f2"; }
fresh(){ $DC restart api >/dev/null 2>&1; until [ "$($DC ps api --format '{{.Status}}' | grep -c healthy)" = 1 ]; do sleep 1; done; sleep 1; }
seq12(){ local out=""; for i in $(seq 1 12); do out="$out $("$@" $i)"; done; echo $out; }

fresh
t1(){ host http://127.0.0.1:18080/api/session/login -H "X-Forwarded-For: 203.0.113.$1"; }
echo "T1 via Caddy, host client, X-Forwarded-For 203.0.113.1..12: $(seq12 t1)"
echo "T2 via Caddy from probe 172.29.241.100 (different real client), after T1 exhausted host budget: $(probe http://caddy:80/api/session/login "--header 'X-Forwarded-For: 198.51.100.7'")"
t1b(){ host http://127.0.0.1:18080/backend/api/session/login -H "X-Forwarded-For: 203.0.113.$1"; }
fresh
echo "T3 via Caddy console-login route /backend/api/session/login, spoofed XFF: $(seq12 t1b)"
fresh
t4(){ host http://127.0.0.1:18080/api/session/login -H "X-Real-IP: 192.0.2.$1" -H "Forwarded: for=192.0.2.$1" -H "X-Forwarded-For: 192.0.2.$1, 10.9.9.$1"; }
echo "T4 via Caddy, X-Real-IP + Forwarded + multi-hop XFF varied: $(seq12 t4)"
fresh
t5(){ probe http://api:8000/api/session/login "--header 'X-Forwarded-For: 203.0.113.$1'"; }
echo "T5 direct to API from untrusted peer 172.29.241.100 (bypassing Caddy), spoofed XFF: $(seq12 t5)"
