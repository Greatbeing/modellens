"""Derive a compact, whitelisted, offline example from the published audit."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def render():
    doc = json.loads((ROOT / 'audits/magpie-2026-12.json').read_text(encoding='utf-8'))
    result = {k: doc[k] for k in ('schema', 'gateway', 'generated_at', 'summary')}
    fields = ('id', 'probes', 'ok', 'verdict', 'stream_ok', 'tools_ok', 'median_ms', 'fail')
    result['models'] = [{k: m.get(k) for k in fields} for m in doc['models']]
    return json.dumps(result, sort_keys=True, indent=1) + '\n'


if __name__ == '__main__':
    import sys
    sys.stdout.write(render())
