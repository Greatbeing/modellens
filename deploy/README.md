# Deploying the ModelLens proxy

Two supported shapes. Both keep `history.json` on persistent storage: that file
is the evidence the router learns from, and throwing it away means starting from
"no data" (a fresh proxy answers `503 no_candidate` until something is probed).

## Docker / Compose

```bash
cp config.example.json deploy/config.json     # then edit endpoints
docker compose -f deploy/docker-compose.yml up -d --build
curl -s localhost:8766/modellens/health
```

Or without Compose:

```bash
docker build -f deploy/proxy.Dockerfile -t modellens-proxy .
docker run --rm -p 127.0.0.1:8766:8766 \
  -v "$PWD/config.json:/config/config.json:ro" \
  -v modellens-data:/data \
  modellens-proxy
```

The image runs as uid 10001 (non-root), keeps only `/data` writable, and has a
`HEALTHCHECK` against `/modellens/health`. CI builds and runs this image on every
push (`.github/workflows/test.yml`, job `docker`), so a broken Dockerfile does
not reach `main` silently.

## systemd

```bash
sudo useradd --system --home /var/lib/modellens --shell /usr/sbin/nologin modellens
sudo install -d -o modellens -g modellens /etc/modellens /var/lib/modellens
sudo cp config.example.json /etc/modellens/config.json      # edit endpoints
sudo install -m 0644 deploy/modellens-proxy.service /etc/systemd/system/
sudo install -m 0644 deploy/modellens-proxy.env.example /etc/modellens/proxy.env
sudo systemctl daemon-reload && sudo systemctl enable --now modellens-proxy
systemctl status modellens-proxy --no-pager
```

The unit runs as `modellens`, keeps `ProtectSystem=strict` with only
`/var/lib/modellens` writable (`StateDirectory=` creates it), and needs nothing
beyond TCP. It listens on `127.0.0.1:8766`; put a reverse proxy in front if the
endpoint must be reachable from other hosts, and set `proxy.admin_token` in
`config.json` when you do — `/modellens/*` is otherwise open.

## Seeding evidence before the first request

With `proxy.probe.enabled: true` (as in `config.example.json`) the proxy probes
up to `probe.warmup_limit` models (default 10) right after start-up, then tops
up every `interval_s`, thinnest evidence first. Expect `503 no_candidate` only
for the few seconds that first round takes.

With probing disabled, a brand-new proxy has no history and `auto` requests get
`503 no_candidate` until you probe once with the same config:

```bash
modellens --config /etc/modellens/config.json \
          --data /var/lib/modellens/history.json \
          --once probe --limit 20 --check-tools
```

Then either leave `probe.enabled: true` for scheduled top-ups, or let the probe
run from cron:

```
*/30 * * * * modellens --config /etc/modellens/config.json --data /var/lib/modellens/history.json --once probe --limit 5 --check-tools
```

Concurrent writers are safe: the history store locks and merges on write, so a
cron probe and the running proxy can share one file.

## Monitor: keep a status file current

The proxy probes to route. The monitor probes to *report*: it writes
`status.json` (`modellens/status@1`) and `status.md` that a dashboard, another
tool or a person can read. Install the unit and it runs alongside the proxy:

```bash
sudo install -D -m 644 deploy/modellens-monitor.service \
  /etc/systemd/system/modellens-monitor.service
sudo systemctl daemon-reload && sudo systemctl enable --now modellens-monitor
```

It shares `history.json` with the proxy (safe: the store locks and merges), or
point `--data` at its own file to keep the two cadences independent.

### The cadence is quota

Every probe is a real completion, so intervals are the budget. The shipped unit
uses **four hours for alive models** and `--no-stream`, which on two measured
gateways (330 models, ~40% alive) costs about **1,600 requests a day** instead of
10,900. A model that dies is noticed within four hours; the router's fallbacks
and circuit breaker cover the gap meanwhile. Restore one-hour freshness with
`--alive-interval 3600`, and TTFT measurement by dropping `--no-stream`.

Failures are not all the same. A model whose last probe returned `400`, `402`,
`403`, `404` or `410` is removed, unpaid, unauthorised or refuses chat
completions; those wait `--structural-interval` (default 24h) because waiting
changes nothing. `429`, timeouts and 5xx keep the shorter interval. On the
gateways measured this was 72% and 85% of all down models, i.e. most of the
wasted quota.

`status.md` says how many models are in that group and why, so a long list of
rarely-checked models does not read as neglect.

### The cheapest probe is the traffic you already have

If the gateway keeps a request log, pass `--usage-log` and stop paying for
liveness you can read for free. Magpie writes one request per line to
`~/.config/magpie/usage.jsonl` with the model, provider, status, latency and
error type; ModelLens reads it from a byte offset and treats every entry as
evidence. A model that answered a real user request is proven alive without a
probe, a failure there records why, and either way that model is then probed only
every `--usage-interval` (default 3h) — its traffic is the probe. Keep that
below the 6h routing freshness bar: `recommend` and the proxy score from probe
rows, which passive evidence never enters, so the model still needs a fresh
probe to stay routable.

On a 359-model catalogue this covered 260 models in 24 hours and cut active
probes by 72%. Client cancellations are not evidence (they say nothing about the
model), and an upstream "Arrearage" reported as HTTP 400 is classified as a
payment problem rather than a model that rejects requests.
