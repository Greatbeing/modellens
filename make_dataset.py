#!/usr/bin/env python3
"""Build the HuggingFace dataset directory from published audits.

A dataset is only worth publishing if someone can reuse it without reading our
code, so this emits plain JSONL (one row per model per audit) plus a dataset
card that states how the numbers were measured and what they cannot tell you.

    python make_dataset.py --audits audits --out .huggingface-dataset
    hf upload Greatbeing/modellens-gateway-health .huggingface-dataset --repo-type dataset
"""
import argparse
import glob
import json
import os
import sys

COLUMNS = ["gateway", "generated_at", "model", "verdict", "probes", "ok",
           "success_lower", "median_ms", "ttft_ms", "stream_ok", "tools_ok",
           "fail", "low_evidence"]

CARD = """---
license: cc-by-4.0
language:
  - en
tags:
  - llm
  - model-routing
  - model-evaluation
  - availability
  - benchmarks
pretty_name: ModelLens gateway health
size_categories:
  - 1K<n<10K
configs:
  - config_name: models
    data_files: models.jsonl
    default: true
  - config_name: gateways
    data_files: gateways.jsonl
---

# ModelLens gateway health

Which models a gateway advertises, and which of them actually answer.

Model gateways list hundreds of models. A meaningful share of those entries are
dead: the id is in `/v1/models` but a chat completion to it returns 404, 402,
429 or nothing at all. Clients trust the catalog, so those requests are spent on
models that cannot answer. This dataset is the measurement behind
[ModelLens](https://github.com/Greatbeing/modellens), published so that routing
layers, model pickers and comparisons can be built on evidence rather than on
advertising.

## How it was measured

Each row is the result of **real chat completions** sent to the gateway — no
synthetic scoring, no vendor metadata.

- Every model the gateway advertised was probed once per pass; passes are
  interleaved (every model gets its first probe before any gets a second).
- Probes run **one at a time** (`workers=1`). Concurrency was measured to cause
  self-inflicted 429s: at four workers, models that were `reliable 5/5` in a
  sequential run looked flaky with ~11 s medians.
- A probe counts as a success only if the response is an actual completion. An
  HTTP 200 carrying `{"error": ...}`, empty `choices`, or a non-JSON body is a
  failure — gateways wrap upstream errors like this.
- `success_lower` is the **95% Wilson lower bound** on the success rate, not the
  raw rate. One lucky reply is worth ~21%; 20 of 20 is worth ~84%. Sort by this
  column, not by `ok / probes`, or a single lucky probe tops the table.

## What it cannot tell you

- **One vantage point.** Latency and reachability are measured from a single
  host. A gateway that is fast for us may be slow from your region, and vice
  versa.
- **A snapshot.** Catalogs and quotas change hourly. `generated_at` is the only
  as-of date; a row from last week is history, not a live verdict.
- **Probing costs the gateway.** Free tiers rate-limit, so a `429` may reflect
  the audit's own footprint rather than a model that never works.
- **No quality judgement.** This measures whether a model answers, how fast, and
  what it fails with. It says nothing about how good the answers are.

## Columns — `models.jsonl`

| column | meaning |
|---|---|
| `gateway` | gateway name as configured in ModelLens |
| `generated_at` | when the audit ran (ISO 8601, UTC) |
| `model` | model id as advertised by the gateway |
| `verdict` | `reliable` (answered every probe), `flaky` (some), `down` (none) |
| `probes` | probes sent to this model in this audit |
| `ok` | probes that returned a real completion |
| `success_lower` | 95% Wilson lower bound on the success rate, percent |
| `median_ms` | median time to a complete non-streaming reply |
| `ttft_ms` | median time to first token, from a separate streaming request |
| `stream_ok` | whether streaming produced real token chunks (`null` = untested) |
| `tools_ok` | whether function calling worked (`null` = untested) |
| `fail` | dominant failure reason for this model, or `null` |
| `low_evidence` | fewer than 5 probes — treat as a snapshot |

## Columns — `gateways.jsonl`

One row per audit: `gateway`, `generated_at`, `advertised`, `probed`, `passes`,
`alive`, `alive_pct`, `reliable`, `flaky`, `never`, `latency_p50_ms`,
`latency_p90_ms`, `ttft_p50_ms`.

## Reproducing it

```bash
pip install modellens-mcp
modellens --config config.json --data history.json --once audit \\
  --endpoint <name> --limit 100 --passes 2 --json > audit.json
```

`config.json` needs only `{"endpoints": [{"name": "...", "base_url": "https://<gateway>/v1", "api_key": "..."}]}`.
Numbers will differ — different network, different moment. That is the point:
rerun it from where you are.

## Licence

The measurements are released under CC BY 4.0: use them, cite them. The tool
that produced them is MIT licensed.
"""


def _load(audits_dir):
    out = []
    for path in sorted(glob.glob(os.path.join(audits_dir, "*.json"))):
        try:
            with open(path, encoding="utf-8") as fh:
                audit = json.load(fh)
        except (OSError, ValueError) as exc:
            print(f"make_dataset: skipping {path}: {exc}", file=sys.stderr)
            continue
        if isinstance(audit, dict) and "summary" in audit and audit.get("models"):
            out.append(audit)
    return out


def build(audits_dir: str, out_dir: str) -> dict:
    audits = _load(audits_dir)
    os.makedirs(out_dir, exist_ok=True)

    rows = []
    gateways = []
    for audit in audits:
        gateway = audit.get("gateway") or "unknown"
        generated_at = audit.get("generated_at")
        for m in audit["models"]:
            rows.append({
                "gateway": gateway, "generated_at": generated_at,
                "model": m.get("id"), "verdict": m.get("verdict"),
                "probes": m.get("probes"), "ok": m.get("ok"),
                "success_lower": m.get("success_lower"),
                "median_ms": m.get("median_ms"), "ttft_ms": m.get("ttft_ms"),
                "stream_ok": m.get("stream_ok"), "tools_ok": m.get("tools_ok"),
                "fail": m.get("fail"), "low_evidence": m.get("low_evidence"),
            })
        s = audit["summary"]
        gateways.append({
            "gateway": gateway, "generated_at": generated_at,
            "advertised": s.get("advertised"), "probed": s.get("probed"),
            "passes": s.get("passes"), "alive": s.get("alive"),
            "alive_pct": s.get("alive_pct"), "reliable": s.get("reliable"),
            "flaky": s.get("flaky"), "never": s.get("never"),
            "latency_p50_ms": (s.get("latency_ms") or {}).get("p50"),
            "latency_p90_ms": (s.get("latency_ms") or {}).get("p90"),
            "ttft_p50_ms": (s.get("ttft_ms") or {}).get("p50"),
        })

    with open(os.path.join(out_dir, "models.jsonl"), "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with open(os.path.join(out_dir, "gateways.jsonl"), "w", encoding="utf-8") as fh:
        for row in gateways:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with open(os.path.join(out_dir, "README.md"), "w", encoding="utf-8") as fh:
        fh.write(CARD)
    return {"audits": len(audits), "rows": len(rows), "gateways": len(gateways)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--audits", default="audits")
    ap.add_argument("--out", default=".huggingface-dataset")
    args = ap.parse_args()
    if not os.path.isdir(args.audits):
        print(f"make_dataset: no audits directory at {args.audits}", file=sys.stderr)
        return 1
    stats = build(args.audits, args.out)
    if not stats["rows"]:
        print("make_dataset: no audit rows to publish", file=sys.stderr)
        return 1
    print(json.dumps(stats), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
