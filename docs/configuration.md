# Configure

```json
{
  "endpoints": [
    {"name": "magpie",  "base_url": "http://127.0.0.1:3425/v1", "api_key": ""},
    {"name": "openai",  "base_url": "https://api.openai.com/v1", "api_key": "sk-..."},
    {"name": "ollama",  "base_url": "http://127.0.0.1:11434/v1"}
  ]
}
```

`api_key` may be empty for a localhost gateway. `models` optionally filters the
advertised list; `enabled: false` disables an endpoint without deleting it.

### Optional endpoint presets

A preset only prefills `name`, `base_url` and the `api_key` environment variable —
nothing else. Presets get no scoring, ranking or routing preference of any kind:
every gateway is probed by the same rules and the numbers are published as
measured. Any OpenAI-compatible gateway works without a preset (plain entry).

| preset | base URL | API key env |
|---|---|---|
| `openrouter` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| `siliconflow` | `https://api.siliconflow.cn/v1` | `SILICONFLOW_API_KEY` |
| `deepinfra` | `https://api.deepinfra.com/v1/openai` | `DEEPINFRA_API_KEY` |
| `groq` | `https://api.groq.com/openai/v1` | `GROQ_API_KEY` |
| [`opendesign-go`](https://go.open-design.ai/?utm_source=affiliate&utm_medium=creator&utm_campaign=affiliate_evergreen&utm_content=aff_038&ref=d3f2ddeaef9e4c35979f48f0b744a653) | `https://amr-link.open-design.ai/v1` | `OPENDESIGN_API_KEY` |

> **Affiliate link.** Signing up for OpenDesign Go through the link above earns
> ModelLens a referral commission, at no extra cost to you. It buys nothing
> else: the preset is not a measurement input, and a gateway that pays earns no
> rank, no score adjustment and no softer write-up. See
> [How ModelLens makes money](#how-modellens-makes-money).

```json
{
  "endpoints": [
    {"preset": "openrouter"},
    {"preset": "opendesign-go", "enabled": false}
  ]
}
```

```bash
export OPENROUTER_API_KEY="sk-..."
modellens --config config.json --data history.json --once list_models
```

Entries override any preset field (`name`, `base_url`, `api_key`, `enabled`);
unknown presets without a `base_url` are skipped. Preset entries stay connection
details only. Affiliate links are welcome for any gateway that runs a referral
programme, as long as each one is labelled: a table where only one vendor is
monetised reads as an ad slot, not a list.
