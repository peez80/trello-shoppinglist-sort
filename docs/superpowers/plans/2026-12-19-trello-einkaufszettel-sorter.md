# Trello Einkaufszettel-Sorter Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a Docker-only, self-hosted FastAPI web app and HTTP API that sorts all checklists on a Trello shopping card according to a chosen supermarket's aisle route, classifies unknown items via `agy -p` with a local YAML cache, and learns department order changes from manual item moves in Trello.

**Architecture:** A single Debian/glibc Python 3.12 Docker container runs a FastAPI service serving both a mobile-friendly HTML page and JSON API endpoints. Market routes, item-to-department cache, and per-checklist snapshots live as human-editable YAML files in `/data`, while `agy -p` is invoked as a batched subprocess using mounted host binary and isolated auth file(s). Hard integrity guards verify exact item preservation before any Trello write and exact department-set preservation before saving learned routes.

**Tech Stack:** Python 3.12 (`python:3.12-slim`), FastAPI, Uvicorn, httpx, PyYAML, Pydantic v2 / pydantic-settings, pytest / pytest-asyncio, Docker & Docker Compose, `agy -p` CLI.

**Spec:** `docs/superpowers/specs/2026-12-19-trello-einkaufszettel-sorter-design.md`

## Global Constraints

- **Docker-only:** Both the server and every test run MUST execute inside Docker (`docker compose build` and `docker compose run --rm app pytest ...`); never require local Python packages on the host.
- **Base image:** Must use a Debian/glibc Python image (`python:3.12-slim`), NEVER Alpine/musl, because `/usr/local/bin/agy` is a glibc-linked x86_64 binary.
- **Isolated `agy` mounts:** Mount `/usr/local/bin/agy:/usr/local/bin/agy:ro` and ONLY the specific auth file(s) under `~/.gemini` (specifically `antigravity-cli/antigravity-oauth-token`, never the whole `~/.gemini` directory), so container `agy` sessions/logs/history stay inside the container.
- **No external AI API key:** All AI classification and route-learning calls go exclusively through `agy -p` with `--output-format json`, `--json-schema`, `--disable-slash-commands`, `--no-server`, and `--print-timeout`.
- **All checklists, all states:** Every checklist on the target card is sorted individually; `complete` and `incomplete` items are sorted together by route without pushing checked items to the bottom or mutating `state`.
- **Hard safety guards:** Before any Trello `PUT`, verify exact preservation of `(id, name, state)` per checklist; before saving learned department order to `markets.yaml`, verify exact permutation of the market's existing department set.
- **Toggleable learning:** `ENABLE_AI_LEARNING` env var (`true`/`false`, default `true`) completely disables AI route learning when `false`.
- **Human-editable YAML:** Persist `/data/markets.yaml`, `/data/item_cache.yaml`, and `/data/snapshots.yaml` as readable UTF-8 YAML (`allow_unicode=True`, `sort_keys=False`).

## Review Focus

1. **Duplicate or non-positive Trello `pos` values:** If Trello returns items with identical or `<= 0` `pos` values, reusing raw `pos` values would fail to change order; fall back to strictly increasing `16384 * (index + 1)` positions so ordering is guaranteed. *(Pinned in Task 2)*
2. **AI returns unknown/hallucinated department or drops/duplicates departments:** Unknown classified departments must fall back to `"Sonstiges"` (and not corrupt `item_cache.yaml` with invalid names); invalid learned department lists must be rejected without modifying `markets.yaml`. *(Pinned in Task 2 & Task 5)*
3. **Market switch or newly created/cleared checklist on the same card:** Sorting the same card for a different market, or a checklist with a new `checklist_id` or `< 2` common `checkItem.id`s, must never trigger AI learning. *(Pinned in Task 2 & Task 5)*
4. **First boot with empty `/data` directory & invalid/duplicate market names:** Starting with no YAML files must initialize cleanly; creating a market with an empty name or colliding slug must return a clean 400/409 error without corrupting `markets.yaml`. *(Pinned in Task 1 & Task 6)*
5. **`agy -p` timeout, non-zero exit code, or malformed JSON stdout:** Must fail safely with a clear error message, making zero Trello writes and leaving `markets.yaml` and `snapshots.yaml` untouched. *(Pinned in Task 4 & Task 5)*

---

## File Structure

| Path | Responsibility |
|------|----------------|
| `Dockerfile` | `python:3.12-slim` image with Python dependencies, `app/`, and `tests/`. |
| `docker-compose.yml` | Server & test service definition with `./data:/data`, `/usr/local/bin/agy:ro`, and isolated auth file mount. |
| `.env.example` | Documented environment variable template. |
| `.gitignore` / `.dockerignore` | Exclude `.env`, `data/`, `__pycache__/`, `.pytest_cache/`. |
| `requirements.txt` | Pinned runtime and test dependencies. |
| `app/config.py` | Environment-driven `Settings` (`pydantic-settings`). |
| `app/models.py` | Shared Pydantic domain models and custom exception types. |
| `app/storage.py` | Atomic YAML persistence (`YamlStore`) for markets, item cache (`defaults` + `market_overrides`), and snapshots. |
| `app/normalizer.py` | Pure item-name normalization stripping quantities/units for cache lookup. |
| `app/trello_client.py` | Async `httpx` Trello REST API client (cards, checklists, `checkItem` `pos` update). |
| `app/agy_client.py` | Subprocess wrapper for `agy -p` (batched item classification & route-learning) with JSON envelope parsing. |
| `app/sorter.py` | Pure sorting, LCS move detection, safety validation, minimal `pos` diffing, and `SortService` orchestration. |
| `app/main.py` | FastAPI app, optional `APP_AUTH_TOKEN` dependency, REST endpoints, and serving `app/static/index.html`. |
| `app/static/index.html` | Single-file mobile-first German web UI (market buttons, add/delete markets, card dropdown, status output). |
| `README.md` | Concise Docker-only setup, Trello API key/token guide, and usage documentation. |
| `tests/test_*.py` | Focused pytest suites run strictly inside Docker. |

---

### Task 1: Docker-only Project Foundation, Configuration & YAML Storage

**Files:**
- Create: `Dockerfile`
- Create: `docker-compose.yml`
- Create: `requirements.txt`
- Create: `.env.example`
- Create: `.gitignore`
- Create: `.dockerignore`
- Create: `app/__init__.py`
- Create: `app/config.py`
- Create: `app/models.py`
- Create: `app/storage.py`
- Test: `tests/test_storage.py`

**Interfaces:**
- Consumes: none (first task).
- Produces:
  - `app/config.py`: `Settings(BaseSettings)` with fields `trello_api_key: str = ""`, `trello_token: str = ""`, `trello_default_card_id: str = ""`, `trello_board_id: str | None = None`, `enable_ai_learning: bool = True`, `data_dir: Path = Path("/data")`, `agy_bin: str = "/usr/local/bin/agy"`, `agy_timeout_seconds: int = 60`, `agy_effort: str = "low"`, `agy_model: str | None = None`, `app_auth_token: str | None = None`; `get_settings() -> Settings`.
  - `app/models.py`:
    - `DEFAULT_DEPARTMENTS: list[str] = ["Obst & Gemüse", "Backwaren", "Kühlregal", "Fleisch & Wurst", "Trockensortiment", "Konserven & Gewürze", "Tiefkühl", "Getränke", "Drogerie & Haushalt", "Süßwaren & Snacks", "Sonstiges"]`
    - `CheckItem(id: str, name: str, state: Literal["complete", "incomplete"], pos: float)`
    - `Checklist(id: str, name: str, items: list[CheckItem])`
    - `CardSummary(id: str, name: str, is_default: bool = False)`
    - `Market(id: str, name: str, departments: list[str])`
    - `ItemCache(defaults: dict[str, str] = {}, market_overrides: dict[str, dict[str, str]] = {})`
    - `SnapshotItem(id: str, name: str, department: str)`
    - `ChecklistSnapshot(market_id: str, items: list[SnapshotItem])`
    - `MovedItemEvent(checklist_name: str, item_name: str, item_department: str, before_item: str | None, before_department: str | None, after_item: str | None, after_department: str | None)`
    - `ChecklistSortSummary(checklist_id: str, checklist_name: str, total_items: int, updated_items: int)`
    - `SortResult(card_id: str, market_id: str, market_name: str, checklists: list[ChecklistSortSummary], total_items: int, newly_classified: int, learned_departments: list[str] | None, learning_applied: bool, warnings: list[str] = [])`
    - Exceptions: `SorterError(Exception)`, `SafetyValidationError(SorterError)`, `AgyError(SorterError)`, `TrelloError(SorterError)`, `MarketExistsError(SorterError)`, `MarketNotFoundError(SorterError)`.
  - `app/storage.py`:
    - `slugify_market_id(name: str) -> str`
    - `YamlStore(data_dir: Path)`:
      - `list_markets() -> list[Market]`
      - `get_market(market_id: str) -> Market` (raises `MarketNotFoundError`)
      - `create_market(name: str, departments: list[str] | None = None) -> Market` (raises `ValueError` on blank name, `MarketExistsError` on duplicate slug)
      - `delete_market(market_id: str) -> None` (raises `MarketNotFoundError`)
      - `update_market_departments(market_id: str, departments: list[str]) -> Market`
      - `load_item_cache() -> ItemCache`
      - `save_item_cache(cache: ItemCache) -> None`
      - `lookup_item_department(cache: ItemCache, market: Market, normalized_name: str) -> str | None`
      - `record_item_department(cache: ItemCache, market: Market, normalized_name: str, department: str) -> None`
      - `get_snapshot(card_id: str, checklist_id: str) -> ChecklistSnapshot | None`
      - `save_snapshot(card_id: str, checklist_id: str, snapshot: ChecklistSnapshot) -> None`

- [ ] **Step 1: Initialize git repo and Docker scaffolding (`Dockerfile`, `docker-compose.yml`, `requirements.txt`, `.env.example`, `.gitignore`, `.dockerignore`)**

Create:
- `requirements.txt`: `fastapi>=0.115,<1.0`, `uvicorn[standard]>=0.32,<1.0`, `httpx>=0.28,<1.0`, `pyyaml>=6.0,<7.0`, `pydantic-settings>=2.6,<3.0`, `pytest>=8.3,<9.0`, `pytest-asyncio>=0.24,<1.0`.
- `Dockerfile`: `FROM python:3.12-slim`, `WORKDIR /workspace`, install `requirements.txt`, `COPY app ./app`, `COPY tests ./tests`, `ENV PYTHONUNBUFFERED=1`, `EXPOSE 8000`, `CMD ["uvicorn", "--factory", "app.main:create_app", "--host", "0.0.0.0", "--port", "8000"]`.
- `docker-compose.yml`: service `app` built from `.`, `env_file: - path: .env / required: false`, `ports: ["${APP_PORT:-8000}:8000"]`, `volumes`: `./data:/data`, `${AGY_HOST_BIN:-/usr/local/bin/agy}:/usr/local/bin/agy:ro`, `${AGY_AUTH_TOKEN_FILE:-${HOME}/.gemini/antigravity-cli/antigravity-oauth-token}:/root/.gemini/antigravity-cli/antigravity-oauth-token:rw`. Include comments explaining optional `oauth_creds.json` / `google_accounts.json` mounts if needed on a given host.
- `.env.example`: all env vars from `Settings` plus `APP_PORT=8000`, `AGY_HOST_BIN=/usr/local/bin/agy`, `AGY_AUTH_TOKEN_FILE=${HOME}/.gemini/antigravity-cli/antigravity-oauth-token`.
- `.gitignore` / `.dockerignore`: ignore `.env`, `data/`, `__pycache__/`, `.pytest_cache/`, `.git/`.
- Initialize git repository (`git init`) if `/apps/.git` does not exist yet so commits work per task.

- [ ] **Step 2: Write the failing storage tests in `tests/test_storage.py`**

```python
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
```

- [ ] **Step 3: Build Docker image and run test to verify it fails**

Run: `docker compose build && docker compose run --rm --no-deps -v "$(pwd):/workspace" app pytest tests/test_storage.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.models'` (or `app.storage`).

- [ ] **Step 4: Implement `app/__init__.py`, `app/config.py`, `app/models.py`, and `app/storage.py`**

Key details:
- `slugify_market_id`: replace `ä->ae`, `ö->oe`, `ü->ue`, `ß->ss` (case-insensitive), lowercase, replace non-`[a-z0-9]` runs with `-`, strip leading/trailing `-`.
- `YamlStore`: atomic YAML writes (`write to <path>.tmp` then `os.replace`) using `yaml.safe_dump(..., allow_unicode=True, sort_keys=False)`.
- `lookup_item_department`: check `cache.market_overrides.get(market.id, {}).get(normalized_name)` first (only return if in `market.departments`), then `cache.defaults.get(normalized_name)` (only return if in `market.departments`), else `None`.
- `record_item_department`: if `normalized_name` not in `cache.defaults`, write to `cache.defaults[normalized_name] = department`; else if `cache.defaults[normalized_name] != department`, write to `cache.market_overrides.setdefault(market.id, {})[normalized_name] = department`.
- Snapshot key format in `snapshots.yaml`: `f"{card_id}:{checklist_id}"`.

- [ ] **Step 5: Run tests inside Docker to verify they pass**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_storage.py -v`
Expected: PASS (6 passed).

- [ ] **Step 6: Commit**

```bash
git add Dockerfile docker-compose.yml requirements.txt .env.example .gitignore .dockerignore app/__init__.py app/config.py app/models.py app/storage.py tests/test_storage.py docs/
git commit -m "feat: add Docker foundation, config, domain models, and YAML storage"
```

---

### Task 2: Item Normalizer, Pure Sorter, LCS Move Detection & Safety Guards

**Files:**
- Create: `app/normalizer.py`
- Create: `app/sorter.py`
- Test: `tests/test_normalizer.py`
- Test: `tests/test_sorter_core.py`

**Interfaces:**
- Consumes: `CheckItem`, `SnapshotItem`, `MovedItemEvent`, `SafetyValidationError` from `app/models.py`.
- Produces:
  - `app/normalizer.py`: `normalize_item_name(name: str) -> str`
  - `app/sorter.py`:
    - `detect_moved_items(checklist_name: str, snapshot_items: list[SnapshotItem], current_items: list[CheckItem]) -> list[MovedItemEvent]`
    - `compute_sorted_items(items: list[CheckItem], item_departments: dict[str, str], market_departments: list[str]) -> list[CheckItem]`
    - `validate_sort_integrity(original_items: list[CheckItem], sorted_items: list[CheckItem]) -> None` (raises `SafetyValidationError`)
    - `validate_department_permutation(original_departments: list[str], candidate_departments: list[str]) -> None` (raises `SafetyValidationError`)
    - `compute_position_updates(original_items: list[CheckItem], sorted_items: list[CheckItem]) -> list[tuple[str, float]]` (returns list of `(check_item_id, new_pos)` only for items whose position changes).

- [ ] **Step 1: Write failing tests in `tests/test_normalizer.py` and `tests/test_sorter_core.py`**

In `tests/test_normalizer.py`:
```python
from app.normalizer import normalize_item_name


def test_normalize_strips_quantities_and_case():
    assert normalize_item_name("  2x Bio-Hafermilch ") == "bio-hafermilch"
    assert normalize_item_name("500g Tomaten") == "tomaten"
    assert normalize_item_name("1,5 l Wasser") == "wasser"
    assert normalize_item_name("3 Stück Äpfel") == "äpfel"
    assert normalize_item_name("Milch (2x)") == "milch"
    assert normalize_item_name("2x") == "2x"  # never collapses to empty string
```

In `tests/test_sorter_core.py`:
```python
import pytest
from app.models import CheckItem, SafetyValidationError, SnapshotItem
from app.sorter import (
    compute_position_updates,
    compute_sorted_items,
    detect_moved_items,
    validate_department_permutation,
    validate_sort_integrity,
)


def test_sort_treats_complete_and_incomplete_equally_and_is_stable():
    items = [
        CheckItem(id="1", name="Cola", state="incomplete", pos=100),
        CheckItem(id="2", name="Äpfel", state="complete", pos=200),
        CheckItem(id="3", name="Bananen", state="incomplete", pos=300),
        CheckItem(id="4", name="Unbekannt", state="incomplete", pos=400),
    ]
    depts = {"1": "Getränke", "2": "Obst & Gemüse", "3": "Obst & Gemüse", "4": "Halluziniert"}
    route = ["Obst & Gemüse", "Getränke", "Sonstiges"]

    sorted_items = compute_sorted_items(items, depts, route)
    assert [i.id for i in sorted_items] == ["2", "3", "1", "4"]
    assert sorted_items[0].state == "complete"


def test_validate_sort_integrity_catches_missing_duplicate_or_renamed():
    orig = [
        CheckItem(id="1", name="Milch", state="incomplete", pos=10),
        CheckItem(id="2", name="Brot", state="complete", pos=20),
    ]
    validate_sort_integrity(orig, [orig[1], orig[0]])  # valid

    with pytest.raises(SafetyValidationError):
        validate_sort_integrity(orig, [orig[0]])  # missing item
    with pytest.raises(SafetyValidationError):
        validate_sort_integrity(orig, [orig[0], orig[0]])  # duplicate
    with pytest.raises(SafetyValidationError):
        validate_sort_integrity(orig, [orig[0], CheckItem(id="2", name="Brötchen", state="complete", pos=20)])


def test_validate_department_permutation():
    orig = ["Obst & Gemüse", "Backwaren", "Sonstiges"]
    validate_department_permutation(orig, ["Backwaren", "Obst & Gemüse", "Sonstiges"])
    with pytest.raises(SafetyValidationError):
        validate_department_permutation(orig, ["Backwaren", "Obst & Gemüse"])
    with pytest.raises(SafetyValidationError):
        validate_department_permutation(orig, ["Backwaren", "Obst & Gemüse", "Neu"])
    with pytest.raises(SafetyValidationError):
        validate_department_permutation(orig, ["Backwaren", "Backwaren", "Sonstiges"])


def test_detect_moved_items_ignores_new_or_unchanged_and_finds_dragged_item():
    snap = [
        SnapshotItem(id="1", name="Äpfel", department="Obst & Gemüse"),
        SnapshotItem(id="2", name="Brot", department="Backwaren"),
        SnapshotItem(id="3", name="Milch", department="Kühlregal"),
        SnapshotItem(id="4", name="Cola", department="Getränke"),
    ]
    # < 2 common IDs (cleared & repopulated checklist) -> no moves
    repopulated = [
        CheckItem(id="91", name="Äpfel", state="incomplete", pos=10),
        CheckItem(id="92", name="Cola", state="incomplete", pos=20),
    ]
    assert detect_moved_items("Einkauf", snap, repopulated) == []

    # Same relative order + new item appended -> no moves
    appended = [
        CheckItem(id="1", name="Äpfel", state="incomplete", pos=10),
        CheckItem(id="2", name="Brot", state="incomplete", pos=20),
        CheckItem(id="3", name="Milch", state="incomplete", pos=30),
        CheckItem(id="4", name="Cola", state="incomplete", pos=40),
        CheckItem(id="5", name="Chips", state="incomplete", pos=50),
    ]
    assert detect_moved_items("Einkauf", snap, appended) == []

    # User dragged "Cola" (4) between "Äpfel" (1) and "Brot" (2)
    moved = [
        CheckItem(id="1", name="Äpfel", state="incomplete", pos=10),
        CheckItem(id="4", name="Cola", state="incomplete", pos=15),
        CheckItem(id="2", name="Brot", state="incomplete", pos=20),
        CheckItem(id="3", name="Milch", state="incomplete", pos=30),
    ]
    events = detect_moved_items("Einkauf", snap, moved)
    assert len(events) == 1
    assert events[0].item_name == "Cola"
    assert events[0].item_department == "Getränke"
    assert events[0].before_department == "Obst & Gemüse"
    assert events[0].after_department == "Backwaren"


def test_compute_position_updates_reuses_slots_and_handles_duplicate_pos():
    orig = [
        CheckItem(id="1", name="A", state="incomplete", pos=100.0),
        CheckItem(id="2", name="B", state="incomplete", pos=200.0),
        CheckItem(id="3", name="C", state="incomplete", pos=300.0),
    ]
    # Already sorted -> 0 updates
    assert compute_position_updates(orig, orig) == []

    # Swap 2 and 3; item 1 stays at 100.0 -> only 2 updates
    sorted_items = [orig[0], orig[2], orig[1]]
    assert compute_position_updates(orig, sorted_items) == [("3", 200.0), ("2", 300.0)]

    # Duplicate/non-positive pos values -> fallback to 16384 * (i + 1)
    dup_orig = [
        CheckItem(id="1", name="A", state="incomplete", pos=0.0),
        CheckItem(id="2", name="B", state="incomplete", pos=0.0),
    ]
    assert compute_position_updates(dup_orig, [dup_orig[1], dup_orig[0]]) == [
        ("2", 16384.0),
        ("1", 32768.0),
    ]
```

- [ ] **Step 2: Run tests inside Docker to verify they fail**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_normalizer.py tests/test_sorter_core.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `app/normalizer.py` and pure functions in `app/sorter.py`**

Key algorithmic details:
- `normalize_item_name`: lowercase, strip whitespace, strip parenthetical quantities like `(2x)` / `(500g)`, strip leading quantity+unit tokens (`\d+(?:[.,]\d+)?\s*(?:x|×|g|kg|ml|l|stk\.?|stück|packung(?:en)?|pck\.?|dose(?:n)?|flasche(?:n)?|bund|becher|netz)?\b`), collapse internal whitespace; if result becomes empty, return `name.strip().lower()`.
- `detect_moved_items`:
  1. Build `snap_by_id = {item.id: item for item in snapshot_items}`.
  2. Filter `old_common = [i.id for i in snapshot_items if i.id in current_ids]` and `new_common = [i.id for i in sorted(current_items, key=lambda x: x.pos) if i.id in snap_by_id]`.
  3. If `len(old_common) < 2` or `old_common == new_common`, return `[]`.
  4. Compute Longest Common Subsequence (LCS) of `old_common` and `new_common`. Every ID in `new_common` not in the LCS set is a moved item.
  5. For each moved ID (in its `new_common` order), find its immediate left and right neighbors in `new_common` (guaranteed to have known departments from `snap_by_id`) and emit a `MovedItemEvent`.
- `compute_sorted_items`: sort input first by current `pos` (to match Trello display order), then stable-sort (`sorted()`) by `dept_index.get(item_departments.get(item.id, ""), fallback_index)` where `fallback_index` is `dept_index.get("Sonstiges", len(market_departments))`.
- `compute_position_updates`: collect `[i.pos for i in sorted(original_items, key=lambda x: x.pos)]`; if all are `> 0` and strictly unique (`len(set(slots)) == len(slots)`), use `sorted(slots)` as target positions; otherwise use `[16384.0 * (idx + 1) for idx in range(len(sorted_items))]`. Return `[(item.id, target_pos)]` only where `item.pos != target_pos`.

- [ ] **Step 4: Run tests inside Docker to verify they pass**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_normalizer.py tests/test_sorter_core.py -v`
Expected: PASS (all tests passing).

- [ ] **Step 5: Commit**

```bash
git add app/normalizer.py app/sorter.py tests/test_normalizer.py tests/test_sorter_core.py
git commit -m "feat: add item normalizer, stable sorter, LCS move detector, and safety guards"
```

---

### Task 3: Trello REST API Client

**Files:**
- Create: `app/trello_client.py`
- Test: `tests/test_trello_client.py`

**Interfaces:**
- Consumes: `CardSummary`, `CheckItem`, `Checklist`, `TrelloError` from `app/models.py`.
- Produces:
  - `app/trello_client.py`:
    - `TrelloClient(api_key: str, token: str, base_url: str = "https://api.trello.com/1", transport: httpx.AsyncBaseTransport | None = None, timeout: float = 20.0)`:
      - `async def get_board_cards(board_id: str, default_card_id: str | None = None) -> list[CardSummary]`
      - `async def get_card_summary(card_id: str, is_default: bool = False) -> CardSummary`
      - `async def get_card_checklists(card_id: str) -> list[Checklist]`
      - `async def update_check_item_pos(card_id: str, checklist_id: str, check_item_id: str, pos: float) -> None`
      - `async def aclose() -> None`

- [ ] **Step 1: Write failing tests in `tests/test_trello_client.py`**

```python
import httpx
import pytest
from app.models import TrelloError
from app.trello_client import TrelloClient


@pytest.mark.asyncio
async def test_get_card_checklists_parses_and_sorts_by_pos():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/1/cards/card123/checklists"
        assert request.url.params["key"] == "k"
        assert request.url.params["token"] == "t"
        return httpx.Response(
            200,
            json=[
                {
                    "id": "cl1",
                    "name": "Wocheneinkauf",
                    "checkItems": [
                        {"id": "i2", "name": "Brot", "state": "complete", "pos": 200},
                        {"id": "i1", "name": "Äpfel", "state": "incomplete", "pos": 100},
                    ],
                }
            ],
        )

    client = TrelloClient("k", "t", transport=httpx.MockTransport(handler))
    checklists = await client.get_card_checklists("card123")
    await client.aclose()
    assert len(checklists) == 1
    assert [i.id for i in checklists[0].items] == ["i1", "i2"]
    assert checklists[0].items[1].state == "complete"


@pytest.mark.asyncio
async def test_update_check_item_pos_sends_put_request():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["pos"] = request.url.params["pos"]
        return httpx.Response(200, json={"id": "i1", "pos": 16384})

    client = TrelloClient("k", "t", transport=httpx.MockTransport(handler))
    await client.update_check_item_pos("card1", "cl1", "i1", 16384.0)
    await client.aclose()
    assert captured == {
        "method": "PUT",
        "path": "/1/cards/card1/checklist/cl1/checkItem/i1",
        "pos": "16384.0",
    }


@pytest.mark.asyncio
async def test_get_board_cards_marks_default_and_raises_on_http_error():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/1/boards/b1/cards":
            return httpx.Response(
                200,
                json=[
                    {"id": "c1", "name": "Einkauf"},
                    {"id": "c2", "name": "Party"},
                ],
            )
        return httpx.Response(401, text="invalid token")

    client = TrelloClient("k", "t", transport=httpx.MockTransport(handler))
    cards = await client.get_board_cards("b1", default_card_id="c1")
    assert [(c.id, c.is_default) for c in cards] == [("c1", True), ("c2", False)]

    with pytest.raises(TrelloError):
        await client.get_board_cards("bad_board")
    await client.aclose()
```

- [ ] **Step 2: Run tests inside Docker to verify they fail**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_trello_client.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.trello_client'`.

- [ ] **Step 3: Implement `app/trello_client.py`**

Key details:
- Use `httpx.AsyncClient(base_url=base_url, transport=transport, timeout=timeout)`.
- Always pass `key` and `token` in query params; for `get_board_cards`, request `GET /boards/{board_id}/cards` with `fields=id,name` (open cards).
- Sort returned `checkItems` per checklist ascending by `pos`.
- Wrap `httpx.HTTPError` and non-2xx responses into `TrelloError` (never leaking `token` in error messages!).

- [ ] **Step 4: Run tests inside Docker to verify they pass**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_trello_client.py -v`
Expected: PASS (3 passed).

- [ ] **Step 5: Commit**

```bash
git add app/trello_client.py tests/test_trello_client.py
git commit -m "feat: add async Trello REST API client"
```

---

### Task 4: `agy -p` Subprocess Client

**Files:**
- Create: `app/agy_client.py`
- Test: `tests/test_agy_client.py`

**Interfaces:**
- Consumes: `AgyError`, `MovedItemEvent` from `app/models.py`.
- Produces:
  - `app/agy_client.py`:
    - `AgyClient(agy_bin: str = "/usr/local/bin/agy", timeout_seconds: int = 60, effort: str = "low", model: str | None = None, runner: Callable[..., Awaitable[tuple[int, str, str]]] | None = None)`:
      - `async def classify_items(items: list[str], departments: list[str]) -> dict[str, str]`
      - `async def learn_department_order(market_name: str, current_departments: list[str], moved_events: list[MovedItemEvent]) -> list[str]`

- [ ] **Step 1: Write failing tests in `tests/test_agy_client.py`**

```python
import json
import pytest
from app.agy_client import AgyClient
from app.models import AgyError, MovedItemEvent


@pytest.mark.asyncio
async def test_classify_items_invokes_agy_with_verified_flags_and_parses_structured_output():
    captured_cmd = []

    async def fake_runner(cmd, timeout):
        captured_cmd.extend(cmd)
        envelope = {
            "status": "SUCCESS",
            "structured_output": {
                "assignments": [
                    {"item": "hafermilch", "department": "Kühlregal"},
                    {"item": "äpfel", "department": "Obst & Gemüse"},
                ]
            },
        }
        return 0, json.dumps(envelope), ""

    client = AgyClient(agy_bin="/usr/local/bin/agy", timeout_seconds=45, effort="low", model="flash", runner=fake_runner)
    result = await client.classify_items(["hafermilch", "äpfel"], ["Obst & Gemüse", "Kühlregal", "Sonstiges"])

    assert result == {"hafermilch": "Kühlregal", "äpfel": "Obst & Gemüse"}
    assert captured_cmd[:2] == ["/usr/local/bin/agy", "-p"]
    assert "--output-format" in captured_cmd and "json" in captured_cmd
    assert "--json-schema" in captured_cmd
    assert "--disable-slash-commands" in captured_cmd
    assert "--no-server" in captured_cmd
    assert "--print-timeout" in captured_cmd and "45s" in captured_cmd
    assert "--effort" in captured_cmd and "low" in captured_cmd
    assert "--model" in captured_cmd and "flash" in captured_cmd


@pytest.mark.asyncio
async def test_learn_department_order_returns_reordered_list():
    async def fake_runner(cmd, timeout):
        envelope = {
            "status": "SUCCESS",
            "structured_output": {"departments": ["Backwaren", "Obst & Gemüse", "Sonstiges"]},
        }
        return 0, json.dumps(envelope), ""

    client = AgyClient(runner=fake_runner)
    events = [
        MovedItemEvent(
            checklist_name="Einkauf",
            item_name="Brötchen",
            item_department="Backwaren",
            before_item=None,
            before_department=None,
            after_item="Äpfel",
            after_department="Obst & Gemüse",
        )
    ]
    updated = await client.learn_department_order("Rewe", ["Obst & Gemüse", "Backwaren", "Sonstiges"], events)
    assert updated == ["Backwaren", "Obst & Gemüse", "Sonstiges"]


@pytest.mark.asyncio
async def test_agy_errors_on_nonzero_exit_timeout_or_malformed_json():
    async def fail_exit(cmd, timeout):
        return 1, "", "auth expired"

    async def bad_json(cmd, timeout):
        return 0, "not-json", ""

    async def fail_status(cmd, timeout):
        return 0, json.dumps({"status": "ERROR", "response": "boom"}), ""

    for runner in (fail_exit, bad_json, fail_status):
        client = AgyClient(runner=runner)
        with pytest.raises(AgyError):
            await client.classify_items(["milch"], ["Kühlregal", "Sonstiges"])
```

- [ ] **Step 2: Run tests inside Docker to verify they fail**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_agy_client.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.agy_client'`.

- [ ] **Step 3: Implement `app/agy_client.py`**

Key details:
- Default runner uses `asyncio.create_subprocess_exec(*cmd, stdout=PIPE, stderr=PIPE)` wrapped in `asyncio.wait_for(..., timeout=timeout + 10)` (converting `TimeoutError` / `FileNotFoundError` into `AgyError`).
- Exact CLI args: `[agy_bin, "-p", prompt, "--output-format", "json", "--json-schema", json.dumps(schema, ensure_ascii=False), "--disable-slash-commands", "--no-server", "--print-timeout", f"{timeout_seconds}s"]`, appending `["--effort", effort]` if set and `["--model", model]` if set.
- `classify_items`: if `items` is empty, return `{}` without launching `agy`. Schema requires `{"assignments": [{"item": str, "department": str}]}` with `department` enum constrained to `departments`.
- `learn_department_order`: schema requires `{"departments": [str]}`. Prompt clearly instructs `agy` to reposition the moved item's department relative to its surrounding neighbors while keeping EVERY department from `current_departments` exactly once.
- Envelope parser: parse stdout JSON; require `data.get("status") == "SUCCESS"`; read `structured_output` (if missing, try parsing `response` as JSON; if still missing/invalid, raise `AgyError`).

- [ ] **Step 4: Run tests inside Docker to verify they pass**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_agy_client.py -v`
Expected: PASS (3 passed).

- [ ] **Step 5: Commit**

```bash
git add app/agy_client.py tests/test_agy_client.py
git commit -m "feat: add agy -p subprocess client for classification and route learning"
```

---

### Task 5: End-to-End `SortService` Orchestration

**Files:**
- Modify: `app/sorter.py`
- Test: `tests/test_sort_service.py`

**Interfaces:**
- Consumes: `YamlStore` (`app/storage.py`), `normalize_item_name` (`app/normalizer.py`), `TrelloClient` (`app/trello_client.py`), `AgyClient` (`app/agy_client.py`), domain models & pure functions in `app/sorter.py`.
- Produces:
  - `app/sorter.py`:
    - `SortService(store: YamlStore, trello: TrelloClient, agy: AgyClient, enable_ai_learning: bool = True)`:
      - `async def sort_card(market_id: str, card_id: str) -> SortResult`

- [ ] **Step 1: Write failing tests in `tests/test_sort_service.py`**

```python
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
```

- [ ] **Step 2: Run tests inside Docker to verify they fail**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_sort_service.py -v`
Expected: FAIL with `ImportError: cannot import name 'SortService'`.

- [ ] **Step 3: Implement `SortService` in `app/sorter.py`**

Key orchestration flow inside `sort_card(market_id: str, card_id: str) -> SortResult`:
1. Load `market = store.get_market(market_id)` and `checklists = await trello.get_card_checklists(card_id)`.
2. Snapshot original items per checklist (`original_by_cl[cl.id] = list(cl.items)`).
3. **AI Learning step (if `enable_ai_learning`):**
   - Gather `MovedItemEvent`s across all checklists where `snapshot` exists AND `snapshot.market_id == market.id`.
   - If any moves detected, invoke `agy.learn_department_order(market.name, market.departments, all_moves)` once.
   - Validate via `validate_department_permutation(market.departments, candidate)`. If invalid, record warning and keep old `market.departments`; if valid and changed, persist via `store.update_market_departments(...)` and set `learning_applied = True`.
4. **Cache lookup & single batched classification:**
   - Load `cache = store.load_item_cache()`.
   - Normalize every item name across all checklists; collect unique unknown normalized names (preserving order).
   - If any unknowns exist, call `agy.classify_items(unknowns, market.departments)` once.
   - For each returned `(norm, dept)`: only cache if `dept in market.departments`; if `agy` returned an invalid/missing department, map to `"Sonstiges"` (fallback) without polluting cache with an invalid department name, and append a warning.
   - Save updated `cache` via `store.save_item_cache(cache)`.
5. **Compute & validate ALL checklists BEFORE writing anything to Trello:**
   - For each checklist, compute `sorted_items = compute_sorted_items(...)`, run `validate_sort_integrity(original_by_cl[cl.id], sorted_items)`, and compute `updates = compute_position_updates(original_by_cl[cl.id], sorted_items)`.
   - Only after ALL checklists pass `validate_sort_integrity`, execute `trello.update_check_item_pos(...)` for each planned update.
6. Save updated snapshots per `(card_id, checklist.id)` in `snapshots.yaml` and return `SortResult`.

- [ ] **Step 4: Run tests inside Docker to verify they pass**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_sort_service.py -v`
Expected: PASS (3 passed).

- [ ] **Step 5: Commit**

```bash
git add app/sorter.py tests/test_sort_service.py
git commit -m "feat: implement SortService orchestration with batching, learning, and safety guards"
```

---

### Task 6: FastAPI HTTP API, Mobile Web UI & README

**Files:**
- Create: `app/main.py`
- Create: `app/static/index.html`
- Create: `README.md`
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `Settings`, `get_settings` (`app/config.py`), `YamlStore` (`app/storage.py`), `TrelloClient` (`app/trello_client.py`), `AgyClient` (`app/agy_client.py`), `SortService` (`app/sorter.py`), models & exceptions (`app/models.py`).
- Produces:
  - `app/main.py`: `create_app(settings: Settings | None = None, trello_client: TrelloClient | None = None, agy_client: AgyClient | None = None) -> FastAPI` (invoked via Uvicorn `--factory` so importing `app.main` in tests never requires live `.env` credentials).
  - Endpoints:
    - `GET /` -> serves `app/static/index.html` (`text/html`)
    - `GET /health` -> `{"status": "ok"}`
    - `GET /api/markets` -> `{"markets": [...]}`
    - `POST /api/markets` (body `{"name": str}`) -> `201` with created `Market` (`400` on blank name, `409` on duplicate)
    - `DELETE /api/markets/{market_id}` -> `204` (`404` if not found)
    - `GET /api/cards` -> `{"default_card_id": str, "cards": [CardSummary, ...]}`
    - `POST /api/sort` (body `{"market_id": str, "card_id": str | None = None}`) -> `200` with `SortResult` (`404` on unknown market, `502` on `TrelloError`/`AgyError`, `500` on `SafetyValidationError`).
  - Auth: when `settings.app_auth_token` is set and non-empty, every `/api/*` route requires matching `Authorization: Bearer <token>` or `X-Auth-Token: <token>` header (else `401`).

- [ ] **Step 1: Write failing tests in `tests/test_api.py`**

```python
from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app
from app.models import CardSummary, CheckItem, Checklist


class StubTrello:
    async def get_board_cards(self, board_id, default_card_id=None):
        return [
            CardSummary(id="default_c", name="Wocheneinkauf", is_default=(default_card_id == "default_c")),
            CardSummary(id="other_c", name="Grillen", is_default=False),
        ]

    async def get_card_summary(self, card_id, is_default=False):
        return CardSummary(id=card_id, name="Standardkarte", is_default=is_default)

    async def get_card_checklists(self, card_id):
        return [
            Checklist(
                id="cl1",
                name="Liste",
                items=[
                    CheckItem(id="1", name="Cola", state="incomplete", pos=100),
                    CheckItem(id="2", name="Äpfel", state="incomplete", pos=200),
                ],
            )
        ]

    async def update_check_item_pos(self, card_id, checklist_id, check_item_id, pos):
        pass

    async def aclose(self):
        pass


class StubAgy:
    async def classify_items(self, items, departments):
        return {"cola": "Getränke", "äpfel": "Obst & Gemüse"}

    async def learn_department_order(self, market_name, current_departments, moved_events):
        return current_departments


def _make_settings(tmp_path, token=None):
    return Settings(
        trello_api_key="k",
        trello_token="t",
        trello_default_card_id="default_c",
        trello_board_id="board1",
        data_dir=tmp_path,
        app_auth_token=token,
    )


def test_mobile_ui_and_market_crud_and_sort(tmp_path):
    app = create_app(_make_settings(tmp_path), trello_client=StubTrello(), agy_client=StubAgy())
    client = TestClient(app)

    assert client.get("/health").json() == {"status": "ok"}
    html = client.get("/")
    assert html.status_code == 200
    assert "Einkaufszettel sortieren" in html.text

    # Add market
    r = client.post("/api/markets", json={"name": "Rewe"})
    assert r.status_code == 201
    assert r.json()["id"] == "rewe"

    # Duplicate rejected with 409, blank with 400
    assert client.post("/api/markets", json={"name": "Rewe"}).status_code == 409
    assert client.post("/api/markets", json={"name": "   "}).status_code == 400

    # Cards list includes default flag
    cards = client.get("/api/cards").json()
    assert cards["default_card_id"] == "default_c"
    assert len(cards["cards"]) == 2

    # Sort using default card
    sort_res = client.post("/api/sort", json={"market_id": "rewe"})
    assert sort_res.status_code == 200
    body = sort_res.json()
    assert body["card_id"] == "default_c"
    assert body["total_items"] == 2
    assert body["newly_classified"] == 2

    # Delete market
    assert client.delete("/api/markets/rewe").status_code == 204
    assert client.delete("/api/markets/rewe").status_code == 404


def test_optional_auth_token_protects_api_routes(tmp_path):
    app = create_app(_make_settings(tmp_path, token="secret123"), trello_client=StubTrello(), agy_client=StubAgy())
    client = TestClient(app)

    assert client.get("/").status_code == 200
    assert client.get("/api/markets").status_code == 401
    assert client.get("/api/markets", headers={"X-Auth-Token": "wrong"}).status_code == 401
    assert client.get("/api/markets", headers={"X-Auth-Token": "secret123"}).status_code == 200
    assert client.get("/api/markets", headers={"Authorization": "Bearer secret123"}).status_code == 200
```

- [ ] **Step 2: Run tests inside Docker to verify they fail**

Run: `docker compose build && docker compose run --rm --no-deps app pytest tests/test_api.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.main'`.

- [ ] **Step 3: Implement `app/main.py`, `app/static/index.html`, and `README.md`**

Key details:
- `app/main.py`:
  - `create_app(...)` wires `YamlStore`, `TrelloClient`, `AgyClient`, and `SortService` cleanly (closing owned `TrelloClient` on lifespan shutdown).
  - `GET /api/cards`: if `settings.trello_board_id` is configured, fetch open board cards and ensure `default_card_id` is present & marked `is_default=True`; if `trello_board_id` is unset, fetch single `get_card_summary(default_card_id, is_default=True)`.
  - `POST /api/sort`: serialize concurrent sorts with an `asyncio.Lock` so rapid double-taps on the phone cannot race on YAML files or Trello `pos` writes.
- `app/static/index.html`:
  - Mobile-first German UI (`viewport`, `apple-mobile-web-app-capable`), no external CDN dependencies (works offline on basement LAN).
  - Card dropdown (defaults to `default_card_id`), large thumb-friendly button per market (disables during in-flight sort with spinner text), delete `[×]` button with `confirm(...)`, `+ Neuer Markt` inline form, clear feedback box displaying sorted item count, newly classified count, learned department changes, warnings, or errors.
  - Supports `?token=...` query parameter (stored to `localStorage`) and prompts for token automatically if an `/api/*` call returns `401`.
- `README.md`:
  - Concise German Docker-only instructions: `.env` setup (how to obtain Trello API Key via Power-Up Admin Portal + Token), `docker compose up -d --build`, running tests via `docker compose run --rm --no-deps app pytest -v`, and manual editing of `data/markets.yaml` & `data/item_cache.yaml`.

- [ ] **Step 4: Run the full Docker test suite and verify container boot**

Run: `docker compose build && docker compose run --rm --no-deps app pytest -v`
Expected: ALL tests across `test_storage.py`, `test_normalizer.py`, `test_sorter_core.py`, `test_trello_client.py`, `test_agy_client.py`, `test_sort_service.py`, and `test_api.py` PASS.

- [ ] **Step 5: Commit**

```bash
git add app/main.py app/static/index.html README.md tests/test_api.py
git commit -m "feat: add FastAPI endpoints, mobile web UI, and Docker usage docs"
```
