import os
import re
import tempfile
import threading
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
        raise RuntimeError(f"Expected YAML mapping in {path}")
    return loaded


def _write_yaml_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = yaml.safe_dump(
        data,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_name = tmp_file.name
            tmp_file.write(serialized)
            tmp_file.flush()
        os.replace(tmp_name, path)
    except BaseException:
        if tmp_name is not None and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


class YamlStore:
    """Human-editable UTF-8 YAML persistence for markets, item cache, and snapshots."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.markets_path = self.data_dir / "markets.yaml"
        self.item_cache_path = self.data_dir / "item_cache.yaml"
        self.snapshots_path = self.data_dir / "snapshots.yaml"
        self.state_path = self.data_dir / "state.yaml"
        self._lock = threading.RLock()

    def _save_markets(self, markets: list[Market]) -> None:
        _write_yaml_atomic(
            self.markets_path,
            {"markets": [market.model_dump() for market in markets]},
        )

    def list_markets(self) -> list[Market]:
        with self._lock:
            data = _read_yaml(self.markets_path)
            raw_markets = data.get("markets") or []
            return [Market.model_validate(entry) for entry in raw_markets]

    def get_market(self, market_id: str) -> Market:
        with self._lock:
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

        with self._lock:
            markets = self.list_markets()
            if any(existing.id == market_id for existing in markets):
                raise MarketExistsError(f"Market already exists: {market_id}")

            market = Market(
                id=market_id,
                name=cleaned_name,
                departments=(
                    list(departments)
                    if departments is not None
                    else list(DEFAULT_DEPARTMENTS)
                ),
            )
            markets.append(market)
            self._save_markets(markets)
            return market

    def delete_market(self, market_id: str) -> None:
        with self._lock:
            markets = self.list_markets()
            remaining = [market for market in markets if market.id != market_id]
            if len(remaining) == len(markets):
                raise MarketNotFoundError(f"Market not found: {market_id}")
            self._save_markets(remaining)

    def update_market_departments(
        self, market_id: str, departments: list[str]
    ) -> Market:
        with self._lock:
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

    def load_item_cache(self) -> ItemCache:
        with self._lock:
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
        with self._lock:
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
        with self._lock:
            data = _read_yaml(self.snapshots_path)
            key = f"{card_id}:{checklist_id}"
            raw = data.get(key)
            if raw is None:
                return None
            return ChecklistSnapshot.model_validate(raw)

    def save_snapshot(
        self, card_id: str, checklist_id: str, snapshot: ChecklistSnapshot
    ) -> None:
        with self._lock:
            data = _read_yaml(self.snapshots_path)
            key = f"{card_id}:{checklist_id}"
            data[key] = snapshot.model_dump()
            _write_yaml_atomic(self.snapshots_path, data)

    def delete_snapshot(self, card_id: str, checklist_id: str) -> None:
        with self._lock:
            data = _read_yaml(self.snapshots_path)
            key = f"{card_id}:{checklist_id}"
            if key not in data:
                return
            del data[key]
            _write_yaml_atomic(self.snapshots_path, data)

    def get_last_selected_card_id(self) -> str | None:
        with self._lock:
            data = _read_yaml(self.state_path)
            raw = data.get("last_selected_card_id")
            if not isinstance(raw, str):
                return None
            cleaned = raw.strip()
            return cleaned or None

    def set_last_selected_card_id(self, card_id: str | None) -> None:
        with self._lock:
            data = _read_yaml(self.state_path)
            cleaned = card_id.strip() if isinstance(card_id, str) else ""
            data["last_selected_card_id"] = cleaned or None
            _write_yaml_atomic(self.state_path, data)
