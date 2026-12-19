import pytest
from app.models import (
    ChecklistSnapshot,
    DEFAULT_DEPARTMENTS,
    MarketExistsError,
    MarketNotFoundError,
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
