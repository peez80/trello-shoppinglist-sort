from collections import Counter
import math

from app.agy_client import AgyClient
from app.headers import (
    ChecklistSyncPlan,
    compute_sync_position_updates,
    partition_checklist_items,
    plan_checklist_sync,
    reconcile_market_from_headers,
    validate_header_sync_safety,
)
from app.models import (
    CheckItem,
    Checklist,
    ChecklistSnapshot,
    ChecklistSortSummary,
    MovedItemEvent,
    SafetyValidationError,
    SnapshotHeader,
    SnapshotItem,
    SortResult,
    TrelloError,
)
from app.normalizer import normalize_item_name
from app.storage import YamlStore
from app.trello_client import TrelloClient

_TRELLO_POS_STEP = 16384.0


def validate_sort_integrity(
    original_items: list[CheckItem],
    sorted_items: list[CheckItem],
) -> None:
    """Verify sorted items preserve every original item without loss, duplication, or mutation."""
    if len(original_items) != len(sorted_items):
        raise SafetyValidationError(
            f"Sorted item count ({len(sorted_items)}) does not match original ({len(original_items)})."
        )

    orig_by_id = {item.id: item for item in original_items}
    if len(orig_by_id) != len(original_items):
        raise SafetyValidationError("Original checklist contains duplicate item IDs.")

    seen_ids: set[str] = set()
    for item in sorted_items:
        if item.id in seen_ids:
            raise SafetyValidationError(f"Duplicate item ID in sorted output: {item.id}")
        seen_ids.add(item.id)

        orig = orig_by_id.get(item.id)
        if orig is None:
            raise SafetyValidationError(f"Unknown item ID in sorted output: {item.id}")
        if item.name != orig.name:
            raise SafetyValidationError(f"Item name changed during sort for ID {item.id}")
        if item.state != orig.state:
            raise SafetyValidationError(f"Item state changed during sort for ID {item.id}")


def validate_department_permutation(
    original_departments: list[str],
    candidate_departments: list[str],
) -> None:
    """Verify candidate departments are an exact permutation of the original departments."""
    if len(candidate_departments) != len(original_departments) or (
        Counter(candidate_departments) != Counter(original_departments)
    ):
        raise SafetyValidationError(
            "Candidate department route must be an exact permutation of the original departments."
        )


def compute_sorted_items(
    items: list[CheckItem],
    item_departments: dict[str, str],
    market_departments: list[str],
) -> list[CheckItem]:
    """Return a new list sorted stably by market department order without separating checked items."""
    dept_index = {dept: idx for idx, dept in enumerate(market_departments)}
    fallback_index = dept_index.get("Sonstiges", len(market_departments))

    pos_ordered = sorted(items, key=lambda item: item.pos)
    return sorted(
        pos_ordered,
        key=lambda item: dept_index.get(item_departments.get(item.id, ""), fallback_index),
    )


def compute_position_updates(
    original_items: list[CheckItem],
    sorted_items: list[CheckItem],
) -> list[tuple[str, float]]:
    """Compute minimal Trello position updates, falling back to 16384*N on invalid/duplicate pos."""
    if not sorted_items:
        return []

    slots = [item.pos for item in sorted(original_items, key=lambda item: item.pos)]
    has_valid_slots = (
        len(slots) == len(sorted_items)
        and all(math.isfinite(pos) and pos > 0 for pos in slots)
        and len(set(slots)) == len(slots)
    )
    target_positions = (
        slots
        if has_valid_slots
        else [_TRELLO_POS_STEP * (idx + 1) for idx in range(len(sorted_items))]
    )

    return [
        (item.id, target_pos)
        for item, target_pos in zip(sorted_items, target_positions)
        if item.pos != target_pos
    ]


def _lcs_id_set(seq_a: list[str], seq_b: list[str]) -> set[str]:
    """Return the set of IDs belonging to a Longest Common Subsequence of seq_a and seq_b."""
    m, n = len(seq_a), len(seq_b)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m - 1, -1, -1):
        for j in range(n - 1, -1, -1):
            if seq_a[i] == seq_b[j]:
                dp[i][j] = 1 + dp[i + 1][j + 1]
            else:
                dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])

    lcs_ids: set[str] = set()
    i = 0
    j = 0
    while i < m and j < n:
        if seq_a[i] == seq_b[j]:
            lcs_ids.add(seq_a[i])
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return lcs_ids


def detect_moved_items(
    checklist_name: str,
    snapshot_items: list[SnapshotItem],
    current_items: list[CheckItem],
) -> list[MovedItemEvent]:
    """Detect items manually reordered since the last snapshot using LCS diffing."""
    snap_by_id = {item.id: item for item in snapshot_items}
    current_by_id = {item.id: item for item in current_items}

    old_common = [item.id for item in snapshot_items if item.id in current_by_id]
    new_common = [
        item.id
        for item in sorted(current_items, key=lambda item: item.pos)
        if item.id in snap_by_id
    ]

    if len(old_common) < 2 or old_common == new_common:
        return []

    lcs_ids = _lcs_id_set(old_common, new_common)
    events: list[MovedItemEvent] = []
    for idx, item_id in enumerate(new_common):
        if item_id in lcs_ids:
            continue
        moved_snap = snap_by_id[item_id]
        left_id = new_common[idx - 1] if idx > 0 else None
        right_id = new_common[idx + 1] if idx + 1 < len(new_common) else None

        events.append(
            MovedItemEvent(
                checklist_name=checklist_name,
                item_name=current_by_id[item_id].name,
                item_department=moved_snap.department,
                before_item=current_by_id[left_id].name if left_id is not None else None,
                before_department=snap_by_id[left_id].department if left_id is not None else None,
                after_item=current_by_id[right_id].name if right_id is not None else None,
                after_department=snap_by_id[right_id].department if right_id is not None else None,
            )
        )
    return events


class SortService:
    """Orchestrates market-aware checklist sorting, item caching, and route learning."""

    def __init__(
        self,
        store: YamlStore,
        trello: TrelloClient,
        agy: AgyClient,
        enable_ai_learning: bool = True,
    ) -> None:
        self._store = store
        self._trello = trello
        self._agy = agy
        self._enable_ai_learning = enable_ai_learning

    async def sort_card(self, market_id: str, card_id: str) -> SortResult:
        """Sort all checklists on a card for the given market with safety validation."""
        market = self._store.get_market(market_id)
        checklists = await self._trello.get_card_checklists(card_id)
        original_by_cl: dict[str, list[CheckItem]] = {
            cl.id: list(cl.items) for cl in checklists
        }
        headers_by_cl: dict[str, list[CheckItem]] = {}
        shopping_by_cl: dict[str, list[CheckItem]] = {}
        snapshots_by_cl: dict[str, ChecklistSnapshot | None] = {}
        for cl in checklists:
            cl_headers, cl_shopping = partition_checklist_items(original_by_cl[cl.id])
            headers_by_cl[cl.id] = cl_headers
            shopping_by_cl[cl.id] = cl_shopping
            snapshots_by_cl[cl.id] = self._store.get_snapshot(card_id, cl.id)

        warnings: list[str] = []
        cache = self._store.load_item_cache()
        reconcile = reconcile_market_from_headers(
            market=market,
            checklists=checklists,
            snapshots_by_cl=snapshots_by_cl,
            cache=cache,
            record_item_department=self._store.record_item_department,
        )
        cache_dirty = reconcile.cache_dirty

        effective_market = market
        pending_departments: list[str] | None = None
        learning_applied = False
        learned_departments: list[str] | None = None
        if reconcile.market_changed:
            pending_departments = list(reconcile.departments)
            effective_market = market.model_copy(
                update={"departments": list(reconcile.departments)}
            )
            learned_departments = list(reconcile.departments)
            learning_applied = True

        if self._enable_ai_learning:
            all_moves: list[MovedItemEvent] = []
            for cl in checklists:
                snapshot = snapshots_by_cl[cl.id]
                if (
                    snapshot is None
                    or snapshot.market_id != market.id
                    or snapshot.headers
                ):
                    continue
                all_moves.extend(
                    detect_moved_items(cl.name, snapshot.items, shopping_by_cl[cl.id])
                )

            if all_moves:
                candidate = await self._agy.learn_department_order(
                    effective_market.name,
                    effective_market.departments,
                    all_moves,
                )
                try:
                    validate_department_permutation(
                        effective_market.departments, candidate
                    )
                except SafetyValidationError as exc:
                    warnings.append(
                        f"Ignored invalid learned department order for '{market.name}': {exc}"
                    )
                else:
                    if candidate != effective_market.departments:
                        pending_departments = list(candidate)
                        effective_market = effective_market.model_copy(
                            update={"departments": list(candidate)}
                        )
                        learned_departments = list(candidate)
                        learning_applied = True

        force_reclassify = reconcile.categories_changed
        normalized_by_cl_item: dict[tuple[str, str], str] = {}
        unknowns: list[str] = []
        seen_unknowns: set[str] = set()
        for cl in checklists:
            for item in shopping_by_cl[cl.id]:
                norm = normalize_item_name(item.name)
                normalized_by_cl_item[(cl.id, item.id)] = norm
                if (
                    force_reclassify
                    or self._store.lookup_item_department(cache, effective_market, norm)
                    is None
                ) and norm not in seen_unknowns:
                    seen_unknowns.add(norm)
                    unknowns.append(norm)

        newly_classified = 0
        reclassified_departments: dict[str, str] = {}
        fallback_departments: dict[str, str] = {}
        if unknowns:
            classified = await self._agy.classify_items(
                unknowns, effective_market.departments
            )
            for norm in unknowns:
                dept = classified.get(norm)
                if dept is not None and dept in effective_market.departments:
                    self._store.record_item_department(
                        cache, effective_market, norm, dept
                    )
                    reclassified_departments[norm] = dept
                    newly_classified += 1
                    cache_dirty = True
                else:
                    fallback_departments[norm] = "Sonstiges"
                    if dept is None:
                        warnings.append(
                            f"Missing AI department for '{norm}'; fell back to 'Sonstiges' without caching."
                        )
                    else:
                        warnings.append(
                            f"Invalid AI department '{dept}' for '{norm}'; fell back to 'Sonstiges' without caching."
                        )

        planned_checklists: list[
            tuple[Checklist, list[CheckItem], ChecklistSyncPlan, dict[str, str]]
        ] = []
        for cl in checklists:
            orig_shopping = shopping_by_cl[cl.id]
            item_departments: dict[str, str] = {}
            for item in orig_shopping:
                norm = normalized_by_cl_item[(cl.id, item.id)]
                if force_reclassify:
                    dept = (
                        reclassified_departments.get(norm)
                        or fallback_departments.get(norm)
                        or "Sonstiges"
                    )
                else:
                    dept = (
                        self._store.lookup_item_department(cache, effective_market, norm)
                        or fallback_departments.get(norm)
                        or "Sonstiges"
                    )
                item_departments[item.id] = dept

            sorted_shopping = compute_sorted_items(
                orig_shopping,
                item_departments,
                effective_market.departments,
            )
            validate_sort_integrity(orig_shopping, sorted_shopping)
            sync_plan = plan_checklist_sync(
                original_by_cl[cl.id],
                sorted_shopping,
                item_departments,
                effective_market.departments,
            )
            validate_header_sync_safety(
                orig_shopping,
                headers_by_cl[cl.id],
                sorted_shopping,
                sync_plan.headers_to_create,
                sync_plan.header_ids_to_delete,
            )
            planned_checklists.append((cl, sorted_shopping, sync_plan, item_departments))

        if pending_departments is not None:
            effective_market = self._store.update_market_departments(
                effective_market.id, pending_departments
            )
        if cache_dirty:
            self._store.save_item_cache(cache)

        modified_checklists: list[str] = []
        modified_set: set[str] = set()
        synced_results: list[
            tuple[Checklist, list[CheckItem], list[SnapshotHeader], dict[str, str], int]
        ] = []

        def _mark_modified(cl_id: str) -> None:
            if cl_id not in modified_set:
                modified_set.add(cl_id)
                modified_checklists.append(cl_id)

        try:
            for cl, sorted_shopping, sync_plan, item_departments in planned_checklists:
                mutation_count = 0
                for del_id in sync_plan.header_ids_to_delete:
                    await self._trello.delete_check_item(cl.id, del_id)
                    _mark_modified(cl.id)
                    mutation_count += 1

                final_items: list[CheckItem] = []
                active_snapshot_headers: list[SnapshotHeader] = []
                rename_by_id: dict[str, str] = {}

                for placement in sync_plan.header_placements:
                    if placement.existing_item is None:
                        header_item = await self._trello.create_check_item(
                            cl.id,
                            placement.canonical_name,
                        )
                        _mark_modified(cl.id)
                        mutation_count += 1
                    else:
                        header_item = placement.existing_item
                        if placement.needs_rename:
                            rename_by_id[header_item.id] = placement.canonical_name

                    active_snapshot_headers.append(
                        SnapshotHeader(id=header_item.id, department=placement.department)
                    )
                    final_items.append(header_item)
                    final_items.extend(sync_plan.items_by_department[placement.department])

                pos_updates = compute_sync_position_updates(
                    original_by_cl[cl.id], final_items
                )
                pos_by_id = {item_id: target_pos for item_id, target_pos in pos_updates}
                final_by_id = {item.id: item for item in final_items}

                ordered_update_ids = [item_id for item_id, _ in pos_updates]
                for hdr_id in rename_by_id:
                    if hdr_id not in pos_by_id:
                        ordered_update_ids.append(hdr_id)
                        pos_by_id[hdr_id] = final_by_id[hdr_id].pos

                for item_id in ordered_update_ids:
                    rename_to = rename_by_id.get(item_id)
                    if rename_to is not None:
                        await self._trello.update_check_item_pos(
                            card_id,
                            cl.id,
                            item_id,
                            pos_by_id[item_id],
                            name=rename_to,
                        )
                    else:
                        await self._trello.update_check_item_pos(
                            card_id,
                            cl.id,
                            item_id,
                            pos_by_id[item_id],
                        )
                    _mark_modified(cl.id)
                    mutation_count += 1

                synced_results.append(
                    (
                        cl,
                        sorted_shopping,
                        active_snapshot_headers,
                        item_departments,
                        mutation_count,
                    )
                )
        except TrelloError:
            for cl_id in modified_checklists:
                prior_snap = snapshots_by_cl.get(cl_id)
                if prior_snap is not None and prior_snap.market_id != market.id:
                    self._store.save_snapshot(
                        card_id,
                        cl_id,
                        ChecklistSnapshot(
                            market_id=prior_snap.market_id,
                            items=[],
                            headers=[],
                        ),
                    )
                else:
                    self._store.delete_snapshot(card_id, cl_id)
            raise

        summaries: list[ChecklistSortSummary] = []
        total_items = 0
        for (
            cl,
            sorted_shopping,
            active_snapshot_headers,
            item_departments,
            mutation_count,
        ) in synced_results:
            snapshot = ChecklistSnapshot(
                market_id=market.id,
                items=[
                    SnapshotItem(
                        id=item.id,
                        name=item.name,
                        department=item_departments[item.id],
                    )
                    for item in sorted_shopping
                ],
                headers=active_snapshot_headers,
            )
            self._store.save_snapshot(card_id, cl.id, snapshot)
            summaries.append(
                ChecklistSortSummary(
                    checklist_id=cl.id,
                    checklist_name=cl.name,
                    total_items=len(sorted_shopping),
                    updated_items=mutation_count,
                )
            )
            total_items += len(sorted_shopping)

        return SortResult(
            card_id=card_id,
            market_id=market.id,
            market_name=market.name,
            checklists=summaries,
            total_items=total_items,
            newly_classified=newly_classified,
            learned_departments=learned_departments,
            learning_applied=learning_applied,
            warnings=warnings,
        )
