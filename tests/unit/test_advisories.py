import json

import pytest

from gauntlet.gate.static import advisories
from gauntlet.gate.static.advisories import Advisory
from tests.tools import SAMPLES


def sample(name: str) -> str:
    return (SAMPLES / "audit" / f"{name}.json").read_text(encoding="utf-8")


def test_the_report_of_npm_audit_gives_one_advisory_per_package() -> None:
    assert advisories.parse(sample("npm")) == [
        Advisory("npm", "lodash", "high", "Prototype Pollution in lodash"),
        Advisory("npm", "shop-forms", "critical", "through lodash"),
        Advisory("npm", "minimist", "moderate", "Prototype Pollution in minimist"),
    ]


def test_the_report_of_pnpm_audit_gives_one_advisory_per_entry() -> None:
    assert advisories.parse(sample("pnpm")) == [
        Advisory("npm", "lodash", "high", "Prototype Pollution in lodash"),
        Advisory("npm", "minimist", "moderate", "Prototype Pollution in minimist"),
        Advisory(
            "npm", "node-fetch", "critical", "https://github.com/advisories/GHSA-r683-j2x4-v87g"
        ),
    ]


def test_the_report_of_pip_audit_gives_each_finding_under_the_normal_name() -> None:
    assert advisories.parse(sample("pip-audit")) == [
        Advisory("python", "flask", None, "PYSEC-2019-179, fixed in 1.0"),
        Advisory("python", "flask", None, "PYSEC-2018-66, fixed in 0.12.3"),
        Advisory("python", "typing-extensions", None, "GHSA-0000-example"),
    ]


def test_the_bare_list_of_older_pip_audit_versions_is_read_too() -> None:
    older = json.dumps(json.loads(sample("pip-audit"))["dependencies"])

    assert advisories.parse(older) == advisories.parse(sample("pip-audit"))


def test_a_clean_report_of_each_tool_gives_no_advisory() -> None:
    assert advisories.parse('{"auditReportVersion": 2, "vulnerabilities": {}}') == []
    assert advisories.parse('{"actions": [], "advisories": {}, "muted": []}') == []
    assert advisories.parse('{"dependencies": [], "fixes": []}') == []
    assert advisories.parse("[]") == []


def test_text_before_the_report_is_passed_over() -> None:
    noisy = "npm warn config production Use `--omit=dev` instead.\n" + sample("npm")

    assert advisories.parse(noisy) == advisories.parse(sample("npm"))


@pytest.mark.parametrize(
    ("severity", "severe"),
    [("critical", True), ("high", True), (None, True), ("moderate", False), ("low", False)],
)
def test_an_advisory_is_severe_when_graded_high_or_critical_or_not_graded(
    severity: str | None, severe: bool
) -> None:
    assert Advisory("npm", "lodash", severity, "title").severe is severe


def test_an_entry_without_a_titled_advisory_names_the_packages_it_inherits_from() -> None:
    entry = {"severity": "high", "via": [{"source": 7, "title": ""}, "lodash", {"url": "x"}, "qs"]}

    found = advisories.parse(json.dumps({"vulnerabilities": {"shop-forms": entry}}))

    assert found == [Advisory("npm", "shop-forms", "high", "through lodash, qs")]


def test_an_advisory_without_a_grade_in_a_graded_report_is_not_severe() -> None:
    found = advisories.parse('{"vulnerabilities": {"lodash": {"via": []}}}')

    assert found == [Advisory("npm", "lodash", "", "through ")]
    assert not found[0].severe


@pytest.mark.parametrize(
    "text",
    [
        "",
        "npm error code ENOLOCK",
        '{"error": {"code": "ENOLOCK", "summary": "This command requires a lockfile."}}',
        '{"metadata": {"vulnerabilities": {"high": 1}}}',
        '"vulnerabilities"',
    ],
)
def test_anything_else_is_no_report(text: str) -> None:
    with pytest.raises(ValueError, match="no JSON value|no report of npm audit, pnpm audit"):
        advisories.parse(text)
