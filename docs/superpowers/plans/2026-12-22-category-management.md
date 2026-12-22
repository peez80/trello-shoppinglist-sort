# Category Management Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an in-page Category Management view to add, rename, reorder, and delete categories per market and for the default template, clear market overrides or shared default product assignments, and stop structural category changes from triggering full AI reclassification.

**Architecture:** Extend `YamlStore` in `app/storage.py` to persist `default_departments` in `markets.yaml`, validate department lists, prune orphaned market overrides, clear overrides/defaults, and invalidate market snapshots with a `__ui_updated__` sentinel so stale Trello headers never revert UI edits. Remove `force_reclassify` from `SortService.sort_card` in `app/sorter.py`, expose authenticated REST endpoints in `app/main.py`, and add a mobile-first in-page view in `app/static/index.html` toggled from a subtle footer link.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, PyYAML, pytest, vanilla HTML/CSS/JS.

**Spec:** `docs/superpowers/specs/2026-12-22-category-management-design.md`

## Global Constraints

- All API endpoints live under `/api` and require `require_auth` when `APP_AUTH_TOKEN` is configured.
- YAML files remain human-editable UTF-8 (`allow_unicode=True`, atomic writes via `_write_yaml_atomic`) and backward-compatible with existing files lacking `default_departments`.
- Category names are stored plain (without `---` Trello header dashes), trimmed, non-empty, at most 80 characters, cannot start with `---`, and must be unique case-insensitively; every list must contain at least 1 category.
- Structural category changes (add/rename/delete) never force full AI reclassification — neither via Trello headers nor via the Category Manager; only items whose cached category no longer exists in the market (or unknown items) are classified by AI.
- Frontend stays single-file (`app/static/index.html`) with no build step, existing token auth (`apiFetch`), and German UI copy.

## Review Focus

1. **Creating, updating, or deleting a market after customizing `default_departments`:** `_save_markets` must preserve `default_departments` in `markets.yaml` instead of overwriting the file with only `markets`. (Pinned in Task 1)
2. **Multiple Trello cards holding snapshots for the edited market:** `replace_market_departments` must invalidate every snapshot with `snapshot.market_id == market_id` while leaving snapshots for other markets untouched. (Pinned in Task 1 & Task 2)
3. **Case-only or whitespace-trimmed category renames vs. duplicate entries:** `["  Obst  ", "Gemüse"]` trims cleanly and is accepted, while `["Obst", "obst"]` is rejected with `ValueError` / HTTP 400. (Pinned in Task 1 & Task 3)
4. **Mid-sort Trello error on the first sort after a UI category edit:** Retrying the sort must still skip Trello header reconciliation so leftover headers from before the UI edit are not re-adopted. (Pinned in Task 2)
5. **Idempotent override/default clearing when already empty:** Calling `clear_market_overrides` or `clear_default_item_cache` with 0 existing entries succeeds and returns `0`. (Pinned in Task 1 & Task 3)

---

### Task 1: Storage layer — validation, default departments, override clearing & snapshot invalidation

**Files:**
- Modify: `app/storage.py`
- Test: `tests/test_storage.py`

**Interfaces:**
- Consumes: `DEFAULT_DEPARTMENTS`, `ChecklistSnapshot`, `Market`, `MarketNotFoundError` from `app/models.py`
- Produces:
  - `UI_UPDATED_SNAPSHOT_MARKET_ID = "__ui_updated__"` in `app/storage.py`
  - `validate_departments(departments: list[str]) -> list[str]` in `app/storage.py`
  - `YamlStore.get_default_departments(self) -> list[str]`
  - `YamlStore.update_default_departments(self, departments: list[str]) -> list[str]`
  - `YamlStore.replace_market_departments(self, market_id: str, departments: list[str]) -> tuple[Market, int]`
  - `YamlStore.get_cache_summary(self) -> tuple[int, dict[str, int]]`
  - `YamlStore.clear_market_overrides(self, market_id: str) -> int`
  - `YamlStore.clear_default_item_cache(self) -> int`

- [ ] **Step 1: Write failing tests in `tests/test_storage.py`**

Add tests covering:
- `test_validate_departments_trims_and_rejects_invalid`: verifies trimming (`["  Obst  ", "Gemüse"] -> ["Obst", "Gemüse"]`), and `ValueError` on empty list `[]`, blank entry `["  "]`, overlong entry `["A" * 81]`, `---` prefix `["--- Obst"]`, and case-insensitive duplicates `["Obst", "obst"]`.
- `test_default_departments_roundtrip_and_preserved_across_market_writes`: verifies fallback to `DEFAULT_DEPARTMENTS` when absent; `update_default_departments(["Obst", "Getränke"])` persists to `markets.yaml`; `create_market("Lidl")` inherits `["Obst", "Getränke"]`; creating/updating/deleting markets preserves `default_departments` in `markets.yaml` (Review Focus #1).
- `test_replace_market_departments_prunes_orphaned_overrides_and_invalidates_all_market_snapshots`: creates markets `hit` and `rewe`, seeds `market_overrides` for `hit` (kept + orphaned) and `rewe`, seeds two snapshots for `hit` (`c1:cl1`, `c2:cl2`) and one for `rewe` (`c3:cl3`); calls `replace_market_departments("hit", ["Gemüse", "Obst"])`; asserts returned `removed_overrides` equals orphaned count, kept override remains, `rewe` overrides untouched, both `hit` snapshots now have `market_id == "__ui_updated__"`, `items == []`, `headers == []`, and `rewe` snapshot is unchanged (Review Focus #2 & #3).
- `test_cache_summary_and_clear_overrides_and_defaults_idempotent`: verifies `get_cache_summary()` returns `(defaults_count, market_override_counts)`, `clear_market_overrides("hit")` deletes only `hit` overrides and returns removed count, calling it again returns `0`, calling it for unknown market raises `MarketNotFoundError`, and `clear_default_item_cache()` clears only `defaults`, returns removed count, and returns `0` on second call (Review Focus #5).

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_storage.py -v`
Expected: FAIL with `ImportError` / `AttributeError` for the new helpers and methods.

- [ ] **Step 3: Implement storage changes in `app/storage.py`**

Implement in `app/storage.py`:
- `UI_UPDATED_SNAPSHOT_MARKET_ID = "__ui_updated__"`
- `validate_departments(departments: list[str]) -> list[str]`: strip each entry; reject empty list (`"Mindestens eine Kategorie ist erforderlich."`), blank entry (`"Kategoriename darf nicht leer sein."`), length > 80 (`"Kategoriename darf maximal 80 Zeichen lang sein."`), entry starting with `"---"` (`"Kategoriename darf nicht mit '---' beginnen."`), and case-insensitive duplicates (`f"Doppelte Kategorie: {cleaned}"`).
- Update `YamlStore._save_markets(self, markets: list[Market], default_departments: list[str] | None = None)` so it reads any existing `default_departments` from `markets.yaml` when `default_departments is None` and preserves it in the written YAML dict.
- Implement `get_default_departments(self) -> list[str]` (reads `default_departments` from `markets.yaml`, returns it if it's a non-empty list of strings, else `list(DEFAULT_DEPARTMENTS)`), update `create_market` to use `self.get_default_departments()`.
- Implement `update_default_departments(self, departments: list[str]) -> list[str]`.
- Implement `replace_market_departments(self, market_id: str, departments: list[str]) -> tuple[Market, int]`: validate `departments`, update market via `self._save_markets`, remove entries in `cache.market_overrides[market_id]` whose value is not in `departments` (deleting empty market dict and saving cache if dirty), and rewrite all entries in `snapshots.yaml` whose `market_id == market_id` to `ChecklistSnapshot(market_id=UI_UPDATED_SNAPSHOT_MARKET_ID, items=[], headers=[]).model_dump()`.
- Implement `get_cache_summary(self) -> tuple[int, dict[str, int]]`, `clear_market_overrides(self, market_id: str) -> int`, and `clear_default_item_cache(self) -> int`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_storage.py -v`
Expected: PASS (all existing + 4 new tests).

- [ ] **Step 5: Commit**

```bash
git add -- app/storage.py tests/test_storage.py
git commit -m "feat(storage): add department management, default template, and override resets"
```

---

### Task 2: SortService — remove full reclassification on structural changes & verify UI-edit snapshot guard

**Files:**
- Modify: `app/sorter.py`
- Test: `tests/test_sort_service.py`

**Interfaces:**
- Consumes: `YamlStore.replace_market_departments` from Task 1, `reconcile_market_from_headers` from `app/headers.py`
- Produces: updated `SortService.sort_card(self, market_id: str, card_id: str) -> SortResult` (same signature; no full reclassification on `reconcile.categories_changed`)

- [ ] **Step 1: Update existing test and add new failing tests in `tests/test_sort_service.py`**

1. In `test_split_category_in_trello_creates_new_departments_and_reclassifies`, change the assertion on `agy2.classify_calls[0][0]` from `{"ananas", "paprika", "cola"}` to `{"ananas", "paprika"}` (so unchanged `"Getränke"` item `"cola"` is NOT reclassified).
2. Add `test_ui_department_edit_takes_precedence_over_stale_trello_headers_and_only_reclassifies_removed_category`:
   - Sort `hit` with `["Obst & Gemüse", "Getränke", "Sonstiges"]` and items `Ananas` (`Obst & Gemüse`), `Cola` (`Getränke`).
   - Call `store.replace_market_departments("hit", ["Getränke", "Obst", "Sonstiges"])` (reordered + renamed `Obst & Gemüse` -> `Obst`).
   - Sort `hit` again while Trello still has `--- Obst & Gemüse ------------` above `--- Getränke ------------`.
   - Assert: `hit.departments` stays `["Getränke", "Obst", "Sonstiges"]` (stale Trello headers did NOT revert order or re-add `Obst & Gemüse`), `agy2.classify_calls[0][0] == ["ananas"]` (`cola` NOT reclassified), Trello final order is `["--- Getränke ------------", "Cola", "--- Obst ------------", "Ananas"]`, and a subsequent Trello header drag works normally again.
3. Add `test_mid_sort_trello_error_after_ui_edit_preserves_guard_on_retry` (Review Focus #4):
   - After `replace_market_departments("hit", ["Getränke", "Sonstiges"])` (removing `Obst & Gemüse`), fail Trello on `fail_on_delete_call=1`, then retry with `fail_on_delete_call=None`; assert `Obst & Gemüse` is NOT re-adopted into `hit.departments`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_sort_service.py -v`
Expected: FAIL on `test_split_category_in_trello_creates_new_departments_and_reclassifies` and `test_ui_department_edit_takes_precedence_over_stale_trello_headers_and_only_reclassifies_removed_category` because `force_reclassify` still sends `"cola"` to AI.

- [ ] **Step 3: Remove `force_reclassify` in `app/sorter.py`**

In `SortService.sort_card` (`app/sorter.py`):
- Remove `force_reclassify = reconcile.categories_changed` and the `reclassified_departments` branch.
- Collect `unknowns` solely when `self._store.lookup_item_department(cache, effective_market, norm) is None`.
- Resolve each item's department via `self._store.lookup_item_department(cache, effective_market, norm) or fallback_departments.get(norm) or "Sonstiges"`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_sort_service.py tests/test_headers.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -- app/sorter.py tests/test_sort_service.py
git commit -m "feat(sorter): reclassify only affected categories on structural changes"
```

---

### Task 3: FastAPI endpoints — default departments, market department updates, cache summary & resets

**Files:**
- Modify: `app/main.py`
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `YamlStore.get_default_departments`, `update_default_departments`, `replace_market_departments`, `get_cache_summary`, `clear_market_overrides`, `clear_default_item_cache` from Task 1
- Produces:
  - `GET /api/default-departments` → `{"departments": list[str]}`
  - `PUT /api/default-departments` (body `{"departments": list[str]}`) → `{"departments": list[str]}` (400 on invalid)
  - `PUT /api/markets/{market_id}/departments` (body `{"departments": list[str]}`) → `{"market": Market, "removed_overrides": int}` (400 on invalid, 404 on unknown market)
  - `GET /api/cache/summary` → `{"defaults_count": int, "market_override_counts": dict[str, int]}`
  - `DELETE /api/markets/{market_id}/overrides` → `{"market_id": str, "removed_count": int}` (404 on unknown market)
  - `DELETE /api/cache/defaults` → `{"removed_count": int}`

- [ ] **Step 1: Write failing API tests in `tests/test_api.py`**

Add tests:
- `test_category_management_endpoints_crud_validation_and_cache_resets`:
  - `GET /api/default-departments` returns `DEFAULT_DEPARTMENTS`.
  - `PUT /api/default-departments` rejects empty `[]`, duplicate `["Obst", "obst"]`, `["--- Obst"]`, and `["A" * 81]` with 400; accepts `["Obst", "Getränke", "Sonstiges"]` with 200; subsequent `POST /api/markets` uses the updated default departments.
  - `PUT /api/markets/{id}/departments` returns 404 for unknown market, 400 for invalid departments, 200 with updated `market` and `removed_overrides` count when removing a category with an existing override.
  - `GET /api/cache/summary` returns accurate `defaults_count` and `market_override_counts`.
  - `DELETE /api/markets/{id}/overrides` returns 404 for unknown market, 200 with `removed_count` on first call and `0` on second call (Review Focus #5).
  - `DELETE /api/cache/defaults` returns 200 with `removed_count` on first call and `0` on second call, leaving market overrides intact.
- `test_optional_auth_token_protects_category_management_routes`: verifies all 6 new endpoints return 401 without token and 200 with valid Bearer / `X-Auth-Token`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_api.py -v`
Expected: FAIL with 404 on the new endpoints.

- [ ] **Step 3: Implement Pydantic models and endpoints in `app/main.py`**

Add to `app/main.py`:
- `UpdateDepartmentsRequest(BaseModel)`: `departments: list[str]`
- `DefaultDepartmentsResponse(BaseModel)`: `departments: list[str]`
- `UpdateMarketDepartmentsResponse(BaseModel)`: `market: Market`, `removed_overrides: int`
- `CacheSummaryResponse(BaseModel)`: `defaults_count: int`, `market_override_counts: dict[str, int]`
- `ClearOverridesResponse(BaseModel)`: `removed_count: int`, `market_id: str | None = None`
- Register the 6 endpoints on `api_router` (so `require_auth` applies automatically), mapping `ValueError` → 400 and `MarketNotFoundError` → 404.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_api.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -- app/main.py tests/test_api.py
git commit -m "feat(api): add endpoints for category management and cache resets"
```

---

### Task 4: Frontend — Category Management view in `app/static/index.html`

**Files:**
- Modify: `app/static/index.html`
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `GET /api/markets`, `GET /api/default-departments`, `PUT /api/default-departments`, `PUT /api/markets/{market_id}/departments`, `GET /api/cache/summary`, `DELETE /api/markets/{market_id}/overrides`, `DELETE /api/cache/defaults` from Task 3
- Produces: In-page Category Management UI accessible via subtle footer link in `app/static/index.html`

- [ ] **Step 1: Write failing frontend smoke test in `tests/test_api.py`**

Add `test_frontend_includes_category_management_view`:
- Fetches `GET /` and asserts presence of:
  - `"Kategorien verwalten"`
  - `"category-target-select"`
  - `"category-view"`
  - `"/api/default-departments"`
  - `"/api/cache/summary"`
  - `"/api/cache/defaults"`
  - `"/overrides"`

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_api.py::test_frontend_includes_category_management_view -v`
Expected: FAIL (`"Kategorien verwalten"` not in HTML).

- [ ] **Step 3: Implement Category Management view in `app/static/index.html`**

Update `app/static/index.html`:
- Wrap the existing card-selection and markets sections in `<div id="main-view">` (keeping `#feedback` shared at top so both views show status/error banners cleanly).
- Add a subtle centered footer link below the markets card inside `#main-view`: `<button id="open-categories-btn" class="footer-link" type="button">Kategorien verwalten</button>` styled small/muted (`font-size: 0.85rem; color: var(--muted); background: transparent; text-decoration: underline`).
- Add `<div id="category-view" class="hidden">` containing:
  - Top bar with `<button id="close-categories-btn" class="btn-secondary" type="button">← Zurück</button>` and heading `Kategorien verwalten`.
  - Target card with `<label for="category-target-select">Markt / Vorlage</label>` and `<select id="category-target-select">` populated with `Standard (neue Märkte)` (`value="__default__"`) + all markets.
  - Categories card with `#category-list` (each row: `<input type="text" maxlength="80">` for inline rename, `↑` button disabled on first row, `↓` button disabled on last row, `×` button disabled when only 1 category remains), add-category row (`#new-category-input` + `+` button supporting Enter), and action bar (`Änderungen speichern` + `Verwerfen`, disabled when clean or busy).
  - Overrides card showing count (`Produkt-Overrides (<n> Einträge für <Markt>)` or `Standard-Produktzuordnungen (<n> Einträge)`) and destructive reset button (`Alle Produkt-Overrides für <Markt> entfernen` or `Alle Standard-Produktzuordnungen entfernen`, disabled when count is 0, confirmed via `window.confirm`).
- Wire JS state (`isDirty`, `draftDepartments`, `defaultDepartments`, `cacheSummary`):
  - Opening `#category-view` clears feedback, loads `/api/default-departments` and `/api/cache/summary` (reusing `apiFetch`), and renders the selected target.
  - Switching dropdown or clicking `← Zurück` with `isDirty === true` prompts `window.confirm("Ungespeicherte Änderungen verwerfen?")` before discarding.
  - Saving calls `PUT /api/default-departments` or `PUT /api/markets/{id}/departments`, updates local state (`markets`, `defaultDepartments`, `cacheSummary`), clears `isDirty`, and shows a success feedback message (including removed overrides count if > 0).
  - Clearing overrides calls `DELETE /api/cache/defaults` or `DELETE /api/markets/{id}/overrides`, refreshes `cacheSummary`, and shows a success feedback message.

- [ ] **Step 4: Run full test suite to verify everything passes**

Run: `pytest -v`
Expected: PASS (all unit, sorter, storage, and API tests green).

- [ ] **Step 5: Commit**

```bash
git add -- app/static/index.html tests/test_api.py
git commit -m "feat(ui): add category management view for markets and defaults"
```
