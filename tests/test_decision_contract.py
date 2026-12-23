import io
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace

import modellens as ml
import modellens_proxy as proxy
from benchmarks.reproduce import catalog_stats


class DecisionContract(unittest.TestCase):
    now = ml._parse_ts('2026-12-22T12:00:00Z')

    def check_routes(self, rows, allowed):
        store = ml.Store('')
        store.add([dict(r, endpoint='gw', model='test') for r in rows])
        ctx = SimpleNamespace(store=store, endpoints=[SimpleNamespace(enabled=True, name='gw')])
        discovery = SimpleNamespace(models=lambda ep: [{'id': 'test'}])
        table = proxy.build_table(ctx, proxy.ProxyConfig({}), discovery, now=self.now)
        s = ml.score_model(rows, now=self.now)
        for profile in ('cheap', 'capable', 'fast'):
            self.assertEqual(bool(ml.recommend([dict(s, id='gw/test')], profile)['picks']), allowed)
            self.assertEqual(bool(table.ordered(profile)), allowed)
        self.assertEqual(bool(table.ordered('balanced')), allowed)
        return s

    def test_failure_does_not_refresh_success(self):
        rows = [dict(ok=False, status=404, probed_at='2026-12-22T11:59:00Z')]
        rows += [dict(ok=True, latency_ms=100, probed_at='2026-12-01T00:00:00Z')] * 40
        s = self.check_routes(rows, False)
        self.assertEqual(s['verdict'], 'stale')
        self.assertAlmostEqual(s['age_hours'], 1 / 60)
        self.assertEqual(s['last_success_at'], '2026-12-01T00:00:00Z')
        self.check_routes(rows + [dict(ok=True, latency_ms=100, probed_at='2026-12-22T12:00:00Z')], True)

    def test_exact_cutoff(self):
        self.check_routes([dict(ok=True, latency_ms=100, probed_at='2026-12-22T06:00:00Z')], True)

    def test_timeout_only_never_routes(self):
        self.check_routes([dict(ok=False, status=0, probed_at='2026-12-22T11:00:00Z')], False)

    def test_old_unreliable_retains_diagnosis(self):
        rows = [dict(ok=ok, status=200 if ok else 0, latency_ms=100,
                     probed_at='2026-12-21T00:00:00Z') for ok in (True, False)]
        self.assertEqual(self.check_routes(rows, False)['verdict'], 'unreliable')

    def test_malformed_chat(self):
        for choice in ('unexpected', {'message': 'unexpected'}, {'message': [1]}):
            self.assertFalse(ml._is_valid_chat_response({'choices': [choice]})[0])

    def test_partial_catalog(self):
        audit = dict(summary=dict(advertised=100), models=[
            dict(id='a', ok=1, verdict='reliable'), dict(id='b', ok=0, verdict='non_chat')])
        with redirect_stdout(io.StringIO()) as out:
            _, total, alive = catalog_stats(audit)
        self.assertEqual((total, alive), (1, 1))
        self.assertIn('advertised 100', out.getvalue())
        self.assertIn('never answered 0', out.getvalue())
