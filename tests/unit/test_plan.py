from gauntlet.plan import Scenario, scenarios

PLAN = """\
# Discounts

## 2. Gherkin Scenarios
```gherkin
Feature: Discounts

  Scenario: S1 — applies the discount
    Given a cart of 100
    Then the total is 90

  @regression @passes-on-base
  Scenario: S2 — adds the prices
    Then the total is the sum

  @slow
  @passes-on-base
  Scenario Outline: S10: rounds <amount>
    Then it is rounded
```
"""


def test_scenarios_are_read_with_their_ids_and_tags() -> None:
    assert scenarios(PLAN) == [
        Scenario("S1", "S1 — applies the discount", False),
        Scenario("S2", "S2 — adds the prices", True),
        Scenario("S10", "S10: rounds <amount>", True),
    ]


def test_a_tag_counts_only_directly_above_its_scenario() -> None:
    plan = (
        "```gherkin\n"
        "@passes-on-base\n"
        "\n"
        "Scenario: S1 a blank line in between\n"
        "@passes-on-base\n"
        "Scenario: S2 tagged\n"
        "Scenario: S3 the tag above is used up\n"
        "@passes-on-base-later\n"
        "Scenario: S4 another tag\n"
        "```\n"
    )

    assert [(found.id, found.passes_on_base) for found in scenarios(plan)] == [
        ("S1", False),
        ("S2", True),
        ("S3", False),
        ("S4", False),
    ]


def test_only_gherkin_blocks_are_read() -> None:
    plan = (
        "Scenario: S1 in the prose\n"
        "```\n"
        "Scenario: S2 in a block without a language\n"
        "```\n"
        "```ts\n"
        "Scenario: S3 in a code block\n"
        "```\n"
        "  ```Gherkin\n"
        "  Scenario: S4 indented block\n"
        "  @passes-on-base\n"
        "  ```\n"
        "Scenario: S5 after the block\n"
        "``` gherkin\n"
        "Scenario: S6 second block, untouched by the tag that ended the first\n"
        "```\n"
    )

    assert [(found.id, found.passes_on_base) for found in scenarios(plan)] == [
        ("S4", False),
        ("S6", False),
    ]


def test_a_title_that_does_not_start_with_an_id_gives_an_empty_id() -> None:
    plan = (
        "```gherkin\n"
        "Scenario: applies the discount\n"
        "Scenario: S1a almost an id\n"
        "Scenario: see S2\n"
        "Scenario:S3\n"
        "```\n"
    )

    assert [found.id for found in scenarios(plan)] == ["", "", "", "S3"]


def test_a_plan_without_a_gherkin_block_has_no_scenario() -> None:
    assert scenarios("# Plan\n\nNothing yet.\n") == []
