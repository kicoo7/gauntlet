import pytest

from gauntlet import conventions


@pytest.mark.parametrize(
    ("subject", "style"),
    [
        ("feat(cart): add codes", "conventional"),
        ("fix: round the total", "conventional"),
        ("refactor!: split the cart", "conventional"),
        ("SHOP-12 Add refunds", "ticket"),
        ("SHOP-12: Add refunds", "ticket"),
        ("[AB2-7] Add refunds", "ticket"),
        ("Add a README", "sentence"),
        ("SHOP-12", "sentence"),
        ("S-1 Add refunds", "sentence"),
        ("shop-12 Add refunds", "sentence"),
        ("Fix: round the total", "sentence"),
    ],
)
def test_subject_style_names_the_form_of_a_subject(subject: str, style: str) -> None:
    assert conventions.subject_style(subject) == style


def test_branch_prefix_is_the_folder_of_a_branch_name() -> None:
    assert conventions.branch_prefix("feat/cart") == "feat"
    assert conventions.branch_prefix("notes") is None
    assert conventions.branch_prefix("feat/") is None


def test_counted_leaves_out_subjects_that_show_no_style() -> None:
    subjects = ["Merge branch 'x'", "Initial commit", 'Revert "Add a README"', "Add a README"]

    assert conventions.counted(subjects) == ["Add a README"]
