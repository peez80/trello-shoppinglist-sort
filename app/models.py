from typing import Literal

from pydantic import BaseModel, Field

DEFAULT_DEPARTMENTS: list[str] = [
    "Obst & Gemüse",
    "Backwaren",
    "Kühlregal",
    "Fleisch & Wurst",
    "Trockensortiment",
    "Konserven & Gewürze",
    "Tiefkühl",
    "Getränke",
    "Drogerie & Haushalt",
    "Süßwaren & Snacks",
    "Sonstiges",
]


class SorterError(Exception):
    """Base exception for sorter domain errors."""


class SafetyValidationError(SorterError):
    """Raised when an AI or sorting output fails safety invariant checks."""


class AgyError(SorterError):
    """Raised when invoking the agy CLI fails or returns invalid output."""


class TrelloError(SorterError):
    """Raised when a Trello API request fails."""


class MarketExistsError(SorterError):
    """Raised when attempting to create a market whose slug already exists."""


class MarketNotFoundError(SorterError):
    """Raised when a requested market cannot be found."""


class CheckItem(BaseModel):
    id: str
    name: str
    state: Literal["complete", "incomplete"]
    pos: float


class Checklist(BaseModel):
    id: str
    name: str
    items: list[CheckItem]


class CardSummary(BaseModel):
    id: str
    name: str
    is_default: bool = False


class Market(BaseModel):
    id: str
    name: str
    departments: list[str]


class ItemCache(BaseModel):
    defaults: dict[str, str] = Field(default_factory=dict)
    market_overrides: dict[str, dict[str, str]] = Field(default_factory=dict)


class SnapshotItem(BaseModel):
    id: str
    name: str
    department: str


class SnapshotHeader(BaseModel):
    id: str
    department: str


class ChecklistSnapshot(BaseModel):
    market_id: str
    items: list[SnapshotItem]
    headers: list[SnapshotHeader] = Field(default_factory=list)


class MovedItemEvent(BaseModel):
    checklist_name: str
    item_name: str
    item_department: str
    before_item: str | None
    before_department: str | None
    after_item: str | None
    after_department: str | None


class ChecklistSortSummary(BaseModel):
    checklist_id: str
    checklist_name: str
    total_items: int
    updated_items: int


class SortResult(BaseModel):
    card_id: str
    market_id: str
    market_name: str
    checklists: list[ChecklistSortSummary]
    total_items: int
    newly_classified: int
    learned_departments: list[str] | None
    learning_applied: bool
    warnings: list[str] = Field(default_factory=list)
