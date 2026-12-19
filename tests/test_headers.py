import pytest
from app.headers import (
    build_observed_sections,
    compute_sync_position_updates,
    format_header_name,
    parse_header_name,
    partition_checklist_items,
    plan_checklist_sync,
    reconcile_market_from_headers,
    resolve_department_name,
    validate_header_sync_safety,
)
from app.models import (
    CheckItem,
    Checklist,
    ChecklistSnapshot,
    ItemCache,
    Market,
    SafetyValidationError,
    SnapshotHeader,
    SnapshotItem,
)
from app.storage import YamlStore


def test_parse_and_format_header_name():
    assert parse_header_name("--- Obst") == "Obst"
    assert parse_header_name("---Obst") == "Obst"
    assert parse_header_name("--- Obst ------------") == "Obst"
    assert parse_header_name("--- Obst ---") == "Obst"
    assert parse_header_name("--- Non-Food ------------") == "Non-Food"
    assert parse_header_name("  ---  Obst & Gemüse  ") == "Obst & Gemüse"
    assert parse_header_name("---") is None
    assert parse_header_name("---   ") is None
    assert parse_header_name("------") is None
    assert parse_header_name("--- ------------") is None
    assert parse_header_name("Äpfel") is None
    assert format_header_name("Obst") == "--- Obst ------------"


def test_build_observed_sections_maps_items_below_headers_and_handles_duplicates():
    items = [
        CheckItem(id="i0", name="Brot", state="incomplete", pos=10),
        CheckItem(id="h1", name="--- Obst", state="incomplete", pos=20),
        CheckItem(id="i1", name="Äpfel", state="incomplete", pos=30),
        CheckItem(id="h2", name="--- obst", state="incomplete", pos=40),
        CheckItem(id="i2", name="Birnen", state="incomplete", pos=50),
        CheckItem(id="i3", name="---", state="incomplete", pos=60),
    ]
    headers, shopping = partition_checklist_items(items)
    assert [h.id for h in headers] == ["h1", "h2"]
    assert [s.id for s in shopping] == ["i0", "i1", "i2", "i3"]

    sections = build_observed_sections(items)
    assert sections == {
        "i0": None,
        "i1": "Obst",
        "i2": "obst",
        "i3": "obst",
    }
    assert resolve_department_name("obst", ["Obst", "Gemüse"]) == "Obst"
    assert resolve_department_name("Unbekannt", ["Obst", "Gemüse"]) is None


def test_reconcile_adds_new_department_at_neighbor_position_and_case_dedups(tmp_path):
    store = YamlStore(tmp_path)
    market = Market(
        id="hit",
        name="HIT",
        departments=["Backwaren", "Kühlregal", "Sonstiges"],
    )
    cl = Checklist(
        id="cl1",
        name="Einkauf",
        items=[
            CheckItem(id="h1", name="--- Backwaren", state="incomplete", pos=10),
            CheckItem(id="h_new", name="--- Obst", state="incomplete", pos=20),
            CheckItem(id="h_dup", name="--- backwaren", state="incomplete", pos=25),
            CheckItem(id="h2", name="--- Kühlregal", state="incomplete", pos=30),
        ],
    )
    cache = ItemCache()
    res = reconcile_market_from_headers(
        market,
        [cl],
        {"cl1": None},
        cache,
        store.record_item_department,
    )
    assert res.departments == ["Backwaren", "Obst", "Kühlregal", "Sonstiges"]
    assert res.market_changed is True
    assert res.newly_added_departments == {"Obst"}


def test_reconcile_market_switch_adopts_zero_headers(tmp_path):
    store = YamlStore(tmp_path)
    market = Market(id="aldi", name="Aldi", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])
    cl = Checklist(
        id="cl1",
        name="Einkauf",
        items=[
            CheckItem(id="h1", name="--- Bio-Ecke", state="incomplete", pos=10),
            CheckItem(id="i1", name="Äpfel", state="incomplete", pos=20),
        ],
    )
    prev_snap = ChecklistSnapshot(
        market_id="rewe",
        items=[SnapshotItem(id="i1", name="Äpfel", department="Bio-Ecke")],
        headers=[SnapshotHeader(id="h1", department="Bio-Ecke")],
    )
    cache = ItemCache()
    res = reconcile_market_from_headers(
        market,
        [cl],
        {"cl1": prev_snap},
        cache,
        store.record_item_department,
    )
    assert res.departments == ["Obst & Gemüse", "Getränke", "Sonstiges"]
    assert res.market_changed is False
    assert res.newly_added_departments == set()


def test_reconcile_renames_header_and_merges_when_target_exists(tmp_path):
    store = YamlStore(tmp_path)
    # 1. Rename to new name -> categories_changed=True, no position-based item overrides
    market = Market(id="hit", name="HIT", departments=["Obst & Gemüse", "Kühlregal", "Sonstiges"])
    snap = ChecklistSnapshot(
        market_id="hit",
        items=[SnapshotItem(id="i1", name="Ananas", department="Obst & Gemüse")],
        headers=[SnapshotHeader(id="h1", department="Obst & Gemüse")],
    )
    cl = Checklist(
        id="cl1",
        name="Einkauf",
        items=[
            CheckItem(id="h1", name="--- Gemüse", state="incomplete", pos=10),
            CheckItem(id="i1", name="Ananas", state="incomplete", pos=20),
        ],
    )
    cache = ItemCache(
        defaults={"ananas": "Obst & Gemüse", "zwiebeln": "Sonstiges"},
        market_overrides={"hit": {"zwiebeln": "Obst & Gemüse"}},
    )
    res = reconcile_market_from_headers(
        market, [cl], {"cl1": snap}, cache, store.record_item_department
    )
    assert res.departments == ["Gemüse", "Kühlregal", "Sonstiges"]
    assert res.market_changed is True
    assert res.categories_changed is True
    # Stale override for removed old_dept is cleared; Ananas is NOT forced into Gemüse by position
    assert "zwiebeln" not in cache.market_overrides.get("hit", {})
    assert "ananas" not in cache.market_overrides.get("hit", {})

    # 2. Rename to already-existing department -> merge, categories_changed=True, no position override
    market2 = Market(id="hit", name="HIT", departments=["Obst", "Obst & Gemüse", "Sonstiges"])
    snap2 = ChecklistSnapshot(
        market_id="hit",
        items=[SnapshotItem(id="i1", name="Birnen", department="Obst")],
        headers=[SnapshotHeader(id="h1", department="Obst")],
    )
    cl2 = Checklist(
        id="cl1",
        name="Einkauf",
        items=[
            CheckItem(id="h1", name="--- Obst & Gemüse", state="incomplete", pos=10),
            CheckItem(id="i1", name="Birnen", state="incomplete", pos=20),
        ],
    )
    cache2 = ItemCache(
        defaults={"birnen": "Obst"},
        market_overrides={"hit": {"trauben": "Obst"}},
    )
    res2 = reconcile_market_from_headers(
        market2, [cl2], {"cl1": snap2}, cache2, store.record_item_department
    )
    assert res2.departments == ["Obst & Gemüse", "Sonstiges"]
    assert res2.categories_changed is True
    assert "trauben" not in cache2.market_overrides.get("hit", {})
    assert "birnen" not in cache2.market_overrides.get("hit", {})


def test_reconcile_deletes_missing_snapshot_header_and_guards_empty_departments(tmp_path):
    store = YamlStore(tmp_path)
    market = Market(
        id="hit",
        name="HIT",
        departments=["Obst & Gemüse", "Tiefkühl", "Getränke", "Sonstiges"],
    )
    snap = ChecklistSnapshot(
        market_id="hit",
        items=[
            SnapshotItem(id="i1", name="Äpfel", department="Obst & Gemüse"),
            SnapshotItem(id="i2", name="Cola", department="Getränke"),
        ],
        headers=[
            SnapshotHeader(id="h1", department="Obst & Gemüse"),
            SnapshotHeader(id="h2", department="Getränke"),
        ],
    )
    # User deleted h1 ("Obst & Gemüse"), Tiefkühl was hidden so must stay
    cl = Checklist(
        id="cl1",
        name="Einkauf",
        items=[
            CheckItem(id="i1", name="Äpfel", state="incomplete", pos=10),
            CheckItem(id="h2", name="--- Getränke", state="incomplete", pos=20),
            CheckItem(id="i2", name="Cola", state="incomplete", pos=30),
        ],
    )
    cache = ItemCache(market_overrides={"hit": {"äpfel": "Obst & Gemüse", "cola": "Getränke"}})
    res = reconcile_market_from_headers(
        market, [cl], {"cl1": snap}, cache, store.record_item_department
    )
    assert res.departments == ["Tiefkühl", "Getränke", "Sonstiges"]
    assert res.deleted_departments == {"Obst & Gemüse"}
    assert "äpfel" not in cache.market_overrides.get("hit", {})
    assert cache.market_overrides["hit"]["cola"] == "Getränke"

    # Deleting ALL departments guards against empty list -> keeps ["Sonstiges"]
    market_small = Market(id="mini", name="Mini", departments=["Obst"])
    snap_small = ChecklistSnapshot(
        market_id="mini",
        items=[SnapshotItem(id="i1", name="Äpfel", department="Obst")],
        headers=[SnapshotHeader(id="h1", department="Obst")],
    )
    cl_small = Checklist(
        id="cl1",
        name="Einkauf",
        items=[CheckItem(id="i1", name="Äpfel", state="incomplete", pos=10)],
    )
    res_small = reconcile_market_from_headers(
        market_small, [cl_small], {"cl1": snap_small}, ItemCache(), store.record_item_department
    )
    assert res_small.departments == ["Sonstiges"]


def test_reconcile_reorders_visible_departments_preserving_hidden_slots(tmp_path):
    store = YamlStore(tmp_path)
    market = Market(id="hit", name="HIT", departments=["A", "Hidden", "B", "C"])
    snap = ChecklistSnapshot(
        market_id="hit",
        items=[],
        headers=[
            SnapshotHeader(id="hA", department="A"),
            SnapshotHeader(id="hC", department="C"),
        ],
    )
    cl = Checklist(
        id="cl1",
        name="Einkauf",
        items=[
            CheckItem(id="hC", name="--- C", state="incomplete", pos=10),
            CheckItem(id="hA", name="--- A", state="incomplete", pos=20),
        ],
    )
    res = reconcile_market_from_headers(
        market, [cl], {"cl1": snap}, ItemCache(), store.record_item_department
    )
    assert res.departments == ["C", "Hidden", "B", "A"]
    assert res.market_changed is True


def test_reconcile_item_reassignment_rules(tmp_path):
    store = YamlStore(tmp_path)
    market = Market(
        id="hit",
        name="HIT",
        departments=["Backwaren", "Obst & Gemüse", "Kühlregal", "Sonstiges"],
    )
    snap = ChecklistSnapshot(
        market_id="hit",
        items=[
            SnapshotItem(id="i_brot", name="Brot", department="Backwaren"),
            SnapshotItem(id="i_mais", name="Mais", department="Kühlregal"),
        ],
        headers=[
            SnapshotHeader(id="h_back", department="Backwaren"),
            SnapshotHeader(id="h_kuehl", department="Kühlregal"),
        ],
    )
    # Case 1: No category changes -> dragging existing Mais under Backwaren learns override,
    #         while brand-new Cola appended at bottom is NOT cached.
    cl_normal = Checklist(
        id="cl1",
        name="Einkauf",
        items=[
            CheckItem(id="h_back", name="--- Backwaren", state="incomplete", pos=10),
            CheckItem(id="i_brot", name="Brot", state="incomplete", pos=20),
            CheckItem(id="i_mais", name="Mais", state="incomplete", pos=28),
            CheckItem(id="h_kuehl", name="--- Kühlregal", state="incomplete", pos=50),
            CheckItem(id="i_new", name="Cola", state="incomplete", pos=60),
        ],
    )
    cache_normal = ItemCache(defaults={"brot": "Backwaren", "mais": "Kühlregal"})
    res_normal = reconcile_market_from_headers(
        market, [cl_normal], {"cl1": snap}, cache_normal, store.record_item_department
    )
    assert res_normal.categories_changed is False
    assert cache_normal.market_overrides["hit"]["mais"] == "Backwaren"
    assert "cola" not in cache_normal.defaults
    assert "cola" not in cache_normal.market_overrides.get("hit", {})

    # Case 2: Category added/deleted -> categories_changed=True and NO position-based overrides
    snap_split = ChecklistSnapshot(
        market_id="hit",
        items=[
            SnapshotItem(id="i_ananas", name="Ananas", department="Obst & Gemüse"),
            SnapshotItem(id="i_birne", name="Birnen", department="Obst & Gemüse"),
            SnapshotItem(id="i_mais", name="Mais", department="Kühlregal"),
        ],
        headers=[
            SnapshotHeader(id="h_back", department="Backwaren"),
            SnapshotHeader(id="h_og", department="Obst & Gemüse"),
            SnapshotHeader(id="h_kuehl", department="Kühlregal"),
        ],
    )
    cl_split = Checklist(
        id="cl1",
        name="Einkauf",
        items=[
            CheckItem(id="h_back", name="--- Backwaren", state="incomplete", pos=10),
            CheckItem(id="i_mais", name="Mais", state="incomplete", pos=15),
            CheckItem(id="h_gem", name="--- Gemüse", state="incomplete", pos=20),
            CheckItem(id="i_ananas", name="Ananas", state="incomplete", pos=25),
            CheckItem(id="h_obst", name="--- Obst", state="incomplete", pos=30),
            CheckItem(id="i_birne", name="Birnen", state="incomplete", pos=40),
            CheckItem(id="h_kuehl", name="--- Kühlregal", state="incomplete", pos=50),
        ],
    )
    cache_split = ItemCache(
        defaults={"ananas": "Obst & Gemüse", "birnen": "Obst & Gemüse", "mais": "Kühlregal"}
    )
    res_split = reconcile_market_from_headers(
        market, [cl_split], {"cl1": snap_split}, cache_split, store.record_item_department
    )
    assert res_split.categories_changed is True
    assert res_split.departments == ["Backwaren", "Gemüse", "Obst", "Kühlregal", "Sonstiges"]
    # No position-based overrides assumed when categories changed
    assert cache_split.market_overrides == {}


def test_plan_checklist_sync_reuses_headers_normalizes_and_deletes_empty_or_dupes():
    orig_items = [
        CheckItem(id="h_obst", name="---Obst", state="incomplete", pos=10),
        CheckItem(id="h_obst_dup", name="--- obst", state="incomplete", pos=15),
        CheckItem(id="h_empty", name="--- Tiefkühl", state="incomplete", pos=20),
        CheckItem(id="i1", name="Äpfel", state="incomplete", pos=30),
        CheckItem(id="i2", name="Milch", state="incomplete", pos=40),
    ]
    sorted_shopping = [orig_items[3], orig_items[4]]
    item_depts = {"i1": "Obst", "i2": "Kühlregal"}
    plan = plan_checklist_sync(
        orig_items, sorted_shopping, item_depts, ["Obst", "Kühlregal", "Tiefkühl"]
    )
    assert plan.active_departments == ["Obst", "Kühlregal"]
    assert plan.headers_to_create == ["--- Kühlregal ------------"]
    assert set(plan.header_ids_to_delete) == {"h_obst_dup", "h_empty"}
    assert plan.header_placements[0].existing_item is not None
    assert plan.header_placements[0].existing_item.id == "h_obst"
    assert plan.header_placements[0].needs_rename is True
    assert plan.header_placements[0].canonical_name == "--- Obst ------------"
    assert [i.id for i in plan.items_by_department["Obst"]] == ["i1"]
    assert [i.id for i in plan.items_by_department["Kühlregal"]] == ["i2"]


def test_validate_header_sync_safety_blocks_deleting_shopping_item_or_bad_create():
    shopping = [CheckItem(id="i1", name="Milch", state="incomplete", pos=10)]
    headers = [CheckItem(id="h1", name="--- Obst", state="incomplete", pos=5)]
    validate_header_sync_safety(shopping, headers, shopping, ["--- Kühlregal"], ["h1"])

    with pytest.raises(SafetyValidationError):
        validate_header_sync_safety(shopping, headers, shopping, [], ["i1"])
    with pytest.raises(SafetyValidationError):
        validate_header_sync_safety(shopping, headers, shopping, ["Kühlregal"], [])


def test_compute_sync_position_updates_reuses_slots_when_unchanged_and_resets_when_changed():
    orig = [
        CheckItem(id="h1", name="--- Obst", state="incomplete", pos=100.0),
        CheckItem(id="i1", name="Äpfel", state="incomplete", pos=200.0),
    ]
    assert compute_sync_position_updates(orig, orig) == []

    # Different count -> fresh 16384*N slots
    expanded = [
        CheckItem(id="h1", name="--- Obst", state="incomplete", pos=100.0),
        CheckItem(id="i1", name="Äpfel", state="incomplete", pos=200.0),
        CheckItem(id="h2", name="--- Milch", state="incomplete", pos=300.0),
    ]
    assert compute_sync_position_updates(orig, expanded) == [
        ("h1", 16384.0),
        ("i1", 32768.0),
        ("h2", 49152.0),
    ]


def test_reconcile_multi_checklist_rename_and_merge_do_not_fork_or_corrupt_overrides(tmp_path):
    store = YamlStore(tmp_path)
    # 1. Rename on cl1 while cl2 still has the old header ID -> must NOT re-add old_dept in Step 2
    market = Market(id="hit", name="HIT", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])
    snap1 = ChecklistSnapshot(
        market_id="hit",
        items=[SnapshotItem(id="i1", name="Paprika", department="Obst & Gemüse")],
        headers=[SnapshotHeader(id="h1", department="Obst & Gemüse")],
    )
    snap2 = ChecklistSnapshot(
        market_id="hit",
        items=[SnapshotItem(id="i2", name="Äpfel", department="Obst & Gemüse")],
        headers=[SnapshotHeader(id="h2", department="Obst & Gemüse")],
    )
    cl1 = Checklist(
        id="cl1",
        name="Liste 1",
        items=[
            CheckItem(id="h1", name="--- Gemüse", state="incomplete", pos=10),
            CheckItem(id="i1", name="Paprika", state="incomplete", pos=20),
        ],
    )
    cl2 = Checklist(
        id="cl2",
        name="Liste 2",
        items=[
            CheckItem(id="h2", name="--- Obst & Gemüse", state="incomplete", pos=10),
            CheckItem(id="i2", name="Äpfel", state="incomplete", pos=20),
        ],
    )
    cache = ItemCache(market_overrides={"hit": {"paprika": "Obst & Gemüse"}})
    res = reconcile_market_from_headers(
        market, [cl1, cl2], {"cl1": snap1, "cl2": snap2}, cache, store.record_item_department
    )
    assert res.departments == ["Gemüse", "Getränke", "Sonstiges"]
    assert "Obst & Gemüse" not in res.newly_added_departments

    # 2. Merge-rename on cl1 while cl2 still has "--- Obst" -> Obst stays in market,
    #    so unrelated market_overrides for "Obst" must NOT be globally rewritten
    market2 = Market(id="hit", name="HIT", departments=["Obst", "Obst & Gemüse", "Sonstiges"])
    snap_a = ChecklistSnapshot(
        market_id="hit",
        items=[SnapshotItem(id="i1", name="Birnen", department="Obst")],
        headers=[SnapshotHeader(id="h1", department="Obst")],
    )
    snap_b = ChecklistSnapshot(
        market_id="hit",
        items=[SnapshotItem(id="i2", name="Äpfel", department="Obst")],
        headers=[SnapshotHeader(id="h2", department="Obst")],
    )
    cl_a = Checklist(
        id="cl1",
        name="Liste 1",
        items=[
            CheckItem(id="h1", name="--- Obst & Gemüse", state="incomplete", pos=10),
            CheckItem(id="i1", name="Birnen", state="incomplete", pos=20),
        ],
    )
    cl_b = Checklist(
        id="cl2",
        name="Liste 2",
        items=[
            CheckItem(id="h2", name="--- Obst", state="incomplete", pos=10),
            CheckItem(id="i2", name="Äpfel", state="incomplete", pos=20),
        ],
    )
    cache2 = ItemCache(
        defaults={"birnen": "Obst", "äpfel": "Obst", "trauben": "Sonstiges"},
        market_overrides={"hit": {"trauben": "Obst"}},
    )
    res2 = reconcile_market_from_headers(
        market2, [cl_a, cl_b], {"cl1": snap_a, "cl2": snap_b}, cache2, store.record_item_department
    )
    assert "Obst" in res2.departments
    assert res2.categories_changed is True
    assert cache2.market_overrides["hit"]["trauben"] == "Obst"
    assert "birnen" not in cache2.market_overrides["hit"]


def test_reconcile_does_not_adopt_existing_snapshot_header_absent_from_market(tmp_path):
    store = YamlStore(tmp_path)
    # Market deliberately omits "Sonstiges", yet previous sort emitted fallback "--- Sonstiges"
    market = Market(id="hit", name="HIT", departments=["Obst", "Getränke"])
    snap = ChecklistSnapshot(
        market_id="hit",
        items=[SnapshotItem(id="i1", name="Unbekannt", department="Sonstiges")],
        headers=[SnapshotHeader(id="h_sonst", department="Sonstiges")],
    )
    cl = Checklist(
        id="cl1",
        name="Einkauf",
        items=[
            CheckItem(id="h_sonst", name="--- Sonstiges", state="incomplete", pos=10),
            CheckItem(id="i1", name="Unbekannt", state="incomplete", pos=20),
        ],
    )
    res = reconcile_market_from_headers(
        market, [cl], {"cl1": snap}, ItemCache(), store.record_item_department
    )
    assert res.departments == ["Obst", "Getränke"]
    assert res.market_changed is False


def test_reconcile_header_dropped_below_unchanged_header_does_not_recache_its_items(tmp_path):
    store = YamlStore(tmp_path)
    market = Market(id="hit", name="HIT", departments=["A", "B", "C"])
    snap = ChecklistSnapshot(
        market_id="hit",
        items=[
            SnapshotItem(id="ia", name="ItemA", department="A"),
            SnapshotItem(id="ib", name="ItemB", department="B"),
            SnapshotItem(id="ic", name="ItemC", department="C"),
        ],
        headers=[
            SnapshotHeader(id="hA", department="A"),
            SnapshotHeader(id="hB", department="B"),
            SnapshotHeader(id="hC", department="C"),
        ],
    )
    # User dragged "--- C" right below "--- A" (above ItemA) -> A stayed at slot 0
    cl = Checklist(
        id="cl1",
        name="Einkauf",
        items=[
            CheckItem(id="hA", name="--- A", state="incomplete", pos=10),
            CheckItem(id="hC", name="--- C", state="incomplete", pos=15),
            CheckItem(id="ia", name="ItemA", state="incomplete", pos=20),
            CheckItem(id="hB", name="--- B", state="incomplete", pos=30),
            CheckItem(id="ib", name="ItemB", state="incomplete", pos=40),
            CheckItem(id="ic", name="ItemC", state="incomplete", pos=50),
        ],
    )
    cache = ItemCache(defaults={"itema": "A", "itemb": "B", "itemc": "C"})
    res = reconcile_market_from_headers(
        market, [cl], {"cl1": snap}, cache, store.record_item_department
    )
    assert res.departments == ["A", "C", "B"]
    assert "itema" not in cache.market_overrides.get("hit", {})
