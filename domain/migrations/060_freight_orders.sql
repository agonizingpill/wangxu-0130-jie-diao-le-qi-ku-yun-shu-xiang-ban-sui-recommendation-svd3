-- 装车提货单：一次 plan-tour-cases 的装箱结果被签收为可提货凭证，
-- 记录最初签的箱号；晚到的报损在提货时触发换箱或停装。
CREATE TABLE freight_orders (
    order_ref TEXT PRIMARY KEY CHECK(length(order_ref) BETWEEN 1 AND 80),
    tour_ref TEXT NOT NULL CHECK(length(tour_ref) BETWEEN 1 AND 80),
    performer TEXT NOT NULL CHECK(length(performer) BETWEEN 1 AND 80),
    instrument_ref TEXT NOT NULL CHECK(length(instrument_ref) BETWEEN 1 AND 80),
    -- 最初签单时为该乐器定的箱号，任何换箱都不改写，原单永远查得到。
    original_case_ref TEXT NOT NULL CHECK(length(original_case_ref) BETWEEN 1 AND 80),
    -- 当前应交付的箱号：与 original_case_ref 相同表示未换箱，否则是换箱后的完好箱。
    assigned_case_ref TEXT NOT NULL CHECK(length(assigned_case_ref) BETWEEN 1 AND 80),
    mass_kg INTEGER NOT NULL CHECK(mass_kg BETWEEN 1 AND 2000),
    status TEXT NOT NULL CHECK(status IN ('ready', 'swapped', 'stopped')),
    source TEXT NOT NULL CHECK(length(source) BETWEEN 1 AND 80),
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX freight_orders_by_tour ON freight_orders(tour_ref, performer);
