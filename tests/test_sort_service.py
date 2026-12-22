import pytest
from app.models import (
    AgyError,
    CheckItem,
    Checklist,
    ChecklistSnapshot,
    SafetyValidationError,
    SnapshotHeader,
    SnapshotItem,
    TrelloError,
)
from app.sorter import SortService
from app.storage import YamlStore


class FakeTrello:
    def __init__(
        self,
        checklists,
        fail_on_update_call=None,
        fail_on_create_call=None,
        fail_on_delete_call=None,
    ):
        self.checklists = checklists
        self.fail_on_update_call = fail_on_update_call
        self.fail_on_create_call = fail_on_create_call
        self.fail_on_delete_call = fail_on_delete_call
        self._update_attempts = 0
        self._create_attempts = 0
        self._delete_attempts = 0
        self._next_created_id = 1
        self.updates = []
        self.created = []
        self.deleted = []

    def _find_checklist(self, checklist_id):
        for cl in self.checklists:
            if cl.id == checklist_id:
                return cl
        raise AssertionError(f"Unknown checklist {checklist_id}")

    async def get_card_checklists(self, card_id):
        return [
            Checklist(
                id=cl.id,
                name=cl.name,
                items=sorted(
                    [item.model_copy() for item in cl.items],
                    key=lambda item: item.pos,
                ),
            )
            for cl in self.checklists
        ]

    async def create_check_item(self, checklist_id, name, pos="bottom"):
        self._create_attempts += 1
        if (
            self.fail_on_create_call is not None
            and self._create_attempts == self.fail_on_create_call
        ):
            raise TrelloError("simulated create failure")
        cl = self._find_checklist(checklist_id)
        item_id = f"hdr-{self._next_created_id}"
        self._next_created_id += 1
        if isinstance(pos, (int, float)):
            numeric_pos = float(pos)
        else:
            max_pos = max((i.pos for i in cl.items), default=0.0)
            numeric_pos = max_pos + 16384.0
        item = CheckItem(id=item_id, name=name, state="incomplete", pos=numeric_pos)
        cl.items.append(item)
        self.created.append((checklist_id, item_id, name, numeric_pos))
        return item

    async def delete_check_item(self, checklist_id, check_item_id):
        self._delete_attempts += 1
        if (
            self.fail_on_delete_call is not None
            and self._delete_attempts == self.fail_on_delete_call
        ):
            raise TrelloError("simulated delete failure")
        cl = self._find_checklist(checklist_id)
        cl.items = [i for i in cl.items if i.id != check_item_id]
        self.deleted.append((checklist_id, check_item_id))

    async def update_check_item_pos(self, card_id, checklist_id, check_item_id, pos, name=None):
        self._update_attempts += 1
        if (
            self.fail_on_update_call is not None
            and self._update_attempts == self.fail_on_update_call
        ):
            raise TrelloError("simulated mid-loop failure")
        cl = self._find_checklist(checklist_id)
        for idx, item in enumerate(cl.items):
            if item.id == check_item_id:
                cl.items[idx] = item.model_copy(
                    update={"pos": float(pos), **({"name": name} if name is not None else {})}
                )
                break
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
    assert res.total_items == 4
    assert len(trello.created) == 4  # 2 active headers per checklist

    # Second run uses cache -> 0 agy classification calls and 0 Trello mutations
    trello.updates.clear()
    trello.created.clear()
    trello.deleted.clear()
    await svc.sort_card("rewe", "card1")
    assert len(agy.classify_calls) == 1
    assert trello.created == []
    assert trello.deleted == []
    assert trello.updates == []


@pytest.mark.asyncio
async def test_learning_triggers_only_for_same_market_when_enabled_and_valid(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("Rewe", departments=["Obst & Gemüse", "Backwaren", "Getränke", "Sonstiges"])
    store.create_market("Aldi", departments=["Obst & Gemüse", "Backwaren", "Getränke", "Sonstiges"])
    agy = FakeAgy(
        classify_map={"äpfel": "Obst & Gemüse", "brot": "Backwaren", "cola": "Getränke"},
        learned_order=["Obst & Gemüse", "Getränke", "Backwaren", "Sonstiges"],
    )

    # Seed legacy headerless snapshot for Rewe to test fallback AI learning
    legacy_snap = ChecklistSnapshot(
        market_id="rewe",
        items=[
            SnapshotItem(id="1", name="Äpfel", department="Obst & Gemüse"),
            SnapshotItem(id="2", name="Brot", department="Backwaren"),
            SnapshotItem(id="3", name="Cola", department="Getränke"),
        ],
        headers=[],
    )
    store.save_snapshot("card1", "cl1", legacy_snap)
    cache = store.load_item_cache()
    rewe = store.get_market("rewe")
    store.record_item_department(cache, rewe, "äpfel", "Obst & Gemüse")
    store.record_item_department(cache, rewe, "brot", "Backwaren")
    store.record_item_department(cache, rewe, "cola", "Getränke")
    store.save_item_cache(cache)

    # User moves Cola between Äpfel and Brot; switching to Aldi must NOT trigger learning
    def make_moved_cl():
        return [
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

    svc_aldi = SortService(store, FakeTrello(make_moved_cl()), agy, enable_ai_learning=True)
    res_aldi = await svc_aldi.sort_card("aldi", "card1")
    assert res_aldi.learning_applied is False
    assert len(agy.learn_calls) == 0

    # Reset legacy headerless snapshot to Rewe and verify ENABLE_AI_LEARNING=false skips learning
    store.save_snapshot("card1", "cl1", legacy_snap)
    svc_disabled = SortService(store, FakeTrello(make_moved_cl()), agy, enable_ai_learning=False)
    res_disabled = await svc_disabled.sort_card("rewe", "card1")
    assert res_disabled.learning_applied is False
    assert len(agy.learn_calls) == 0

    # With ENABLE_AI_LEARNING=true and same market Rewe -> learns new order & persists
    store.save_snapshot("card1", "cl1", legacy_snap)
    svc_learn = SortService(store, FakeTrello(make_moved_cl()), agy, enable_ai_learning=True)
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
    store.save_snapshot(
        "card1",
        "cl1",
        ChecklistSnapshot(
            market_id="rewe",
            items=[
                SnapshotItem(id="1", name="Äpfel", department="Obst & Gemüse"),
                SnapshotItem(id="2", name="Brot", department="Backwaren"),
                SnapshotItem(id="3", name="Cola", department="Getränke"),
            ],
            headers=[],
        ),
    )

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
    # Cola (Getränke) + its header move before Geheimartikel (fallback Sonstiges) + its header
    final_names = [i.name for i in sorted(trello.checklists[0].items, key=lambda i: i.pos)]
    assert final_names == [
        "--- Getränke ------------",
        "Cola",
        "--- Sonstiges ------------",
        "Geheimartikel",
    ]
    snapshot = store.get_snapshot("card1", "cl1")
    assert snapshot is not None
    assert [(item.id, item.department) for item in snapshot.items] == [
        ("2", "Getränke"),
        ("1", "Sonstiges"),
    ]
    assert [h.department for h in snapshot.headers] == ["Getränke", "Sonstiges"]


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


@pytest.mark.asyncio
async def test_learning_and_cache_not_persisted_when_classify_fails(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market(
        "Rewe", departments=["Obst & Gemüse", "Backwaren", "Getränke", "Sonstiges"]
    )
    store.save_snapshot(
        "card1",
        "cl1",
        ChecklistSnapshot(
            market_id="rewe",
            items=[
                SnapshotItem(id="1", name="Äpfel", department="Obst & Gemüse"),
                SnapshotItem(id="2", name="Brot", department="Backwaren"),
                SnapshotItem(id="3", name="Cola", department="Getränke"),
            ],
            headers=[],
        ),
    )
    cache = store.load_item_cache()
    rewe = store.get_market("rewe")
    store.record_item_department(cache, rewe, "äpfel", "Obst & Gemüse")
    store.record_item_department(cache, rewe, "brot", "Backwaren")
    store.record_item_department(cache, rewe, "cola", "Getränke")
    store.save_item_cache(cache)

    markets_before = store.markets_path.read_text(encoding="utf-8")
    cache_before = store.item_cache_path.read_text(encoding="utf-8")
    snapshots_before = store.snapshots_path.read_text(encoding="utf-8")

    # User moved Cola between Äpfel and Brot, and added an unknown item
    cl_next = [
        Checklist(
            id="cl1",
            name="Einkauf",
            items=[
                CheckItem(id="1", name="Äpfel", state="incomplete", pos=100),
                CheckItem(id="3", name="Cola", state="incomplete", pos=150),
                CheckItem(id="2", name="Brot", state="incomplete", pos=200),
                CheckItem(id="4", name="Neues Produkt", state="incomplete", pos=300),
            ],
        )
    ]
    trello_next = FakeTrello(cl_next)
    agy_fail = FakeAgy(
        learned_order=["Obst & Gemüse", "Getränke", "Backwaren", "Sonstiges"],
        raise_on_classify=True,
    )
    svc = SortService(store, trello_next, agy_fail, enable_ai_learning=True)

    with pytest.raises(AgyError):
        await svc.sort_card("rewe", "card1")

    assert len(agy_fail.learn_calls) == 1
    assert len(agy_fail.classify_calls) == 1
    assert trello_next.updates == []
    assert store.markets_path.read_text(encoding="utf-8") == markets_before
    assert store.item_cache_path.read_text(encoding="utf-8") == cache_before
    assert store.snapshots_path.read_text(encoding="utf-8") == snapshots_before


@pytest.mark.asyncio
async def test_safety_validation_failure_defers_learning_and_cache_writes(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market(
        "Rewe", departments=["Obst & Gemüse", "Backwaren", "Getränke", "Sonstiges"]
    )
    store.save_snapshot(
        "card1",
        "cl1",
        ChecklistSnapshot(
            market_id="rewe",
            items=[
                SnapshotItem(id="1", name="Äpfel", department="Obst & Gemüse"),
                SnapshotItem(id="2", name="Brot", department="Backwaren"),
                SnapshotItem(id="3", name="Cola", department="Getränke"),
            ],
            headers=[],
        ),
    )
    cache = store.load_item_cache()
    rewe = store.get_market("rewe")
    store.record_item_department(cache, rewe, "äpfel", "Obst & Gemüse")
    store.record_item_department(cache, rewe, "brot", "Backwaren")
    store.record_item_department(cache, rewe, "cola", "Getränke")
    store.save_item_cache(cache)

    markets_before = store.markets_path.read_text(encoding="utf-8")
    cache_before = store.item_cache_path.read_text(encoding="utf-8")
    snapshots_before = store.snapshots_path.read_text(encoding="utf-8")

    cl_next = [
        Checklist(
            id="cl1",
            name="Einkauf",
            items=[
                CheckItem(id="1", name="Äpfel", state="incomplete", pos=100),
                CheckItem(id="3", name="Cola", state="incomplete", pos=150),
                CheckItem(id="2", name="Brot", state="incomplete", pos=200),
            ],
        ),
        Checklist(
            id="cl2",
            name="Kaputt",
            items=[
                CheckItem(id="dup", name="Neuer Artikel", state="incomplete", pos=100),
                CheckItem(id="dup", name="Cola", state="incomplete", pos=200),
            ],
        ),
    ]
    trello_next = FakeTrello(cl_next)
    agy_next = FakeAgy(
        classify_map={"neuer artikel": "Getränke"},
        learned_order=["Obst & Gemüse", "Getränke", "Backwaren", "Sonstiges"],
    )
    svc = SortService(store, trello_next, agy_next, enable_ai_learning=True)

    with pytest.raises(SafetyValidationError):
        await svc.sort_card("rewe", "card1")

    assert len(agy_next.learn_calls) == 1
    assert len(agy_next.classify_calls) == 1
    assert trello_next.updates == []
    assert store.markets_path.read_text(encoding="utf-8") == markets_before
    assert store.item_cache_path.read_text(encoding="utf-8") == cache_before
    assert store.snapshots_path.read_text(encoding="utf-8") == snapshots_before


@pytest.mark.asyncio
async def test_mid_put_trello_error_invalidates_modified_checklist_snapshots(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("Rewe", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])
    agy = FakeAgy(classify_map={"cola": "Getränke", "äpfel": "Obst & Gemüse"})

    def make_unsorted_checklists():
        return [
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
                name="Zweit",
                items=[
                    CheckItem(id="3", name="Cola", state="incomplete", pos=100),
                    CheckItem(id="4", name="Äpfel", state="incomplete", pos=200),
                ],
            ),
            Checklist(
                id="cl3",
                name="Dritt",
                items=[
                    CheckItem(id="5", name="Cola", state="incomplete", pos=100),
                    CheckItem(id="6", name="Äpfel", state="incomplete", pos=200),
                ],
            ),
        ]

    # Seed snapshots for all three checklists
    await SortService(
        store, FakeTrello(make_unsorted_checklists()), agy, enable_ai_learning=False
    ).sort_card("rewe", "card1")
    snap_cl3_before = store.get_snapshot("card1", "cl3")
    assert store.get_snapshot("card1", "cl1") is not None
    assert store.get_snapshot("card1", "cl2") is not None
    assert snap_cl3_before is not None

    # cl1 gets creates + PUTs; fail during cl2's 1st PUT so cl1 and cl2 are invalidated, cl3 untouched
    trello_fail = FakeTrello(make_unsorted_checklists(), fail_on_update_call=5)
    svc = SortService(store, trello_fail, agy, enable_ai_learning=False)

    with pytest.raises(TrelloError):
        await svc.sort_card("rewe", "card1")

    assert store.get_snapshot("card1", "cl1") is None
    assert store.get_snapshot("card1", "cl2") is None
    assert store.get_snapshot("card1", "cl3") == snap_cl3_before


@pytest.mark.asyncio
async def test_sort_creates_active_headers_and_second_sort_reuses_ids(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("Rewe", departments=["Obst & Gemüse", "Tiefkühl", "Getränke", "Sonstiges"])
    trello = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Einkauf",
                items=[
                    CheckItem(id="i1", name="Cola", state="incomplete", pos=100),
                    CheckItem(id="i2", name="Äpfel", state="complete", pos=200),
                ],
            )
        ]
    )
    agy = FakeAgy(classify_map={"cola": "Getränke", "äpfel": "Obst & Gemüse"})
    svc = SortService(store, trello, agy, enable_ai_learning=True)

    res1 = await svc.sort_card("rewe", "card1")
    assert res1.total_items == 2
    ordered1 = sorted(trello.checklists[0].items, key=lambda i: i.pos)
    assert [i.name for i in ordered1] == [
        "--- Obst & Gemüse ------------",
        "Äpfel",
        "--- Getränke ------------",
        "Cola",
    ]
    assert ordered1[1].state == "complete"
    header_ids_first = [ordered1[0].id, ordered1[2].id]

    trello.created.clear()
    trello.deleted.clear()
    trello.updates.clear()
    res2 = await svc.sort_card("rewe", "card1")
    assert res2.total_items == 2
    assert trello.created == []
    assert trello.deleted == []
    assert trello.updates == []
    ordered2 = sorted(trello.checklists[0].items, key=lambda i: i.pos)
    assert [ordered2[0].id, ordered2[2].id] == header_ids_first


@pytest.mark.asyncio
async def test_split_category_in_trello_creates_new_departments_and_reclassifies(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("HIT", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])
    trello = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Einkauf",
                items=[
                    CheckItem(id="i1", name="Ananas", state="incomplete", pos=100),
                    CheckItem(id="i2", name="Paprika", state="incomplete", pos=200),
                    CheckItem(id="i3", name="Cola", state="incomplete", pos=300),
                ],
            )
        ]
    )
    agy = FakeAgy(
        classify_map={
            "ananas": "Obst & Gemüse",
            "paprika": "Obst & Gemüse",
            "cola": "Getränke",
        }
    )
    svc = SortService(store, trello, agy, enable_ai_learning=True)
    await svc.sort_card("hit", "card1")

    # User renames "--- Obst & Gemüse ------------" to "--- Gemüse" (leaving Ananas physically under Gemüse!)
    # and adds "--- Obst" at the bottom -> AI must reclassify ALL items cleanly without trusting position!
    cl = trello.checklists[0]
    for idx, item in enumerate(cl.items):
        if item.name == "--- Obst & Gemüse ------------":
            cl.items[idx] = item.model_copy(update={"name": "--- Gemüse"})
    cl.items.append(CheckItem(id="u_obst", name="--- Obst", state="incomplete", pos=90000))

    agy2 = FakeAgy(classify_map={"ananas": "Obst", "paprika": "Gemüse", "cola": "Getränke"})
    res2 = await SortService(store, trello, agy2, enable_ai_learning=True).sort_card("hit", "card1")
    assert res2.learning_applied is True
    assert len(agy2.classify_calls) == 1
    assert set(agy2.classify_calls[0][0]) == {"ananas", "paprika"}
    assert store.get_market("hit").departments == ["Gemüse", "Getränke", "Obst", "Sonstiges"]
    ordered = [i.name for i in sorted(trello.checklists[0].items, key=lambda i: i.pos)]
    assert ordered == [
        "--- Gemüse ------------",
        "Paprika",
        "--- Getränke ------------",
        "Cola",
        "--- Obst ------------",
        "Ananas",
    ]
    assert store.load_item_cache().market_overrides["hit"]["ananas"] == "Obst"
    assert store.load_item_cache().market_overrides["hit"]["paprika"] == "Gemüse"


@pytest.mark.asyncio
async def test_moving_header_reorders_market_without_ai_call(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("HIT", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])
    trello = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Einkauf",
                items=[
                    CheckItem(id="i1", name="Äpfel", state="incomplete", pos=100),
                    CheckItem(id="i2", name="Cola", state="incomplete", pos=200),
                ],
            )
        ]
    )
    agy = FakeAgy(classify_map={"äpfel": "Obst & Gemüse", "cola": "Getränke"})
    svc = SortService(store, trello, agy, enable_ai_learning=True)
    await svc.sort_card("hit", "card1")

    # Drag "--- Getränke ------------" header above "--- Obst & Gemüse ------------"
    for idx, item in enumerate(trello.checklists[0].items):
        if item.name == "--- Getränke ------------":
            trello.checklists[0].items[idx] = item.model_copy(update={"pos": 1.0})

    res = await svc.sort_card("hit", "card1")
    assert res.learning_applied is True
    assert len(agy.learn_calls) == 0
    assert store.get_market("hit").departments == ["Getränke", "Obst & Gemüse", "Sonstiges"]
    ordered = [i.name for i in sorted(trello.checklists[0].items, key=lambda i: i.pos)]
    assert ordered == [
        "--- Getränke ------------",
        "Cola",
        "--- Obst & Gemüse ------------",
        "Äpfel",
    ]


@pytest.mark.asyncio
async def test_moving_item_under_other_header_saves_market_override(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("HIT", departments=["Konserven & Gewürze", "Kühlregal", "Sonstiges"])
    trello = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Einkauf",
                items=[
                    CheckItem(id="i1", name="Mais", state="incomplete", pos=100),
                    CheckItem(id="i2", name="Käse", state="incomplete", pos=200),
                ],
            )
        ]
    )
    agy = FakeAgy(classify_map={"mais": "Konserven & Gewürze", "käse": "Kühlregal"})
    svc = SortService(store, trello, agy, enable_ai_learning=True)
    await svc.sort_card("hit", "card1")

    # Drag Mais below "--- Kühlregal"
    max_pos = max(i.pos for i in trello.checklists[0].items)
    for idx, item in enumerate(trello.checklists[0].items):
        if item.id == "i1":
            trello.checklists[0].items[idx] = item.model_copy(update={"pos": max_pos + 100.0})

    await svc.sort_card("hit", "card1")
    assert len(agy.learn_calls) == 0
    assert store.load_item_cache().market_overrides["hit"]["mais"] == "Kühlregal"
    ordered = [i.name for i in sorted(trello.checklists[0].items, key=lambda i: i.pos)]
    assert ordered == ["--- Kühlregal ------------", "Käse", "Mais"]


@pytest.mark.asyncio
async def test_market_switch_ignores_previous_market_headers_and_replaces_them(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("Rewe", departments=["Bio-Ecke", "Getränke", "Sonstiges"])
    store.create_market("Aldi", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])
    trello = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Einkauf",
                items=[
                    CheckItem(id="i1", name="Äpfel", state="incomplete", pos=100),
                    CheckItem(id="i2", name="Cola", state="incomplete", pos=200),
                ],
            )
        ]
    )
    agy_rewe = FakeAgy(classify_map={"äpfel": "Bio-Ecke", "cola": "Getränke"})
    await SortService(store, trello, agy_rewe).sort_card("rewe", "card1")

    # Switch to Aldi while "--- Bio-Ecke" is still on the checklist
    agy_aldi = FakeAgy(classify_map={"äpfel": "Obst & Gemüse", "cola": "Getränke"})
    res_aldi = await SortService(store, trello, agy_aldi).sort_card("aldi", "card1")
    assert res_aldi.learning_applied is False
    assert store.get_market("aldi").departments == ["Obst & Gemüse", "Getränke", "Sonstiges"]
    ordered = [i.name for i in sorted(trello.checklists[0].items, key=lambda i: i.pos)]
    assert ordered == [
        "--- Obst & Gemüse ------------",
        "Äpfel",
        "--- Getränke ------------",
        "Cola",
    ]


@pytest.mark.asyncio
async def test_standalone_triple_dash_preserved_as_shopping_item(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("Rewe", departments=["Getränke", "Sonstiges"])
    trello = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Einkauf",
                items=[
                    CheckItem(id="i1", name="---", state="incomplete", pos=100),
                    CheckItem(id="i2", name="Cola", state="incomplete", pos=200),
                ],
            )
        ]
    )
    agy = FakeAgy(classify_map={"---": "Sonstiges", "cola": "Getränke"})
    res = await SortService(store, trello, agy).sort_card("rewe", "card1")
    assert res.total_items == 2
    assert trello.deleted == []
    item_ids = {i.id for i in trello.checklists[0].items}
    assert "i1" in item_ids


@pytest.mark.asyncio
async def test_mid_create_trello_error_invalidates_snapshot(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("Rewe", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])
    agy = FakeAgy(classify_map={"äpfel": "Obst & Gemüse", "cola": "Getränke"})
    store.save_snapshot(
        "card1",
        "cl1",
        ChecklistSnapshot(
            market_id="rewe",
            items=[SnapshotItem(id="i1", name="Äpfel", department="Obst & Gemüse")],
            headers=[],
        ),
    )
    trello = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Einkauf",
                items=[
                    CheckItem(id="i1", name="Äpfel", state="incomplete", pos=100),
                    CheckItem(id="i2", name="Cola", state="incomplete", pos=200),
                ],
            )
        ],
        fail_on_create_call=2,
    )
    with pytest.raises(TrelloError):
        await SortService(store, trello, agy).sort_card("rewe", "card1")
    assert store.get_snapshot("card1", "cl1") is None


@pytest.mark.asyncio
async def test_mid_delete_trello_error_during_market_switch_preserves_switch_guard_on_retry(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("Rewe", departments=["Alt-1", "Bio-Ecke", "Sonstiges"])
    store.create_market("Aldi", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])
    trello = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Einkauf",
                items=[
                    CheckItem(id="i1", name="Äpfel", state="incomplete", pos=100),
                    CheckItem(id="i2", name="Cola", state="incomplete", pos=200),
                ],
            )
        ]
    )
    agy_rewe = FakeAgy(classify_map={"äpfel": "Alt-1", "cola": "Bio-Ecke"})
    await SortService(store, trello, agy_rewe).sort_card("rewe", "card1")

    # Switch to Aldi, fail on 2nd delete so "--- Bio-Ecke" remains on the checklist
    trello.fail_on_delete_call = 2
    agy_aldi = FakeAgy(classify_map={"äpfel": "Obst & Gemüse", "cola": "Getränke"})
    with pytest.raises(TrelloError):
        await SortService(store, trello, agy_aldi).sort_card("aldi", "card1")

    # Retry switch to Aldi -> leftover "--- Bio-Ecke" MUST NOT be adopted into Aldi!
    trello.fail_on_delete_call = None
    res_retry = await SortService(store, trello, agy_aldi).sort_card("aldi", "card1")
    assert res_retry.learning_applied is False
    assert store.get_market("aldi").departments == ["Obst & Gemüse", "Getränke", "Sonstiges"]
    ordered = [i.name for i in sorted(trello.checklists[0].items, key=lambda i: i.pos)]
    assert ordered == [
        "--- Obst & Gemüse ------------",
        "Äpfel",
        "--- Getränke ------------",
        "Cola",
    ]


@pytest.mark.asyncio
async def test_end_to_end_review_focus_edge_cases(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("Rewe", departments=["Obst", "Getränke", "Sonstiges"])
    trello = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Einkauf",
                items=[
                    CheckItem(id="h1", name="---Obst", state="incomplete", pos=10),
                    CheckItem(id="i1", name="Äpfel", state="incomplete", pos=20),
                    CheckItem(id="h2", name="--- obst", state="incomplete", pos=30),
                    CheckItem(id="i2", name="Birnen", state="incomplete", pos=40),
                    CheckItem(id="i_dash", name="---   ", state="incomplete", pos=50),
                ],
            )
        ]
    )
    agy = FakeAgy(classify_map={"äpfel": "Obst", "birnen": "Obst", "---": "Sonstiges", "milch": "Getränke"})
    svc = SortService(store, trello, agy)
    res1 = await svc.sort_card("rewe", "card1")
    assert res1.total_items == 3
    # Duplicate "--- obst" deleted, first "---Obst" reused and normalized to "--- Obst", "---   " preserved
    assert ("cl1", "h2") in trello.deleted
    ordered1 = sorted(trello.checklists[0].items, key=lambda i: i.pos)
    assert [i.name for i in ordered1] == [
        "--- Obst ------------",
        "Äpfel",
        "Birnen",
        "--- Sonstiges ------------",
        "---   ",
    ]
    assert ordered1[0].id == "h1"

    # Append brand-new item "Milch" at bottom below "--- Sonstiges" -> classified by AI, NOT cached as Sonstiges
    trello.checklists[0].items.append(
        CheckItem(id="i_new", name="Milch", state="incomplete", pos=999999.0)
    )
    await svc.sort_card("rewe", "card1")
    assert store.load_item_cache().defaults["milch"] == "Getränke"


@pytest.mark.asyncio
async def test_ui_department_edit_takes_precedence_over_stale_trello_headers_and_only_reclassifies_removed_category(
    tmp_path,
):
    store = YamlStore(tmp_path)
    store.create_market("HIT", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])
    trello = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Einkauf",
                items=[
                    CheckItem(id="i1", name="Ananas", state="incomplete", pos=100),
                    CheckItem(id="i2", name="Cola", state="incomplete", pos=200),
                ],
            )
        ]
    )
    agy1 = FakeAgy(classify_map={"ananas": "Obst & Gemüse", "cola": "Getränke"})
    await SortService(store, trello, agy1, enable_ai_learning=True).sort_card("hit", "card1")

    # Edit HIT categories in UI: reorder Getränke first and rename Obst & Gemüse -> Obst
    store.replace_market_departments("hit", ["Getränke", "Obst", "Sonstiges"])

    # Next sort while Trello still has stale "--- Obst & Gemüse ------------" above "--- Getränke ------------"
    agy2 = FakeAgy(classify_map={"ananas": "Obst", "cola": "Getränke"})
    res2 = await SortService(store, trello, agy2, enable_ai_learning=True).sort_card("hit", "card1")
    assert res2.learning_applied is False
    assert store.get_market("hit").departments == ["Getränke", "Obst", "Sonstiges"]
    assert len(agy2.classify_calls) == 1
    assert agy2.classify_calls[0][0] == ["ananas"]  # cola stays cached in Getränke
    ordered = [i.name for i in sorted(trello.checklists[0].items, key=lambda i: i.pos)]
    assert ordered == [
        "--- Getränke ------------",
        "Cola",
        "--- Obst ------------",
        "Ananas",
    ]

    # Subsequent Trello header drag works normally again
    for idx, item in enumerate(trello.checklists[0].items):
        if item.name == "--- Obst ------------":
            trello.checklists[0].items[idx] = item.model_copy(update={"pos": 1.0})
    res3 = await SortService(store, trello, agy2, enable_ai_learning=True).sort_card("hit", "card1")
    assert res3.learning_applied is True
    assert store.get_market("hit").departments == ["Obst", "Getränke", "Sonstiges"]


@pytest.mark.asyncio
async def test_mid_sort_trello_error_after_ui_edit_preserves_guard_on_retry(tmp_path):
    store = YamlStore(tmp_path)
    store.create_market("HIT", departments=["Obst & Gemüse", "Getränke", "Sonstiges"])
    trello = FakeTrello(
        [
            Checklist(
                id="cl1",
                name="Einkauf",
                items=[
                    CheckItem(id="i1", name="Ananas", state="incomplete", pos=100),
                    CheckItem(id="i2", name="Cola", state="incomplete", pos=200),
                ],
            )
        ]
    )
    agy1 = FakeAgy(classify_map={"ananas": "Obst & Gemüse", "cola": "Getränke"})
    await SortService(store, trello, agy1, enable_ai_learning=True).sort_card("hit", "card1")

    # Remove Obst & Gemüse in UI
    store.replace_market_departments("hit", ["Getränke", "Sonstiges"])

    # Fail during delete of stale "--- Obst & Gemüse ------------"
    trello.fail_on_delete_call = 1
    agy2 = FakeAgy(classify_map={"ananas": "Sonstiges", "cola": "Getränke"})
    with pytest.raises(TrelloError):
        await SortService(store, trello, agy2, enable_ai_learning=True).sort_card("hit", "card1")

    # Retry -> stale "--- Obst & Gemüse ------------" MUST NOT be re-adopted into HIT
    trello.fail_on_delete_call = None
    res_retry = await SortService(store, trello, agy2, enable_ai_learning=True).sort_card("hit", "card1")
    assert res_retry.learning_applied is False
    assert store.get_market("hit").departments == ["Getränke", "Sonstiges"]
    ordered = [i.name for i in sorted(trello.checklists[0].items, key=lambda i: i.pos)]
    assert ordered == [
        "--- Getränke ------------",
        "Cola",
        "--- Sonstiges ------------",
        "Ananas",
    ]
