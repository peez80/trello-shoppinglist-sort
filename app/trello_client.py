from typing import Any
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from app.models import CardSummary, CheckItem, Checklist, TrelloError


class TrelloClient:
    """Async REST client for Trello board, card, and checklist operations."""

    def __init__(
        self,
        api_key: str,
        token: str,
        base_url: str = "https://api.trello.com/1",
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 20.0,
    ) -> None:
        self._api_key = api_key
        self._token = token
        normalized_base_url = f"{base_url.rstrip('/')}/"
        self._client = httpx.AsyncClient(
            base_url=normalized_base_url,
            transport=transport,
            timeout=timeout,
        )

    async def __aenter__(self) -> "TrelloClient":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the underlying HTTP client."""
        await self._client.aclose()

    def _sanitize(self, text: str) -> str:
        """Redact API credentials from error messages."""
        sanitized = text
        for secret in (self._api_key, self._token):
            if not secret:
                continue
            sanitized = sanitized.replace(secret, "[REDACTED]")
            encoded = quote(secret, safe="")
            if encoded != secret:
                sanitized = sanitized.replace(encoded, "[REDACTED]")
        return sanitized

    async def _request_json(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        """Execute an authenticated Trello API request and return parsed JSON."""
        query_params: dict[str, Any] = {
            **(params or {}),
            "key": self._api_key,
            "token": self._token,
        }
        relative_path = path.lstrip("/")
        try:
            response = await self._client.request(method, relative_path, params=query_params)
        except httpx.HTTPError as exc:
            raise TrelloError(f"Trello API request failed: {self._sanitize(str(exc))}") from exc

        if response.is_error:
            detail = self._sanitize(response.text.strip())
            if len(detail) > 300:
                detail = f"{detail[:300]}..."
            suffix = f": {detail}" if detail else ""
            raise TrelloError(
                f"Trello API request failed with status {response.status_code}{suffix}"
            )

        try:
            return response.json()
        except ValueError as exc:
            raise TrelloError(
                f"Trello API returned invalid JSON: {self._sanitize(str(exc))}"
            ) from exc

    async def get_board_cards(
        self,
        board_id: str,
        default_card_id: str | None = None,
    ) -> list[CardSummary]:
        """Fetch open cards on a Trello board."""
        payload = await self._request_json(
            "GET",
            f"boards/{quote(board_id, safe='')}/cards",
            params={"fields": "id,name"},
        )
        if not isinstance(payload, list):
            raise TrelloError("Trello API returned unexpected payload for board cards.")

        cards: list[CardSummary] = []
        for entry in payload:
            try:
                card = CardSummary.model_validate(
                    {
                        "id": entry["id"],
                        "name": entry["name"],
                        "is_default": entry["id"] == default_card_id,
                    }
                )
            except (KeyError, TypeError, ValidationError) as exc:
                raise TrelloError(
                    f"Trello API returned malformed card entry: {self._sanitize(str(exc))}"
                ) from exc
            cards.append(card)
        return cards

    async def get_card_summary(
        self,
        card_id: str,
        is_default: bool = False,
    ) -> CardSummary:
        """Fetch id and name for a single Trello card."""
        payload = await self._request_json(
            "GET",
            f"cards/{quote(card_id, safe='')}",
            params={"fields": "id,name"},
        )
        if not isinstance(payload, dict):
            raise TrelloError("Trello API returned unexpected payload for card summary.")
        try:
            return CardSummary.model_validate(
                {
                    "id": payload["id"],
                    "name": payload["name"],
                    "is_default": is_default,
                }
            )
        except (KeyError, TypeError, ValidationError) as exc:
            raise TrelloError(
                f"Trello API returned malformed card summary: {self._sanitize(str(exc))}"
            ) from exc

    async def get_card_checklists(self, card_id: str) -> list[Checklist]:
        """Fetch checklists on a card, with check items sorted ascending by pos."""
        payload = await self._request_json(
            "GET",
            f"cards/{quote(card_id, safe='')}/checklists",
        )
        if not isinstance(payload, list):
            raise TrelloError("Trello API returned unexpected payload for card checklists.")

        checklists: list[Checklist] = []
        for cl_raw in payload:
            try:
                raw_items = cl_raw.get("checkItems", [])
                items = [
                    CheckItem.model_validate(
                        {
                            "id": item["id"],
                            "name": item["name"],
                            "state": item["state"],
                            "pos": item["pos"],
                        }
                    )
                    for item in raw_items
                ]
                items.sort(key=lambda item: item.pos)
                checklist = Checklist.model_validate(
                    {
                        "id": cl_raw["id"],
                        "name": cl_raw["name"],
                        "items": items,
                    }
                )
            except (AttributeError, KeyError, TypeError, ValidationError) as exc:
                raise TrelloError(
                    f"Trello API returned malformed checklist entry: {self._sanitize(str(exc))}"
                ) from exc
            checklists.append(checklist)
        return checklists

    async def create_check_item(
        self,
        checklist_id: str,
        name: str,
        pos: float | str = "bottom",
    ) -> CheckItem:
        """Create a new check item on a Trello checklist."""
        payload = await self._request_json(
            "POST",
            f"checklists/{quote(checklist_id, safe='')}/checkItems",
            params={"name": name, "pos": pos},
        )
        if not isinstance(payload, dict):
            raise TrelloError("Trello API returned unexpected payload for created check item.")
        try:
            return CheckItem.model_validate(
                {
                    "id": payload["id"],
                    "name": payload["name"],
                    "state": payload.get("state", "incomplete"),
                    "pos": payload["pos"],
                }
            )
        except (KeyError, TypeError, ValidationError) as exc:
            raise TrelloError(
                f"Trello API returned malformed created check item: {self._sanitize(str(exc))}"
            ) from exc

    async def delete_check_item(
        self,
        checklist_id: str,
        check_item_id: str,
    ) -> None:
        """Delete a check item from a Trello checklist."""
        await self._request_json(
            "DELETE",
            (
                f"checklists/{quote(checklist_id, safe='')}"
                f"/checkItems/{quote(check_item_id, safe='')}"
            ),
        )

    async def update_check_item_pos(
        self,
        card_id: str,
        checklist_id: str,
        check_item_id: str,
        pos: float,
        name: str | None = None,
    ) -> None:
        """Update the position (and optionally name) of a checklist item on a Trello card."""
        params: dict[str, Any] = {"pos": pos}
        if name is not None:
            params["name"] = name
        await self._request_json(
            "PUT",
            (
                f"cards/{quote(card_id, safe='')}"
                f"/checklist/{quote(checklist_id, safe='')}"
                f"/checkItem/{quote(check_item_id, safe='')}"
            ),
            params=params,
        )
