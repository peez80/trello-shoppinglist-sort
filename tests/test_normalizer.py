from app.normalizer import normalize_item_name


def test_normalize_strips_quantities_and_case():
    assert normalize_item_name("  2x Bio-Hafermilch ") == "bio-hafermilch"
    assert normalize_item_name("500g Tomaten") == "tomaten"
    assert normalize_item_name("1,5 l Wasser") == "wasser"
    assert normalize_item_name("3 Stück Äpfel") == "äpfel"
    assert normalize_item_name("Milch (2x)") == "milch"
    assert normalize_item_name("2x") == "2x"  # never collapses to empty string


def test_normalize_handles_additional_units_and_whitespace():
    assert normalize_item_name("2 Pck.   Toastbrot  (500g)") == "toastbrot"
    assert normalize_item_name("2 Packungen Toastbrot (500 g)") == "toastbrot"
    assert normalize_item_name("10 Stk. Eier") == "eier"
    assert normalize_item_name("4 Dosen Tomaten") == "tomaten"
    assert normalize_item_name("2 Flaschen Olivenöl") == "olivenöl"
    assert normalize_item_name("1 Bund Petersilie") == "petersilie"
    assert normalize_item_name("3 Becher Joghurt") == "joghurt"
    assert normalize_item_name("1 Netz Orangen") == "orangen"
    assert normalize_item_name("2 × Cola") == "cola"
    assert normalize_item_name("  (2x)  ") == "(2x)"
