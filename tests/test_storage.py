import pytest
from app.models import (
    ChecklistSnapshot,
    DEFAULT_DEPARTMENTS,
    MarketExistsError,
    MarketNotFoundError,
    SnapshotHeader,
    SnapshotItem,
)
from app.storage import YamlStore, slugify_market_id


def test_empty_data_dir_loads_cleanly(tmp_path):
    store = YamlStore(tmp_path)
    assert store.list_markets() == []
    cache = store.load_item_cache()
    assert cache.defaults == {}
    assert cache.market_overrides == {}
    assert store.get_snapshot("card1", "cl1") is None


def test_create_list_update_delete_market(tmp_path):
    store = YamlStore(tmp_path)
    m = store.create_market("Rewe City")
    assert m.id == "rewe-city"
    assert m.name == "Rewe City"
    assert m.departments == DEFAULT_DEPARTMENTS
    assert [x.id for x in store.list_markets()] == ["rewe-city"]

    updated = store.update_market_departments("rewe-city", ["Backwaren", "Obst & Gemüse", "Sonstiges"])
    assert updated.departments == ["Backwaren", "Obst & Gemüse", "Sonstiges"]
    assert store.get_market("rewe-city").departments == ["Backwaren", "Obst & Gemüse", "Sonstiges"]

    store.delete_market("rewe-city")
    assert store.list_markets() == []
    with pytest.raises(MarketNotFoundError):
        store.get_market("rewe-city")


def test_create_market_rejects_blank_and_duplicate_slug(tmp_path):
    store = YamlStore(tmp_path)
    with pytest.raises(ValueError):
        store.create_market("   ")
    store.create_market("Rewe")
    with pytest.raises(MarketExistsError):
        store.create_market("rewe!")


def test_item_cache_defaults_and_market_overrides(tmp_path):
    store = YamlStore(tmp_path)
    rewe = store.create_market("Rewe")
    dm = store.create_market("dm", departments=["Drogerie", "Haushalt", "Sonstiges"])
    cache = store.load_item_cache()

    store.record_item_department(cache, rewe, "milch", "Kühlregal")
    assert cache.defaults["milch"] == "Kühlregal"
    assert store.lookup_item_department(cache, rewe, "milch") == "Kühlregal"
    # "Kühlregal" does not exist in dm -> lookup returns None so dm reclassifies
    assert store.lookup_item_department(cache, dm, "milch") is None

    store.record_item_department(cache, dm, "milch", "Sonstiges")
    assert cache.defaults["milch"] == "Kühlregal"
    assert cache.market_overrides["dm"]["milch"] == "Sonstiges"
    assert store.lookup_item_department(cache, dm, "milch") == "Sonstiges"

    store.save_item_cache(cache)
    reloaded = store.load_item_cache()
    assert reloaded.defaults["milch"] == "Kühlregal"
    assert reloaded.market_overrides["dm"]["milch"] == "Sonstiges"


def test_snapshot_roundtrip_per_card_and_checklist(tmp_path):
    store = YamlStore(tmp_path)
    snap = ChecklistSnapshot(
        market_id="rewe",
        items=[SnapshotItem(id="i1", name="Äpfel", department="Obst & Gemüse")],
    )
    store.save_snapshot("card1", "cl1", snap)
    assert store.get_snapshot("card1", "cl1") == snap
    assert store.get_snapshot("card1", "cl2") is None


def test_slugify_handles_german_umlauts():
    assert slugify_market_id("Bäckerei Müller") == "baeckerei-mueller"
    assert slugify_market_id("Straße & Co.") == "strasse-co"


def test_yaml_filenames_and_utf8_unescaped_output(tmp_path):
    store = YamlStore(tmp_path)
    rewe = store.create_market("Bäckerei Müller")
    cache = store.load_item_cache()
    store.record_item_department(cache, rewe, "milch", "Kühlregal")
    store.save_item_cache(cache)
    store.save_snapshot(
        "card1",
        "cl1",
        ChecklistSnapshot(
            market_id=rewe.id,
            items=[SnapshotItem(id="i1", name="Äpfel", department="Obst & Gemüse")],
        ),
    )

    markets_file = tmp_path / "markets.yaml"
    item_cache_file = tmp_path / "item_cache.yaml"
    snapshots_file = tmp_path / "snapshots.yaml"
    assert markets_file.is_file()
    assert item_cache_file.is_file()
    assert snapshots_file.is_file()
    assert not (tmp_path / "items.yaml").exists()

    markets_text = markets_file.read_text(encoding="utf-8")
    item_cache_text = item_cache_file.read_text(encoding="utf-8")
    snapshots_text = snapshots_file.read_text(encoding="utf-8")
    assert "Bäckerei Müller" in markets_text
    assert "Obst & Gemüse" in markets_text
    assert "Kühlregal" in item_cache_text
    assert "Äpfel" in snapshots_text
    assert "\\u" not in markets_text
    assert "\\u" not in item_cache_text
    assert "\\u" not in snapshots_text


def test_null_yaml_sections_load_cleanly(tmp_path):
    store = YamlStore(tmp_path)
    store.markets_path.write_text("markets:\n", encoding="utf-8")
    store.item_cache_path.write_text(
        "defaults:\nmarket_overrides:\n", encoding="utf-8"
    )

    assert store.list_markets() == []
    cache = store.load_item_cache()
    assert cache.defaults == {}
    assert cache.market_overrides == {}

    store.item_cache_path.write_text(
        "defaults:\nmarket_overrides:\n  rewe:\n", encoding="utf-8"
    )
    cache_with_null_override = store.load_item_cache()
    assert cache_with_null_override.defaults == {}
    assert cache_with_null_override.market_overrides == {"rewe": {}}


def test_delete_snapshot_removes_existing_and_noop_when_absent(tmp_path):
    store = YamlStore(tmp_path)
    # No-op when snapshots.yaml does not exist yet
    store.delete_snapshot("card1", "cl1")
    assert not store.snapshots_path.exists()

    snap1 = ChecklistSnapshot(
        market_id="rewe",
        items=[SnapshotItem(id="i1", name="Äpfel", department="Obst & Gemüse")],
    )
    snap2 = ChecklistSnapshot(
        market_id="rewe",
        items=[SnapshotItem(id="i2", name="Cola", department="Getränke")],
    )
    store.save_snapshot("card1", "cl1", snap1)
    store.save_snapshot("card1", "cl2", snap2)

    store.delete_snapshot("card1", "cl1")
    assert store.get_snapshot("card1", "cl1") is None
    assert store.get_snapshot("card1", "cl2") == snap2

    # No-op when key is absent
    store.delete_snapshot("card1", "cl1")
    assert store.get_snapshot("card1", "cl2") == snap2


def test_last_selected_card_id_roundtrip_and_null_state(tmp_path):
    store = YamlStore(tmp_path)
    assert store.get_last_selected_card_id() is None

    store.set_last_selected_card_id("other_c")
    assert store.state_path.exists()
    assert store.get_last_selected_card_id() == "other_c"

    store.set_last_selected_card_id("   ")
    assert store.get_last_selected_card_id() is None

    store.state_path.write_text("last_selected_card_id:\n", encoding="utf-8")
    assert store.get_last_selected_card_id() is None


def test_snapshot_headers_roundtrip_and_legacy_backward_compat(tmp_path):
    store = YamlStore(tmp_path)
    # Legacy YAML without 'headers' key loads with empty headers list
    store.snapshots_path.write_text(
        "c1:cl1:\n"
        "  market_id: rewe\n"
        "  items:\n"
        "  - id: i1\n"
        "    name: Milch\n"
        "    department: Kühlregal\n",
        encoding="utf-8",
    )
    legacy = store.get_snapshot("c1", "cl1")
    assert legacy is not None
    assert legacy.headers == []

    # Roundtrip with SnapshotHeader entries
    snap = ChecklistSnapshot(
        market_id="rewe",
        items=[SnapshotItem(id="i1", name="Milch", department="Kühlregal")],
        headers=[SnapshotHeader(id="h1", department="Kühlregal")],
    )
    store.save_snapshot("c1", "cl1", snap)
    loaded = store.get_snapshot("c1", "cl1")
    assert loaded == snap


def test_validate_departments_trims_and_rejects_invalid():
    from app.storage import validate_departments

    assert validate_departments(["  Obst  ", "Gemüse"]) == ["Obst", "Gemüse"]

    with pytest.raises(ValueError, match="Mindestens eine Kategorie"):
        validate_departments([])
    with pytest.raises(ValueError, match="leer"):
        validate_departments(["Obst", "   "])
    with pytest.raises(ValueError, match="80"):
        validate_departments(["A" * 81])
    with pytest.raises(ValueError, match="---"):
        validate_departments(["--- Obst"])
    with pytest.raises(ValueError, match="Doppelte Kategorie"):
        validate_departments(["Obst", "obst"])


def test_default_departments_roundtrip_and_preserved_across_market_writes(tmp_path):
    store = YamlStore(tmp_path)
    assert store.get_default_departments() == DEFAULT_DEPARTMENTS

    saved = store.update_default_departments(["  Obst  ", "Getränke"])
    assert saved == ["Obst", "Getränke"]
    assert store.get_default_departments() == ["Obst", "Getränke"]

    lidl = store.create_market("Lidl")
    assert lidl.departments == ["Obst", "Getränke"]
    assert store.get_default_departments() == ["Obst", "Getränke"]

    store.update_market_departments("lidl", ["Getränke", "Obst"])
    assert store.get_default_departments() == ["Obst", "Getränke"]

    store.delete_market("lidl")
    assert store.get_default_departments() == ["Obst", "Getränke"]


def test_replace_market_departments_prunes_orphaned_overrides_and_invalidates_all_market_snapshots(
    tmp_path,
):
    from app.storage import UI_UPDATED_SNAPSHOT_MARKET_ID

    store = YamlStore(tmp_path)
    hit = store.create_market("HIT", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])
    rewe = store.create_market("Rewe", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])

    cache = store.load_item_cache()
    cache.defaults = {"äpfel": "Obst & Gemüse", "cola": "Getränke"}
    cache.market_overrides = {
        "hit": {"birnen": "Obst & Gemüse", "wasser": "Getränke", "feuerzeuge": "Sonstiges"},
        "rewe": {"birnen": "Obst & Gemüse"},
    }
    store.save_item_cache(cache)

    snap_hit_1 = ChecklistSnapshot(
        market_id="hit",
        items=[SnapshotItem(id="i1", name="Äpfel", department="Obst & Gemüse")],
        headers=[SnapshotHeader(id="h1", department="Obst & Gemüse")],
    )
    snap_hit_2 = ChecklistSnapshot(
        market_id="hit",
        items=[SnapshotItem(id="i2", name="Cola", department="Getränke")],
        headers=[SnapshotHeader(id="h2", department="Getränke")],
    )
    snap_rewe = ChecklistSnapshot(
        market_id="rewe",
        items=[SnapshotItem(id="i3", name="Birnen", department="Obst & Gemüse")],
        headers=[SnapshotHeader(id="h3", department="Obst & Gemüse")],
    )
    store.save_snapshot("c1", "cl1", snap_hit_1)
    store.save_snapshot("c2", "cl2", snap_hit_2)
    store.save_snapshot("c3", "cl3", snap_rewe)

    updated, removed_overrides = store.replace_market_departments(
        hit.id, ["  Getränke ", "Obst"]
    )
    assert updated.departments == ["Getränke", "Obst"]
    assert removed_overrides == 2  # birnen (Obst & Gemüse) and feuerzeuge (Sonstiges)

    reloaded_cache = store.load_item_cache()
    assert reloaded_cache.market_overrides["hit"] == {"wasser": "Getränke"}
    assert reloaded_cache.market_overrides["rewe"] == {"birnen": "Obst & Gemüse"}

    assert store.get_snapshot("c1", "cl1") == ChecklistSnapshot(
        market_id=UI_UPDATED_SNAPSHOT_MARKET_ID, items=[], headers=[]
    )
    assert store.get_snapshot("c2", "cl2") == ChecklistSnapshot(
        market_id=UI_UPDATED_SNAPSHOT_MARKET_ID, items=[], headers=[]
    )
    assert store.get_snapshot("c3", "cl3") == snap_rewe

    # Human-editable YAML must not emit anchors/aliases when invalidating multiple snapshots
    snapshots_text = store.snapshots_path.read_text(encoding="utf-8")
    assert "&id" not in snapshots_text
    assert "*id" not in snapshots_text


def test_delete_market_cleans_up_overrides_and_snapshots(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("Rewe", departments=["Obst", "Getränke"])
    store.create_market("HIT", departments=["Obst", "Getränke"])

    cache = store.load_item_cache()
    cache.defaults = {"äpfel": "Obst"}
    cache.market_overrides = {
        "rewe": {"birnen": "Obst"},
        "hit": {"cola": "Getränke"},
    }
    store.save_item_cache(cache)

    snap_rewe = ChecklistSnapshot(
        market_id="rewe",
        items=[SnapshotItem(id="i1", name="Äpfel", department="Obst")],
        headers=[SnapshotHeader(id="h1", department="Obst")],
    )
    snap_hit = ChecklistSnapshot(
        market_id="hit",
        items=[SnapshotItem(id="i2", name="Cola", department="Getränke")],
        headers=[SnapshotHeader(id="h2", department="Getränke")],
    )
    store.save_snapshot("c1", "cl1", snap_rewe)
    store.save_snapshot("c2", "cl2", snap_hit)

    store.delete_market("rewe")

    reloaded_cache = store.load_item_cache()
    assert "rewe" not in reloaded_cache.market_overrides
    assert reloaded_cache.market_overrides == {"hit": {"cola": "Getränke"}}
    assert reloaded_cache.defaults == {"äpfel": "Obst"}
    assert store.get_snapshot("c1", "cl1") is None
    assert store.get_snapshot("c2", "cl2") == snap_hit


def test_cache_summary_and_clear_overrides_and_defaults_idempotent(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("HIT")
    store.create_market("Rewe")

    cache = store.load_item_cache()
    cache.defaults = {"äpfel": "Obst & Gemüse", "cola": "Getränke"}
    cache.market_overrides = {
        "hit": {"birnen": "Obst", "zwiebeln": "Gemüse"},
        "rewe": {"mais": "Kühlregal"},
    }
    store.save_item_cache(cache)

    defaults_count, market_counts = store.get_cache_summary()
    assert defaults_count == 2
    assert market_counts == {"hit": 2, "rewe": 1}

    assert store.clear_market_overrides("hit") == 2
    assert store.clear_market_overrides("hit") == 0
    assert store.load_item_cache().market_overrides == {"rewe": {"mais": "Kühlregal"}}

    with pytest.raises(MarketNotFoundError):
        store.clear_market_overrides("unknown")

    assert store.clear_default_item_cache() == 2
    assert store.clear_default_item_cache() == 0
    reloaded = store.load_item_cache()
    assert reloaded.defaults == {}
    assert reloaded.market_overrides == {"rewe": {"mais": "Kühlregal"}}
