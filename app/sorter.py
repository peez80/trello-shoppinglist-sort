from collections import Counter
import math

from app.models import CheckItem, MovedItemEvent, SafetyValidationError, SnapshotItem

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
