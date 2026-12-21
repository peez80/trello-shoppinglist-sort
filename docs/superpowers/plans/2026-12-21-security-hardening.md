# Security Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Resolve five prioritized security findings: fail-closed `APP_AUTH_TOKEN` enforcement & disabled public API docs, non-root Docker container hardening, hash-only frontend token handling, race-free atomic YAML persistence, and sanitized API error responses with server-side logging.

**Architecture:** Harden configuration and API boundaries in `app/config.py` and `app/main.py`, synchronize and randomize atomic writes inside `app/storage.py`, remove query-string token handling in `app/static/index.html`, and run the container as a dedicated non-root user with dropped Linux capabilities in `Dockerfile` and Compose files.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2 (`pydantic-settings`), PyYAML, pytest, Docker / Docker Compose.

**Spec:** User-selected findings #1, #2, #7, #9, and #11 from the 2026-12-21 security audit.

## Global Constraints

- All tests must run and pass inside Docker (`docker compose run --rm --no-deps app pytest -v`) or local `pytest -v`.
- `docker-compose.prod.yml` is listed in `.gitignore` — update it locally in Task 5, but never `git add` or commit it.
- Keep zero external CDN dependencies in `app/static/index.html` and preserve `textContent`-only DOM rendering.
- Preserve existing UTF-8 human-readable YAML format (`allow_unicode=True`, `sort_keys=False`) in `app/storage.py`.
- Existing domain error codes (`400`, `401`, `404`, `409`, `500`, `502`) and `/health` (`200`, unauthenticated) must remain intact.

## Review Focus

- `APP_AUTH_TOKEN` set to whitespace-only (`"   "`) with `ALLOW_UNAUTHENTICATED=false` — must still fail closed at startup (treated as unset by `_empty_str_to_none`).
- Hash URL with `#token=abc&other=1` or `#token=abc` — must extract the token, strip only `token=...` from the URL bar via `history.replaceState`, and never read `?token=...` from `window.location.search`.
- Concurrent `POST /api/markets` / `YamlStore` writes and a simulated `os.replace` failure — must neither lose updates nor leave orphaned `*.tmp` files behind.
- `AgyError` / `TrelloError` / `SafetyValidationError` containing file paths or stderr snippets — HTTP response `detail` must only contain the generic German message while the full detail is logged at `ERROR` level.
- Non-root container (`uid=1000`) writing to `/data` and reading `/home/app/.gemini/antigravity-cli/antigravity-oauth-token` — must succeed without `PermissionError`.

---

### Task 1: Fail-Closed `APP_AUTH_TOKEN` & Disable Public OpenAPI Docs

**Files:**
- Modify: `app/config.py`
- Modify: `app/main.py`
- Modify: `.env.example`
- Modify: `README.md`
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `Settings` in `app/config.py`, `create_app` in `app/main.py`
- Produces: `Settings.allow_unauthenticated: bool = False` (env `ALLOW_UNAUTHENTICATED`); `create_app(...)` raises `RuntimeError` when both `app_auth_token` is `None` and `allow_unauthenticated` is `False`; `/docs`, `/redoc`, `/openapi.json` return `404`.

- [ ] **Step 1: Write failing tests in `tests/test_api.py`**

Update `_make_settings` in `tests/test_api.py` to accept `allow_unauthenticated: bool | None = None` (defaulting to `token is None` so existing tests explicitly opt in when testing without a token), and add two new tests:

```python
def test_create_app_fails_closed_without_auth_token(tmp_path):
    for bad_token in (None, "", "   "):
        settings = Settings(
            trello_api_key="k",
            trello_token="t",
            trello_default_card_id="default_c",
            data_dir=tmp_path,
            app_auth_token=bad_token,
            allow_unauthenticated=False,
        )
        with pytest.raises(RuntimeError, match="APP_AUTH_TOKEN"):
            create_app(settings, trello_client=StubTrello(), agy_client=StubAgy())


def test_openapi_docs_endpoints_are_disabled(tmp_path):
    app = create_app(
        _make_settings(tmp_path, token="secret123"),
        trello_client=StubTrello(),
        agy_client=StubAgy(),
    )
    client = TestClient(app)
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404
    assert client.get("/openapi.json").status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_api.py -k "fails_closed or openapi_docs" -v`
Expected: FAIL (`create_app` does not raise `RuntimeError`, and `/docs` returns `200`).

- [ ] **Step 3: Implement fail-closed check and disable OpenAPI docs**

1. In `app/config.py`, add `allow_unauthenticated: bool = False` to `Settings`.
2. In `app/main.py`, at the start of `create_app` right after `resolved_settings` is determined:
   - If `not resolved_settings.app_auth_token and not resolved_settings.allow_unauthenticated`, raise `RuntimeError("APP_AUTH_TOKEN must be configured (or set ALLOW_UNAUTHENTICATED=true explicitly for local development).")`.
   - Pass `docs_url=None, redoc_url=None, openapi_url=None` to `FastAPI(...)`.
3. In `.env.example`, add `# ALLOW_UNAUTHENTICATED=false` beneath `APP_AUTH_TOKEN=` with a short comment noting `APP_AUTH_TOKEN` is required by default.
4. In `README.md`, update the `APP_AUTH_TOKEN` description to state it is required by default unless `ALLOW_UNAUTHENTICATED=true` is explicitly set for local development.

- [ ] **Step 4: Run test suite to verify Task 1 passes**

Run: `pytest tests/test_api.py -v`
Expected: PASS (all tests in `tests/test_api.py` pass).

- [ ] **Step 5: Commit**

```bash
git add app/config.py app/main.py .env.example README.md tests/test_api.py
git commit -m "security: enforce APP_AUTH_TOKEN by default and disable OpenAPI docs"
```

---

### Task 2: Sanitize API Error Responses & Add Server-Side Logging

**Files:**
- Modify: `app/main.py`
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `TrelloError`, `AgyError`, `SafetyValidationError` from `app/models.py`
- Produces: Sanitized German `detail` strings on `502` and `500` responses in `app/main.py`, with full exception messages logged via `logging.getLogger(__name__).error(...)`.

- [ ] **Step 1: Write failing test in `tests/test_api.py`**

Add a test that checks both the sanitized HTTP response body and the server-side `ERROR` log via `caplog`:

```python
def test_upstream_and_safety_errors_are_sanitized_and_logged(tmp_path, caplog):
    class LeakTrello(StubTrello):
        async def get_board_cards(self, board_id, default_card_id=None):
            raise TrelloError("secret-trello-internal-detail")

        async def get_card_checklists(self, card_id):
            raise TrelloError("secret-trello-sort-detail")

    class LeakAgy(StubAgy):
        async def classify_items(self, items, departments):
            raise AgyError("agy binary not found at '/usr/local/bin/agy'")

    with caplog.at_level("ERROR", logger="app.main"):
        # TrelloError on /api/cards and /api/sort
        c_trello = TestClient(
            create_app(_make_settings(tmp_path / "t"), trello_client=LeakTrello(), agy_client=StubAgy())
        )
        c_trello.post("/api/markets", json={"name": "Rewe"})
        r_cards = c_trello.get("/api/cards")
        assert r_cards.status_code == 502
        assert "secret-trello-internal-detail" not in r_cards.json()["detail"]
        assert r_cards.json()["detail"] == "Trello-Anfrage fehlgeschlagen. Bitte später erneut versuchen."

        r_sort_t = c_trello.post("/api/sort", json={"market_id": "rewe"})
        assert r_sort_t.status_code == 502
        assert "secret-trello-sort-detail" not in r_sort_t.json()["detail"]
        assert r_sort_t.json()["detail"] == "Trello-Anfrage fehlgeschlagen. Bitte später erneut versuchen."

        # AgyError on /api/sort
        c_agy = TestClient(
            create_app(_make_settings(tmp_path / "a"), trello_client=StubTrello(), agy_client=LeakAgy())
        )
        c_agy.post("/api/markets", json={"name": "Rewe"})
        r_sort_a = c_agy.post("/api/sort", json={"market_id": "rewe"})
        assert r_sort_a.status_code == 502
        assert "/usr/local/bin/agy" not in r_sort_a.json()["detail"]
        assert r_sort_a.json()["detail"] == "KI-Klassifizierung fehlgeschlagen. Bitte später erneut versuchen."

        # SafetyValidationError on /api/sort
        app_s = create_app(_make_settings(tmp_path / "s"), trello_client=StubTrello(), agy_client=StubAgy())
        c_s = TestClient(app_s)
        c_s.post("/api/markets", json={"name": "Rewe"})

        async def boom(*args, **kwargs):
            raise SafetyValidationError("internal-item-id-999")

        app_s.state.sort_service.sort_card = boom
        r_sort_s = c_s.post("/api/sort", json={"market_id": "rewe"})
        assert r_sort_s.status_code == 500
        assert "internal-item-id-999" not in r_sort_s.json()["detail"]
        assert r_sort_s.json()["detail"] == "Interner Sicherheitsfehler beim Sortieren. Die Checkliste wurde nicht verändert."

    assert "secret-trello-internal-detail" in caplog.text
    assert "secret-trello-sort-detail" in caplog.text
    assert "/usr/local/bin/agy" in caplog.text
    assert "internal-item-id-999" in caplog.text
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_api.py::test_upstream_and_safety_errors_are_sanitized_and_logged -v`
Expected: FAIL because `detail` currently echoes `str(exc)` verbatim.

- [ ] **Step 3: Implement error sanitization and logging in `app/main.py`**

1. Add `import logging` and `logger = logging.getLogger(__name__)` at module level in `app/main.py`.
2. In `list_cards`, catch `TrelloError as exc`, log `logger.error("Trello error while listing cards: %s", exc)`, and raise `HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Trello-Anfrage fehlgeschlagen. Bitte später erneut versuchen.") from exc`.
3. In `sort_card`, split `(TrelloError, AgyError)` into separate handlers:
   - `TrelloError`: log `logger.error("Trello error while sorting card %s: %s", card_id, exc)` -> `502` with `"Trello-Anfrage fehlgeschlagen. Bitte später erneut versuchen."`
   - `AgyError`: log `logger.error("Agy error while sorting card %s: %s", card_id, exc)` -> `502` with `"KI-Klassifizierung fehlgeschlagen. Bitte später erneut versuchen."`
   - `SafetyValidationError`: log `logger.error("Safety validation failed while sorting card %s: %s", card_id, exc)` -> `500` with `"Interner Sicherheitsfehler beim Sortieren. Die Checkliste wurde nicht verändert."`

- [ ] **Step 4: Run tests to verify Task 2 passes**

Run: `pytest tests/test_api.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/main.py tests/test_api.py
git commit -m "security: sanitize upstream and safety error responses and log details server-side"
```

---

### Task 3: Fix YAML Persistence Race Condition & Add Market Name Length Limit

**Files:**
- Modify: `app/storage.py`
- Modify: `app/main.py`
- Test: `tests/test_storage.py`
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `YamlStore` in `app/storage.py`, `CreateMarketRequest` in `app/main.py`
- Produces: Thread-safe `YamlStore` using `threading.RLock` and unique `tempfile.NamedTemporaryFile` per `_write_yaml_atomic` call (with cleanup on error); `CreateMarketRequest.name` constrained to `max_length=80`.

- [ ] **Step 1: Write failing tests in `tests/test_storage.py` and `tests/test_api.py`**

In `tests/test_storage.py`:

```python
def test_concurrent_market_creation_and_state_writes_are_race_free(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    store = YamlStore(tmp_path)

    def worker(idx: int) -> None:
        store.create_market(f"Markt {idx}")
        store.set_last_selected_card_id(f"card_{idx}")

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(24)))

    markets = store.list_markets()
    assert len(markets) == 24
    assert {m.id for m in markets} == {f"markt-{i}" for i in range(24)}
    assert list(tmp_path.glob("*.tmp")) == []


def test_write_yaml_atomic_cleans_up_temp_file_on_replace_error(tmp_path, monkeypatch):
    from app.storage import _write_yaml_atomic

    def failing_replace(src, dst):
        raise OSError("simulated replace failure")

    monkeypatch.setattr("app.storage.os.replace", failing_replace)

    with pytest.raises(OSError, match="simulated replace failure"):
        _write_yaml_atomic(tmp_path / "markets.yaml", {"markets": []})

    assert list(tmp_path.glob("*")) == []
```

In `tests/test_api.py`:

```python
def test_create_market_rejects_overlong_name(tmp_path):
    app = create_app(_make_settings(tmp_path), trello_client=StubTrello(), agy_client=StubAgy())
    client = TestClient(app)
    assert client.post("/api/markets", json={"name": "A" * 81}).status_code == 422
    assert client.post("/api/markets", json={"name": "A" * 80}).status_code == 201
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_storage.py::test_concurrent_market_creation_and_state_writes_are_race_free tests/test_storage.py::test_write_yaml_atomic_cleans_up_temp_file_on_replace_error tests/test_api.py::test_create_market_rejects_overlong_name -v`
Expected: FAIL (race/lost updates or leftover `.tmp` file, and `201` instead of `422` for 81-char market name).

- [ ] **Step 3: Implement unique atomic temp files, `RLock` synchronization, and Pydantic length limit**

1. In `app/storage.py`:
   - Import `tempfile` and `threading`.
   - Rewrite `_write_yaml_atomic(path: Path, data: dict[str, Any]) -> None` to serialize YAML, write to `tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False)`, flush/close, and call `os.replace(tmp_name, path)`. On any exception, `os.unlink(tmp_name)` if it exists before re-raising.
   - Initialize `self._lock = threading.RLock()` in `YamlStore.__init__`.
   - Guard all file-reading/writing methods of `YamlStore` (`list_markets`, `get_market`, `create_market`, `delete_market`, `update_market_departments`, `load_item_cache`, `save_item_cache`, `get_snapshot`, `save_snapshot`, `delete_snapshot`, `get_last_selected_card_id`, `set_last_selected_card_id`) with `with self._lock:`.
2. In `app/main.py`:
   - Import `Field` from `pydantic` and change `CreateMarketRequest.name` to `name: str = Field(max_length=80)`.

- [ ] **Step 4: Run tests to verify Task 3 passes**

Run: `pytest tests/test_storage.py tests/test_api.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/storage.py app/main.py tests/test_storage.py tests/test_api.py
git commit -m "security: fix YAML write race condition with unique temp files and RLock"
```

---

### Task 4: Frontend Token Handling — Hash-Only (`#token`) & Strip From URL

**Files:**
- Modify: `app/static/index.html`
- Modify: `README.md`
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `GET /` serving `app/static/index.html`
- Produces: `captureTokenFromUrl()` in `app/static/index.html` reads only `#token=...`, stores it, and strips `token=...` from `window.location.hash` via `window.history.replaceState` without ever reading `window.location.search`.

- [ ] **Step 1: Write failing test in `tests/test_api.py`**

```python
def test_frontend_supports_hash_token_only_and_strips_it_from_url(tmp_path):
    app = create_app(_make_settings(tmp_path), trello_client=StubTrello(), agy_client=StubAgy())
    client = TestClient(app)
    html = client.get("/").text

    assert "readTokenFromHash" in html
    assert "stripTokenFromHash" in html
    assert "window.location.search" not in html
    assert "URLSearchParams" not in html
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_api.py::test_frontend_supports_hash_token_only_and_strips_it_from_url -v`
Expected: FAIL (`window.location.search` and `URLSearchParams` are currently present, and `stripTokenFromHash` is missing).

- [ ] **Step 3: Update `app/static/index.html` and `README.md`**

1. In `app/static/index.html`:
   - Add `stripTokenFromHash()` that splits `window.location.hash.slice(1)` on `&`, filters out parts starting with `"token="`, constructs `nextUrl = window.location.pathname + (remaining.length ? "#" + remaining.join("&") : "")`, and calls `window.history.replaceState({}, document.title, nextUrl)`.
   - Simplify `captureTokenFromUrl()` so it only calls `readTokenFromHash()`; if non-empty, calls `saveToken(hashToken)` and `stripTokenFromHash()`. Remove the `URLSearchParams` / `?token=` block completely.
2. In `README.md`, remove the sentence mentioning `?token=<APP_AUTH_TOKEN>` and note that `#token=<APP_AUTH_TOKEN>` is automatically stripped from the URL bar after loading.

- [ ] **Step 4: Run tests to verify Task 4 passes**

Run: `pytest tests/test_api.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/static/index.html README.md tests/test_api.py
git commit -m "security: remove query-string token support and strip hash token from URL"
```

---

### Task 5: Non-Root Docker Container & Compose Hardening

**Files:**
- Modify: `Dockerfile`
- Modify: `docker-compose.yml`
- Modify: `docker-compose.prod.yml` *(gitignored — local update only, do not commit)*
- Test: `tests/test_api.py` (or static Dockerfile/Compose verification test + Docker build/runtime check)

**Interfaces:**
- Consumes: `Dockerfile`, `docker-compose.yml`, `docker-compose.prod.yml`
- Produces: Container running as non-root user `app` (`uid=1000`, `gid=1000`, `HOME=/home/app`), OAuth token mounted at `/home/app/.gemini/antigravity-cli/antigravity-oauth-token:rw`, and `cap_drop: [ALL]` + `security_opt: ["no-new-privileges:true"]` in Compose files.

- [ ] **Step 1: Write failing configuration test in `tests/test_api.py`**

Add a test that inspects `Dockerfile` and `docker-compose.yml` from the repo root (skipping gracefully if not present inside a minimal runtime context) to verify non-root user and hardening flags:

```python
def test_dockerfile_and_compose_enforce_non_root_and_hardening():
    from pathlib import Path

    repo_root = Path(__file__).resolve().parent.parent
    dockerfile_path = repo_root / "Dockerfile"
    compose_path = repo_root / "docker-compose.yml"
    if not dockerfile_path.exists() or not compose_path.exists():
        pytest.skip("Dockerfile/docker-compose.yml not present inside container image")

    dockerfile = dockerfile_path.read_text(encoding="utf-8")
    compose = compose_path.read_text(encoding="utf-8")

    assert "USER app" in dockerfile
    assert "HOME=/home/app" in dockerfile
    assert "/home/app/.gemini/antigravity-cli/antigravity-oauth-token" in compose
    assert "/root/.gemini/" not in compose
    assert "cap_drop:" in compose
    assert "no-new-privileges:true" in compose
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_api.py::test_dockerfile_and_compose_enforce_non_root_and_hardening -v`
Expected: FAIL (`USER app` not in `Dockerfile`, `/root/.gemini/` still in `docker-compose.yml`).

- [ ] **Step 3: Harden `Dockerfile`, `docker-compose.yml`, and local `docker-compose.prod.yml`**

1. In `Dockerfile`:
   - After `COPY tests ./tests`, create group & user `app` (UID/GID `1000`, home `/home/app`, shell `/usr/sbin/nologin`), create `/data` and `/home/app/.gemini/antigravity-cli`, and `chown -R app:app /workspace /data /home/app`.
   - Set `ENV HOME=/home/app` and `USER app` before `EXPOSE 8000` and `CMD`.
2. In `docker-compose.yml`:
   - Update OAuth token volume mount target from `/root/.gemini/antigravity-cli/antigravity-oauth-token:rw` to `/home/app/.gemini/antigravity-cli/antigravity-oauth-token:rw` (and update commented optional paths to `/home/app/.gemini/...`).
   - Add `cap_drop: [ALL]` and `security_opt: ["no-new-privileges:true"]` to the `app` service.
3. Apply the same volume target and `cap_drop` / `security_opt` updates to the local gitignored `docker-compose.prod.yml`.
4. Note for host deployment: ensure the host `./data` directory and `antigravity-oauth-token` file are readable/writable by UID `1000` (or match the host UID via build arg if needed).

- [ ] **Step 4: Run full test suite and verify container runs as non-root**

Run:
```bash
docker compose build
docker compose run --rm --no-deps app id
docker compose run --rm --no-deps app pytest -v
```
Expected:
- `id` outputs `uid=1000(app) gid=1000(app) groups=1000(app)`.
- `pytest -v` passes all tests with 0 failures.

- [ ] **Step 5: Commit**

```bash
git add Dockerfile docker-compose.yml tests/test_api.py
git commit -m "security: run container as non-root app user and harden compose config"
```
