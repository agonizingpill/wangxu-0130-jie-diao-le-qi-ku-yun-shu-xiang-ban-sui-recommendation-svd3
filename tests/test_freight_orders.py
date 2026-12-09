"""装车单与凭单提货：晚到报损后的换箱、停装与原单可追溯。"""
from domain import cases, preferences, recommendations, tour_freight
from runtime.errors import BusinessError
from tests.support import BusinessCase


def _add_second_case(conn):
    """为 horn-7 再登记一只木箱，形成两只同乐器的核准箱（泡棉箱轻 6 公斤）。"""
    cases.apply(conn, {
        'ref': 'case-7-wood', 'instrument_key': 'horn-7', 'shell': 'wood',
        'capacity': 32, 'instruments': 'horn-7',
    }, 'operator')
    preferences.apply(conn, {
        'ref': 'pref-7-wood', 'case_key': 'case-7-wood', 'performer': '岑号',
        'ease': 8, 'cases': 'case-7-wood',
    }, 'operator')
    recommendations.apply(conn, {
        'ref': 'rec-7-wood', 'preference_key': 'pref-7-wood', 'case_key': 'case-7-wood',
        'approved': True, 'preferences': 'pref-7-wood', 'cases': 'case-7-wood',
    }, 'operator')


class FreightOrderTests(BusinessCase):
    kind = 'recommendations'

    def _dispatch(self):
        return tour_freight.dispatch_case_order(self.conn, {
            'order': 'order-1', 'tour': 'tour-winter', 'performer': '岑号',
            'instrument': 'horn-7', 'vehicle_limit_kg': 40,
        }, 'operator')

    def test_dispatch_picks_one_case_and_keeps_original_ref(self):
        _add_second_case(self.conn)
        order = self._dispatch()
        # 泡棉箱（mass 20）比木箱（mass 26）轻 6 公斤，装车单为乐器定一只泡棉箱。
        self.assertEqual(order['status'], 'ready')
        self.assertEqual(order['original_case'], 'case-7')
        self.assertEqual(order['assigned_case'], 'case-7')
        self.assertFalse(order['reassigned'])
        self.assertEqual(order['mass_kg'], 20)

    def test_dispatch_retry_does_not_replan_or_duplicate(self):
        _add_second_case(self.conn)
        first = self._dispatch()
        second = self._dispatch()
        self.assertEqual(first, second)
        count = self.conn.execute(
            "SELECT count(*) c FROM freight_orders WHERE order_ref='order-1'"
        ).fetchone()['c']
        self.assertEqual(count, 1)

    def test_late_damage_on_original_swaps_to_good_case_once(self):
        _add_second_case(self.conn)
        order = self._dispatch()
        self.assertEqual(order['original_case'], 'case-7')
        # 签单后，晚到的报损记录点名最初签的那只箱。
        tour_freight.mark_damage(self.conn, {
            'case': 'case-7', 'incident': 'damage-late-1', 'reason': 'foam seam pulled',
        }, 'operator')
        picked = tour_freight.pickup_case_order(self.conn, {'order': 'order-1'}, 'operator')
        self.assertEqual(picked['status'], 'swapped')
        self.assertTrue(picked['reassigned'])
        # 换上同乐器另一只完好的木箱；最初签的箱号仍查得到。
        self.assertEqual(picked['assigned_case'], 'case-7-wood')
        self.assertEqual(picked['original_case'], 'case-7')
        # 提货重试不重复换箱：返回同一张单、同一只替换箱。
        again = tour_freight.pickup_case_order(self.conn, {'order': 'order-1'}, 'operator')
        self.assertEqual(again, picked)

    def test_pickup_without_damage_keeps_original_case(self):
        _add_second_case(self.conn)
        self._dispatch()
        picked = tour_freight.pickup_case_order(self.conn, {'order': 'order-1'}, 'operator')
        self.assertEqual(picked['status'], 'ready')
        self.assertEqual(picked['assigned_case'], 'case-7')
        self.assertFalse(picked['reassigned'])

    def test_stop_loading_when_both_cases_damaged(self):
        _add_second_case(self.conn)
        self._dispatch()
        for damaged, incident in (('case-7', 'dmg-1'), ('case-7-wood', 'dmg-2')):
            tour_freight.mark_damage(self.conn, {
                'case': damaged, 'incident': incident, 'reason': 'shell cracked',
            }, 'operator')
        picked = tour_freight.pickup_case_order(self.conn, {'order': 'order-1'}, 'operator')
        self.assertEqual(picked['status'], 'stopped')
        self.assertEqual(picked['reason'], 'no_replacement_case')
        # 原单号与最初签的箱号仍然保留可查。
        self.assertEqual(picked['original_case'], 'case-7')

    def test_inspect_returns_original_signed_case_after_swap(self):
        _add_second_case(self.conn)
        self._dispatch()
        tour_freight.mark_damage(self.conn, {
            'case': 'case-7', 'incident': 'dmg-x', 'reason': 'wet foam',
        }, 'operator')
        tour_freight.pickup_case_order(self.conn, {'order': 'order-1'}, 'operator')
        inspected = tour_freight.inspect_case_order(self.conn, {'order': 'order-1'}, 'viewer')
        self.assertEqual(inspected['original_case'], 'case-7')
        self.assertEqual(inspected['assigned_case'], 'case-7-wood')

    def test_unknown_order_is_a_not_found_business_error(self):
        with self.assertRaises(BusinessError) as failure:
            tour_freight.pickup_case_order(self.conn, {'order': 'missing'}, 'operator')
        self.assertEqual(failure.exception.status, 404)

    def test_dispatch_without_any_approved_case_is_rejected(self):
        # 默认夹具只有一只箱；报损后没有可装的完好箱。
        tour_freight.mark_damage(self.conn, {
            'case': 'case-7', 'incident': 'dmg-block', 'reason': 'broken',
        }, 'operator')
        with self.assertRaises(BusinessError) as failure:
            tour_freight.dispatch_case_order(self.conn, {
                'order': 'order-blocked', 'tour': 'tour-winter', 'performer': '岑号',
                'instrument': 'horn-7', 'vehicle_limit_kg': 40,
            }, 'operator')
        self.assertEqual(failure.exception.code, 'no_case_available')
