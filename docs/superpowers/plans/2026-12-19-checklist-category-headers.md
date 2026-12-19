# Checklist Category Headers & Dynamic Departments Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Render `--- <Kategorie>` headers above active categories on Trello checklists and deterministically sync user-added, renamed, deleted, reordered headers and reassigned items to the selected market.

**Architecture:** Extend `ChecklistSnapshot` with header tracking, add create/delete/rename-capable check-item methods to `TrelloClient`, isolate header parsing, market reconciliation, and in-place header sync planning in a new pure module `app/headers.py`, and integrate it into `SortService.sort_card` in `app/sorter.py` while keeping real shopping items strictly non-destructively protected.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, httpx, PyYAML, pytest (Docker-only test runner: `docker compose build && docker compose run --rm --no-deps app pytest -v`).

**Spec:** [docs/superpowers/specs/2026-12-19-checklist-category-headers-design.md](file:///apps/docs/superpowers/specs/2026-12-19-checklist-category-headers-design.md)

## Global Constraints

- Docker-only workflow: tests run inside Docker via `docker compose build && docker compose run --rm --no-deps app pytest -v`.
- Header input pattern: `^---\s*(.+?)\s*$` (trimmed, non-empty name after `---`); canonical output format: `--- <Kategorie>`, state `incomplete`.
- Real shopping items (non-headers) must NEVER be created, deleted, renamed, or have their checked/unchecked state changed.
- Only active (non-empty) categories appear as `--- <Kategorie>` headers on the checklist.
- Department and item-override changes are strictly scoped to the selected `market_id`; on a market switch (`snapshot.market_id != market.id`), NO `--- …` headers are adopted into the newly selected market.
- `ChecklistSortSummary.total_items` and `SortResult.total_items` count only real shopping items (excluding headers).

## Review Focus

1. Standalone `---` or `---   ` item on a checklist is NOT recognized as a header and remains protected as a normal shopping item.
2. Duplicate headers on the same checklist (including case variants like `--- Obst` and `--- obst`) collapse to the first header's ID, assign items under both to the same category, and delete only the duplicate header.
3. Deleting every visible header on a checklist never leaves `market.departments` empty (at least `"Sonstiges"` survives).
4. A newly added shopping item appended at the bottom of a checklist (physically below the last `--- <Kategorie>` header) is classified via cache/AI, NOT blindly cached under the last header.
5. Switching from Market A to Market B while Market A's custom `--- …` headers are still on the checklist adopts zero new departments into Market B and replaces non-matching headers with Market B's active headers.

---

### Task 1: Snapshot Header Model & Backward-Compatible Storage

**Files:**
- Modify: `app/models.py:74-83`
- Test: `tests/test_storage.py`

**Interfaces:**
- Consumes: existing `ChecklistSnapshot` and `YamlStore.{get_snapshot,save_snapshot}`
- Produces:
  - `app.models.SnapshotHeader(id: str, department: str)`
  - `app.models.ChecklistSnapshot(market_id: str, items: list[SnapshotItem], headers: list[SnapshotHeader] = Field(default_factory=list))`

- [ ] **Step 1: Write the failing test in `tests/test_storage.py`**

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_storage.py -k test_snapshot_headers_roundtrip_and_legacy_backward_compat -v`
Expected: FAIL with `ImportError` for `SnapshotHeader`

- [ ] **Step 3: Add `SnapshotHeader` and extend `ChecklistSnapshot` in `app/models.py`**

Add `class SnapshotHeader(BaseModel)` with `id: str` and `department: str`, and add `headers: list[SnapshotHeader] = Field(default_factory=list)` to `ChecklistSnapshot`.

- [ ] **Step 4: Run tests to verify pass**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_storage.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/models.py tests/test_storage.py
git commit -m "feat: add SnapshotHeader to ChecklistSnapshot with legacy compat"
```

---

### Task 2: TrelloClient Check-Item Create, Delete, and Optional Name Update

**Files:**
- Modify: `app/trello_client.py:182-198`
- Test: `tests/test_trello_client.py`

**Interfaces:**
- Consumes: `TrelloClient._request_json`, `CheckItem`, `TrelloError`
- Produces:
  - `async def TrelloClient.create_check_item(self, checklist_id: str, name: str, pos: float | str = "bottom") -> CheckItem`
  - `async def TrelloClient.delete_check_item(self, checklist_id: str, check_item_id: str) -> None`
  - `async def TrelloClient.update_check_item_pos(self, card_id: str, checklist_id: str, check_item_id: str, pos: float, name: str | None = None) -> None`

- [ ] **Step 1: Write failing tests in `tests/test_trello_client.py`**

```python
@pytest.mark.asyncio
async def test_create_check_item_sends_post_and_parses_check_item():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["name"] = request.url.params["name"]
        captured["pos"] = request.url.params["pos"]
        return httpx.Response(
            200,
            json={"id": "h1", "name": "--- Obst", "state": "incomplete", "pos": 16384.0},
        )

    client = TrelloClient("k", "t", transport=httpx.MockTransport(handler))
    item = await client.create_check_item("cl1", "--- Obst", pos=16384.0)
    await client.aclose()
    assert captured == {
        "method": "POST",
        "path": "/1/checklists/cl1/checkItems",
        "name": "--- Obst",
        "pos": "16384.0",
    }
    assert item == CheckItem(id="h1", name="--- Obst", state="incomplete", pos=16384.0)


@pytest.mark.asyncio
async def test_delete_check_item_sends_delete_request():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        return httpx.Response(200, json={"limits": {}})

    client = TrelloClient("k", "t", transport=httpx.MockTransport(handler))
    await client.delete_check_item("cl1", "h1")
    await client.aclose()
    assert captured == {
        "method": "DELETE",
        "path": "/1/checklists/cl1/checkItems/h1",
    }


@pytest.mark.asyncio
async def test_update_check_item_pos_includes_optional_name():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["pos"] = request.url.params["pos"]
        captured["name"] = request.url.params.get("name")
        return httpx.Response(200, json={"id": "h1", "pos": 32768})

    client = TrelloClient("k", "t", transport=httpx.MockTransport(handler))
    await client.update_check_item_pos("card1", "cl1", "h1", 32768.0, name="--- Obst")
    await client.aclose()
    assert captured == {
        "method": "PUT",
        "path": "/1/cards/card1/checklist/cl1/checkItem/h1",
        "pos": "32768.0",
        "name": "--- Obst",
    }
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_trello_client.py -v`
Expected: FAIL with `AttributeError` / `TypeError`

- [ ] **Step 3: Implement `create_check_item`, `delete_check_item`, and optional `name` param in `app/trello_client.py`**

- `create_check_item`: `POST checklists/{quote(checklist_id, safe='')}/checkItems` with `params={"name": name, "pos": pos}`; validate returned dict into `CheckItem` (raising `TrelloError` on malformed payload).
- `delete_check_item`: `DELETE checklists/{quote(checklist_id, safe='')}/checkItems/{quote(check_item_id, safe='')}`.
- `update_check_item_pos`: add `name: str | None = None`; include `"name": name` in `params` only when `name is not None`.

- [ ] **Step 4: Run tests to verify pass**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_trello_client.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/trello_client.py tests/test_trello_client.py
git commit -m "feat: add check item create, delete, and rename support to TrelloClient"
```

---

### Task 3: Header Parsing, Section Mapping, and Deterministic Market Reconciliation (`app/headers.py`)

**Files:**
- Create: `app/headers.py`
- Test: `tests/test_headers.py`

**Interfaces:**
- Consumes:
  - `app.models.{CheckItem, Checklist, ChecklistSnapshot, ItemCache, Market, SafetyValidationError}`
  - `app.normalizer.normalize_item_name`
  - `app.storage.YamlStore.record_item_department`
- Produces:
  - `parse_header_name(name: str) -> str | None`
  - `format_header_name(department: str) -> str`
  - `partition_checklist_items(items: list[CheckItem]) -> tuple[list[CheckItem], list[CheckItem]]`
  - `build_observed_sections(items: list[CheckItem]) -> dict[str, str | None]`
  - `resolve_department_name(raw_name: str, departments: list[str]) -> str | None`
  - `@dataclass class HeaderReconcileResult(departments: list[str], market_changed: bool, cache_dirty: bool, newly_added_departments: set[str], deleted_departments: set[str])`
  - `reconcile_market_from_headers(market: Market, checklists: list[Checklist], snapshots_by_cl: dict[str, ChecklistSnapshot | None], cache: ItemCache, record_item_department: Callable[[ItemCache, Market, str, str], None]) -> HeaderReconcileResult`

- [ ] **Step 1: Write failing tests in `tests/test_headers.py`**

Cover all parsing, reconciliation, and Review Focus cases:
- `test_parse_and_format_header_name`: `"--- Obst"` -> `"Obst"`, `"---Obst"` -> `"Obst"`, `"  ---  Obst & Gemüse  "` -> `"Obst & Gemüse"`, `"---"` -> `None`, `"---   "` -> `None`, `"Äpfel"` -> `None`; `format_header_name("Obst") == "--- Obst"`.
- `test_build_observed_sections_maps_items_below_headers_and_handles_duplicates`: items above first header map to `None`; items under `--- Obst` and duplicate `--- obst` map to `"Obst"` / `"obst"`.
- `test_reconcile_adds_new_department_at_neighbor_position_and_case_dedups`: adding `--- Obst` between `--- Backwaren` and `--- Kühlregal` inserts `"Obst"` right after `"Backwaren"`; adding `--- backwaren` does NOT create a duplicate.
- `test_reconcile_market_switch_adopts_zero_headers`: when `snapshot.market_id != market.id` and checklist has `--- CustomA`, `result.departments == market.departments` and `result.market_changed is False`.
- `test_reconcile_renames_header_and_merges_when_target_exists`:
  - renaming header ID `h1` from `"Obst & Gemüse"` to `"Gemüse"` replaces in-place and rewrites `market_overrides[market.id]` + items under `h1`;
  - renaming header ID `h1` from `"Obst"` to already-existing `"Obst & Gemüse"` removes `"Obst"`, rewrites overrides to `"Obst & Gemüse"`, and keeps `"Obst & Gemüse"` once.
- `test_reconcile_deletes_missing_snapshot_header_and_guards_empty_departments`:
  - removing displayed header `"Obst & Gemüse"` removes it from `departments` and clears its `market_overrides[market.id]`, while leaving hidden/inactive `"Tiefkühl"` untouched;
  - removing ALL visible headers when they are the only departments leaves `["Sonstiges"]`.
- `test_reconcile_reorders_visible_departments_preserving_hidden_slots`:
  - `departments = ["A", "Hidden", "B", "C"]`, headers on checklist are `[C, A]` -> `result.departments == ["C", "Hidden", "B", "A"]`.
- `test_reconcile_item_reassignment_rules`:
  - existing snapshot item dragged under different existing header -> recorded via `record_item_department`;
  - brand-new item (not in snapshot) at bottom below last header -> NOT recorded;
  - snapshot item whose old department was just deleted and which slid under a *pre-existing* header -> NOT recorded (left for AI reclassification);
  - snapshot item whose old department was just deleted and which now sits under a *newly added* header (e.g. `--- Obst`) -> recorded under `"Obst"`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_headers.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.headers'`

- [ ] **Step 3: Implement parsing and `reconcile_market_from_headers` in `app/headers.py`**

Key algorithm details pinned by the spec:
1. `parse_header_name` matches `^---\s*(.+?)\s*$` on `name.strip()` and returns group 1 or `None`.
2. In `reconcile_market_from_headers`:
   - Collect per-checklist `is_market_switch = snapshot is not None and snapshot.market_id != market.id` and `is_same_market = snapshot is not None and snapshot.market_id == market.id`.
   - Step 1 (Renames, same-market checklists only): match `SnapshotHeader.id` still present as header with changed parsed name (case-insensitive or exact casing update). Rename in-place or merge if target already exists; rewrite `cache.market_overrides[market.id]` from `old_dept` to `new_dept` and record overrides for snapshot items of `old_dept` still under that header.
   - Step 2 (Additions, only checklists with `not is_market_switch`): insert unknown header names at neighbor position (after preceding known header, else before following known header, else before `"Sonstiges"` or at end). Track `newly_added_departments`.
   - Step 3 (Deletions, same-market checklists only): any `SnapshotHeader.department` that was not renamed and is absent from all headers across all checklists on the card is removed from `departments` (guard: if `departments` would become empty, keep `["Sonstiges"]`), and remove stale `cache.market_overrides[market.id]` entries pointing to it. Track `deleted_departments`.
   - Step 4 (Reordering, same-market checklists only): for each same-market checklist, take unique resolved known departments in checklist header order; if their relative order differs from their current order in `departments`, replace those exact slot indices in `departments` with the observed order.
   - Step 5 (Item reassignment, same-market checklists only): for each shopping item present in `snapshot.items`, resolve its `observed_section` against `departments`. Skip if `observed_section is None` or equals `effective_prev_dept` (accounting for renames). If `snapshot_item.department in deleted_departments`, only apply reassignment when `observed_section in newly_added_departments`. Otherwise record via `record_item_department`.

- [ ] **Step 4: Run tests to verify pass**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_headers.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/headers.py tests/test_headers.py
git commit -m "feat: add header parsing and deterministic market reconciliation"
```

---

### Task 4: In-Place Header Sync Planner & Safety Validation (`app/headers.py`)

**Files:**
- Modify: `app/headers.py`
- Test: `tests/test_headers.py`

**Interfaces:**
- Consumes: `app.headers.{parse_header_name, format_header_name, resolve_department_name}`, `app.models.{CheckItem, SafetyValidationError}`
- Produces:
  - `@dataclass class HeaderPlacement(department: str, existing_item: CheckItem | None, canonical_name: str, needs_rename: bool)`
  - `@dataclass class ChecklistSyncPlan(active_departments: list[str], header_placements: list[HeaderPlacement], items_by_department: dict[str, list[CheckItem]], header_ids_to_delete: list[str], headers_to_create: list[str])`
  - `plan_checklist_sync(orig_items: list[CheckItem], sorted_shopping_items: list[CheckItem], item_departments: dict[str, str], market_departments: list[str]) -> ChecklistSyncPlan`
  - `validate_header_sync_safety(orig_shopping_items: list[CheckItem], orig_headers: list[CheckItem], sorted_shopping_items: list[CheckItem], headers_to_create: list[str], header_ids_to_delete: list[str]) -> None`
  - `compute_sync_position_updates(orig_items: list[CheckItem], final_items: list[CheckItem]) -> list[tuple[str, float]]`

- [ ] **Step 1: Write failing tests in `tests/test_headers.py`**

```python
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
    assert plan.headers_to_create == ["--- Kühlregal"]
    assert set(plan.header_ids_to_delete) == {"h_obst_dup", "h_empty"}
    assert plan.header_placements[0].existing_item.id == "h_obst"
    assert plan.header_placements[0].needs_rename is True
    assert plan.header_placements[0].canonical_name == "--- Obst"


def test_validate_header_sync_safety_blocks_deleting_shopping_item_or_bad_create():
    shopping = [CheckItem(id="i1", name="Milch", state="incomplete", pos=10)]
    headers = [CheckItem(id="h1", name="--- Obst", state="incomplete", pos=5)]
    validate_header_sync_safety(shopping, headers, shopping, ["--- Kühlregal"], ["h1"])

    with pytest.raises(SafetyValidationError):
        validate_header_sync_safety(shopping, headers, shopping, [], ["i1"])
    with pytest.raises(SafetyValidationError):
        validate_header_sync_safety(shopping, headers, shopping, ["Kühlregal"], [])
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_headers.py -k "plan_checklist_sync or validate_header_sync_safety" -v`
Expected: FAIL with `ImportError`

- [ ] **Step 3: Implement `plan_checklist_sync`, `validate_header_sync_safety`, and `compute_sync_position_updates` in `app/headers.py`**

- `plan_checklist_sync`: group `sorted_shopping_items` by active department in `market_departments` order (preserving any fallback `"Sonstiges"` group at the end if items fell back there). For each active department, reuse the first matching existing header (by `pos`, case-insensitive match) and flag `needs_rename = existing.name != f"--- {dept}"`; schedule creation for missing active headers; schedule deletion for all remaining unused/duplicate original header IDs.
- `validate_header_sync_safety`: verify every ID in `header_ids_to_delete` belongs to `orig_headers` and NOT `orig_shopping_items`, and every string in `headers_to_create` starts with `"--- "` and has a non-empty parsed name.
- `compute_sync_position_updates`: reuse valid strictly-increasing `orig_items` pos slots when `len(orig_items) == len(final_items)` and slots are finite/positive/unique; otherwise assign `16384.0 * (idx + 1)` and return only `(item.id, target_pos)` where `item.pos != target_pos`.

- [ ] **Step 4: Run tests to verify pass**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_headers.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/headers.py tests/test_headers.py
git commit -m "feat: add in-place header sync planner and safety validation"
```

---

### Task 5: Integrate Category Headers into `SortService` & End-to-End Tests

**Files:**
- Modify: `app/sorter.py:176-361`
- Modify: `tests/test_sort_service.py`

**Interfaces:**
- Consumes:
  - `app.headers.{partition_checklist_items, reconcile_market_from_headers, plan_checklist_sync, validate_header_sync_safety, compute_sync_position_updates}`
  - `TrelloClient.{create_check_item, delete_check_item, update_check_item_pos}`
  - `ChecklistSnapshot(market_id, items, headers)`
- Produces:
  - Header-aware `SortService.sort_card(market_id: str, card_id: str) -> SortResult` (same external signature and `SortResult` schema).

- [ ] **Step 1: Update `FakeTrello` and add end-to-end tests in `tests/test_sort_service.py`**

Extend `FakeTrello` to track `created`, `deleted`, and `updates` (supporting optional `name` param on `update_check_item_pos`, mutating `self.checklists` in memory or returning synthetic `CheckItem` IDs like `"created-1"`).
Add integration tests covering:
- `test_sort_creates_active_headers_and_second_sort_reuses_ids`: first sort creates `--- Obst & Gemüse` and `--- Getränke` (not empty `--- Sonstiges`), `total_items` counts only shopping items; second sort on resulting checklist performs 0 creates, 0 deletes, 0 updates.
- `test_split_category_in_trello_creates_new_departments_and_reclassifies`: user deletes `--- Obst & Gemüse`, adds `--- Obst` (above `Birnen`) and `--- Gemüse` (empty or above `Paprika`) -> `markets.yaml` updated without `Obst & Gemüse`, `Birnen` cached under `Obst`, remaining affected items reclassified by AI into `Obst`/`Gemüse`.
- `test_moving_header_reorders_market_without_ai_call`: user drags `--- Getränke` above `--- Obst & Gemüse` -> `market.departments` reordered deterministically with `len(agy.learn_calls) == 0` and `res.learning_applied is True`.
- `test_moving_item_under_other_header_saves_market_override`: dragging `Mais` under `--- Kühlregal` records `market_overrides[market.id]["mais"] = "Kühlregal"` without triggering `agy.learn_department_order`.
- `test_market_switch_ignores_previous_market_headers_and_replaces_them`: switching from `rewe` (with custom `--- Bio-Ecke`) to `aldi` does NOT add `Bio-Ecke` to `aldi.departments`, deletes `--- Bio-Ecke`, and creates `aldi`'s active headers.
- `test_standalone_triple_dash_preserved_as_shopping_item`: `"---"` is never deleted or treated as a header.
- `test_mid_sync_trello_error_invalidates_snapshot`: failure during `create_check_item` / `delete_check_item` / `update_check_item_pos` deletes snapshot for modified checklists.
Update any existing tests in `tests/test_sort_service.py` whose exact `trello.updates` count changes because headers are now created on initial sort.

- [ ] **Step 2: Run tests to verify new tests fail**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_sort_service.py -v`
Expected: FAIL on new header tests

- [ ] **Step 3: Integrate header reconciliation and sync into `SortService.sort_card` in `app/sorter.py`**

In `SortService.sort_card`:
1. Load `snapshots_by_cl` for all checklists on the card and `cache = self._store.load_item_cache()`.
2. Run `reconcile_market_from_headers(market, checklists, snapshots_by_cl, cache, self._store.record_item_department)`. If `market_changed`, update `effective_market`, `pending_departments`, `learned_departments`, `learning_applied = True`.
3. Run legacy `detect_moved_items` + `agy.learn_department_order` ONLY for checklists where `self._enable_ai_learning` is true, `snapshot` matches `market.id`, and `not snapshot.headers`, passing only shopping items from `partition_checklist_items`.
4. Collect unknown normalized names ONLY from shopping items (never header items) and batch-classify via `self._agy.classify_items(unknowns, effective_market.departments)`.
5. For each checklist: sort shopping items with `compute_sorted_items`, validate shopping items with `validate_sort_integrity`, build sync plan with `plan_checklist_sync`, and validate header sync safety with `validate_header_sync_safety`.
6. Persist `pending_departments` and `cache` (if dirty) before Trello writes.
7. Execute Trello writes per checklist (tracking `modified_checklists` so any `TrelloError` deletes their snapshots):
   - Delete `header_ids_to_delete` via `delete_check_item`.
   - Create missing active headers via `create_check_item` at temporary/target pos.
   - Assemble final ordered `CheckItem` list `[header, items..., ...]` and compute minimal position updates with `compute_sync_position_updates` plus any header `needs_rename`; apply via `update_check_item_pos(..., name=canonical_name if needs_rename else None)`.
8. Save updated `ChecklistSnapshot` with both `items` (shopping items) and `headers` (active `SnapshotHeader`s in order). Keep `ChecklistSortSummary.total_items` equal to `len(sorted_shopping_items)`.

- [ ] **Step 4: Run full test suite to verify everything passes**

Run: `docker compose build && docker compose run --rm --no-deps app pytest -v`
Expected: ALL tests PASS (0 failures)

- [ ] **Step 5: Commit**

```bash
git add app/sorter.py tests/test_sort_service.py
git commit -m "feat: integrate category headers and dynamic departments into SortService"
```
