# Integrations

ModelLens is most useful where a model list is trusted and shown to a person —
or used to route a request.

| Integration | What it does | Where |
|---|---|---|
| **Magpie** | The gateway ModelLens was measured on. The monitor consumes Magpie's `usage.jsonl` as zero-token liveness evidence; the community plugin `@magpie-community/tools-modellens` gives agents `modellens_probe` (opt-in live check) and, in v0.2.0 review, `modellens_status` (cached status, zero tokens). | [`integrations/magpie/`](../integrations/magpie/) · [community package](https://github.com/magpie-community/plugins/tree/main/packages/modellens) |
| **Open WebUI Pipe** | Fronts a gateway in Open WebUI and lists only models an audit measured alive. Fails open: an unreachable audit shows everything rather than emptying the picker. | [`integrations/openwebui/`](../integrations/openwebui/) |
| **LiteLLM** | Generates a `model_list` containing only models that answered. LiteLLM health-checks what you configured; this decides what to configure. | [`integrations/litellm/`](../integrations/litellm/) |
| **New API** | Model-level audit over every channel × model via New API's own channel-test endpoint, plus `--apply-prune` to remove the dead ids from channel lists (backup + `--restore`). | [`integrations/newapi/`](../integrations/newapi/) |
| **JSON API** | `api/gateways.json` and `api/<gateway>.json` — anything that routes models can read them. | [greatbeing.github.io/modellens/api/gateways.json](https://greatbeing.github.io/modellens/api/gateways.json) |
| **Badge** | A measured health badge for any gateway README, served from our own Pages so it loads where shields.io is blocked. | [badges/models-alive.svg](https://greatbeing.github.io/modellens/badges/models-alive.svg) |
| **MCP** | `list_models`, `probe`, `ranking`, `recommend`, `report`, `audit` over stdio; `audit`/`report` can return JSON. | README → Run as an MCP server |

## Reading status.json

The monitor's `status.json` is meant to be consumed by anything:

```python
import json
s = json.load(open("status.json"))
alive = [m["id"] for m in s["models"] if m["state"] == "alive"]
```

- `state`: `alive` / `down` / `unknown`
- `evidence`: `probe` or `usage` (real traffic, zero tokens)
- `fail`: human-readable failure class; `fail_status`: HTTP-ish code
- `next_due_at`: when the monitor will re-check it

## Publishing your own audit

`make_report.py`, `make_api.py` and `make_dataset.py` in the repository turn an
audit into a markdown report, a JSON API / badge and a HuggingFace dataset
input. `deploy_status.sh` pushes a report to the `gh-pages` branch. See the
top-level README for the workflow.
