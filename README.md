# ModelLens website

The landing page published at <https://greatbeing.github.io/modellens/> lives
here as a static site: no build step, no JS framework, no external runtime
dependencies.

| File | What it is |
|---|---|
| `index.html` | the landing page: hero, evidence, capabilities, loop, live audit, quickstart, integrations |
| `assets/style.css` | the visual system, responsive rules and self-hosted font faces |
| `assets/app.js` | progressive enhancement: live panel (reads `api/`), mobile nav, copy buttons, scroll reveal |
| `assets/fonts/` | Inter, Space Grotesk and JetBrains Mono (variable, latin subsets; SIL OFL in `LICENSE.txt`) |
| `assets/favicon.svg` | the lens mark |
| `assets/og.png` | 1200×630 social preview (source: `assets/og-source.html`) |

## Preview locally

```bash
rm -rf .site-preview
mkdir -p .site-preview
cp -r site/. .site-preview/
python make_api.py --audits audits --out .site-preview
python -m http.server 8000 --directory .site-preview
# open http://127.0.0.1:8000/
```

`api/` is generated, not committed under `site/`: the deploy workflow builds it
from `audits/*.json` and copies it next to this page.

## Deploy

`.github/workflows/pages.yml` runs on every push to `main` that touches
`site/**`, `audits/**` or `make_api.py`: it builds `api/`, verifies the payloads,
replaces the tree on the `gh-pages` branch and pushes. `deploy_status.sh` is a
thin manual trigger that dispatches that workflow.

## How the live panel behaves

- With JS, it fetches `api/gateways.json`, takes the newest gateway and fetches
  its audit JSON, then updates every metric, the failure bars and the fastest
  reliable table.
- The HTML ships with the same snapshot baked in, so the page reads correctly
  with JavaScript disabled or if the fetch fails.
- It only reads static JSON – there is no server-side rendering or API key.

## Regenerating the social preview

```bash
chrome --headless=new --disable-gpu --hide-scrollbars \
  --window-size=1200,630 --force-device-scale-factor=1 \
  --screenshot=site/assets/og.png "file:///…/site/assets/og-source.html"
```

The SVG lens mark is inline in the HTML and in `favicon.svg`; edit both if the
mark changes.
