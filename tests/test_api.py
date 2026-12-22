import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models import (
    AgyError,
    CardSummary,
    CheckItem,
    Checklist,
    SafetyValidationError,
    TrelloError,
)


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

    async def create_check_item(self, checklist_id, name, pos="bottom"):
        numeric_pos = float(pos) if isinstance(pos, (int, float)) else 99999.0
        return CheckItem(id=f"hdr-{name}", name=name, state="incomplete", pos=numeric_pos)

    async def delete_check_item(self, checklist_id, check_item_id):
        pass

    async def update_check_item_pos(self, card_id, checklist_id, check_item_id, pos, name=None):
        pass

    async def aclose(self):
        pass


class StubAgy:
    async def classify_items(self, items, departments):
        return {"cola": "Getränke", "äpfel": "Obst & Gemüse"}

    async def learn_department_order(self, market_name, current_departments, moved_events):
        return current_departments


def _make_settings(tmp_path, token=None, board_id="board1", default_card_id="default_c"):
    return Settings(
        trello_api_key="k",
        trello_token="t",
        trello_default_card_id=default_card_id,
        trello_board_id=board_id,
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
    assert "readTokenFromHash" in html.text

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
    assert client.get("/health").status_code == 200
    assert client.get("/api/markets").status_code == 401
    assert client.post("/api/markets", json={"name": "Rewe"}).status_code == 401
    assert client.delete("/api/markets/rewe").status_code == 401
    assert client.get("/api/cards").status_code == 401
    assert client.post("/api/sort", json={"market_id": "rewe"}).status_code == 401
    assert client.get("/api/markets", headers={"X-Auth-Token": "wrong"}).status_code == 401
    assert client.get("/api/markets", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/markets", headers={"X-Auth-Token": "secret123"}).status_code == 200
    assert client.get("/api/markets", headers={"Authorization": "Bearer secret123"}).status_code == 200


def test_cards_fallback_and_missing_default_card(tmp_path):
    class BoardWithoutDefault(StubTrello):
        async def get_board_cards(self, board_id, default_card_id=None):
            return [CardSummary(id="other_c", name="Grillen", is_default=False)]

    # Board configured, default card missing from board list -> fetched and marked default
    app = create_app(
        _make_settings(tmp_path / "with_board", board_id="board1", default_card_id="default_c"),
        trello_client=BoardWithoutDefault(),
        agy_client=StubAgy(),
    )
    client = TestClient(app)
    res = client.get("/api/cards")
    assert res.status_code == 200
    cards = res.json()["cards"]
    assert len(cards) == 2
    assert cards[0] == {"id": "default_c", "name": "Standardkarte", "is_default": True}

    # No board configured -> single default card summary
    app_no_board = create_app(
        _make_settings(tmp_path / "no_board", board_id=None, default_card_id="default_c"),
        trello_client=StubTrello(),
        agy_client=StubAgy(),
    )
    res = TestClient(app_no_board).get("/api/cards")
    assert res.status_code == 200
    assert res.json() == {
        "default_card_id": "default_c",
        "last_selected_card_id": None,
        "cards": [{"id": "default_c", "name": "Standardkarte", "is_default": True}],
    }

    # Neither card_id nor TRELLO_DEFAULT_CARD_ID -> 400 on /api/sort
    app_no_default = create_app(
        _make_settings(tmp_path / "no_default", board_id=None, default_card_id=""),
        trello_client=StubTrello(),
        agy_client=StubAgy(),
    )
    client_no_default = TestClient(app_no_default)
    assert client_no_default.get("/api/cards").json() == {
        "default_card_id": "",
        "last_selected_card_id": None,
        "cards": [],
    }
    assert client_no_default.post("/api/markets", json={"name": "Rewe"}).status_code == 201
    assert client_no_default.post("/api/sort", json={"market_id": "rewe"}).status_code == 400


def test_sort_and_cards_error_status_mapping(tmp_path):
    class FailingTrello(StubTrello):
        async def get_board_cards(self, board_id, default_card_id=None):
            raise TrelloError("trello down")

        async def get_card_checklists(self, card_id):
            raise TrelloError("trello down")

    class FailingAgy(StubAgy):
        async def classify_items(self, items, departments):
            raise AgyError("agy failed")

    # Unknown market -> 404
    app = create_app(_make_settings(tmp_path / "ok"), trello_client=StubTrello(), agy_client=StubAgy())
    client = TestClient(app)
    assert client.post("/api/sort", json={"market_id": "missing"}).status_code == 404

    # TrelloError -> 502
    app_trello_err = create_app(
        _make_settings(tmp_path / "trello_err"),
        trello_client=FailingTrello(),
        agy_client=StubAgy(),
    )
    c_trello = TestClient(app_trello_err)
    c_trello.post("/api/markets", json={"name": "Rewe"})
    assert c_trello.get("/api/cards").status_code == 502
    assert c_trello.post("/api/sort", json={"market_id": "rewe"}).status_code == 502

    # AgyError -> 502
    app_agy_err = create_app(
        _make_settings(tmp_path / "agy_err"),
        trello_client=StubTrello(),
        agy_client=FailingAgy(),
    )
    c_agy = TestClient(app_agy_err)
    c_agy.post("/api/markets", json={"name": "Rewe"})
    assert c_agy.post("/api/sort", json={"market_id": "rewe"}).status_code == 502

    # SafetyValidationError -> 500
    app_safety_err = create_app(
        _make_settings(tmp_path / "safety_err"),
        trello_client=StubTrello(),
        agy_client=StubAgy(),
    )
    c_safety = TestClient(app_safety_err)
    c_safety.post("/api/markets", json={"name": "Rewe"})

    async def boom(*args, **kwargs):
        raise SafetyValidationError("integrity violated")

    app_safety_err.state.sort_service.sort_card = boom
    assert c_safety.post("/api/sort", json={"market_id": "rewe"}).status_code == 500


@pytest.mark.asyncio
async def test_concurrent_sort_requests_are_serialized(tmp_path):
    in_flight = 0
    max_in_flight = 0

    class SlowTrello(StubTrello):
        async def get_card_checklists(self, card_id):
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            try:
                await asyncio.sleep(0.05)
                return await super().get_card_checklists(card_id)
            finally:
                in_flight -= 1

    app = create_app(_make_settings(tmp_path), trello_client=SlowTrello(), agy_client=StubAgy())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.post("/api/markets", json={"name": "Rewe"})).status_code == 201
        r1, r2 = await asyncio.gather(
            client.post("/api/sort", json={"market_id": "rewe"}),
            client.post("/api/sort", json={"market_id": "rewe"}),
        )

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert max_in_flight == 1


def test_lifespan_closes_only_owned_trello_client(tmp_path, monkeypatch):
    injected = StubTrello()
    injected.aclose = AsyncMock()
    app_injected = create_app(
        _make_settings(tmp_path / "injected"),
        trello_client=injected,
        agy_client=StubAgy(),
    )
    with TestClient(app_injected) as client:
        assert client.get("/health").status_code == 200
    injected.aclose.assert_not_awaited()

    owned = StubTrello()
    owned.aclose = AsyncMock()
    monkeypatch.setattr("app.main.TrelloClient", MagicMock(return_value=owned))
    app_owned = create_app(_make_settings(tmp_path / "owned"), agy_client=StubAgy())
    with TestClient(app_owned) as client:
        assert client.get("/health").status_code == 200
    owned.aclose.assert_awaited_once()


def test_last_selected_card_persisted_on_backend_across_clients(tmp_path):
    app = create_app(_make_settings(tmp_path), trello_client=StubTrello(), agy_client=StubAgy())
    client_browser_a = TestClient(app)
    client_browser_b = TestClient(app)

    assert client_browser_a.post("/api/markets", json={"name": "Rewe"}).status_code == 201
    assert client_browser_a.get("/api/cards").json()["last_selected_card_id"] is None

    # Browser A selects other_c -> Browser B immediately sees it from backend
    assert client_browser_a.put("/api/cards/selected", json={"card_id": "   "}).status_code == 400
    sel = client_browser_a.put("/api/cards/selected", json={"card_id": "other_c"})
    assert sel.status_code == 200
    assert sel.json() == {"card_id": "other_c"}
    assert client_browser_b.get("/api/cards").json()["last_selected_card_id"] == "other_c"

    # Sorting without explicit card_id uses backend's last_selected_card_id
    sort_res = client_browser_b.post("/api/sort", json={"market_id": "rewe"})
    assert sort_res.status_code == 200
    assert sort_res.json()["card_id"] == "other_c"

    # Sorting with explicit card_id updates backend's last_selected_card_id
    sort_res2 = client_browser_b.post("/api/sort", json={"market_id": "rewe", "card_id": "default_c"})
    assert sort_res2.status_code == 200
    assert client_browser_a.get("/api/cards").json()["last_selected_card_id"] == "default_c"


def test_category_management_endpoints_crud_validation_and_cache_resets(tmp_path):
    from app.models import DEFAULT_DEPARTMENTS

    app = create_app(_make_settings(tmp_path), trello_client=StubTrello(), agy_client=StubAgy())
    client = TestClient(app)

    # Default departments GET & PUT validation
    res_def = client.get("/api/default-departments")
    assert res_def.status_code == 200
    assert res_def.json() == {"departments": DEFAULT_DEPARTMENTS}

    assert client.put("/api/default-departments", json={"departments": []}).status_code == 400
    assert client.put("/api/default-departments", json={"departments": ["Obst", "obst"]}).status_code == 400
    assert client.put("/api/default-departments", json={"departments": ["--- Obst"]}).status_code == 400
    assert client.put("/api/default-departments", json={"departments": ["A" * 81]}).status_code == 400

    res_def_put = client.put(
        "/api/default-departments",
        json={"departments": ["  Obst  ", "Getränke", "Sonstiges"]},
    )
    assert res_def_put.status_code == 200
    assert res_def_put.json() == {"departments": ["Obst", "Getränke", "Sonstiges"]}

    # Newly created market inherits updated default departments
    created = client.post("/api/markets", json={"name": "HIT"}).json()
    assert created["departments"] == ["Obst", "Getränke", "Sonstiges"]

    # Seed cache with defaults + market overrides
    store = app.state.store
    cache = store.load_item_cache()
    cache.defaults = {"äpfel": "Obst", "cola": "Getränke"}
    cache.market_overrides = {"hit": {"birnen": "Obst", "wasser": "Getränke"}}
    store.save_item_cache(cache)

    # Unknown market -> 404; invalid departments -> 400
    assert client.put("/api/markets/missing/departments", json={"departments": ["Obst"]}).status_code == 404
    assert client.put("/api/markets/hit/departments", json={"departments": []}).status_code == 400
    assert client.put("/api/markets/hit/departments", json={"departments": ["Obst", "obst"]}).status_code == 400

    # Valid update prunes orphaned override for removed category "Obst"
    res_upd = client.put(
        "/api/markets/hit/departments",
        json={"departments": ["Getränke", "Gemüse", "Sonstiges"]},
    )
    assert res_upd.status_code == 200
    assert res_upd.json() == {
        "market": {
            "id": "hit",
            "name": "HIT",
            "departments": ["Getränke", "Gemüse", "Sonstiges"],
        },
        "removed_overrides": 1,
    }

    # Cache summary reflects remaining counts
    assert client.get("/api/cache/summary").json() == {
        "defaults_count": 2,
        "market_override_counts": {"hit": 1},
    }

    # Clear market overrides (404 on unknown, idempotent on second call)
    assert client.delete("/api/markets/missing/overrides").status_code == 404
    res_clr_m = client.delete("/api/markets/hit/overrides")
    assert res_clr_m.status_code == 200
    assert res_clr_m.json() == {"market_id": "hit", "removed_count": 1}
    assert client.delete("/api/markets/hit/overrides").json() == {"market_id": "hit", "removed_count": 0}

    # Seed another override to prove clearing defaults does not touch market overrides
    cache2 = store.load_item_cache()
    cache2.market_overrides = {"hit": {"wasser": "Getränke"}}
    store.save_item_cache(cache2)

    res_clr_d = client.delete("/api/cache/defaults")
    assert res_clr_d.status_code == 200
    assert res_clr_d.json() == {"market_id": None, "removed_count": 2}
    assert client.delete("/api/cache/defaults").json() == {"market_id": None, "removed_count": 0}
    assert client.get("/api/cache/summary").json() == {
        "defaults_count": 0,
        "market_override_counts": {"hit": 1},
    }


def test_optional_auth_token_protects_category_management_routes(tmp_path):
    app = create_app(
        _make_settings(tmp_path, token="secret123"),
        trello_client=StubTrello(),
        agy_client=StubAgy(),
    )
    client = TestClient(app)
    headers = {"Authorization": "Bearer secret123"}
    assert client.post("/api/markets", json={"name": "HIT"}, headers=headers).status_code == 201

    assert client.get("/api/default-departments").status_code == 401
    assert client.put("/api/default-departments", json={"departments": ["Obst"]}).status_code == 401
    assert client.put("/api/markets/hit/departments", json={"departments": ["Obst"]}).status_code == 401
    assert client.get("/api/cache/summary").status_code == 401
    assert client.delete("/api/markets/hit/overrides").status_code == 401
    assert client.delete("/api/cache/defaults").status_code == 401

    assert client.get("/api/default-departments", headers=headers).status_code == 200
    assert client.put("/api/default-departments", json={"departments": ["Obst"]}, headers=headers).status_code == 200
    assert client.put("/api/markets/hit/departments", json={"departments": ["Obst"]}, headers=headers).status_code == 200
    assert client.get("/api/cache/summary", headers=headers).status_code == 200
    assert client.delete("/api/markets/hit/overrides", headers=headers).status_code == 200
    assert client.delete("/api/cache/defaults", headers=headers).status_code == 200


def test_frontend_includes_category_management_view(tmp_path):
    app = create_app(_make_settings(tmp_path), trello_client=StubTrello(), agy_client=StubAgy())
    client = TestClient(app)
    html = client.get("/").text

    assert "Kategorien verwalten" in html
    assert "category-target-select" in html
    assert "category-view" in html
    assert "/api/default-departments" in html
    assert "/api/cache/summary" in html
    assert "/api/cache/defaults" in html
    assert "/overrides" in html
    # Category view reloads markets on open and returns to main view on load failure
    assert 'apiFetch("/api/markets")' in html
    assert "mainView.classList.remove(\"hidden\")" in html


@pytest.mark.asyncio
async def test_category_update_serializes_with_inflight_sort(tmp_path):
    sort_entered = asyncio.Event()
    release_sort = asyncio.Event()

    class BlockingTrello(StubTrello):
        async def get_card_checklists(self, card_id):
            sort_entered.set()
            await release_sort.wait()
            return await super().get_card_checklists(card_id)

    app = create_app(_make_settings(tmp_path), trello_client=BlockingTrello(), agy_client=StubAgy())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.post("/api/markets", json={"name": "HIT"})).status_code == 201
        sort_task = asyncio.create_task(client.post("/api/sort", json={"market_id": "hit"}))
        await sort_entered.wait()

        update_task = asyncio.create_task(
            client.put("/api/markets/hit/departments", json={"departments": ["Getränke", "Obst"]})
        )
        await asyncio.sleep(0.05)
        # Update MUST wait for sort_lock instead of racing with in-flight sort
        assert not update_task.done()

        release_sort.set()
        sort_res, update_res = await asyncio.gather(sort_task, update_task)

    assert sort_res.status_code == 200
    assert update_res.status_code == 200
    assert app.state.store.get_market("hit").departments == ["Getränke", "Obst"]
    snap = app.state.store.get_snapshot("default_c", "cl1")
    assert snap is not None
    assert snap.market_id == "__ui_updated__"
