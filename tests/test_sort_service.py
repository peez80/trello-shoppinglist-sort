import pytest
from app.models import AgyError, CheckItem, Checklist, SafetyValidationError
from app.sorter import SortService
from app.storage import YamlStore


class FakeTrello:
    def __init__(self, checklists):
        self.checklists = checklists
        self.updates = []

    async def get_card_checklists(self, card_id):
        return self.checklists

    async def update_check_item_pos(self, card_id, checklist_id, check_item_id, pos):
        self.updates.append((card_id, checklist_id, check_item_id, pos))


class FakeAgy:
    def __init__(self, classify_map=None, learned_order=None, raise_on_classify=False):
        self.classify_map = classify_map or {}
        self.learned_order = learned_order
        self.raise_on_classify = raise_on_classify
        self.classify_calls = []
        self.learn_calls = []

    async def classify_items(self, items, departments):
        self.classify_calls.append((list(items), list(departments)))
        if self.raise_on_classify:
            raise AgyError("timeout")
        return {item: self.classify_map.get(item, "Sonstiges") for item in items}

    async def learn_department_order(self, market_name, current_departments, moved_events):
        self.learn_calls.append((market_name, list(current_departments), list(moved_events)))
        return self.learned_order if self.learned_order is not None else current_departments


@pytest.mark.asyncio
async def test_sorts_multiple_checklists_batches_unknowns_and_caches(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("Rewe", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])
    trello = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Lebensmittel",
                items=[
                    CheckItem(id="1", name="2x Cola", state="incomplete", pos=100),
                    CheckItem(id="2", name="Äpfel", state="complete", pos=200),
                ],
            ),
            Checklist(
                id="cl2",
                name="Extra",
                items=[
                    CheckItem(id="3", name="3x Cola", state="incomplete", pos=100),
                    CheckItem(id="4", name="Birnen", state="incomplete", pos=200),
                ],
            ),
        ]
    )
    agy = FakeAgy(classify_map={"cola": "Getränke", "äpfel": "Obst & Gemüse", "birnen": "Obst & Gemüse"})
    svc = SortService(store, trello, agy, enable_ai_learning=True)

    res = await svc.sort_card("rewe", "card1")
    # Single batched agy call for all unique normalized items across BOTH checklists
    assert len(agy.classify_calls) == 1
    assert set(agy.classify_calls[0][0]) == {"cola", "äpfel", "birnen"}
    assert res.newly_classified == 3
    assert len(res.checklists) == 2
    assert len(trello.updates) == 4  # 2 swaps per checklist

    # Second run uses cache -> 0 agy classification calls
    trello.updates.clear()
    await svc.sort_card("rewe", "card1")
    assert len(agy.classify_calls) == 1


@pytest.mark.asyncio
async def test_learning_triggers_only_for_same_market_when_enabled_and_valid(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("Rewe", departments=["Obst & Gemüse", "Backwaren", "Getränke", "Sonstiges"])
    store.create_market("Aldi", departments=["Obst & Gemüse", "Backwaren", "Getränke", "Sonstiges"])
    agy = FakeAgy(
        classify_map={"äpfel": "Obst & Gemüse", "brot": "Backwaren", "cola": "Getränke"},
        learned_order=["Obst & Gemüse", "Getränke", "Backwaren", "Sonstiges"],
    )

    # Initial sort for Rewe creates snapshot
    trello1 = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Einkauf",
                items=[
                    CheckItem(id="1", name="Äpfel", state="incomplete", pos=100),
                    CheckItem(id="2", name="Brot", state="incomplete", pos=200),
                    CheckItem(id="3", name="Cola", state="incomplete", pos=300),
                ],
            )
        ]
    )
    svc = SortService(store, trello1, agy, enable_ai_learning=True)
    await svc.sort_card("rewe", "card1")

    # User moves Cola between Äpfel and Brot; switching to Aldi must NOT trigger learning
    moved_cl = [
        Checklist(
            id="cl1",
            name="Einkauf",
            items=[
                CheckItem(id="1", name="Äpfel", state="incomplete", pos=100),
                CheckItem(id="3", name="Cola", state="incomplete", pos=150),
                CheckItem(id="2", name="Brot", state="incomplete", pos=200),
            ],
        )
    ]
    svc_aldi = SortService(store, FakeTrello(moved_cl), agy, enable_ai_learning=True)
    res_aldi = await svc_aldi.sort_card("aldi", "card1")
    assert res_aldi.learning_applied is False
    assert len(agy.learn_calls) == 0

    # Reset snapshot to Rewe and verify ENABLE_AI_LEARNING=false skips learning
    await svc.sort_card("rewe", "card1")
    svc_disabled = SortService(store, FakeTrello(moved_cl), agy, enable_ai_learning=False)
    res_disabled = await svc_disabled.sort_card("rewe", "card1")
    assert res_disabled.learning_applied is False
    assert len(agy.learn_calls) == 0

    # With ENABLE_AI_LEARNING=true and same market Rewe -> learns new order & persists
    svc_learn = SortService(store, FakeTrello(moved_cl), agy, enable_ai_learning=True)
    res_learn = await svc_learn.sort_card("rewe", "card1")
    assert res_learn.learning_applied is True
    assert store.get_market("rewe").departments == ["Obst & Gemüse", "Getränke", "Backwaren", "Sonstiges"]


@pytest.mark.asyncio
async def test_invalid_ai_learning_keeps_markets_yaml_and_agy_failure_makes_zero_trello_writes(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("Rewe", departments=["Obst & Gemüse", "Backwaren", "Getränke", "Sonstiges"])
    # AI failure during classification -> zero Trello writes
    trello_fail = FakeTrello(
        [Checklist(id="cl1", name="Einkauf", items=[CheckItem(id="1", name="Neu", state="incomplete", pos=100)])]
    )
    svc_fail = SortService(store, trello_fail, FakeAgy(raise_on_classify=True))
    with pytest.raises(AgyError):
        await svc_fail.sort_card("rewe", "card1")
    assert trello_fail.updates == []

    # Invalid learned department list (dropped "Backwaren") -> markets.yaml unchanged, warning recorded
    agy_bad_learn = FakeAgy(
        classify_map={"äpfel": "Obst & Gemüse", "brot": "Backwaren", "cola": "Getränke"},
        learned_order=["Obst & Gemüse", "Getränke", "Sonstiges"],
    )
    cl_init = [
        Checklist(
            id="cl1",
            name="Einkauf",
            items=[
                CheckItem(id="1", name="Äpfel", state="incomplete", pos=100),
                CheckItem(id="2", name="Brot", state="incomplete", pos=200),
                CheckItem(id="3", name="Cola", state="incomplete", pos=300),
            ],
        )
    ]
    await SortService(store, FakeTrello(cl_init), agy_bad_learn, enable_ai_learning=True).sort_card("rewe", "card1")

    cl_moved = [
        Checklist(
            id="cl1",
            name="Einkauf",
            items=[
                CheckItem(id="1", name="Äpfel", state="incomplete", pos=100),
                CheckItem(id="3", name="Cola", state="incomplete", pos=150),
                CheckItem(id="2", name="Brot", state="incomplete", pos=200),
            ],
        )
    ]
    res = await SortService(store, FakeTrello(cl_moved), agy_bad_learn, enable_ai_learning=True).sort_card("rewe", "card1")
    assert res.learning_applied is False
    assert store.get_market("rewe").departments == ["Obst & Gemüse", "Backwaren", "Getränke", "Sonstiges"]
    assert len(res.warnings) == 1


@pytest.mark.asyncio
async def test_hallucinated_department_falls_back_to_sonstiges_without_polluting_cache(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("Rewe", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])
    trello = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Einkauf",
                items=[
                    CheckItem(id="1", name="Geheimartikel", state="incomplete", pos=100),
                    CheckItem(id="2", name="Cola", state="incomplete", pos=200),
                ],
            )
        ]
    )
    agy = FakeAgy(classify_map={"geheimartikel": "Weltraum", "cola": "Getränke"})
    svc = SortService(store, trello, agy, enable_ai_learning=False)

    res = await svc.sort_card("rewe", "card1")

    assert res.newly_classified == 1
    assert len(res.warnings) == 1
    assert "geheimartikel" in res.warnings[0]
    assert "Weltraum" in res.warnings[0]
    assert store.load_item_cache().defaults == {"cola": "Getränke"}
    assert store.load_item_cache().market_overrides == {}
    # Cola (Getränke) moves before Geheimartikel (fallback Sonstiges)
    assert trello.updates == [
        ("card1", "cl1", "2", 100),
        ("card1", "cl1", "1", 200),
    ]
    snapshot = store.get_snapshot("card1", "cl1")
    assert snapshot is not None
    assert [(item.id, item.department) for item in snapshot.items] == [
        ("2", "Getränke"),
        ("1", "Sonstiges"),
    ]


@pytest.mark.asyncio
async def test_safety_validation_failure_in_second_checklist_makes_zero_trello_writes(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("Rewe", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])
    trello = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Erst",
                items=[
                    CheckItem(id="1", name="Cola", state="incomplete", pos=100),
                    CheckItem(id="2", name="Äpfel", state="incomplete", pos=200),
                ],
            ),
            Checklist(
                id="cl2",
                name="Kaputt",
                items=[
                    CheckItem(id="dup", name="Cola", state="incomplete", pos=100),
                    CheckItem(id="dup", name="Äpfel", state="incomplete", pos=200),
                ],
            ),
        ]
    )
    agy = FakeAgy(classify_map={"cola": "Getränke", "äpfel": "Obst & Gemüse"})
    svc = SortService(store, trello, agy, enable_ai_learning=False)

    with pytest.raises(SafetyValidationError):
        await svc.sort_card("rewe", "card1")

    assert trello.updates == []
    assert store.get_snapshot("card1", "cl1") is None
    assert store.get_snapshot("card1", "cl2") is None
