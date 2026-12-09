"""回归：同内容续签不应使下游核准推荐失效，以及装箱查询的性能口径。"""
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from domain import preferences, recommendations, tour_freight
from tests.support import BusinessCase


class ResignToleranceTests(BusinessCase):
    kind = 'recommendations'

    def _plan(self):
        return tour_freight.packing_plan(self.conn, {
            'tour': 'tour-winter', 'performer': '岑号', 'vehicle_limit_kg': 40,
            'days_on_road': 8, 'preference_age_days': 30,
        }, 'viewer')

    def test_same_payload_resign_keeps_recommendation_live_and_case_packable(self):
        # 圆号手照旧签了搬运评分：同一条偏好以相同内容续签为新版本。
        preferences.apply(self.conn, {
            'ref': 'pref-7', 'expected_revision': 1, 'case_key': 'case-7',
            'performer': '岑号', 'ease': 8, 'cases': 'case-7',
        }, 'operator')
        # 续签前能装，续签后照样查得到这只箱，不会变成 requires_review。
        self.assertIsNotNone(recommendations.read_live(self.conn, 'rec-7'))
        plan = self._plan()
        self.assertEqual(plan['status'], 'packed')
        self.assertEqual([item['case'] for item in plan['cases']], ['case-7'])

    def test_repeated_resign_five_times_still_packs_same_case(self):
        # 照原分续签五次：每一次都是相同业务内容的新版本。
        for revision in range(1, 6):
            preferences.apply(self.conn, {
                'ref': 'pref-7', 'expected_revision': revision, 'case_key': 'case-7',
                'performer': '岑号', 'ease': 8, 'cases': 'case-7',
            }, 'operator')
        plan = self._plan()
        self.assertEqual(plan['status'], 'packed')
        self.assertEqual(plan['cases'][0]['case'], 'case-7')

    def test_real_content_change_still_hides_recommendation(self):
        # 续签若改变了业务内容（ease 变化），下游推荐仍应失效，不能被容忍逻辑误放行。
        preferences.apply(self.conn, {
            'ref': 'pref-7', 'expected_revision': 1, 'case_key': 'case-7',
            'performer': '岑号', 'ease': 3, 'cases': 'case-7',
        }, 'operator')
        self.assertIsNone(recommendations.read_live(self.conn, 'rec-7'))
        self.assertEqual(self._plan()['status'], 'requires_review')

    def test_full_chain_same_payload_resign_keeps_case_packable(self):
        # 整条 tour→instrument→case→preference 链都以相同内容续签一轮，
        # 外键指针随父版本移动不应被误判为业务内容变化，推荐依旧可装箱。
        from domain import tours as tours_module
        from domain import instruments as instruments_module
        from domain import cases as cases_module
        tours_module.apply(self.conn, {
            'ref': 'tour-winter', 'expected_revision': 1, 'city': '海州', 'days': 14,
        }, 'operator')
        instruments_module.apply(self.conn, {
            'ref': 'horn-7', 'expected_revision': 1, 'tour_key': 'tour-winter',
            'family': 'horn', 'weight': 18, 'tours': 'tour-winter',
        }, 'operator')
        cases_module.apply(self.conn, {
            'ref': 'case-7', 'expected_revision': 1, 'instrument_key': 'horn-7',
            'shell': 'foam', 'capacity': 32, 'instruments': 'horn-7',
        }, 'operator')
        preferences.apply(self.conn, {
            'ref': 'pref-7', 'expected_revision': 1, 'case_key': 'case-7',
            'performer': '岑号', 'ease': 8, 'cases': 'case-7',
        }, 'operator')
        self.assertIsNotNone(recommendations.read_live(self.conn, 'rec-7'))
        plan = self._plan()
        self.assertEqual(plan['status'], 'packed')
        self.assertEqual(plan['cases'][0]['case'], 'case-7')


class PackingPerformanceTests(BusinessCase):
    kind = 'recommendations'

    def _build_catalog(self, instruments=32):
        # 32 件乐器 × 2 只核准箱 = 64 条核准推荐，对应谜面的库容量级。
        from domain import tours as tours_module
        from domain import instruments as instruments_module
        from domain import cases as cases_module
        from domain import preferences as preferences_module
        tours_module.apply(self.conn, {'ref': 'tour-big', 'city': '海州', 'days': 30}, 'operator')
        for index in range(instruments):
            instrument = f'big-horn-{index}'
            instruments_module.apply(self.conn, {
                'ref': instrument, 'tour_key': 'tour-big', 'family': 'horn',
                'weight': 10, 'tours': 'tour-big',
            }, 'operator')
            for shell in ('foam', 'wood'):
                case_ref = f'big-case-{index}-{shell}'
                cases_module.apply(self.conn, {
                    'ref': case_ref, 'instrument_key': instrument, 'shell': shell,
                    'capacity': 30, 'instruments': instrument,
                }, 'operator')
                pref_ref = f'big-pref-{index}-{shell}'
                preferences_module.apply(self.conn, {
                    'ref': pref_ref, 'case_key': case_ref, 'performer': '岑号',
                    'ease': 8, 'cases': case_ref,
                }, 'operator')
                recommendations.apply(self.conn, {
                    'ref': f'big-rec-{index}-{shell}', 'preference_key': pref_ref,
                    'case_key': case_ref, 'approved': True,
                    'preferences': pref_ref, 'cases': case_ref,
                }, 'operator')

    def test_at_least_38_of_40_lookups_report_a_case_under_4ms(self):
        self._build_catalog()
        approved = self.conn.execute(
            "SELECT count(*) c FROM recommendations_current WHERE approved=1 AND ref LIKE 'big-rec-%'"
        ).fetchone()['c']
        self.assertEqual(approved, 64)
        body = {
            'tour': 'tour-big', 'performer': '岑号', 'vehicle_limit_kg': 2000,
            'days_on_road': 8, 'preference_age_days': 30,
        }
        for _ in range(10):  # 预热，避免首次连接/计划抖动计入。
            tour_freight.packing_plan(self.conn, body, 'viewer')
        latencies = []
        for _ in range(40):
            start = time.perf_counter_ns()
            result = tour_freight.packing_plan(self.conn, body, 'viewer')
            latencies.append((time.perf_counter_ns() - start) / 1_000_000)
            self.assertEqual(result['status'], 'packed')
        within = sum(latency < 4.0 for latency in latencies)
        self.assertGreaterEqual(within, 38)
