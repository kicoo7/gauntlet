from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import cast

import yaml

from gauntlet.core import approvals
from gauntlet.core.config import Config
from gauntlet.gate import gate
from gauntlet.gate.static import secret_scan

ROOT = Path(__file__).parents[2]
README_PATH = ROOT / "README.md"
ISSUE_DIR = ROOT / ".github" / "ISSUE_TEMPLATE"
SKILLS_DIR = ROOT / "skills"

SHIPPED_SKILLS = (
    "gauntlet-run",
    "gauntlet-plan",
    "gauntlet-code",
    "gauntlet-retro",
    "gauntlet-setup",
)

ALLOWED_FORM_TYPES = frozenset({"markdown", "input", "textarea", "dropdown", "checkboxes"})


def _fence_mask(lines: list[str]) -> list[bool]:
    mask: list[bool] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    for line in lines:
        match = re.match(r"^([`~]{3,})", line)
        if match:
            ch, length = match.group(1)[0], len(match.group(1))
            if not in_fence:
                in_fence, fence_char, fence_len = True, ch, length
                mask.append(True)
                continue
            if ch == fence_char and length >= fence_len:
                in_fence = False
                mask.append(True)
                continue
        mask.append(in_fence)
    return mask


def _is_heading_at_or_above(line: str, level: int) -> bool:
    if not line.startswith("#"):
        return False
    hashes = len(line) - len(line.lstrip("#"))
    return hashes <= level and len(line) > hashes and line[hashes] == " "


def _section(text: str, heading: str) -> str:
    level = len(heading) - len(heading.lstrip("#"))
    lines = text.splitlines()
    in_fence = _fence_mask(lines)
    start = next(idx for idx, line in enumerate(lines) if not in_fence[idx] and line == heading) + 1
    end = next(
        (
            idx
            for idx in range(start, len(lines))
            if not in_fence[idx] and _is_heading_at_or_above(lines[idx], level)
        ),
        len(lines),
    )
    return "\n".join(lines[start:end])


def _heading_slugs(text: str) -> set[str]:
    lines = text.splitlines()
    in_fence = _fence_mask(lines)
    slugs: set[str] = set()
    counts: dict[str, int] = {}
    for idx, line in enumerate(lines):
        if in_fence[idx]:
            continue
        match = re.match(r"^#{1,6}\s+(.*)$", line)
        if not match:
            continue
        base = re.sub(r"[^\w\s-]", "", match.group(1).strip()).lower().replace(" ", "-")
        seen = counts.get(base, 0)
        counts[base] = seen + 1
        slugs.add(base if seen == 0 else f"{base}-{seen}")
    return slugs


def _internal_links(text: str) -> list[str]:
    lines = text.splitlines()
    in_fence = _fence_mask(lines)
    plain = "\n".join(line for idx, line in enumerate(lines) if not in_fence[idx])
    return re.findall(r"\]\(#([^)]+)\)", plain)


def _as_dict(value: object, context: str) -> dict[str, object]:
    assert isinstance(value, dict), f"{context} must be a mapping"
    raw = cast(dict[object, object], value)
    assert all(isinstance(k, str) for k in raw), f"{context} keys must be strings"
    return cast(dict[str, object], raw)


def _as_list(value: object, context: str) -> list[object]:
    assert isinstance(value, list), f"{context} must be a list"
    return cast(list[object], value)


def _assert_non_empty_str(value: object, context: str) -> str:
    assert isinstance(value, str) and value.strip(), f"{context} must be a non-empty string"
    return value


def _validate_markdown_item(item: dict[str, object], attrs: dict[str, object]) -> None:
    assert "id" not in item, "markdown item must not define id"
    assert "validations" not in item, "markdown item must not define validations"
    _assert_non_empty_str(attrs.get("value"), "markdown attributes.value")


def _validate_checkboxes_item(item: dict[str, object], attrs: dict[str, object]) -> bool:
    assert "validations" not in item, "checkboxes item must not define top-level validations"
    _assert_non_empty_str(attrs.get("label"), "checkboxes attributes.label")
    options = _as_list(attrs.get("options"), "checkboxes attributes.options")
    assert options, "checkboxes attributes.options must be non-empty"
    has_required = False
    for opt in options:
        entry = _as_dict(opt, "checkbox option")
        _assert_non_empty_str(entry.get("label"), "checkbox option label")
        if "required" in entry:
            req = entry["required"]
            assert type(req) is bool, "checkbox option required must be bool"
            has_required = has_required or req
    return has_required


def _validate_dropdown_item(attrs: dict[str, object]) -> list[str]:
    _assert_non_empty_str(attrs.get("label"), "dropdown attributes.label")
    options = _as_list(attrs.get("options"), "dropdown attributes.options")
    assert options, "dropdown attributes.options must be non-empty"
    return [_assert_non_empty_str(opt, "dropdown option") for opt in options]


def _validate_text_item(item: dict[str, object], attrs: dict[str, object]) -> None:
    _assert_non_empty_str(attrs.get("label"), "input/textarea attributes.label")
    if "validations" in item:
        validations = _as_dict(item["validations"], "input/textarea validations")
        if "required" in validations:
            assert type(validations["required"]) is bool


def _validate_body_item(item: dict[str, object], seen_ids: set[str]) -> tuple[bool, list[str]]:
    kind = _assert_non_empty_str(item.get("type"), "body item type")
    assert kind in ALLOWED_FORM_TYPES, f"unexpected Issue Form item type: {kind}"
    attrs = _as_dict(item.get("attributes"), f"{kind} attributes")
    if kind == "markdown":
        _validate_markdown_item(item, attrs)
        return False, []
    field_id = _assert_non_empty_str(item.get("id"), f"{kind} id")
    assert field_id not in seen_ids, f"duplicate field id: {field_id}"
    seen_ids.add(field_id)
    if kind == "checkboxes":
        return _validate_checkboxes_item(item, attrs), []
    if kind == "dropdown":
        return False, _validate_dropdown_item(attrs)
    _validate_text_item(item, attrs)
    return False, []


def _validate_issue_form(path: Path) -> tuple[str, list[str]]:
    assert path.is_file(), f"missing issue template: {path}"
    raw_text = path.read_text(encoding="utf-8")
    loaded = cast(object, yaml.safe_load(raw_text))
    doc = _as_dict(loaded, path.name)
    _assert_non_empty_str(doc.get("name"), f"{path.name} name")
    _assert_non_empty_str(doc.get("description"), f"{path.name} description")
    body = _as_list(doc.get("body"), f"{path.name} body")
    assert body, f"{path.name} body must be non-empty"
    seen_ids: set[str] = set()
    has_required_checkbox = False
    dropdown_options: list[str] = []
    for raw_item in body:
        req_box, opts = _validate_body_item(_as_dict(raw_item, f"{path.name} item"), seen_ids)
        has_required_checkbox = has_required_checkbox or req_box
        dropdown_options.extend(opts)
    assert has_required_checkbox, f"{path.name} must require a secret-redaction checkbox"
    return raw_text, dropdown_options


def _validate_config_yml(path: Path) -> None:
    assert path.is_file(), f"missing issue template config: {path}"
    loaded = cast(object, yaml.safe_load(path.read_text(encoding="utf-8")))
    doc = _as_dict(loaded, path.name)
    assert doc.get("blank_issues_enabled") is True
    links = _as_list(doc.get("contact_links"), "config.yml contact_links")
    assert links, "config.yml contact_links must be non-empty"
    for raw_link in links:
        link = _as_dict(raw_link, "contact_link")
        _assert_non_empty_str(link.get("name"), "contact_link.name")
        url = _assert_non_empty_str(link.get("url"), "contact_link.url")
        assert url.startswith("https://"), f"contact_link.url must be https: {url}"
        _assert_non_empty_str(link.get("about"), "contact_link.about")


def _assert_all_in(haystack: str, needles: tuple[str, ...]) -> None:
    for needle in needles:
        assert needle in haystack, f"missing expected text: {needle}"


def _assert_s1_gate_section(gate_sec: str) -> None:
    assert len(gate.CHECKS) == 31
    _assert_all_in(gate_sec, tuple(f"| `{name}` |" for name in gate.CHECKS))
    assert "seven checks from `secrets`" not in gate_sec.lower()
    assert re.search(r"\b(8|eight)\b.*anti-cheat", gate_sec, re.IGNORECASE)

    non_blocking = cast(tuple[str, ...], vars(gate)["_NON_BLOCKING"])
    assert len(non_blocking) == 4
    _assert_all_in(gate_sec, tuple(f"`{name}`" for name in non_blocking))

    only_only = set(gate.ONLY) - set(gate.CHECKS)
    assert only_only == {"review-quotes", "review-receipt"}
    assert "One check runs only this way" not in gate_sec
    _assert_all_in(gate_sec, ("`review-quotes`", "`review-receipt`"))
    _assert_all_in(gate_sec, ("`sabotage`", "`caps`", "correction", "unmeasured"))


def _assert_s1_config_section(config_sec: str, cfg: Config) -> None:
    source_row = next(
        line for line in config_sec.splitlines() if line.startswith("| `sourceExts` |")
    )
    _assert_all_in(source_row, tuple(f'"{ext}"' for ext in cfg.source_exts))

    memory_row = next(line for line in config_sec.splitlines() if line.startswith("| `memory` |"))
    assert f'"maxPlanRounds": {cfg.memory.max_plan_rounds}' in memory_row

    retro_rows = [line for line in config_sec.splitlines() if line.startswith("| `retro` |")]
    assert len(retro_rows) == 1
    _assert_all_in(
        retro_rows[0],
        (
            f'"maxPlanRounds": {cfg.retro.max_plan_rounds}',
            '"maxCheckSec": 300',
            '"maxRoleRespawns": 3',
        ),
    )


def test_s1_readme_aligns_with_gate_cli_and_config_defaults() -> None:
    readme = README_PATH.read_text(encoding="utf-8")
    _assert_s1_gate_section(_section(readme, "## The gate"))

    works_sec = _section(readme, "## What works today")
    _assert_all_in(
        works_sec,
        ("gauntlet-next retro", "gauntlet-next memory", "--host", "3.12", "uv", "git"),
    )
    _assert_all_in(works_sec, SHIPPED_SKILLS)

    _assert_s1_config_section(_section(readme, "## Configuration"), Config())


def test_s2_readme_documents_secret_formats_approvable_kinds_and_approval_prefixes() -> None:
    readme = README_PATH.read_text(encoding="utf-8")
    anticheat_sec = _section(readme, "### Anti-cheat checks")

    bearer_kind = cast(tuple[str, object], vars(secret_scan)["_BEARER"])[0]
    all_kinds = {kind for kind, _ in secret_scan.PATTERNS} | {bearer_kind}
    required_formats = ("gitlab-token", "sendgrid-key", "huggingface-token", "bearer-token")
    assert set(required_formats) <= all_kinds
    _assert_all_in(anticheat_sec, required_formats)

    assert {"assigned-secret", "url-credentials"} == set(secret_scan.APPROVABLE_KINDS)
    secrets_row = next(
        line for line in anticheat_sec.splitlines() if line.startswith("| `secrets` |")
    )
    assert "| none |" not in secrets_row
    assert "secret:<file>:<kind>" in secrets_row
    _assert_all_in(anticheat_sec, tuple(sorted(secret_scan.APPROVABLE_KINDS)))

    approval_samples = (
        ("protected-path:package.json", "protected-path:"),
        ("test-file-removed:tests/a.test.ts", "test-file-removed:"),
        ("test-removed:tests/a.test.ts::t", "test-removed:"),
        ("assertions:tests/a.test.ts", "assertions:"),
        ("new-dep:lodash", "new-dep:"),
        ("advisory:GHSA-1234", "advisory:"),
        ("plan-drift:src/a.ts", "plan-drift:"),
        ("mutant:src/a.ts:1:x#1:+->-", "mutant:"),
        ("secret:src/a.ts:assigned-secret", "secret:"),
        ("test-reads-source:tests/a.test.ts", "test-reads-source:"),
        ("test-runs-git:tests/a.test.ts", "test-runs-git:"),
        ("unlock-test:S1", "unlock-test:"),
        ("unattributed-commit:0123456789ab", "unattributed-commit:"),
        ("part-size", "part-size"),
        ("memory-edit:.gauntlet/memory/lessons.md", "memory-edit:"),
        ("branch-name", "branch-name"),
    )
    for sample_id, prefix in approval_samples:
        assert approvals.is_approvable(sample_id), f"unexpected sample id: {sample_id}"
        assert prefix in readme, f"README missing approval prefix: {prefix}"


def _assert_s3_gate_and_lock_behavior(readme: str) -> None:
    rules_sec = _section(readme, "### The rules check")
    assert "ran without ruff" not in rules_sec
    assert "or when none of the tools is installed" not in rules_sec
    _assert_all_in(
        rules_sec,
        ("configured linter not installed", ".oxlintrc.json", "ruff.toml", "pyproject.toml"),
    )

    baseline_sec = _section(readme, "### The baseline")
    _assert_all_in(baseline_sec, ("depDigest", "5 + max(worktrees - 1, 0)"))

    anticheat_sec = _section(readme, "### Anti-cheat checks")
    assert "a `conftest.py` in the root" not in anticheat_sec
    _assert_all_in(anticheat_sec, ("**/conftest.py", ".github/actions/", "Makefile"))

    locked_sec = _section(readme, "### Locked scenario tests")
    assert "This holds only while A stays in the history" not in locked_sec
    _assert_all_in(locked_sec.lower(), ("rebase", "patch-id"))

    scenarios_sec = _section(readme, "### The scenarios check")
    assert "Without `--part` every scenario of the plan counts" not in scenarios_sec
    _assert_all_in(scenarios_sec.lower(), ("two throwaway trees", "part 1"))

    mutation_sec = _section(readme, "#### The mutation check")
    assert "[the scenarios check](#the-scenarios-check)" in mutation_sec
    assert "[the scenarios check](#locked-scenario-tests)" not in mutation_sec


def _assert_s3_roles_guard_and_setup(readme: str) -> None:
    role_sec = _section(readme, "### The role checks")
    assert "gauntlet-next retro" in role_sec
    _assert_all_in(role_sec.lower(), ("default", "base", "part 1", "part 2"))

    guard_sec = _section(readme, "## Role subagents and the guard")
    assert "refuses every way to skip git hooks" not in guard_sec
    assert "issue #99" not in guard_sec
    assert "CI" in guard_sec and "human" in guard_sec.lower()
    _assert_all_in(
        guard_sec,
        (
            "exclude-local",
            "init-scan",
            "check-freshness",
            "memory recall",
            "disallowedTools",
            "skills:",
            "--host",
        ),
    )

    onboarding_sec = _section(readme, "## Onboarding with gauntlet-setup")
    assert "`gauntlet-next install-agents`," not in onboarding_sec
    _assert_all_in(onboarding_sec, ("--model", "--family"))

    assert "learn skill" not in _section(readme, "## The freshness check").lower()

    custom_rules_sec = _section(readme, "## Custom rules")
    assert "two receipts or more" not in custom_rules_sec
    assert "episodes" in custom_rules_sec.lower()

    sabotage_sec = _section(readme, "## Sabotage proofs and pre-commit hook")
    sabotage_mod = importlib.import_module("gauntlet.gate.sabotage")
    not_covered = cast(frozenset[str], vars(sabotage_mod)["NOT_COVERED"])
    _assert_all_in(sabotage_sec, tuple(f"`{name}`" for name in sorted(not_covered)))
    _assert_all_in(sabotage_sec, ("`review-receipt`", "`test-isolation`", "`role-receipts`"))


def test_s3_readme_fixes_verified_behavioral_contradictions_and_stale_references() -> None:
    readme = README_PATH.read_text(encoding="utf-8")
    _assert_s3_gate_and_lock_behavior(readme)
    _assert_s3_roles_guard_and_setup(readme)


def test_s4_readme_frames_tech_discovery_spike_around_riskiest_part() -> None:
    readme = README_PATH.read_text(encoding="utf-8")
    episodes_sec = _section(readme, "### Episodes and receipts")
    cfg = Config()

    _assert_all_in(readme.lower(), ("riskiest part", "throwaway worktree"))
    _assert_all_in(
        episodes_sec,
        ("--verdict blocked", "spike start", "spike finish", "500", 'kind: "spike"'),
    )
    assert "subagent" in episodes_sec.lower()
    _assert_all_in(
        readme,
        (
            f"`spikeMaxMinutes` | `{cfg.spike_max_minutes}`",
            f"`spikeMaxTurns` | `{cfg.spike_max_turns}`",
            f"`spikeMaxProbes` | `{cfg.spike_max_probes}`",
        ),
    )


def test_s5_github_issue_templates_are_valid_issue_forms() -> None:
    bug_text, _ = _validate_issue_form(ISSUE_DIR / "bug_report.yml")
    assert "gauntlet-next version" in bug_text
    assert "--version" not in bug_text
    _assert_all_in(
        bug_text.lower(),
        (
            ".gauntlet.json",
            "episodes.jsonl",
            "retro.jsonl",
            "gate-runs.json",
            ".git/gauntlet/",
            "redact",
        ),
    )

    retro_text, retro_opts = _validate_issue_form(ISSUE_DIR / "gauntlet_retro_finding.yml")
    assert "gauntlet-next version" in retro_text
    assert "--version" not in retro_text
    assert "gauntlet-next retro --json" in retro_text
    assert any("metric 11" in opt.lower() for opt in retro_opts)
    _assert_all_in(
        retro_text.lower(),
        ("retro.jsonl", "episodes.jsonl", ".git/gauntlet/", "ruff:", "oxlint:", "ast-grep:"),
    )

    _validate_config_yml(ISSUE_DIR / "config.yml")


def test_s6_readme_documents_reporting_issues_and_diagnostics() -> None:
    readme = README_PATH.read_text(encoding="utf-8")
    ux_heading = "## Console UX & styling"
    report_heading = "## Reporting issues & diagnostics"
    dev_heading = "## Development"

    assert report_heading in readme
    assert readme.index(ux_heading) < readme.index(report_heading) < readme.index(dev_heading)

    report_sec = _section(readme, report_heading)
    assert "--version" not in report_sec
    _assert_all_in(
        report_sec,
        (
            "https://github.com/kicoo7/gauntlet-next/issues/new/choose",
            "Bug Report",
            "Gauntlet Retro Finding",
            "gauntlet-next version",
            "gauntlet-next gate --json",
            "gauntlet-next retro --json",
            "gauntlet-next check-freshness --json",
            ".gauntlet.json",
            "episodes.jsonl",
            "retro.jsonl",
            "gate-runs.json",
        ),
    )
    _assert_all_in(report_sec.lower(), ("agent", "human", "secret", "token"))


def test_s7_readme_anchors_resolve_and_shipped_skills_exist() -> None:
    readme = README_PATH.read_text(encoding="utf-8")
    slugs = _heading_slugs(readme)
    links = _internal_links(readme)
    assert links, "expected internal #anchor links in README.md"
    broken = [target for target in links if target not in slugs]
    assert broken == [], f"broken README internal anchors: {broken}"

    for skill_name in SHIPPED_SKILLS:
        assert (SKILLS_DIR / skill_name / "SKILL.md").is_file(), f"missing skill: {skill_name}"
