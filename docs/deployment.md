# Ubuntu sandbox deployment

This is an optional single-host, synthetic-data sandbox. It is a disposable portfolio layout, not
a regulated production architecture, and the repository does not host or deploy it for you. Use a
current Ubuntu LTS host with Docker Engine and Compose v2.24.4 or newer (the overlay uses the
`ports: !reset []` and [`ports: !override`](https://docs.docker.com/reference/compose-file/merge/)
merge tags), DNS pointed at the host, inbound TCP 80/443 and UDP 443 only, and SSH restricted to
operator addresses.

## Configure

```bash
cp .env.production.example .env.production
chmod 600 .env.production
```

Replace every `GENERATE_...` value with independent random material. Never reuse development
values. The overlay (`compose.production.yaml`) requires every database password and secret
(`${VAR:?}`), sets `APP_ENV=production` (HTTPS-only `PUBLIC_BASE_URL`, `Secure` session cookies,
rejection of development secrets), removes the host port bindings of PostgreSQL, Redpanda, the API,
the receiver, the console, and every simulator, and leaves Caddy as the only service published on all
interfaces. The ingress network gives Caddy a fixed address for Uvicorn's forwarded-header trust.
If the default subnet overlaps a network on your host, configure `CADDY_PROXY_SUBNET`,
`CADDY_PROXY_IP`, and `CADDY_PROXY_IP_RANGE` together, with the Caddy address outside the range. See the [configuration reference](configuration.md).

`.dockerignore` excludes `.env` files at any depth (the `.env*.example` templates stay),
`.dev.vars` files, private key and PKCS#12/PFX bundles, `.npmrc` and `.netrc`, and local
tool-state directories such as `.claude` and `.wrangler`. The Python images copy all of `apps/`,
and the console build copies `apps/console`, so a credential file left in those trees would
otherwise be sent to the build. A COPY-only build from a dummy context verified representative
nested `.env`, `.dev.vars`, PEM, `.npmrc`, `.claude` and `.aws` exclusions and example-template
retention. It did not read real secrets or build the application images. Keep real values in
`.env.production`, which only Compose reads on the host.

## Start

```bash
docker compose \
  --env-file .env.production \
  -f compose.yaml \
  -f compose.production.yaml \
  --profile edge \
  up -d --build --wait
```

The stack runs `postgres`, `redpanda`, the one-shot `migrate`, `api`, `poller`, `console`,
`receiver`, and the six simulators (`provider`, `bank`, `commerce`, `dispute-network`,
`recovery-network`, `merchant-site`), plus `caddy` under the `edge` profile. Caddy obtains and
renews the certificate, redirects HTTP to HTTPS, serves HTTP/3, and routes `/api/*` and
`/health/*` to the API and `/webhooks/relaypay` to the receiver. The console login endpoint also
goes directly through Caddy to the API so login throttling can use the trusted client address.
Other console API calls go through the console's route allowlist. Provider control routes and
the API's scrape endpoint stay internal.

Verify `https://$CADDY_DOMAIN/health/live` and `/health/ready`, then bootstrap a private operator
account. Production seeding initializes the simulator accounts. It disables the two reserved
demo identities and their original organisations on existing volumes, which blocks their
sessions and merchant keys while retaining their history.

From Bash on the host, set your operator email and enter a private password at the prompt.
Use a new email for a dedicated platform administrator.

```bash
export RELAYPAY_BOOTSTRAP_ADMIN_EMAIL=operator@example.test
read -rs -p 'Operator password: ' RELAYPAY_BOOTSTRAP_ADMIN_PASSWORD
printf '\n'
export RELAYPAY_BOOTSTRAP_ADMIN_PASSWORD
docker compose --env-file .env.production -f compose.yaml -f compose.production.yaml \
  run --rm -e RELAYPAY_BOOTSTRAP_ADMIN_EMAIL -e RELAYPAY_BOOTSTRAP_ADMIN_PASSWORD \
  migrate python -m scripts.bootstrap_platform_admin
unset RELAYPAY_BOOTSTRAP_ADMIN_PASSWORD
```

Sign in with that account and confirm the console loads. If the host previously accepted public
demo credentials, review its audit history and rebuild from a fresh volume when the state is
disposable.

### Before exposing it

- **Redpanda** runs in `dev-container` mode with no data volume. It carries only derived events and
  is rebuilt empty on restart; nothing in this repository consumes the topics.
- **Observability.** Add `--profile observability` to the start command to run the collector,
  Prometheus, and Grafana. The overlay binds their ports to loopback only: Prometheus
  `127.0.0.1:9090`, Grafana `127.0.0.1:3001` (anonymous viewer access, as in development), and the
  collector `127.0.0.1:4317` and `127.0.0.1:4318`. Containers reach them by service name over the
  Compose network, so only host access changes. Check the effective Docker networking and host
  policy as part of deployment; loopback binding does not replace that review. From a workstation,
  forward the ports over SSH: `ssh -N -L 9090:127.0.0.1:9090 -L 3001:127.0.0.1:3001 operator@HOST`.
  Anyone with a shell on the host can still open Grafana without signing in, so leave the profile
  off unless you need it.
- Container hardening in place: non-root application images (`relaypay` uid 10001 for Python,
  `nextjs` uid 1001 for the console), `no-new-privileges`, `init`, and 1 CPU / 512 MB limits.
  Containers are not read-only, drop no capabilities, and the console, poller, and Caddy have no
  health checks.

## Backup and restore posture

The sandbox should be resettable, but daily encrypted logical backups make operational failures
observable. There are four databases to back up; the `relaypay` dump includes the isolated
`receiver` schema.

```bash
C="docker compose --env-file .env.production -f compose.yaml -f compose.production.yaml"
for db in relaypay provider bank commerce; do
  $C exec -T postgres pg_dump -U postgres --format=custom "$db" > "$db.dump"
done
```

Encrypt and move dumps off-host, enforce retention, and test restoration on a separate host. Stop
all application services before restore. Restore with `pg_restore --clean --if-exists` into empty
databases, then run the migration service and readiness checks. Backups are not a substitute for a
managed database with point-in-time recovery.

## Reset and operations

`scripts.reset_sandbox` truncates application data in all four databases and the receiver schema.
In production it restores the simulator accounts and requires a new administrator bootstrap.
It needs `SANDBOX_RESET_CONFIRM=RESET_SYNTHETIC_RELAYPAY` and `ALLOW_SANDBOX_RESET=true`.
There is no reset service in Compose, and PostgreSQL has no host port
in this layout, so `make reset` from the host cannot connect. Stop every writer, then run the
script from a one-off container (which has the migrator URLs the script prefers):

```bash
$C stop api poller console provider receiver bank commerce \
  dispute-network recovery-network merchant-site
$C run --rm \
  -e SANDBOX_RESET_CONFIRM=RESET_SYNTHETIC_RELAYPAY -e ALLOW_SANDBOX_RESET=true \
  migrate python -m scripts.reset_sandbox
$C up -d --wait
```

Bootstrap the administrator again and confirm stack readiness. Monitor container health, disk
usage, certificate renewal, restart counts, and backup completion. Rotate secrets by rebuilding
disposable state or by coordinating database role and password changes during downtime.

The Cloudflare Worker in `apps/edge` is not part of this deployment; see
[operations/cloudflare-edge.md](operations/cloudflare-edge.md).
