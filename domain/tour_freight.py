"""Bundle approved touring instrument cases under a vehicle mass limit."""
from dataclasses import dataclass
from math import exp

from domain import cases, tours
from domain.contract import require_int, require_text, equivalent_revision
from runtime.errors import BusinessError

SHELL = {'foam': 2, 'wood': 8}

# Each upstream link a live chain must keep: (table, ref column on the row,
# pinned revision column, current revision column, business columns to compare).
# Foreign-key pointer columns (e.g. tours_revision) are intentionally excluded: they
# move when the parent is itself re-signed, while parent liveness is checked separately.
_TOLERANCE = (
    ('tours_revisions', 'tours_ref', 'tours_revision_pin', 'tours_revision_now',
     ('city', 'days', 'rank', 'score')),
    ('instruments_revisions', 'instruments_ref', 'instruments_revision_pin', 'instruments_revision_now',
     ('tour_key', 'family', 'weight', 'rank', 'score')),
    ('cases_revisions', 'rec_cases_ref', 'rec_cases_revision_pin', 'cases_revision_now',
     ('instrument_key', 'shell', 'capacity', 'rank', 'score')),
    ('cases_revisions', 'preference_cases_ref', 'preference_cases_revision_pin', 'cases_revision_now',
     ('instrument_key', 'shell', 'capacity', 'rank', 'score')),
    ('preferences_revisions', 'preferences_ref', 'preferences_revision_pin', 'preferences_revision_now',
     ('case_key', 'performer', 'ease', 'rank', 'score')),
)


@dataclass(frozen=True)
class Load:
    case: str
    instrument: str
    mass: int
    weight: float
    versions: tuple


def _liveness_holds(conn, row):
    """Mirror the pinned-revision liveness checks without issuing per-row queries."""
    for table, ref_column, pin_column, current_column, columns in _TOLERANCE:
        pinned = row[pin_column]
        current = row[current_column]
        if pinned == current:
            continue
        if not equivalent_revision(conn, table, row[ref_column], pinned, current, columns):
            return False
    return True


def choices(conn, tour, performer, recency):
    # One set-based read across the five revision chains; the old implementation issued
    # a read_live round-trip (and its own parent lookups) for every recommendation row.
    rows = conn.execute(
        """
        SELECT i.ref AS instrument_ref, i.weight AS instrument_weight,
               c.ref AS cases_ref, c.shell AS shell, c.capacity AS capacity,
               p.ref AS preferences_ref, p.performer AS performer, p.ease AS ease,
               t.ref AS tours_ref,
               t.revision AS tours_revision_now, i.tours_revision AS tours_revision_pin,
               i.revision AS instruments_revision_now, c.instruments_revision AS instruments_revision_pin,
               c.revision AS cases_revision_now,
               rec.cases_ref AS rec_cases_ref, rec.cases_revision AS rec_cases_revision_pin,
               p.cases_ref AS preference_cases_ref, p.cases_revision AS preference_cases_revision_pin,
               rec.preferences_ref AS preferences_ref, rec.preferences_revision AS preferences_revision_pin,
               p.revision AS preferences_revision_now,
               i.revision AS instrument_revision, p.revision AS preference_revision
        FROM recommendations_current AS rec
        JOIN preferences_current AS p ON p.ref = rec.preferences_ref AND p.withdrawn = 0
        JOIN cases_current AS c ON c.ref = rec.cases_ref AND c.withdrawn = 0
        JOIN instruments_current AS i ON i.ref = c.instruments_ref AND i.withdrawn = 0
        JOIN tours_current AS t ON t.ref = i.tours_ref AND t.withdrawn = 0
        WHERE rec.approved = 1 AND rec.withdrawn = 0
          AND t.ref = ? AND p.performer = ? AND p.cases_ref = c.ref
          AND c.capacity >= i.weight AND c.shell IN ('foam', 'wood')
          AND rec.cases_ref NOT IN (SELECT case_ref FROM transit_incidents WHERE cleared = 0)
        ORDER BY rec.ref
        """,
        (tour, performer),
    ).fetchall()
    candidates = {}
    for row in rows:
        if not _liveness_holds(conn, row):
            continue
        mass = row['instrument_weight'] + SHELL[row['shell']]
        weight = 1 + row['ease'] / 10.0 * exp(-recency / 90.0)
        available = Load(
            row['cases_ref'], row['instrument_ref'], mass, weight,
            (row['tours_revision_now'], row['instrument_revision'], row['preference_revision']),
        )
        candidates.setdefault(row['instrument_ref'], []).append(available)
    return candidates


def fit(candidates, capacity):
    # Layered 0/1 knapsack, O(instruments * capacity) time.
    #
    # The original implementation kept the full chosen Load tuple in every state and
    # concatenated it on each transition (chosen + (item,)), which is O(n) work per
    # transition and O(n^2 * capacity) overall. Here each (layer, mass) state stores
    # only a parent pointer (parent-layer mass plus the item picked in *this* layer,
    # None when the instrument is skipped). A per-layer memo maps every surviving
    # mass to its case path, so the equal-value lexicographic tie-break is a C-level
    # tuple comparison with no backtracking; only the final winning Load list is
    # rebuilt. Slot semantics stay identical to the original.
    identities = sorted(candidates)
    if not identities:
        return ()
    # layer: mass -> (value, parent_mass, item_or_None); mass 0 is the empty start.
    layer = {0: (0.0, None, None)}
    history = []
    path_layers = [{0: ()}]
    for identity in identities:
        layer_index = len(history)
        parent_paths = path_layers[layer_index]
        preserved = {
            mass: (value, mass, None) for mass, (value, _, _) in layer.items()
        }  # carry-forward: skipping this instrument points at the same parent mass
        current_paths = {mass: parent_paths[mass] for mass in preserved}
        for existing_mass, (prior_value, _, _) in layer.items():
            base_path = parent_paths[existing_mass]
            for item in candidates[identity]:
                new_mass = existing_mass + item.mass
                if new_mass > capacity:
                    continue
                new_value = prior_value + item.weight
                challenger_path = base_path + (item.case,)
                previous = preserved.get(new_mass)
                if previous is None or new_value > previous[0]:
                    preserved[new_mass] = (new_value, existing_mass, item)
                    current_paths[new_mass] = challenger_path
                elif new_value == previous[0] and challenger_path < current_paths[new_mass]:
                    preserved[new_mass] = (new_value, existing_mass, item)
                    current_paths[new_mass] = challenger_path
        layer = preserved
        history.append(layer)
        path_layers.append(current_paths)
    last = len(history) - 1
    final_paths = path_layers[last + 1]
    best_mass = min(layer, key=lambda mass: (-layer[mass][0], mass, final_paths[mass]))
    return _rebuild(history, last, best_mass)


def _rebuild(history, layer_index, mass):
    """Loads of the winning state at (layer, mass), following parent pointers."""
    packed = []
    cursor = mass
    for index in range(layer_index, -1, -1):
        _, parent, item = history[index][cursor]
        if item is not None:
            packed.append(item)
        if parent is not None:
            cursor = parent
    packed.reverse()
    return tuple(packed)


def packing_plan(conn, body, role):
    tour_key = require_text(body, 'tour', limit=80)
    performer = require_text(body, 'performer', limit=80)
    capacity = require_int(body, 'vehicle_limit_kg', 1, 2000)
    recent = require_int(body, 'preference_age_days', 0, 3650, default=0)
    horizon = require_int(body, 'days_on_road', 1, 100, default=1)
    tour = tours.read_live(conn, tour_key)
    if tour is None:
        return {'status': 'unavailable', 'reason': 'tour_inactive', 'cases': []}
    if horizon > tour['days']:
        return {'status': 'requires_review', 'reason': 'beyond_tour_window', 'cases': []}
    candidates = choices(conn, tour_key, performer, recent)
    packed = fit(candidates, capacity)
    return {'status': 'packed' if packed else 'requires_review', 'unpacked': sorted(set(candidates) - {p.instrument for p in packed}),
            'tour_revision': tour['revision'], 'total_mass_kg': sum(p.mass for p in packed),
            'cases': [{'case': p.case, 'instrument': p.instrument, 'mass_kg': p.mass,
                       'preference_strength': round(p.weight, 4), 'revisions': list(p.versions)} for p in packed]}


def mark_damage(conn, body, role):
    key = require_text(body, 'case', limit=80)
    notice = require_text(body, 'incident', limit=80)
    reason = require_text(body, 'reason', limit=200)
    condition = cases.read_live(conn, key)
    if condition is None:
        raise BusinessError('Case is not currently dispatchable', code='stale_reference')
    older = conn.execute('SELECT case_ref,reason FROM transit_incidents WHERE incident=?', (notice,)).fetchone()
    if older is not None and tuple(older) != (key, reason):
        raise BusinessError('Damage incident belongs to a different report', code='incident_conflict')
    conn.execute('INSERT OR IGNORE INTO transit_incidents (incident,case_ref,reason) VALUES(?,?,?)', (notice, key, reason))
    return {'case': key, 'incident': notice, 'status': 'blocked_for_transport'}


def _order_row(conn, order_ref):
    return conn.execute('SELECT * FROM freight_orders WHERE order_ref=?', (order_ref,)).fetchone()


def _blocked_cases(conn):
    return {row['case_ref'] for row in conn.execute(
        'SELECT case_ref FROM transit_incidents WHERE cleared=0')}


def dispatch_case_order(conn, body, role):
    """签装车单：把装箱计划里为一件乐器定的箱签收为可提货凭证。"""
    order_ref = require_text(body, 'order', limit=80)
    tour_key = require_text(body, 'tour', limit=80)
    performer = require_text(body, 'performer', limit=80)
    instrument = require_text(body, 'instrument', limit=80)
    capacity = require_int(body, 'vehicle_limit_kg', 1, 2000)
    recent = require_int(body, 'preference_age_days', 0, 3650, default=0)
    existing = _order_row(conn, order_ref)
    if existing is not None:
        # 同单号重试是安全重放：不重新规划、不换箱，返回已签收的原单。
        return _order_payload(existing)
    candidates = choices(conn, tour_key, performer, recent)
    group = candidates.get(instrument)
    if not group:
        raise BusinessError('No dispatchable case is approved for this instrument',
                            code='no_case_available')
    # 装车单为乐器定一只箱：与 fit 相同的确定性选择（质量小者优先，再按箱号）。
    chosen = min(group, key=lambda load: (load.mass, load.case))
    conn.execute(
        """INSERT INTO freight_orders
           (order_ref, tour_ref, performer, instrument_ref, original_case_ref,
            assigned_case_ref, mass_kg, status, source)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'ready', ?)""",
        (order_ref, tour_key, performer, instrument, chosen.case, chosen.case,
         chosen.mass, role),
    )
    return _order_payload(_order_row(conn, order_ref))


def pickup_case_order(conn, body, role):
    """凭单提货：原箱被晚到报损点名时换一只完好箱，两箱都坏则停装。"""
    order_ref = require_text(body, 'order', limit=80)
    order = _order_row(conn, order_ref)
    if order is None:
        raise BusinessError('Freight order does not exist', 404, code='not_found')
    blocked = _blocked_cases(conn)
    if order['assigned_case_ref'] not in blocked:
        # 当前箱仍完好（含尚未发生报损，或已经换成完好箱后的重试）：不重复换箱。
        return _order_payload(order)
    # 原箱（或已换箱）已坏，从同一乐器当前可用的核准箱里另挑一只完好的。
    candidates = choices(conn, order['tour_ref'], order['performer'], 0)
    alternatives = sorted(
        (load for load in candidates.get(order['instrument_ref'], ()) if load.case not in blocked),
        key=lambda load: (load.mass, load.case),
    )
    if not alternatives:
        conn.execute(
            "UPDATE freight_orders SET status='stopped' WHERE order_ref=?",
            (order_ref,),
        )
        payload = _order_payload(_order_row(conn, order_ref))
        payload['reason'] = 'no_replacement_case'
        return payload
    replacement = alternatives[0]
    conn.execute(
        "UPDATE freight_orders SET assigned_case_ref=?, mass_kg=?, status='swapped' WHERE order_ref=?",
        (replacement.case, replacement.mass, order_ref),
    )
    return _order_payload(_order_row(conn, order_ref))


def inspect_case_order(conn, body, role):
    order_ref = require_text(body, 'order', limit=80)
    order = _order_row(conn, order_ref)
    if order is None:
        raise BusinessError('Freight order does not exist', 404, code='not_found')
    return _order_payload(order)


def _order_payload(order):
    swapped = order['assigned_case_ref'] != order['original_case_ref']
    return {
        'order': order['order_ref'],
        'tour': order['tour_ref'],
        'performer': order['performer'],
        'instrument': order['instrument_ref'],
        'original_case': order['original_case_ref'],
        'assigned_case': order['assigned_case_ref'],
        'mass_kg': order['mass_kg'],
        'status': order['status'],
        'reassigned': swapped,
    }
