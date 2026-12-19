from collections.abc import Callable
from dataclasses import dataclass, field
import math
import re

from app.models import (
    CheckItem,
    Checklist,
    ChecklistSnapshot,
    ItemCache,
    Market,
    SafetyValidationError,
)
from app.normalizer import normalize_item_name

_HEADER_PREFIX_RE = re.compile(r"^---\s*(.+)$")
_TRAILING_DASHES_RE = re.compile(r"(?:\s*-+)+\s*$")
_HEADER_TRAILING_DASHES = "------------"
_TRELLO_POS_STEP = 16384.0


def parse_header_name(name: str) -> str | None:
    """Return the trimmed category name if `name` is a `--- <Kategorie>` header, else None."""
    match = _HEADER_PREFIX_RE.match(name.strip())
    if not match:
        return None
    category = _TRAILING_DASHES_RE.sub("", match.group(1)).strip()
    return category or None


def format_header_name(department: str) -> str:
    """Format a department name into the canonical `--- <Kategorie> ------------` header text."""
    return f"--- {department.strip()} {_HEADER_TRAILING_DASHES}"


def partition_checklist_items(
    items: list[CheckItem],
) -> tuple[list[CheckItem], list[CheckItem]]:
    """Split checklist items (ordered by `pos`) into `(headers, shopping_items)`."""
    headers: list[CheckItem] = []
    shopping_items: list[CheckItem] = []
    for item in sorted(items, key=lambda entry: entry.pos):
        if parse_header_name(item.name) is not None:
            headers.append(item)
        else:
            shopping_items.append(item)
    return headers, shopping_items


def build_observed_sections(items: list[CheckItem]) -> dict[str, str | None]:
    """Map each shopping item ID to the parsed header name directly above it (or None)."""
    current_section: str | None = None
    sections: dict[str, str | None] = {}
    for item in sorted(items, key=lambda entry: entry.pos):
        parsed = parse_header_name(item.name)
        if parsed is not None:
            current_section = parsed
        else:
            sections[item.id] = current_section
    return sections


def resolve_department_name(raw_name: str, departments: list[str]) -> str | None:
    """Resolve `raw_name` case-insensitively against `departments`, returning canonical name."""
    target = raw_name.strip().casefold()
    for dept in departments:
        if dept.casefold() == target:
            return dept
    return None


@dataclass
class HeaderReconcileResult:
    departments: list[str]
    market_changed: bool
    cache_dirty: bool
    newly_added_departments: set[str] = field(default_factory=set)
    deleted_departments: set[str] = field(default_factory=set)


def reconcile_market_from_headers(
    market: Market,
    checklists: list[Checklist],
    snapshots_by_cl: dict[str, ChecklistSnapshot | None],
    cache: ItemCache,
    record_item_department: Callable[[ItemCache, Market, str, str], None],
) -> HeaderReconcileResult:
    """Deterministically reconcile market departments and item overrides from Trello headers."""
    departments = list(market.departments)
    cache_dirty = False
    newly_added: set[str] = set()
    deleted: set[str] = set()
    renamed_map: dict[str, str] = {}

    headers_by_cl: dict[str, list[CheckItem]] = {}
    shopping_by_cl: dict[str, list[CheckItem]] = {}
    sections_by_cl: dict[str, dict[str, str | None]] = {}
    for cl in checklists:
        cl_headers, cl_shopping = partition_checklist_items(cl.items)
        headers_by_cl[cl.id] = cl_headers
        shopping_by_cl[cl.id] = cl_shopping
        sections_by_cl[cl.id] = build_observed_sections(cl.items)

    # Step 1: Detect header renames (same-market snapshots only)
    for cl in checklists:
        snapshot = snapshots_by_cl.get(cl.id)
        if snapshot is None or snapshot.market_id != market.id:
            continue

        current_headers_by_id = {hdr.id: hdr for hdr in headers_by_cl[cl.id]}
        snap_items_by_id = {si.id: si for si in snapshot.items}
        cl_sections = sections_by_cl[cl.id]

        for snap_hdr in snapshot.headers:
            current_hdr = current_headers_by_id.get(snap_hdr.id)
            if current_hdr is None:
                continue
            new_raw = parse_header_name(current_hdr.name)
            if new_raw is None or new_raw == snap_hdr.department:
                continue

            old_dept = snap_hdr.department
            other_depts = [d for d in departments if d.casefold() != old_dept.casefold()]
            existing_target = resolve_department_name(new_raw, other_depts)

            if existing_target is not None:
                new_dept = existing_target
                other_header_uses_old = any(
                    hdr.id != snap_hdr.id
                    and (parse_header_name(hdr.name) or "").casefold() == old_dept.casefold()
                    for cl_hdrs in headers_by_cl.values()
                    for hdr in cl_hdrs
                )
                old_dept_removed_or_replaced = not other_header_uses_old
                if old_dept_removed_or_replaced:
                    departments = [d for d in departments if d != old_dept]
            else:
                new_dept = new_raw
                old_dept_removed_or_replaced = True
                departments = [new_dept if d == old_dept else d for d in departments]

            renamed_map[old_dept] = new_dept

            if old_dept_removed_or_replaced:
                overrides = cache.market_overrides.get(market.id)
                if overrides:
                    for norm_name, dept_val in list(overrides.items()):
                        if dept_val == old_dept:
                            overrides[norm_name] = new_dept
                            cache_dirty = True

            for item in shopping_by_cl[cl.id]:
                snap_item = snap_items_by_id.get(item.id)
                if snap_item is None or snap_item.department != old_dept:
                    continue
                if cl_sections.get(item.id) == new_raw:
                    record_item_department(
                        cache, market, normalize_item_name(item.name), new_dept
                    )
                    cache_dirty = True

    # Step 2: Detect newly added departments (skip completely on market switch)
    for cl in checklists:
        snapshot = snapshots_by_cl.get(cl.id)
        is_market_switch = snapshot is not None and snapshot.market_id != market.id
        if is_market_switch:
            continue

        cl_headers = headers_by_cl[cl.id]
        snap_header_ids = (
            {hdr.id for hdr in snapshot.headers}
            if snapshot is not None and snapshot.market_id == market.id
            else set()
        )
        parsed_names = [parse_header_name(hdr.name) for hdr in cl_headers]
        for idx, (hdr, raw_name) in enumerate(zip(cl_headers, parsed_names)):
            if raw_name is None:
                continue
            if hdr.id in snap_header_ids:
                continue
            if resolve_department_name(raw_name, departments) is not None:
                continue

            insert_at: int | None = None
            for prev_idx in range(idx - 1, -1, -1):
                prev_raw = parsed_names[prev_idx]
                if prev_raw is None:
                    continue
                prev_dept = resolve_department_name(prev_raw, departments)
                if prev_dept is not None:
                    insert_at = departments.index(prev_dept) + 1
                    break

            if insert_at is None:
                for next_idx in range(idx + 1, len(parsed_names)):
                    next_raw = parsed_names[next_idx]
                    if next_raw is None:
                        continue
                    next_dept = resolve_department_name(next_raw, departments)
                    if next_dept is not None:
                        insert_at = departments.index(next_dept)
                        break

            if insert_at is None:
                sonstiges = resolve_department_name("Sonstiges", departments)
                if sonstiges is not None:
                    insert_at = departments.index(sonstiges)
                else:
                    insert_at = len(departments)

            departments.insert(insert_at, raw_name)
            newly_added.add(raw_name)

    # Step 3: Detect deleted departments (same-market snapshots only)
    present_depts: set[str] = set()
    for cl_hdrs in headers_by_cl.values():
        for hdr in cl_hdrs:
            parsed = parse_header_name(hdr.name)
            if parsed is not None:
                resolved = resolve_department_name(parsed, departments)
                if resolved is not None:
                    present_depts.add(resolved)

    for cl in checklists:
        snapshot = snapshots_by_cl.get(cl.id)
        if snapshot is None or snapshot.market_id != market.id:
            continue

        for snap_hdr in snapshot.headers:
            if snap_hdr.department in renamed_map:
                continue
            if snap_hdr.department in departments and snap_hdr.department not in present_depts:
                departments = [d for d in departments if d != snap_hdr.department]
                deleted.add(snap_hdr.department)

                overrides = cache.market_overrides.get(market.id)
                if overrides:
                    for norm_name in [
                        k for k, v in overrides.items() if v == snap_hdr.department
                    ]:
                        del overrides[norm_name]
                        cache_dirty = True
                    if not overrides:
                        del cache.market_overrides[market.id]

    if not departments:
        departments = ["Sonstiges"]

    # Step 4: Detect reordered headers (same-market snapshots only)
    reordered_cl_ids: set[str] = set()
    for cl in checklists:
        snapshot = snapshots_by_cl.get(cl.id)
        if snapshot is None or snapshot.market_id != market.id:
            continue

        observed_order: list[str] = []
        seen: set[str] = set()
        for hdr in headers_by_cl[cl.id]:
            parsed = parse_header_name(hdr.name)
            if parsed is None:
                continue
            resolved = resolve_department_name(parsed, departments)
            if resolved is not None and resolved not in seen:
                seen.add(resolved)
                observed_order.append(resolved)

        if len(observed_order) >= 2:
            slots = sorted(departments.index(dept) for dept in observed_order)
            current_rel = [departments[slot] for slot in slots]
            if current_rel != observed_order:
                reordered_cl_ids.add(cl.id)
                for slot, dept in zip(slots, observed_order):
                    departments[slot] = dept

    # Step 5: Detect existing shopping items dragged under a different header
    for cl in checklists:
        snapshot = snapshots_by_cl.get(cl.id)
        if snapshot is None or snapshot.market_id != market.id:
            continue

        snap_items_by_id = {si.id: si for si in snapshot.items}
        cl_sections = sections_by_cl[cl.id]
        for item in shopping_by_cl[cl.id]:
            snap_item = snap_items_by_id.get(item.id)
            if snap_item is None:
                continue

            raw_sec = cl_sections.get(item.id)
            if raw_sec is None:
                continue
            resolved_sec = resolve_department_name(raw_sec, departments)
            if resolved_sec is None:
                continue

            effective_prev = renamed_map.get(snap_item.department, snap_item.department)
            if resolved_sec == effective_prev:
                continue

            if (
                snap_item.department in deleted
                or cl.id in reordered_cl_ids
            ) and resolved_sec not in newly_added:
                continue

            record_item_department(
                cache, market, normalize_item_name(item.name), resolved_sec
            )
            cache_dirty = True

    return HeaderReconcileResult(
        departments=departments,
        market_changed=(departments != market.departments),
        cache_dirty=cache_dirty,
        newly_added_departments=newly_added,
        deleted_departments=deleted,
    )


@dataclass
class HeaderPlacement:
    department: str
    existing_item: CheckItem | None
    canonical_name: str
    needs_rename: bool


@dataclass
class ChecklistSyncPlan:
    active_departments: list[str]
    header_placements: list[HeaderPlacement]
    items_by_department: dict[str, list[CheckItem]]
    header_ids_to_delete: list[str]
    headers_to_create: list[str]


def plan_checklist_sync(
    orig_items: list[CheckItem],
    sorted_shopping_items: list[CheckItem],
    item_departments: dict[str, str],
    market_departments: list[str],
) -> ChecklistSyncPlan:
    """Plan in-place header reuse, creation, deletion, and item grouping for one checklist."""
    orig_headers, _ = partition_checklist_items(orig_items)

    items_by_dept: dict[str, list[CheckItem]] = {}
    for item in sorted_shopping_items:
        dept = item_departments.get(item.id) or "Sonstiges"
        items_by_dept.setdefault(dept, []).append(item)

    active_departments: list[str] = [
        dept for dept in market_departments if dept in items_by_dept
    ]
    for dept in items_by_dept:
        if dept not in active_departments:
            active_departments.append(dept)

    reused_ids: set[str] = set()
    header_placements: list[HeaderPlacement] = []
    headers_to_create: list[str] = []

    for dept in active_departments:
        canonical = format_header_name(dept)
        matched: CheckItem | None = None
        for hdr in orig_headers:
            if hdr.id in reused_ids:
                continue
            parsed = parse_header_name(hdr.name)
            if parsed is not None and parsed.casefold() == dept.casefold():
                matched = hdr
                reused_ids.add(hdr.id)
                break

        if matched is not None:
            header_placements.append(
                HeaderPlacement(
                    department=dept,
                    existing_item=matched,
                    canonical_name=canonical,
                    needs_rename=(matched.name != canonical),
                )
            )
        else:
            header_placements.append(
                HeaderPlacement(
                    department=dept,
                    existing_item=None,
                    canonical_name=canonical,
                    needs_rename=False,
                )
            )
            headers_to_create.append(canonical)

    header_ids_to_delete = [
        hdr.id for hdr in orig_headers if hdr.id not in reused_ids
    ]

    return ChecklistSyncPlan(
        active_departments=active_departments,
        header_placements=header_placements,
        items_by_department=items_by_dept,
        header_ids_to_delete=header_ids_to_delete,
        headers_to_create=headers_to_create,
    )


def validate_header_sync_safety(
    orig_shopping_items: list[CheckItem],
    orig_headers: list[CheckItem],
    sorted_shopping_items: list[CheckItem],
    headers_to_create: list[str],
    header_ids_to_delete: list[str],
) -> None:
    """Verify header sync operations can never delete a shopping item or create non-header items."""
    shopping_ids = {item.id for item in orig_shopping_items}
    header_ids = {hdr.id for hdr in orig_headers}

    if len(orig_shopping_items) != len(sorted_shopping_items):
        raise SafetyValidationError(
            "Shopping item count changed during header sync planning."
        )

    for del_id in header_ids_to_delete:
        if del_id in shopping_ids:
            raise SafetyValidationError(
                f"Refusing to delete shopping item ID {del_id} as a category header."
            )
        if del_id not in header_ids:
            raise SafetyValidationError(
                f"Refusing to delete unknown non-header ID {del_id}."
            )

    for name in headers_to_create:
        if not name.startswith("--- ") or parse_header_name(name) is None:
            raise SafetyValidationError(
                f"Refusing to create non-header item {name!r}."
            )


def compute_sync_position_updates(
    orig_items: list[CheckItem],
    final_items: list[CheckItem],
) -> list[tuple[str, float]]:
    """Compute minimal Trello position updates for the combined header+item final order."""
    if not final_items:
        return []

    slots = [item.pos for item in sorted(orig_items, key=lambda item: item.pos)]
    has_valid_slots = (
        len(slots) == len(final_items)
        and all(math.isfinite(pos) and pos > 0 for pos in slots)
        and len(set(slots)) == len(slots)
    )
    target_positions = (
        slots
        if has_valid_slots
        else [_TRELLO_POS_STEP * (idx + 1) for idx in range(len(final_items))]
    )

    return [
        (item.id, target_pos)
        for item, target_pos in zip(final_items, target_positions)
        if item.pos != target_pos
    ]
