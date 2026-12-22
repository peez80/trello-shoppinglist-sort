import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
import secrets

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.agy_client import AgyClient
from app.config import Settings, get_settings
from app.models import (
    AgyError,
    CardSummary,
    Market,
    MarketExistsError,
    MarketNotFoundError,
    SafetyValidationError,
    SortResult,
    TrelloError,
)
from app.sorter import SortService
from app.storage import YamlStore
from app.trello_client import TrelloClient

_STATIC_DIR = Path(__file__).resolve().parent / "static"


class CreateMarketRequest(BaseModel):
    name: str


class MarketsResponse(BaseModel):
    markets: list[Market]


class CardsResponse(BaseModel):
    default_card_id: str
    last_selected_card_id: str | None = None
    cards: list[CardSummary]


class SelectCardRequest(BaseModel):
    card_id: str


class SortRequest(BaseModel):
    market_id: str
    card_id: str | None = None


class UpdateDepartmentsRequest(BaseModel):
    departments: list[str]


class DefaultDepartmentsResponse(BaseModel):
    departments: list[str]


class UpdateMarketDepartmentsResponse(BaseModel):
    market: Market
    removed_overrides: int


class CacheSummaryResponse(BaseModel):
    defaults_count: int
    market_override_counts: dict[str, int]


class ClearOverridesResponse(BaseModel):
    removed_count: int
    market_id: str | None = None


def _token_matches(candidate: str | None, expected: str) -> bool:
    if candidate is None:
        return False
    return secrets.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def create_app(
    settings: Settings | None = None,
    trello_client: TrelloClient | None = None,
    agy_client: AgyClient | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_settings = settings if settings is not None else get_settings()
    store = YamlStore(resolved_settings.data_dir)
    owns_trello = trello_client is None
    trello = (
        trello_client
        if trello_client is not None
        else TrelloClient(
            api_key=resolved_settings.trello_api_key,
            token=resolved_settings.trello_token,
        )
    )
    agy = (
        agy_client
        if agy_client is not None
        else AgyClient(
            agy_bin=resolved_settings.agy_bin,
            timeout_seconds=resolved_settings.agy_timeout_seconds,
            effort=resolved_settings.agy_effort,
            model=resolved_settings.agy_model,
        )
    )
    sort_service = SortService(
        store=store,
        trello=trello,
        agy=agy,
        enable_ai_learning=resolved_settings.enable_ai_learning,
    )
    sort_lock = asyncio.Lock()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if owns_trello:
                await trello.aclose()

    app = FastAPI(title="Trello Einkaufszettel Sorter", lifespan=lifespan)
    app.state.settings = resolved_settings
    app.state.store = store
    app.state.trello = trello
    app.state.agy = agy
    app.state.sort_service = sort_service
    app.state.sort_lock = sort_lock

    def require_auth(
        authorization: str | None = Header(default=None),
        x_auth_token: str | None = Header(default=None, alias="X-Auth-Token"),
    ) -> None:
        expected_token = resolved_settings.app_auth_token
        if not expected_token:
            return

        bearer_token: str | None = None
        if authorization:
            scheme, sep, credentials = authorization.partition(" ")
            if sep and scheme.lower() == "bearer":
                bearer_token = credentials.strip()

        x_ok = _token_matches(x_auth_token, expected_token)
        bearer_ok = _token_matches(bearer_token, expected_token)
        if not (x_ok or bearer_ok):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized",
                headers={"WWW-Authenticate": "Bearer"},
            )

    @app.get("/", response_class=FileResponse)
    async def index() -> FileResponse:
        return FileResponse(_STATIC_DIR / "index.html", media_type="text/html")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    api_router = APIRouter(prefix="/api", dependencies=[Depends(require_auth)])

    @api_router.get("/markets", response_model=MarketsResponse)
    async def list_markets() -> MarketsResponse:
        return MarketsResponse(markets=store.list_markets())

    @api_router.post("/markets", response_model=Market, status_code=status.HTTP_201_CREATED)
    async def create_market(payload: CreateMarketRequest) -> Market:
        try:
            return store.create_market(payload.name)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        except MarketExistsError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc

    @api_router.delete("/markets/{market_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_market(market_id: str) -> Response:
        async with app.state.sort_lock:
            try:
                store.delete_market(market_id)
            except MarketNotFoundError as exc:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=str(exc),
                ) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @api_router.get("/default-departments", response_model=DefaultDepartmentsResponse)
    async def get_default_departments() -> DefaultDepartmentsResponse:
        return DefaultDepartmentsResponse(departments=store.get_default_departments())

    @api_router.put("/default-departments", response_model=DefaultDepartmentsResponse)
    async def update_default_departments(
        payload: UpdateDepartmentsRequest,
    ) -> DefaultDepartmentsResponse:
        async with app.state.sort_lock:
            try:
                departments = store.update_default_departments(payload.departments)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=str(exc),
                ) from exc
        return DefaultDepartmentsResponse(departments=departments)

    @api_router.put(
        "/markets/{market_id}/departments",
        response_model=UpdateMarketDepartmentsResponse,
    )
    async def update_market_departments(
        market_id: str,
        payload: UpdateDepartmentsRequest,
    ) -> UpdateMarketDepartmentsResponse:
        async with app.state.sort_lock:
            try:
                market, removed_overrides = store.replace_market_departments(
                    market_id, payload.departments
                )
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=str(exc),
                ) from exc
            except MarketNotFoundError as exc:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=str(exc),
                ) from exc
        return UpdateMarketDepartmentsResponse(
            market=market,
            removed_overrides=removed_overrides,
        )

    @api_router.get("/cache/summary", response_model=CacheSummaryResponse)
    async def get_cache_summary() -> CacheSummaryResponse:
        defaults_count, market_override_counts = store.get_cache_summary()
        return CacheSummaryResponse(
            defaults_count=defaults_count,
            market_override_counts=market_override_counts,
        )

    @api_router.delete(
        "/markets/{market_id}/overrides",
        response_model=ClearOverridesResponse,
    )
    async def clear_market_overrides(market_id: str) -> ClearOverridesResponse:
        async with app.state.sort_lock:
            try:
                removed_count = store.clear_market_overrides(market_id)
            except MarketNotFoundError as exc:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=str(exc),
                ) from exc
        return ClearOverridesResponse(
            market_id=market_id,
            removed_count=removed_count,
        )

    @api_router.delete("/cache/defaults", response_model=ClearOverridesResponse)
    async def clear_default_cache() -> ClearOverridesResponse:
        async with app.state.sort_lock:
            removed_count = store.clear_default_item_cache()
        return ClearOverridesResponse(
            market_id=None,
            removed_count=removed_count,
        )

    @api_router.get("/cards", response_model=CardsResponse)
    async def list_cards() -> CardsResponse:
        default_card_id = resolved_settings.trello_default_card_id.strip()
        try:
            if resolved_settings.trello_board_id:
                raw_cards = await trello.get_board_cards(
                    resolved_settings.trello_board_id,
                    default_card_id=default_card_id or None,
                )
                cards: list[CardSummary] = []
                found_default = False
                for card in raw_cards:
                    if default_card_id and card.id == default_card_id:
                        found_default = True
                        cards.append(card.model_copy(update={"is_default": True}))
                    else:
                        cards.append(card)
                if default_card_id and not found_default:
                    default_card = await trello.get_card_summary(
                        default_card_id,
                        is_default=True,
                    )
                    cards.insert(0, default_card)
            elif default_card_id:
                cards = [
                    await trello.get_card_summary(default_card_id, is_default=True)
                ]
            else:
                cards = []
        except TrelloError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=str(exc),
            ) from exc

        return CardsResponse(
            default_card_id=default_card_id,
            last_selected_card_id=store.get_last_selected_card_id(),
            cards=cards,
        )

    @api_router.put("/cards/selected")
    async def select_card(payload: SelectCardRequest) -> dict[str, str]:
        card_id = payload.card_id.strip()
        if not card_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="card_id darf nicht leer sein.",
            )
        store.set_last_selected_card_id(card_id)
        return {"card_id": card_id}

    @api_router.post("/sort", response_model=SortResult)
    async def sort_card(payload: SortRequest) -> SortResult:
        card_id = (
            (payload.card_id or "").strip()
            or (store.get_last_selected_card_id() or "")
            or resolved_settings.trello_default_card_id.strip()
        )
        if not card_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Keine card_id angegeben und TRELLO_DEFAULT_CARD_ID ist nicht konfiguriert.",
            )

        async with app.state.sort_lock:
            try:
                result = await app.state.sort_service.sort_card(payload.market_id, card_id)
            except MarketNotFoundError as exc:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=str(exc),
                ) from exc
            except (TrelloError, AgyError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=str(exc),
                ) from exc
            except SafetyValidationError as exc:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=str(exc),
                ) from exc
            store.set_last_selected_card_id(card_id)
            return result

    app.include_router(api_router)
    return app
