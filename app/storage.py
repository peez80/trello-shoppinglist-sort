import os
import re
from pathlib import Path
from typing import Any

import yaml

from app.models import (
    ChecklistSnapshot,
    DEFAULT_DEPARTMENTS,
    ItemCache,
    Market,
    MarketExistsError,
    MarketNotFoundError,
)

_UMLAUT_MAP = str.maketrans(
    {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "ß": "ss",
    }
)

UI_UPDATED_SNAPSHOT_MARKET_ID = "__ui_updated__"
_MAX_DEPARTMENT_NAME_LENGTH = 80


def validate_departments(departments: list[str]) -> list[str]:
    """Validate and normalize a list of department names."""
    if not departments:
        raise ValueError("Mindestens eine Kategorie ist erforderlich.")

    cleaned_list: list[str] = []
    seen_lower: set[str] = set()
    for raw in departments:
        cleaned = raw.strip()
        if not cleaned:
            raise ValueError("Kategoriename darf nicht leer sein.")
        if len(cleaned) > _MAX_DEPARTMENT_NAME_LENGTH:
            raise ValueError(
                f"Kategoriename darf maximal {_MAX_DEPARTMENT_NAME_LENGTH} Zeichen lang sein."
            )
        if cleaned.startswith("---"):
            raise ValueError("Kategoriename darf nicht mit '---' beginnen.")
        key = cleaned.casefold()
        if key in seen_lower:
            raise ValueError(f"Doppelte Kategorie: {cleaned}")
        seen_lower.add(key)
        cleaned_list.append(cleaned)

    return cleaned_list


def slugify_market_id(name: str) -> str:
    """Convert a human-readable market name into a URL/YAML-safe slug."""
    normalized = name.lower().translate(_UMLAUT_MAP)
    slug = re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")
    return slug


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    content = path.read_text(encoding="utf-8")
    loaded = yaml.safe_load(content)
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ValueError(f"Expected YAML mapping in {path}")
    return loaded


def _write_yaml_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp")
    serialized = yaml.safe_dump(
        data,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    tmp_path.write_text(serialized, encoding="utf-8")
    os.replace(tmp_path, path)


class YamlStore:
    """Human-editable UTF-8 YAML persistence for markets, item cache, and snapshots."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.markets_path = self.data_dir / "markets.yaml"
        self.item_cache_path = self.data_dir / "item_cache.yaml"
        self.snapshots_path = self.data_dir / "snapshots.yaml"
        self.state_path = self.data_dir / "state.yaml"

    def _save_markets(
        self,
        markets: list[Market],
        default_departments: list[str] | None = None,
    ) -> None:
        if default_departments is None:
            existing_data = _read_yaml(self.markets_path)
            raw_defaults = existing_data.get("default_departments")
            if isinstance(raw_defaults, list) and raw_defaults:
                default_departments = [str(entry) for entry in raw_defaults]

        payload: dict[str, Any] = {}
        if default_departments is not None:
            payload["default_departments"] = list(default_departments)
        payload["markets"] = [market.model_dump() for market in markets]
        _write_yaml_atomic(self.markets_path, payload)

    def get_default_departments(self) -> list[str]:
        data = _read_yaml(self.markets_path)
        raw_defaults = data.get("default_departments")
        if isinstance(raw_defaults, list) and raw_defaults:
            cleaned = [str(entry).strip() for entry in raw_defaults if str(entry).strip()]
            if cleaned:
                return cleaned
        return list(DEFAULT_DEPARTMENTS)

    def update_default_departments(self, departments: list[str]) -> list[str]:
        validated = validate_departments(departments)
        markets = self.list_markets()
        self._save_markets(markets, default_departments=validated)
        return validated

    def list_markets(self) -> list[Market]:
        data = _read_yaml(self.markets_path)
        raw_markets = data.get("markets") or []
        return [Market.model_validate(entry) for entry in raw_markets]

    def get_market(self, market_id: str) -> Market:
        for market in self.list_markets():
            if market.id == market_id:
                return market
        raise MarketNotFoundError(f"Market not found: {market_id}")

    def create_market(
        self, name: str, departments: list[str] | None = None
    ) -> Market:
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValueError("Market name must not be blank")

        market_id = slugify_market_id(cleaned_name)
        if not market_id:
            raise ValueError("Market name must contain alphanumeric characters")

        markets = self.list_markets()
        if any(existing.id == market_id for existing in markets):
            raise MarketExistsError(f"Market already exists: {market_id}")

        market = Market(
            id=market_id,
            name=cleaned_name,
            departments=(
                list(departments)
                if departments is not None
                else self.get_default_departments()
            ),
        )
        markets.append(market)
        self._save_markets(markets)
        return market

    def delete_market(self, market_id: str) -> None:
        markets = self.list_markets()
        remaining = [market for market in markets if market.id != market_id]
        if len(remaining) == len(markets):
            raise MarketNotFoundError(f"Market not found: {market_id}")
        self._save_markets(remaining)

        cache = self.load_item_cache()
        if market_id in cache.market_overrides:
            del cache.market_overrides[market_id]
            self.save_item_cache(cache)

        snapshots_data = _read_yaml(self.snapshots_path)
        if snapshots_data:
            remaining_snapshots = {
                key: raw
                for key, raw in snapshots_data.items()
                if not (isinstance(raw, dict) and raw.get("market_id") == market_id)
            }
            if len(remaining_snapshots) != len(snapshots_data):
                _write_yaml_atomic(self.snapshots_path, remaining_snapshots)

    def update_market_departments(
        self, market_id: str, departments: list[str]
    ) -> Market:
        markets = self.list_markets()
        updated_market: Market | None = None
        for index, market in enumerate(markets):
            if market.id == market_id:
                updated_market = Market(
                    id=market.id,
                    name=market.name,
                    departments=list(departments),
                )
                markets[index] = updated_market
                break

        if updated_market is None:
            raise MarketNotFoundError(f"Market not found: {market_id}")

        self._save_markets(markets)
        return updated_market

    def replace_market_departments(
        self, market_id: str, departments: list[str]
    ) -> tuple[Market, int]:
        validated = validate_departments(departments)
        updated_market = self.update_market_departments(market_id, validated)

        valid_set = set(validated)
        cache = self.load_item_cache()
        removed_overrides = 0
        overrides = cache.market_overrides.get(market_id)
        if overrides:
            orphaned_keys = [
                key for key, dept in overrides.items() if dept not in valid_set
            ]
            for key in orphaned_keys:
                del overrides[key]
                removed_overrides += 1
            if not overrides:
                del cache.market_overrides[market_id]
            if removed_overrides > 0:
                self.save_item_cache(cache)

        snapshots_data = _read_yaml(self.snapshots_path)
        if snapshots_data:
            snapshots_dirty = False
            for key, raw in list(snapshots_data.items()):
                if isinstance(raw, dict) and raw.get("market_id") == market_id:
                    snapshots_data[key] = ChecklistSnapshot(
                        market_id=UI_UPDATED_SNAPSHOT_MARKET_ID,
                        items=[],
                        headers=[],
                    ).model_dump()
                    snapshots_dirty = True
            if snapshots_dirty:
                _write_yaml_atomic(self.snapshots_path, snapshots_data)

        return updated_market, removed_overrides

    def get_cache_summary(self) -> tuple[int, dict[str, int]]:
        cache = self.load_item_cache()
        market_counts = {
            market_id: len(items)
            for market_id, items in cache.market_overrides.items()
            if items
        }
        return len(cache.defaults), market_counts

    def clear_market_overrides(self, market_id: str) -> int:
        self.get_market(market_id)
        cache = self.load_item_cache()
        removed = len(cache.market_overrides.get(market_id, {}))
        if market_id in cache.market_overrides:
            del cache.market_overrides[market_id]
            self.save_item_cache(cache)
        return removed

    def clear_default_item_cache(self) -> int:
        cache = self.load_item_cache()
        removed = len(cache.defaults)
        if cache.defaults:
            cache.defaults = {}
            self.save_item_cache(cache)
        return removed

    def load_item_cache(self) -> ItemCache:
        data = _read_yaml(self.item_cache_path)
        if not data:
            return ItemCache()
        normalized = dict(data)
        if normalized.get("defaults") is None:
            normalized["defaults"] = {}
        raw_overrides = normalized.get("market_overrides")
        if raw_overrides is None:
            normalized["market_overrides"] = {}
        elif isinstance(raw_overrides, dict):
            normalized["market_overrides"] = {
                market_id: ({} if items is None else items)
                for market_id, items in raw_overrides.items()
            }
        return ItemCache.model_validate(normalized)

    def save_item_cache(self, cache: ItemCache) -> None:
        _write_yaml_atomic(self.item_cache_path, cache.model_dump())

    def lookup_item_department(
        self, cache: ItemCache, market: Market, normalized_name: str
    ) -> str | None:
        override = cache.market_overrides.get(market.id, {}).get(normalized_name)
        if override is not None and override in market.departments:
            return override

        default = cache.defaults.get(normalized_name)
        if default is not None and default in market.departments:
            return default

        return None

    def record_item_department(
        self,
        cache: ItemCache,
        market: Market,
        normalized_name: str,
        department: str,
    ) -> None:
        if normalized_name not in cache.defaults:
            cache.defaults[normalized_name] = department
        elif cache.defaults[normalized_name] != department:
            cache.market_overrides.setdefault(market.id, {})[
                normalized_name
            ] = department
        elif market.id in cache.market_overrides:
            cache.market_overrides[market.id].pop(normalized_name, None)
            if not cache.market_overrides[market.id]:
                del cache.market_overrides[market.id]

    def get_snapshot(
        self, card_id: str, checklist_id: str
    ) -> ChecklistSnapshot | None:
        data = _read_yaml(self.snapshots_path)
        key = f"{card_id}:{checklist_id}"
        raw = data.get(key)
        if raw is None:
            return None
        return ChecklistSnapshot.model_validate(raw)

    def save_snapshot(
        self, card_id: str, checklist_id: str, snapshot: ChecklistSnapshot
    ) -> None:
        data = _read_yaml(self.snapshots_path)
        key = f"{card_id}:{checklist_id}"
        data[key] = snapshot.model_dump()
        _write_yaml_atomic(self.snapshots_path, data)

    def delete_snapshot(self, card_id: str, checklist_id: str) -> None:
        data = _read_yaml(self.snapshots_path)
        key = f"{card_id}:{checklist_id}"
        if key not in data:
            return
        del data[key]
        _write_yaml_atomic(self.snapshots_path, data)

    def get_last_selected_card_id(self) -> str | None:
        data = _read_yaml(self.state_path)
        raw = data.get("last_selected_card_id")
        if not isinstance(raw, str):
            return None
        cleaned = raw.strip()
        return cleaned or None

    def set_last_selected_card_id(self, card_id: str | None) -> None:
        data = _read_yaml(self.state_path)
        cleaned = card_id.strip() if isinstance(card_id, str) else ""
        data["last_selected_card_id"] = cleaned or None
        _write_yaml_atomic(self.state_path, data)
