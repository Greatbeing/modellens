# ModelLens Gateway — Open WebUI Pipe

Front an OpenAI-compatible gateway from Open WebUI, but list only the models a
[ModelLens](https://github.com/Greatbeing/modellens) audit measured as alive.

## The problem this fixes

Open WebUI builds its model picker from whatever the provider's `/models`
returns. Gateways advertise models that do not answer — in the audit published
with this repo, **145 of 359 advertised models never answered a single real
request**. Those dead entries still appear in the picker, so a user picks one and
waits for a request that cannot succeed.

## What it does

This is a **Pipe**, which is the documented Open WebUI way to front an
OpenAI-compatible provider: `pipes()` returns the model list, `pipe()` forwards
the conversation to the gateway. The health data decides which models survive
`pipes()`.

Measured against a live gateway, 356 advertised models became **215 visible**
models — the 141 that never answered were dropped.

## Install

1. **Admin → Settings → Functions → ➕**, paste the contents of
   [`modellens_gateway.py`](modellens_gateway.py).
2. Open its **⚙ Valves** and set at least `BASE_URL` and `API_KEY` for your
   gateway.
3. Set `MODELLENS_AUDIT_URL` to an audit you trust:
   - a published one, e.g.
     `https://greatbeing.github.io/modellens/api/magpie.json`
   - or your own: `modellens --config config.json --once audit --endpoint gw --passes 2 --json > audit.json`
     then point at the file's path on the Open WebUI host.
4. Enable the function. Its models appear as `<function id>.<model>`.

## Valves

| Valve | Default | Meaning |
|---|---|---|
| `BASE_URL` | `http://127.0.0.1:3425/v1` | Gateway to proxy |
| `API_KEY` | *(empty)* | Gateway key; empty for a local one |
| `MODELLENS_AUDIT_URL` | published magpie audit | http(s) URL or a local audit path. **Empty lists every model** |
| `HIDE_UNKNOWN` | `false` | Hide models the audit never saw |
| `ONLY_RELIABLE` | `false` | Also hide `flaky` models (answered some probes only) |
| `SHOW_VERDICT` | `false` | Append the verdict to the model name |
| `CACHE_TTL_S` | `900` | Seconds to cache the model list and the audit |
| `REQUEST_TIMEOUT_S` | `600` | Per-completion timeout |

## The rule that matters: it fails open

If the audit is unreachable, unparseable, or empty, **every model stays
visible**. A model picker that empties itself because an external JSON file is
down is worse than one that shows a dead model. This is tested
(`tests/test_openwebui_pipe.py`, `FailOpenTest`).

Two consequences worth knowing:

- **Unmeasured ≠ broken.** A model the audit has never seen is shown by default.
  Set `HIDE_UNKNOWN` only when your audit covers the whole catalog.
- **`flaky` is not dropped by default.** A free-tier model that rate-limited
  once during a two-pass audit still works; `ONLY_RELIABLE` is the strict mode.

## Verdicts

| verdict | meaning |
|---|---|
| `reliable` | answered every probe in the audit |
| `flaky` | answered some |
| `down` | answered none — this is what gets hidden |

The audit's `success_lower` is a 95% Wilson lower bound, not a raw success rate:
one lucky reply counts as ~21%, twenty of twenty as ~84%.

## Re-auditing

Health data goes stale. Re-run the audit on a schedule and the Pipe picks up the
new file after `CACHE_TTL_S`:

```bash
modellens --config config.json --data history.json --once audit \
  --endpoint gw --limit 100 --passes 2 --json > /srv/openwebui/modellens-audit.json
```

## Licence

MIT.
