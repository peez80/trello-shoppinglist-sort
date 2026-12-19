import pytest
from app.models import CheckItem, SafetyValidationError, SnapshotItem
from app.sorter import (
    compute_position_updates,
    compute_sorted_items,
    detect_moved_items,
    validate_department_permutation,
    validate_sort_integrity,
)


def test_sort_treats_complete_and_incomplete_equally_and_is_stable():
    items = [
        CheckItem(id="1", name="Cola", state="incomplete", pos=100),
        CheckItem(id="2", name="Äpfel", state="complete", pos=200),
        CheckItem(id="3", name="Bananen", state="incomplete", pos=300),
        CheckItem(id="4", name="Unbekannt", state="incomplete", pos=400),
    ]
    depts = {"1": "Getränke", "2": "Obst & Gemüse", "3": "Obst & Gemüse", "4": "Halluziniert"}
    route = ["Obst & Gemüse", "Getränke", "Sonstiges"]

    sorted_items = compute_sorted_items(items, depts, route)
    assert [i.id for i in sorted_items] == ["2", "3", "1", "4"]
    assert sorted_items[0].state == "complete"


def test_validate_sort_integrity_catches_missing_duplicate_or_renamed():
    orig = [
        CheckItem(id="1", name="Milch", state="incomplete", pos=10),
        CheckItem(id="2", name="Brot", state="complete", pos=20),
    ]
    validate_sort_integrity(orig, [orig[1], orig[0]])  # valid

    with pytest.raises(SafetyValidationError):
        validate_sort_integrity(orig, [orig[0]])  # missing item
    with pytest.raises(SafetyValidationError):
        validate_sort_integrity(orig, [orig[0], orig[0]])  # duplicate
    with pytest.raises(SafetyValidationError):
        validate_sort_integrity(orig, [orig[0], CheckItem(id="2", name="Brötchen", state="complete", pos=20)])
    with pytest.raises(SafetyValidationError):
        validate_sort_integrity(orig, [orig[0], CheckItem(id="2", name="Brot", state="incomplete", pos=20)])


def test_validate_department_permutation():
    orig = ["Obst & Gemüse", "Backwaren", "Sonstiges"]
    validate_department_permutation(orig, ["Backwaren", "Obst & Gemüse", "Sonstiges"])
    with pytest.raises(SafetyValidationError):
        validate_department_permutation(orig, ["Backwaren", "Obst & Gemüse"])
    with pytest.raises(SafetyValidationError):
        validate_department_permutation(orig, ["Backwaren", "Obst & Gemüse", "Neu"])
    with pytest.raises(SafetyValidationError):
        validate_department_permutation(orig, ["Backwaren", "Backwaren", "Sonstiges"])


def test_detect_moved_items_ignores_new_or_unchanged_and_finds_dragged_item():
    snap = [
        SnapshotItem(id="1", name="Äpfel", department="Obst & Gemüse"),
        SnapshotItem(id="2", name="Brot", department="Backwaren"),
        SnapshotItem(id="3", name="Milch", department="Kühlregal"),
        SnapshotItem(id="4", name="Cola", department="Getränke"),
    ]
    # < 2 common IDs (cleared & repopulated checklist) -> no moves
    repopulated = [
        CheckItem(id="91", name="Äpfel", state="incomplete", pos=10),
        CheckItem(id="92", name="Cola", state="incomplete", pos=20),
    ]
    assert detect_moved_items("Einkauf", snap, repopulated) == []

    # Same relative order + new item appended -> no moves
    appended = [
        CheckItem(id="1", name="Äpfel", state="incomplete", pos=10),
        CheckItem(id="2", name="Brot", state="incomplete", pos=20),
        CheckItem(id="3", name="Milch", state="incomplete", pos=30),
        CheckItem(id="4", name="Cola", state="incomplete", pos=40),
        CheckItem(id="5", name="Chips", state="incomplete", pos=50),
    ]
    assert detect_moved_items("Einkauf", snap, appended) == []

    # User dragged "Cola" (4) between "Äpfel" (1) and "Brot" (2)
    moved = [
        CheckItem(id="1", name="Äpfel", state="incomplete", pos=10),
        CheckItem(id="4", name="Cola", state="incomplete", pos=15),
        CheckItem(id="2", name="Brot", state="incomplete", pos=20),
        CheckItem(id="3", name="Milch", state="incomplete", pos=30),
    ]
    events = detect_moved_items("Einkauf", snap, moved)
    assert len(events) == 1
    assert events[0].checklist_name == "Einkauf"
    assert events[0].item_name == "Cola"
    assert events[0].item_department == "Getränke"
    assert events[0].before_item == "Äpfel"
    assert events[0].before_department == "Obst & Gemüse"
    assert events[0].after_item == "Brot"
    assert events[0].after_department == "Backwaren"


def test_detect_moved_items_at_boundaries():
    snap = [
        SnapshotItem(id="1", name="Äpfel", department="Obst & Gemüse"),
        SnapshotItem(id="2", name="Brot", department="Backwaren"),
        SnapshotItem(id="3", name="Milch", department="Kühlregal"),
    ]
    moved_to_start = [
        CheckItem(id="3", name="Milch", state="incomplete", pos=5),
        CheckItem(id="1", name="Äpfel", state="incomplete", pos=10),
        CheckItem(id="2", name="Brot", state="incomplete", pos=20),
    ]
    events = detect_moved_items("Einkauf", snap, moved_to_start)
    assert len(events) == 1
    assert events[0].item_name == "Milch"
    assert events[0].before_item is None
    assert events[0].before_department is None
    assert events[0].after_item == "Äpfel"
    assert events[0].after_department == "Obst & Gemüse"


def test_compute_position_updates_reuses_slots_and_handles_duplicate_pos():
    orig = [
        CheckItem(id="1", name="A", state="incomplete", pos=100.0),
        CheckItem(id="2", name="B", state="incomplete", pos=200.0),
        CheckItem(id="3", name="C", state="incomplete", pos=300.0),
    ]
    # Already sorted -> 0 updates
    assert compute_position_updates(orig, orig) == []

    # Swap 2 and 3; item 1 stays at 100.0 -> only 2 updates
    sorted_items = [orig[0], orig[2], orig[1]]
    assert compute_position_updates(orig, sorted_items) == [("3", 200.0), ("2", 300.0)]

    # Duplicate/non-positive pos values -> fallback to 16384 * (i + 1)
    dup_orig = [
        CheckItem(id="1", name="A", state="incomplete", pos=0.0),
        CheckItem(id="2", name="B", state="incomplete", pos=0.0),
    ]
    assert compute_position_updates(dup_orig, [dup_orig[1], dup_orig[0]]) == [
        ("2", 16384.0),
        ("1", 32768.0),
    ]

    neg_orig = [
        CheckItem(id="1", name="A", state="incomplete", pos=-10.0),
        CheckItem(id="2", name="B", state="incomplete", pos=100.0),
    ]
    assert compute_position_updates(neg_orig, neg_orig) == [
        ("1", 16384.0),
        ("2", 32768.0),
    ]
