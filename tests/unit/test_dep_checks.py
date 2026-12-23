import json
import tempfile
from pathlib import Path

from gauntlet.core import config
from gauntlet.gate import gate_checks
from gauntlet.gate.testing import quality
from gauntlet.gate.testing.anticheat import Scope
from tests.conftest import Repo, RunCli, check_lines
from tests.stories import checks, only, publish, story
from tests.tools import settings

A, B, C, D = "src/a.ts", "src/b.ts", "src/c.ts", "src/d.ts"
RING = {
    A: 'import { b } from "./b";\nexport const a = b;\n',
    B: 'import { c } from "./c";\nexport const b = c;\n',
    C: 'import { a } from "./a";\nexport const c = a;\n',
}
UI_RULE = {
    "from": ["src/ui/**"],
    "notTo": ["src/db/**"],
    "why": "The UI reads the database through src/api only.",
}
DB = {"src/db/client.ts": "export const client = {};\n"}
LIST = 'export const rows = [];\nimport { client } from "../db/client";\nexport { client };\n'
NO_IMPORTS = "no new cycle or forbidden import"


def deps(run_cli: RunCli, repo: Repo) -> list[str]:
    """The lines the deps check prints."""
    return check_lines(only(run_cli, repo, "deps"))


def test_a_story_whose_imports_close_no_cycle_passes(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"src/tax.ts": 'import { total } from "./cart";\nexport const tax = total;\n'})

    result = only(run_cli, js_repo, "deps")

    assert result.code == 0
    assert check_lines(result) == [f"PASS deps: 2 imports, {NO_IMPORTS}"]


def test_a_new_cycle_of_two_files_fails_and_names_each_import(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(
        js_repo,
        {
            A: '// The first.\nimport { b } from "./b";\nexport const a = b;\n',
            B: 'import { a } from "./a";\nexport const b = a;\n',
        },
    )

    result = only(run_cli, js_repo, "deps")

    assert result.code == 1
    assert check_lines(result) == [
        "FAIL deps: 2 new imports not allowed: src/a.ts:2 imports src/b.ts: a new cycle; "
        "src/b.ts:1 imports src/a.ts: a new cycle"
    ]
    assert result.next_lines == [
        "next: fix the cause of the failing 'deps' check in product code, then run "
        "gauntlet-next gate again"
    ]


def test_an_import_that_closes_a_cycle_with_an_old_import_fails_alone(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {A: 'import "./b";\n', B: "export const b = 1;\n"})
    story(js_repo, {B: 'import "./a";\nexport const b = 1;\n'})

    assert deps(run_cli, js_repo) == [
        "FAIL deps: 1 new import not allowed: src/b.ts:1 imports src/a.ts: a new cycle"
    ]


def test_a_file_that_imports_itself_fails(js_repo: Repo, run_cli: RunCli) -> None:
    again = 'export const a = 1;\nimport { a as again } from "./a";\nexport * from "./a";\n'
    story(js_repo, {A: again})

    assert deps(run_cli, js_repo) == [
        "FAIL deps: 1 new import not allowed: src/a.ts:2 imports src/a.ts: a self-import"
    ]


def test_an_import_that_grows_a_cycle_of_the_base_commit_passes_and_is_counted(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, RING)
    story(
        js_repo,
        {
            C: RING[C] + 'import { d } from "./d";\nexport { d };\n',
            D: 'import { a } from "./a";\nexport const d = a;\n',
        },
    )

    result = only(run_cli, js_repo, "deps")

    assert result.code == 0
    assert check_lines(result) == [f"PASS deps: 6 imports, {NO_IMPORTS}, +2 grow an existing cycle"]


def test_a_changed_file_inside_a_cycle_of_the_base_commit_passes(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, RING)
    story(js_repo, {A: RING[A] + "export const more = 1;\n"})

    assert deps(run_cli, js_repo) == [f"PASS deps: 4 imports, {NO_IMPORTS}"]


def test_an_import_that_joins_two_cycles_of_the_base_commit_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    pair = {"src/x.ts": 'import "./y";\n', "src/y.ts": 'import "./x";\n'}
    publish(js_repo, {**RING, **pair})
    story(js_repo, {A: RING[A] + 'import "./x";\n', "src/y.ts": 'import "./x";\nimport "./a";\n'})

    assert deps(run_cli, js_repo) == [
        "FAIL deps: 2 new imports not allowed: "
        "src/a.ts:3 imports src/x.ts: joins 2 cycles of the base commit; "
        "src/y.ts:2 imports src/a.ts: joins 2 cycles of the base commit"
    ]


def test_two_changed_files_of_an_old_cycle_that_import_each_other_fail(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, RING)
    story(js_repo, {A: RING[A] + "export const more = 1;\n", B: RING[B] + 'import "./a";\n'})

    assert deps(run_cli, js_repo) == [
        "FAIL deps: 1 new import not allowed: src/b.ts:3 imports src/a.ts: both files changed "
        "and import each other"
    ]


def test_a_renamed_file_of_a_cycle_of_the_base_commit_adds_no_cycle(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {A: 'import "./b";\nexport const a = 1;\n', B: 'import "./a";\n'})
    js_repo.story_branch()
    js_repo.git("mv", A, "src/first.ts")
    js_repo.write(B, 'import "./first";\n')
    js_repo.commit("Rename a file of the cycle")

    assert deps(run_cli, js_repo) == [f"PASS deps: 3 imports, {NO_IMPORTS}"]


def test_an_import_through_a_tsconfig_alias_takes_part_in_a_cycle(
    js_repo: Repo, run_cli: RunCli
) -> None:
    paths = {"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["./src/*"]}}}
    publish(js_repo, {"tsconfig.json": json.dumps(paths)})
    story(js_repo, {A: 'import { b } from "@/b";\n', B: 'import { a } from "./a";\n'})

    assert deps(run_cli, js_repo) == [
        "FAIL deps: 2 new imports not allowed: src/a.ts:1 imports src/b.ts: a new cycle; "
        "src/b.ts:1 imports src/a.ts: a new cycle"
    ]


def test_a_cycle_of_python_modules_fails(python_repo: Repo, run_cli: RunCli) -> None:
    story(
        python_repo,
        {
            "src/shop/tax.py": "from shop import rates\n\nTAX = rates.RATE\n",
            "src/shop/rates.py": "RATE = 0.2\n\n\ndef tax() -> float:\n    from . import tax\n",
        },
    )

    assert deps(run_cli, python_repo) == [
        "FAIL deps: 2 new imports not allowed: "
        "src/shop/rates.py:5 imports src/shop/tax.py: a new cycle; "
        "src/shop/tax.py:1 imports src/shop/rates.py: a new cycle"
    ]


def test_an_untracked_file_takes_part_in_a_cycle(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {A: 'import "./b";\n'})
    js_repo.write(B, 'import "./a";\n')

    assert deps(run_cli, js_repo)[0].startswith("FAIL deps: 2 new imports not allowed: ")


def test_a_new_import_that_a_layer_forbids_fails_with_the_reason_of_the_rule(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**settings(layers=[UI_RULE]), **DB})
    story(js_repo, {"src/ui/list.ts": LIST, "src/api/cart.ts": LIST})

    result = only(run_cli, js_repo, "deps")

    assert result.code == 1
    assert check_lines(result) == [
        "FAIL deps: 1 new import not allowed: src/ui/list.ts:2 imports src/db/client.ts: "
        "The UI reads the database through src/api only."
    ]


def test_a_forbidden_import_of_the_base_commit_passes_in_a_changed_file(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**settings(layers=[UI_RULE]), **DB, "src/ui/list.ts": LIST})
    story(js_repo, {"src/ui/list.ts": "// The list.\n" + LIST})

    assert deps(run_cli, js_repo) == [f"PASS deps: 2 imports, {NO_IMPORTS}"]


def test_a_second_forbidden_import_in_a_file_that_has_one_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    files = {**DB, "src/db/rows.ts": "export const rows = [];\n", "src/ui/list.ts": LIST}
    publish(js_repo, {**settings(layers=[UI_RULE]), **files})
    story(js_repo, {"src/ui/list.ts": LIST + 'import "../db/rows";\n'})

    assert deps(run_cli, js_repo) == [
        "FAIL deps: 1 new import not allowed: src/ui/list.ts:4 imports src/db/rows.ts: "
        "The UI reads the database through src/api only."
    ]


def test_a_new_cycle_and_a_forbidden_import_are_both_named(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {**settings(layers=[UI_RULE]), **DB})
    story(js_repo, {"src/ui/list.ts": LIST + 'import "./list";\n'})

    assert deps(run_cli, js_repo) == [
        "FAIL deps: 2 new imports not allowed: "
        "src/ui/list.ts:4 imports src/ui/list.ts: a self-import; "
        "src/ui/list.ts:2 imports src/db/client.ts: "
        "The UI reads the database through src/api only."
    ]


def test_a_changed_source_file_that_does_not_parse_fails_the_check(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"src/tax.ts": "export const tax = 1;\nexport const = ;\n"})

    result = only(run_cli, js_repo, "deps")

    assert result.code == 1
    assert check_lines(result) == ["FAIL deps: src/tax.ts does not parse: syntax error on line 2"]


def test_an_untouched_file_that_did_not_parse_on_the_base_commit_is_left_out(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/legacy.js": "function (\n"})
    story(js_repo, {"src/tax.ts": "export const tax = 1;\n"})

    passed = deps(run_cli, js_repo)
    js_repo.write("src/legacy.js", "function (\n// touched\n")
    touched = deps(run_cli, js_repo)

    assert passed == [f"PASS deps: 1 import, {NO_IMPORTS}"]
    assert touched == ["FAIL deps: src/legacy.js does not parse: syntax error on line 1"]


def test_files_that_git_ignores_and_dependency_folders_are_not_read(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            **settings(depDirs=["node_modules", "third_party/vendor"], sourceExts=[".ts", ".js"]),
            ".gitignore": "node_modules/\nbuild/\n",
        },
    )
    story(
        js_repo,
        {
            "src/tax.ts": 'import "./cart";\n',
            "lib/vendor/broken.js": "function (\n",
            "src/broken.mjs": "function (\n",
            "src/notes.md": "function (\n",
        },
    )
    js_repo.write("node_modules/left-pad/broken.js", "function (\n")
    js_repo.write("build/out.js", "function (\n")

    assert deps(run_cli, js_repo) == [f"PASS deps: 2 imports, {NO_IMPORTS}"]


def test_a_tracked_file_outside_the_dependency_folders_is_read(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"lib/vendor/broken.js": "function (\n"})

    assert deps(run_cli, js_repo) == [
        "FAIL deps: lib/vendor/broken.js does not parse: syntax error on line 1"
    ]


def test_a_file_named_like_a_dependency_folder_is_read(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, settings(depDirs=["vendor.ts"]))
    story(js_repo, {"src/vendor.ts": 'import "./vendor";\n'})

    assert deps(run_cli, js_repo)[0].startswith("FAIL deps: 1 new import not allowed")


def test_without_the_imports_of_the_base_commit_the_base_counts_as_empty(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**RING, "tsconfig.json": "{not json"})
    story(js_repo, {"tsconfig.json": "{}\n", "src/tax.ts": "export const tax = 1;\n"})
    note = "; compared with an empty base, the imports of the base commit could not be measured: "

    passed = deps(run_cli, js_repo)
    js_repo.write(A, RING[A] + "export const more = 1;\n")
    failed = deps(run_cli, js_repo)

    assert passed[0].startswith(f"PASS deps: 4 imports, {NO_IMPORTS}{note}")
    assert passed[0].endswith(
        "tsconfig.json cannot be read as JSON: Expecting property name "
        "enclosed in double quotes: line 1 column 2 (char 1)"
    )
    assert failed[0].startswith(
        "FAIL deps: 2 new imports not allowed: src/a.ts:1 imports src/b.ts: a new cycle; "
        f"src/c.ts:1 imports src/a.ts: a new cycle{note}"
    )


def test_a_configuration_the_imports_depend_on_that_cannot_be_read_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"tsconfig.json": "{not json", "src/tax.ts": 'import "./cart";\n'})

    found = deps(run_cli, js_repo)

    assert found[0].startswith(f"FAIL deps: {js_repo.root}/tsconfig.json cannot be read as JSON")


def test_a_story_without_a_changed_source_file_skips_the_check(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"README.md": "# Shop\n\nReworded.\n", "src/broken.vue": "<template>\n"})

    result = only(run_cli, js_repo, "deps")

    assert result.code == 0
    assert check_lines(result) == ["SKIP deps: no changed source file"]


def test_json_holds_the_verdict_and_the_baseline(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {A: 'import "./a";\n'})

    result = only(run_cli, js_repo, "deps", "--json")

    assert result.code == 1
    assert json.loads(result.out)["baseline"]["cached"] is False
    assert checks(result)["deps"] == {
        "name": "deps",
        "status": "fail",
        "detail": "1 new import not allowed: src/a.ts:1 imports src/a.ts: a self-import",
    }


def test_a_run_that_did_not_load_the_baseline_compares_with_an_empty_base(js_repo: Repo) -> None:
    publish(js_repo, {A: 'import "./b";\n', B: 'import "./a";\n'})
    story(js_repo, {A: 'import "./b";\nexport const a = 1;\n'})

    with tempfile.TemporaryDirectory() as scratch:
        loaded = config.load(js_repo.root)
        base = js_repo.git("rev-parse", "origin/main")
        context = gate_checks.context(js_repo.root, loaded, base, Path(scratch))
        found = quality.check("deps", quality.Session(Scope(context)))

    assert found.status == "fail"
    assert found.detail == (
        "2 new imports not allowed: src/a.ts:1 imports src/b.ts: a new cycle; "
        "src/b.ts:1 imports src/a.ts: a new cycle; compared with an empty base, the imports of "
        "the base commit could not be measured: the baseline was not loaded"
    )


def test_a_file_that_is_deleted_but_not_committed_yet_is_not_read(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {A: "export const a = 1;\n"})
    story(js_repo, {"src/tax.ts": 'import "./cart";\n'})
    (js_repo.root / A).unlink()
    (js_repo.root / "src" / "link.ts").symlink_to("nowhere.ts")

    assert deps(run_cli, js_repo) == [f"PASS deps: 2 imports, {NO_IMPORTS}"]


def test_type_only_imports_in_typescript_do_not_form_runtime_cycles(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(
        js_repo,
        {
            A: 'import type { B } from "./b";\nexport type A = { b: B };\n',
            B: 'import { type A } from "./a";\nexport type B = { a: A };\n',
        },
    )

    assert deps(run_cli, js_repo) == [f"PASS deps: 1 import, {NO_IMPORTS}"]


def test_type_only_imports_in_python_do_not_form_runtime_cycles(
    python_repo: Repo, run_cli: RunCli
) -> None:
    story(
        python_repo,
        {
            "src/shop/tax.py": (
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n"
                "    from . import rates\n"
                "TAX = 1\n"
            ),
            "src/shop/rates.py": "from . import tax\nRATE = tax.TAX\n",
        },
    )

    assert deps(run_cli, python_repo) == [f"PASS deps: 2 imports, {NO_IMPORTS}"]


def test_a_non_test_file_that_imports_a_test_file_fails(js_repo: Repo, run_cli: RunCli) -> None:
    story(
        js_repo,
        {
            "src/sneaky.test.ts": "export const hidden = () => 42;\n",
            "src/tax.ts": 'import { hidden } from "./sneaky.test";\nexport const tax = hidden();\n',
        },
    )

    assert deps(run_cli, js_repo) == [
        "FAIL deps: 1 new import not allowed: src/tax.ts:1 imports src/sneaky.test.ts: "
        "a non-test file cannot import a test file"
    ]
