import httpx
import pytest
from app.models import CheckItem, TrelloError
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


@pytest.mark.asyncio
async def test_get_card_summary_and_secret_redaction_on_errors():
    secret_key = "super-secret-api-key"
    secret_token = "super-secret-trello-token"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/1/cards/c9":
            assert request.url.params["fields"] == "id,name"
            assert request.url.params["key"] == secret_key
            assert request.url.params["token"] == secret_token
            return httpx.Response(200, json={"id": "c9", "name": "Wochenmarkt"})
        if request.url.path == "/1/cards/err_status":
            return httpx.Response(
                500,
                text=f"upstream failed for key={secret_key} token={secret_token}",
            )
        raise httpx.ConnectError(
            f"failed connecting to {request.url}",
            request=request,
        )

    client = TrelloClient(secret_key, secret_token, transport=httpx.MockTransport(handler))
    summary = await client.get_card_summary("c9", is_default=True)
    assert summary.id == "c9"
    assert summary.name == "Wochenmarkt"
    assert summary.is_default is True

    with pytest.raises(TrelloError) as exc_status:
        await client.get_card_summary("err_status")
    assert secret_key not in str(exc_status.value)
    assert secret_token not in str(exc_status.value)

    with pytest.raises(TrelloError) as exc_conn:
        await client.get_card_summary("err_conn")
    assert secret_key not in str(exc_conn.value)
    assert secret_token not in str(exc_conn.value)
    await client.aclose()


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
