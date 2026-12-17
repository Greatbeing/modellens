# Contributing to ModelLens

Thanks for wanting to help. ModelLens measures what gateways claim about their
models, so the project values **evidence over features**: a change that makes a
number more honest is worth more than one that adds a dashboard.

## Run the tests

```bash
python -m unittest discover -s tests
```

Python 3.9+. The core is standard-library only; optional integration tests skip
themselves when their application libraries (httpx/pydantic) are absent. CI runs
3.9–3.13 plus a Docker smoke test of the proxy.

## What is in scope

- **Model-level health**: probing, failure classification, scoring, monitor
  cadence, catalogue change detection, passive use of real traffic.
- **Cost**: anything that spends fewer tokens/quota for the same evidence.
- **Integrations** that put the measured state in front of users: Open WebUI,
  LiteLLM, New API, JSON API, MCP.
- **Honest docs**: measured numbers only; say what a number cannot tell you.

Out of scope: ranking model *quality*, paid placement, hosted services.

## Adding an integration

Put it in `integrations/<app>/` with its own README and tests under `tests/`.
Keep it optional: the core package must stay zero-dependency. The integration
may use the host application's own libraries.

## Adding a gateway transport

The default is OpenAI-compatible `GET /v1/models` + `POST /v1/chat/completions`.
If a gateway needs different discovery or probing, add it behind a clearly
documented option; do not change the default behaviour for existing users.

## Pull requests

- One topic per PR; describe what you measured.
- Add a test that fails before your change and passes after it.
- Update CHANGELOG.md under `## Unreleased` for user-visible changes.
- Run `python -m unittest discover -s tests` and make sure it passes.
- Never include real API keys, tokens or private gateway URLs in a test, a log
  or a config you commit.

## Releases vs. documentation-only changes

- A release (GitHub release + PyPI publish) is for a change to what users
  install: code, runtime behaviour, packaging or CLI. README, `docs/`, `site/`
  and benchmark wording changes go straight to `main` — they do not need a
  version bump or a release. The site has its own deploy workflow.
- When a release is needed, bump the version in `modellens.py`,
  `pyproject.toml`, `server.json` and the PyPI badge in both README files, and
  move `## Unreleased` in `CHANGELOG.md` to the new version.
  `tests/test_version_consistency.py` fails if any copy disagrees.
- **README badges are ours, not shields.io.** `make_badge.py` renders every
  badge as SVG and `pages.yml` publishes them under
  `https://greatbeing.github.io/modellens/badges/`, rebuilt on every push and
  every six hours. Do not add an `img.shields.io` badge: that host is blocked or
  slow on some networks (the badge silently disappears) and it caches each
  badge for hours, so its numbers lag with no way to refresh them. To add a
  badge, add it to `make_badge.py` and reference
  `badges/<name>.svg`; `tests/test_version_consistency.py` rejects any shields
  reference in the READMEs.

## Reporting a bug

Open an issue with the gateway type, the model id (or a redacted one), what you
ran, and what you expected. For security problems do not open a public issue —
see [SECURITY.md](SECURITY.md).
