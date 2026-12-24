"""Offline verification of audit snapshots. No discovery, history or credentials."""
import argparse
from collections import Counter
import html
import json
import math
from pathlib import Path
import sys
import time

import modellens as ml


def load(path):
    doc = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if (not isinstance(doc, dict) or doc.get('schema') != ml.AUDIT_JSON_SCHEMA
            or not isinstance(doc.get('models'), list) or not doc['models']
            or not isinstance(doc.get('gateway'), str) or not doc['gateway']
            or ml._parse_ts(doc.get('generated_at')) is None or doc.get('error')):
        raise ValueError('expected a non-empty modellens/audit@1 snapshot with gateway and UTC time')
    ids = set()
    for model in doc['models']:
        if not isinstance(model, dict):
            raise ValueError('every model must be an object')
        key = model.get('id')
        if not isinstance(key, str) or not key or key in ids:
            raise ValueError('missing or duplicate model id')
        ids.add(key)
        probes, ok = model.get('probes'), model.get('ok')
        if (type(probes) is not int or type(ok) is not int
                or not 0 <= ok <= probes or probes < 1):
            raise ValueError('invalid probe counts')
    return doc


def evidence(model, name, stamp):
    # Old snapshots only tell us whether a check ever passed. Never infer
    # chronology, number of trials or stream completion from those booleans.
    checks = model.get('checks', {})
    if checks is None:
        checks = {}
    if not isinstance(checks, dict):
        raise ValueError('checks must be an object')
    if name in checks:
        item = checks[name]
        if not isinstance(item, dict):
            raise ValueError('inconsistent evidence for ' + name)
        n, k, last = item.get('tested'), item.get('passed'), item.get('last')
        if (type(n) is not int or type(k) is not int or not 0 <= k <= n <= model['probes']
                or (n and (type(last) is not bool or (last and not k) or (not last and k == n)))
                or (not n and last is not None)):
            raise ValueError('inconsistent evidence for ' + name)
        at = item.get('at')
        if at is not None and not isinstance(at, str):
            raise ValueError('invalid evidence timestamp for ' + name)
        return dict(tested=n, passed=k, last=last, at=at, basis='last')
    if name == 'chat':
        return dict(tested=model['probes'], passed=model['ok'], last=None,
                    at=stamp, basis='any')
    value = model.get(name + '_ok')
    if value is not None and type(value) is not bool:
        raise ValueError('expected boolean or null for ' + name)
    return dict(tested=None, passed=None, last=None, any=value, at=stamp, basis='any')


def inspect(doc, required, minimum=1, max_age=None, now=None):
    if isinstance(required, str):
        raise ValueError('required checks must be a sequence of check names')
    try:
        required = list(required)
    except TypeError:
        raise ValueError('required checks must be a sequence of check names') from None
    if any(not isinstance(name, str) for name in required):
        raise ValueError('required checks must be strings')
    required = list(dict.fromkeys(required))
    if set(required) - set(ml.CHECKS):
        raise ValueError('unknown required check')
    if type(minimum) is not int or minimum < 1:
        raise ValueError('minimum sample count must be a positive integer')
    if max_age is not None and (isinstance(max_age, bool)
                                or not isinstance(max_age, (int, float))
                                or not math.isfinite(max_age) or max_age < 0):
        raise ValueError('max age must be a finite non-negative number of hours')
    now = time.time() if now is None else now
    generated_ts = ml._parse_ts(doc['generated_at'])
    age_hours = (max(0.0, now - generated_ts) / 3600.0
                 if generated_ts is not None else None)
    rows = []
    for m in doc['models']:
        states, details = {}, {}
        excluded = m.get('verdict') == 'non_chat'
        blocked = m.get('verdict') == 'blocked'
        for name in ml.CHECKS:
            item = evidence(m, name, doc['generated_at'])
            details[name] = item
            value = item['last'] if item['basis'] == 'last' else item.get('any', bool(item['passed']))
            ts = ml._parse_ts(item['at'])
            if excluded or blocked or value is None or (value is True and ts is None) or (ts is not None and ts > now):
                # An undated or future-dated pass cannot prove current health;
                # legacy audits are dated by generated_at, new checks by probed_at.
                state = 'unknown'
            elif max_age is not None and (ts is None or not 0 <= now - ts <= max_age * 3600):
                state = 'stale'
            elif not value:
                state = 'fail'
            elif (item['tested'] or 1) < minimum:
                state = 'thin'
            else:
                state = 'pass'
            states[name] = state
        if excluded:
            reasons = ['non_chat']
        elif blocked:
            reasons = ['blocked']
        else:
            reasons = [f'{k}:{states[k]}' for k in required if states[k] != 'pass']
        rows.append(dict(id=m['id'], eligible=not reasons, reasons=reasons, states=states,
                         evidence=details, median_ms=m.get('median_ms'), probes=m['probes'],
                         ok=m['ok'], failure=m.get('fail') if not m['ok'] else None))
    rows.sort(key=lambda r: r['id'])
    summary = dict(sample=len(rows), eligible=sum(r['eligible'] for r in rows),
                   low_evidence=sum(r['probes'] < ml.MIN_EVIDENCE for r in rows),
                   answered=sum(r['ok'] > 0 for r in rows),
                   reasons=dict(Counter(x for r in rows for x in r['reasons'])),
                   failures=dict(Counter(r['failure'] for r in rows if r['failure'])))
    return dict(schema='modellens/verify@1', gateway=doc['gateway'], generated_at=doc['generated_at'],
                scope=doc.get('scope'), required=required, min_samples=minimum,
                max_age_hours=max_age,
                snapshot_age_hours=round(age_hours, 1) if age_hours is not None else None,
                snapshot_stale=bool(age_hours is not None and age_hours > ml.STALE_AFTER_HOURS),
                summary=summary, models=rows)


def compare(a, b):
    if a['gateway'] != b['gateway'] or a['generated_at'] > b['generated_at']:
        raise ValueError('expected same gateway and chronological snapshots')
    if (set(a['required']) != set(b['required'])
            or a['min_samples'] != b['min_samples']
            or a['max_age_hours'] != b['max_age_hours']):
        raise ValueError('snapshots were evaluated with different requirements')
    left, right = ({m['id']: m for m in doc['models']} for doc in (a, b))
    changes = []
    for mid in sorted(left.keys() & right.keys()):
        old, new = left[mid], right[mid]
        delta = {k: [old['states'][k], new['states'][k]] for k in ml.CHECKS
                 if old['states'][k] != new['states'][k]}
        if delta:
            event = ('lost' if old['eligible'] else 'gained') if old['eligible'] != new['eligible'] else 'changed'
            changes.append(dict(id=mid, event=event, checks=delta))
    slower, faster = [], []
    for mid in sorted(left.keys() & right.keys()):
        mo = left[mid].get('median_ms')
        mn = right[mid].get('median_ms')
        if mo and mn and mo > 0:
            if mn > mo * 1.5:
                slower.append(dict(id=mid, before_ms=mo, after_ms=mn))
            elif mn < mo * 0.7:
                faster.append(dict(id=mid, before_ms=mo, after_ms=mn))
    return dict(schema='modellens/diff@1', gateway=a['gateway'], before=a['generated_at'],
                after=b['generated_at'], required=a['required'], min_samples=a['min_samples'],
                max_age_hours=a['max_age_hours'], scope_changed=a['scope'] != b['scope'],
                before_age_hours=a.get('snapshot_age_hours'),
                after_age_hours=b.get('snapshot_age_hours'),
                before_stale=bool(a.get('snapshot_stale')),
                after_stale=bool(b.get('snapshot_stale')),
                only_before=sorted(left.keys() - right.keys()), only_after=sorted(right.keys() - left.keys()),
                changes=changes, lost=sum(r['event'] == 'lost' for r in changes),
                slower=slower, faster=faster)


def text(report, explain=False):
    if 'changes' in report:
        lines = [f"{report['gateway']} | {report['before']} -> {report['after']} | lost eligibility: {report['lost']}"]
        if report.get('before_stale') or report.get('after_stale'):
            lines.append(f"Warning: snapshot older than {ml.STALE_AFTER_HOURS}h; eligibility is historical, not current health.")
        gained = sum(1 for c in report['changes'] if c['event'] == 'gained')
        lost_stream = sum(1 for c in report['changes']
                          if c['checks'].get('stream', [None, None])[0] == 'pass'
                          and c['checks']['stream'][1] != 'pass')
        lines += [f"+ {len(report['only_after'])} models added",
                  f"- {len(report['only_before'])} models removed",
                  f"\u2193 {report['lost']} models lost eligibility",
                  f"\u2191 {gained} models recovered",
                  f"! {lost_stream} models lost streaming compatibility",
                  f"! {len(report.get('slower') or [])} models became significantly slower"]
        for key in ('only_before', 'only_after'):
            lines.append(f"{key} (sample only): {', '.join(report[key]) or '-'}")
        for change in report['changes']:
            fields = ', '.join(f'{k}: {x} -> {y}' for k, (x, y) in change['checks'].items())
            lines.append(f"{change['event']}  {change['id']}  {fields}")
        return '\n'.join(lines)
    s = report['summary']
    lines = [f"{report['gateway']} | snapshot {report['generated_at']} | require {', '.join(report['required'])}",
             f"{s['sample']} sampled | {s['answered']} answered at least once | {s['eligible']} eligible | {s['low_evidence']} low evidence",
             'Legacy checks use any success; new checks use last observed result. Unknown checks do not pass.']
    if report.get('snapshot_stale'):
        lines.append(f"Warning: snapshot is {report['snapshot_age_hours']}h old (>{ml.STALE_AFTER_HOURS}h); "
                     "eligibility is historical, not current health.")
    if explain:
        m = report['models'][0]
        lines.append(f"{m['id']}  {m['ok']}/{m['probes']}  " + (', '.join(m['reasons']) or 'eligible'))
        for k, e in m['evidence'].items():
            count = f"{e['passed']}/{e['tested']}" if e['tested'] is not None else 'counts unknown'
            lines.append(f"  {k:10} {m['states'][k]:8} {count}  {e['basis']}  {e['at'] or 'undated'}")
        if m['failure']:
            lines.append(str(m['failure']))
    else:
        for k, n in Counter(s['reasons']).most_common():
            lines.append(f'  {n:4}  {k}')
        for k, n in Counter(s['failures']).most_common(5):
            lines.append(f'  {n:4}  {k}')
        lines.append('Review unknown or stale checks before routing. Use explain FILE --model ID for evidence.')
    return '\n'.join(lines)


def page(report):
    def esc(x):
        return html.escape(str(x))
    parts = ['<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">',
             '<title>ModelLens | Audit evidence</title><style>body{font:16px/1.5 system-ui;color:#172c35;margin:4vw;background:#f7f8f4}h1{letter-spacing:-.04em}pre{white-space:pre-wrap}section{overflow:auto}table{background:white;border-collapse:collapse;width:100%}th,td{padding:.65em;text-align:left;border-bottom:1px solid #ddd}th{background:#142e36;color:white;position:sticky;top:0}td{color:#536570}.pass{color:#006641;background:#e1f7ef}.fail{color:#ac271a;background:#ffebe8}.thin,.stale{color:#875202;background:#fff3d9}.unknown{color:#536570}</style>',
             '<h1>ModelLens / Audit evidence</h1><pre>' + esc(text(report)) + '</pre>',
             '<section><table><thead><tr><th>Model<th>Chat replies<th>Decision' + ''.join('<th>' + k for k in ml.CHECKS) + '</thead><tbody>']
    for r in report['models']:
        parts.append(f"<tr><td>{esc(r['id'])}<td>{r['ok']}/{r['probes']}<td>{esc(', '.join(r['reasons']) or 'eligible')}")
        parts.extend(f'<td class="{state}">{state}' for state in r['states'].values())
    return ''.join(parts) + '</tbody></table></section></html>'


def offline_main(argv):
    parser = argparse.ArgumentParser(prog='modellens ' + argv[0], description=__doc__)
    cmd = argv[0]
    if cmd != 'demo':
        parser.add_argument('audit')
    if cmd == 'diff':
        parser.add_argument('after')
    if cmd == 'explain':
        parser.add_argument('--model', required=True)
    parser.add_argument('--require', default='stream' if cmd == 'demo' else '', help=', '.join(ml.CHECKS))
    parser.add_argument('--min-samples', type=int, default=1)
    parser.add_argument('--max-age-hours', type=float)
    parser.add_argument('--json', action='store_true')
    if cmd in ('demo', 'verify'):
        parser.add_argument('--html', metavar='NEW_FILE')
    parser.add_argument('--fail-on', choices=['loss', 'change'] if cmd == 'diff' else ['empty', 'excluded'])
    args = parser.parse_args(argv[1:])
    required = list(dict.fromkeys(['chat'] + [s.strip().lower() for s in args.require.split(',')
                                             if s.strip()]))
    if set(required) - set(ml.CHECKS) or args.min_samples < 1 or (args.max_age_hours is not None and
            (not math.isfinite(args.max_age_hours) or args.max_age_hours < 0)):
        parser.error('invalid requirements, minimum sample count or age')
    now = time.time()
    def read(path):
        return inspect(load(path), required, args.min_samples, args.max_age_hours, now)
    try:
        report = read(Path(__file__).with_name('demo.json') if cmd == 'demo' else args.audit)
        if cmd == 'explain':
            selected = [m for m in report['models'] if m['id'] == args.model]
            if not selected:
                raise ValueError('model absent from this sample')
            report['models'] = selected
            report['schema'] = 'modellens/explain@1'
        eligible = sum(m['eligible'] for m in report['models'])
        fail = ((args.fail_on == 'empty' and not eligible) or
                (args.fail_on == 'excluded' and eligible < len(report['models'])))
        if cmd == 'diff':
            report = compare(report, read(args.after))
            fail = (args.fail_on == 'loss' and report['lost']) or (args.fail_on == 'change' and
                    any(report[k] for k in ('only_before', 'only_after', 'changes', 'scope_changed')))
        if getattr(args, 'html', None):
            with open(args.html, 'x', encoding='utf-8') as f:
                f.write(page(report))
        print(json.dumps(report, indent=2) if args.json else text(report, cmd == 'explain'))
        return 1 if fail else 0
    except (ValueError, OSError, TypeError, AttributeError, KeyError) as exc:
        print('modellens: ' + str(exc), file=sys.stderr)
        return 2
