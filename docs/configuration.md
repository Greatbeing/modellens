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
| `opendesign-go` | `https://amr-link.open-design.ai/v1` | `OPENDESIGN_API_KEY` |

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
details only: a preset never buys a score, a rank or wording.
