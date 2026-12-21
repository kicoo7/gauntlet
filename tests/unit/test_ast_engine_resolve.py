import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from gauntlet.core.errors import UsageError
from gauntlet.gate import ast_engine


def checkout(folder: Path, files: Mapping[str, str]) -> Path:
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return folder


def importing(*specifiers: str) -> str:
    return "".join(f'import "{specifier}";\n' for specifier in specifiers)


def resolved(root: Path, name: str) -> dict[str, str]:
    """Where each import of the file `name` leads, by specifier."""
    return {edge.specifier: edge.target for edge in ast_engine.resolve_imports(root, [name])}


def test_a_path_alias_leads_to_the_file_it_stands_for(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["src/*"]}}}',
            "src/cart.ts": 'import { price } from "@/lib/price";\n\nexport const cart = price;\n',
            "src/lib/price.ts": "export const price = 1;\n",
        },
    )

    assert ast_engine.resolve_imports(root, ["src/cart.ts", "src/lib/price.ts"]) == [
        ast_engine.Edge("src/cart.ts", "src/lib/price.ts", "@/lib/price", 1)
    ]


@pytest.mark.parametrize(
    "extension", [".ts", ".tsx", ".d.ts", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".json"]
)
def test_a_relative_specifier_finds_the_file_with_each_source_extension(
    tmp_path: Path, extension: str
) -> None:
    root = checkout(tmp_path, {"src/a.ts": importing("./lib/b"), f"src/lib/b{extension}": "{}\n"})

    assert resolved(root, "src/a.ts") == {"./lib/b": f"src/lib/b{extension}"}


@pytest.mark.parametrize("extension", [".ts", ".tsx", ".js", ".jsx", ".mjs"])
def test_a_folder_stands_for_its_index_file(tmp_path: Path, extension: str) -> None:
    root = checkout(
        tmp_path,
        {"src/a.ts": importing("./lib", "."), f"src/lib/index{extension}": "", "src/index.ts": ""},
    )

    assert resolved(root, "src/a.ts") == {"./lib": f"src/lib/index{extension}", ".": "src/index.ts"}


def test_a_file_wins_over_a_folder_of_the_same_name(tmp_path: Path) -> None:
    root = checkout(tmp_path, {"a.ts": importing("./lib"), "lib.ts": "", "lib/index.ts": ""})

    assert resolved(root, "a.ts") == {"./lib": "lib.ts"}


def test_typescript_wins_over_javascript_of_the_same_name(tmp_path: Path) -> None:
    root = checkout(tmp_path, {"a.ts": importing("./b"), "b.js": "", "b.ts": "", "b.tsx": ""})

    assert resolved(root, "a.ts") == {"./b": "b.ts"}


def test_a_specifier_with_its_extension_is_taken_as_written(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "a.ts": importing("./b.ts", "./data.json", "./style.css", "./c.js"),
            "b.ts": "",
            "data.json": "{}",
            "style.css": "",
            "c.js": "",
        },
    )

    assert resolved(root, "a.ts") == {
        "./b.ts": "b.ts",
        "./data.json": "data.json",
        "./style.css": "style.css",
        "./c.js": "c.js",
    }


@pytest.mark.parametrize(
    ("written", "source"),
    [
        ("./b.js", "b.ts"),
        ("./b.js", "b.tsx"),
        ("./b.js", "b.d.ts"),
        ("./b.jsx", "b.tsx"),
        ("./b.mjs", "b.mts"),
        ("./b.cjs", "b.cts"),
    ],
)
def test_a_javascript_extension_finds_the_typescript_source(
    tmp_path: Path, written: str, source: str
) -> None:
    root = checkout(tmp_path, {"a.ts": importing(written), source: ""})

    assert resolved(root, "a.ts") == {written: source}


def test_the_typescript_source_wins_over_built_javascript_beside_it(tmp_path: Path) -> None:
    root = checkout(tmp_path, {"a.ts": importing("./b.js"), "b.js": "", "b.ts": ""})

    assert resolved(root, "a.ts") == {"./b.js": "b.ts"}


def test_parent_folders_are_followed_and_the_root_is_never_left(tmp_path: Path) -> None:
    root = checkout(
        tmp_path / "repo",
        {
            "src/deep/a.ts": importing("../b", "../../top", "../../../outside", "/etc/hosts"),
            "src/b.ts": "",
            "top.ts": "",
        },
    )
    checkout(tmp_path, {"outside.ts": "", "repo.ts": ""})
    checkout(root, {"at-root.ts": importing("..", "../outside", ".")})

    assert resolved(root, "src/deep/a.ts") == {"../b": "src/b.ts", "../../top": "top.ts"}
    assert resolved(root, "at-root.ts") == {}


def test_outside_packages_and_missing_files_give_no_edge(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "a.ts": importing("react", "@scope/pkg", "node:fs", "./missing", "lodash/get"),
            "node_modules/react/index.js": "",
        },
    )

    assert ast_engine.resolve_imports(root, ["a.ts"]) == []


def test_every_kind_of_import_gives_an_edge_with_its_line(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "a.ts": (
                'import one from "./one";\n'
                'export * from "./two";\n'
                'const three = require("./three");\n'
                'const four = () => import("./four");\n'
                'const none = require("./" + name);\n'
            ),
            "one.ts": "",
            "two.ts": "",
            "three.ts": "",
            "four.ts": "",
        },
    )

    assert ast_engine.resolve_imports(root, ["a.ts"]) == [
        ast_engine.Edge("a.ts", "one.ts", "./one", 1),
        ast_engine.Edge("a.ts", "two.ts", "./two", 2),
        ast_engine.Edge("a.ts", "three.ts", "./three", 3),
        ast_engine.Edge("a.ts", "four.ts", "./four", 4),
    ]


def test_edges_keep_the_order_of_the_files_and_files_without_a_grammar_add_none(
    tmp_path: Path,
) -> None:
    root = checkout(
        tmp_path,
        {
            "b.ts": importing("./a"),
            "a.ts": importing("./b"),
            "notes.md": "import './a'\n",
            "data.json": "{}",
        },
    )

    edges = ast_engine.resolve_imports(root, ["b.ts", "notes.md", "data.json", "a.ts"])

    assert [(edge.source, edge.target) for edge in edges] == [("b.ts", "a.ts"), ("a.ts", "b.ts")]


def test_the_root_may_be_given_as_text_or_with_dots(tmp_path: Path) -> None:
    root = checkout(tmp_path, {"src/a.ts": importing("./b"), "src/b.ts": ""})

    assert resolved(Path(f"{root}/src/.."), "src/a.ts") == {"./b": "src/b.ts"}
    assert [edge.target for edge in ast_engine.resolve_imports(str(root), ["src/a.ts"])] == [
        "src/b.ts"
    ]


def test_a_file_that_cannot_be_read_stops_with_its_name(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match=r"^src/gone\.ts cannot be read: "):
        ast_engine.resolve_imports(tmp_path, ["src/gone.ts"])


@pytest.mark.parametrize("name", ["../outside/a.ts", "src/../../outside/a.ts"])
def test_a_file_outside_the_root_is_refused(tmp_path: Path, name: str) -> None:
    root = checkout(tmp_path / "repo", {"lib/b.ts": ""})
    checkout(
        tmp_path,
        {
            "outside/a.ts": importing("lib/b"),
            "tsconfig.json": '{"compilerOptions": {"baseUrl": "repo"}}',
        },
    )

    with pytest.raises(UsageError) as raised:
        ast_engine.resolve_imports(root, [name])

    assert str(raised.value) == f"{name} is not inside {root}"


def test_an_exact_alias_and_a_wildcard_alias(tmp_path: Path) -> None:
    paths = {
        "~config": ["./config/main.ts"],
        "#lib/*": ["./src/lib/*"],
        "*-x": ["./suffix/*"],
        "lap*lap": ["./overlap/*"],
    }
    root = checkout(
        tmp_path,
        {
            "tsconfig.json": json.dumps({"compilerOptions": {"paths": paths}}),
            "a.ts": importing(
                "~config",
                "#lib/price",
                "#lib/deep/total",
                "tail-x",
                "~config/x",
                "tail-y",
                "lap",
                "lap-over-lap",
            ),
            "overlap/index.ts": "",
            "overlap/-over-.ts": "",
            "config/main.ts": "",
            "src/lib/price.ts": "",
            "src/lib/deep/total/index.ts": "",
            "suffix/tail.ts": "",
        },
    )

    assert resolved(root, "a.ts") == {
        "~config": "config/main.ts",
        "#lib/price": "src/lib/price.ts",
        "#lib/deep/total": "src/lib/deep/total/index.ts",
        "tail-x": "suffix/tail.ts",
        "lap-over-lap": "overlap/-over-.ts",
    }


def test_the_first_target_that_exists_wins(tmp_path: Path) -> None:
    paths = {"@/*": ["generated/*", "src/*", "fallback/*"]}
    root = checkout(
        tmp_path,
        {
            "tsconfig.json": json.dumps({"compilerOptions": {"paths": paths}}),
            "a.ts": importing("@/one", "@/two", "@/three", "@/none"),
            "generated/one.ts": "",
            "src/one.ts": "",
            "src/two.ts": "",
            "fallback/two.ts": "",
            "fallback/three.ts": "",
        },
    )

    assert resolved(root, "a.ts") == {
        "@/one": "generated/one.ts",
        "@/two": "src/two.ts",
        "@/three": "fallback/three.ts",
    }


def test_the_most_specific_pattern_wins(tmp_path: Path) -> None:
    paths = {
        "@/*": ["src/*"],
        "@/lib/*": ["vendor/*"],
        "@/lib/exact": ["exact.ts"],
        "~ui*": ["wild/*"],
        "~ui": ["ui.ts"],
    }
    root = checkout(
        tmp_path,
        {
            "tsconfig.json": json.dumps({"compilerOptions": {"paths": paths}}),
            "a.ts": importing("@/lib/price", "@/lib/exact", "@/cart", "~ui", "~ui/button"),
            "ui.ts": "",
            "wild.ts": "",
            "wild/index.ts": "",
            "wild/button.ts": "",
            "src/lib/price.ts": "",
            "src/lib/exact.ts": "",
            "src/cart.ts": "",
            "vendor/price.ts": "",
            "vendor/exact.ts": "",
            "exact.ts": "",
        },
    )

    assert resolved(root, "a.ts") == {
        "@/lib/price": "vendor/price.ts",
        "@/lib/exact": "exact.ts",
        "@/cart": "src/cart.ts",
        "~ui": "ui.ts",
        "~ui/button": "wild/button.ts",
    }


def test_base_url_resolves_plain_names_and_is_where_paths_start(tmp_path: Path) -> None:
    options = {"baseUrl": "./src", "paths": {"@lib/*": ["lib/*"]}}
    root = checkout(
        tmp_path,
        {
            "tsconfig.json": json.dumps({"compilerOptions": options}),
            "src/a.ts": importing("lib/price", "@lib/price", "components", "react"),
            "src/lib/price.ts": "",
            "src/components/index.tsx": "",
            "lib/price.ts": "",
        },
    )

    assert resolved(root, "src/a.ts") == {
        "lib/price": "src/lib/price.ts",
        "@lib/price": "src/lib/price.ts",
        "components": "src/components/index.tsx",
    }


def test_paths_without_base_url_start_at_the_config_that_defines_them(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "app/tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}',
            "app/src/a.ts": importing("@/b", "src/b"),
            "app/src/b.ts": "",
            "src/b.ts": "",
        },
    )

    assert resolved(root, "app/src/a.ts") == {"@/b": "app/src/b.ts"}


def test_the_nearest_config_above_the_importing_file_decides(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["shared/*"]}}}',
            "packages/app/tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["src/*"]}}}',
            "packages/app/src/deep/a.ts": importing("@/b"),
            "packages/app/src/b.ts": "",
            "packages/lib/a.ts": importing("@/b"),
            "shared/b.ts": "",
            "a.ts": importing("@/b"),
        },
    )

    assert resolved(root, "packages/app/src/deep/a.ts") == {"@/b": "packages/app/src/b.ts"}
    assert resolved(root, "packages/lib/a.ts") == {"@/b": "shared/b.ts"}
    assert resolved(root, "a.ts") == {"@/b": "shared/b.ts"}


def test_a_config_above_the_root_is_not_read(tmp_path: Path) -> None:
    checkout(tmp_path, {"tsconfig.json": '{"compilerOptions": {"baseUrl": "repo/src"}}'})
    root = checkout(tmp_path / "repo", {"src/a.ts": importing("b"), "src/b.ts": ""})

    assert resolved(root, "src/a.ts") == {}


def test_jsconfig_is_read_and_tsconfig_wins_beside_it(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "js/jsconfig.json": '{"compilerOptions": {"baseUrl": "."}}',
            "js/a.js": importing("lib/b"),
            "js/lib/b.js": "",
            "both/jsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["from-js/*"]}}}',
            "both/tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["from-ts/*"]}}}',
            "both/a.ts": importing("@/b"),
            "both/from-js/b.ts": "",
            "both/from-ts/b.ts": "",
        },
    )

    assert resolved(root, "js/a.js") == {"lib/b": "js/lib/b.js"}
    assert resolved(root, "both/a.ts") == {"@/b": "both/from-ts/b.ts"}


def test_a_relative_extends_chain_is_followed(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "config/base.json": '{"compilerOptions": {"paths": {"@/*": ["../src/*"]}}}',
            "config/middle.json": '{"extends": "./base"}',
            "tsconfig.json": '{"extends": "./config/middle.json", "compilerOptions": {}}',
            "a.ts": importing("@/b"),
            "src/b.ts": "",
            "config/src/b.ts": "",
        },
    )

    assert resolved(root, "a.ts") == {"@/b": "src/b.ts"}


def test_an_inherited_base_url_starts_at_the_config_that_sets_it(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "config/base.json": '{"compilerOptions": {"baseUrl": "../src"}}',
            "app/tsconfig.json": (
                '{"extends": "../config/base.json",'
                ' "compilerOptions": {"paths": {"@/*": ["lib/*"]}}}'
            ),
            "app/a.ts": importing("@/b", "plain"),
            "src/lib/b.ts": "",
            "src/plain.ts": "",
            "app/lib/b.ts": "",
        },
    )

    assert resolved(root, "app/a.ts") == {"@/b": "src/lib/b.ts", "plain": "src/plain.ts"}


def test_a_config_overrides_what_it_extends(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "base.json": (
                '{"compilerOptions": {"baseUrl": "base",'
                ' "paths": {"@/*": ["one/*"], "~/*": ["two/*"]}}}'
            ),
            "tsconfig.json": (
                '{"extends": "./base.json",'
                ' "compilerOptions": {"baseUrl": "own", "paths": {"@/*": ["three/*"]}}}'
            ),
            "a.ts": importing("@/b", "~/c", "d"),
            "base/one/b.ts": "",
            "base/two/c.ts": "",
            "base/d.ts": "",
            "own/three/b.ts": "",
            "own/two/c.ts": "",
            "own/d.ts": "",
        },
    )

    assert resolved(root, "a.ts") == {"@/b": "own/three/b.ts", "d": "own/d.ts"}


def test_of_several_extended_configs_the_last_wins(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "first.json": '{"compilerOptions": {"paths": {"@/*": ["first/*"]}, "baseUrl": "one"}}',
            "second.json": '{"compilerOptions": {"paths": {"@/*": ["second/*"]}}}',
            "tsconfig.json": '{"extends": ["./first.json", "./second.json"]}',
            "a.ts": importing("@/b", "c"),
            "one/first/b.ts": "",
            "one/second/b.ts": "",
            "one/c.ts": "",
        },
    )

    assert resolved(root, "a.ts") == {"@/b": "one/second/b.ts", "c": "one/c.ts"}


def test_extends_that_cannot_be_followed_are_let_go(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "tsconfig.json": (
                '{"extends": ["./missing.json", "./loop.json", "node20/tsconfig.json"],'
                ' "compilerOptions": {"paths": {"@/*": ["src/*"]}}}'
            ),
            "loop.json": '{"extends": "./tsconfig.json", "compilerOptions": {"baseUrl": "."}}',
            "node20/tsconfig.json": '{"compilerOptions": {"baseUrl": "."}}',
            "a.ts": importing("@/b", "src/b"),
            "src/b.ts": "",
        },
    )

    assert resolved(root, "a.ts") == {"@/b": "src/b.ts", "src/b": "src/b.ts"}


def test_comments_and_trailing_commas_in_a_config_are_tolerated(tmp_path: Path) -> None:
    config = """\
// The compiler options of the shop.
{
  /* aliases,
     over two lines */
  "compilerOptions": {
    "baseUrl": ".", // the root
    "paths": {
      "@//*": ["src/*",],
      "/*not-a-comment*/": ["src/b.ts"],
    },
  },
}
"""
    root = checkout(
        tmp_path,
        {
            "tsconfig.json": "\ufeff" + config,
            "a.ts": importing("@//b", "/*not-a-comment*/"),
            "src/b.ts": "",
        },
    )

    assert resolved(root, "a.ts") == {"@//b": "src/b.ts", "/*not-a-comment*/": "src/b.ts"}


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ('{"compilerOptions": ', "cannot be read as JSON"),
        ("[]", "must hold one JSON object"),
    ],
)
def test_a_config_that_is_not_json_stops_with_its_name(
    tmp_path: Path, text: str, problem: str
) -> None:
    root = checkout(tmp_path, {"tsconfig.json": text, "a.ts": importing("lib/b")})

    with pytest.raises(UsageError) as raised:
        ast_engine.resolve_imports(root, ["a.ts"])

    assert str(root / "tsconfig.json") in str(raised.value)
    assert problem in str(raised.value)


def test_odd_values_in_a_config_are_ignored(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "tsconfig.json": '{"compilerOptions": {"baseUrl": 1, "paths": ["@/*"]}, "extends": 2}',
            "sub/tsconfig.json": '{"compilerOptions": "strict"}',
            "a.ts": importing("@/b", "./b"),
            "sub/a.ts": importing("./b"),
            "b.ts": "",
            "sub/b.ts": "",
        },
    )

    assert resolved(root, "a.ts") == {"./b": "b.ts"}
    assert resolved(root, "sub/a.ts") == {"./b": "sub/b.ts"}


def test_a_config_is_read_once_for_all_the_files_below_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = checkout(
        tmp_path,
        {
            "tsconfig.json": '{"extends": "./base.json"}',
            "base.json": '{"compilerOptions": {"baseUrl": "."}}',
            "src/a.ts": importing("src/b"),
            "src/b.ts": importing("src/a"),
            "src/deep/c.ts": importing("src/a"),
        },
    )
    read: list[str] = []
    read_text = Path.read_text

    def counting(path: Path, encoding: str | None = None, errors: str | None = None) -> str:
        read.append(path.name)
        return read_text(path, encoding=encoding, errors=errors)

    monkeypatch.setattr(Path, "read_text", counting)

    edges = ast_engine.resolve_imports(root, ["src/a.ts", "src/b.ts", "src/deep/c.ts"])

    assert len(edges) == 3
    assert sorted(read) == ["a.ts", "b.ts", "base.json", "c.ts", "tsconfig.json"]


def workspace(packages: Mapping[str, Mapping[str, object]]) -> dict[str, str]:
    return {f"{place}/package.json": json.dumps(manifest) for place, manifest in packages.items()}


def test_workspace_packages_of_package_json_are_found_by_name(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "package.json": '{"name": "shop", "workspaces": ["packages/*", "./tools/cli/"]}',
            **workspace(
                {
                    "packages/core": {"name": "@shop/core"},
                    "packages/ui": {"name": "ui"},
                    "tools/cli": {"name": "cli"},
                    "tools/other": {"name": "other"},
                    "packages/core/nested": {"name": "nested"},
                    "packages/unnamed": {"version": "1.0.0"},
                },
            ),
            "packages/core/src/index.ts": "",
            "packages/ui/index.tsx": "",
            "tools/cli/index.js": "",
            "tools/other/index.js": "",
            "packages/core/nested/index.ts": "",
            "packages/unnamed/index.ts": "",
            "apps/web/a.ts": importing(
                "@shop/core", "ui", "cli", "other", "nested", "shop", "None"
            ),
            "index.ts": "",
        },
    )

    assert resolved(root, "apps/web/a.ts") == {
        "@shop/core": "packages/core/src/index.ts",
        "ui": "packages/ui/index.tsx",
        "cli": "tools/cli/index.js",
    }


def test_workspaces_may_be_an_object_with_packages(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "package.json": '{"workspaces": {"packages": ["libs/**"], "nohoist": ["**"]}}',
            **workspace(
                {
                    "libs/a/b/core": {"name": "core"},
                    "apps/web": {"name": "web"},
                    "libs/a/node_modules/dep": {"name": "dep"},
                    "libs/.cache/copy": {"name": "copy"},
                }
            ),
            "libs/a/b/core/index.ts": "",
            "apps/web/index.ts": "",
            "libs/a/node_modules/dep/index.ts": "",
            "libs/.cache/copy/index.ts": "",
            "a.ts": importing("core", "web", "dep", "copy"),
        },
    )

    assert resolved(root, "a.ts") == {"core": "libs/a/b/core/index.ts"}


def test_pnpm_workspace_packages_are_found_and_exclusions_respected(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "pnpm-workspace.yaml": 'packages:\n  - "packages/*"\n  - "!packages/private"\n',
            "package.json": '{"name": "shop"}',
            **workspace(
                {
                    "packages/core": {"name": "core"},
                    "packages/private": {"name": "private"},
                    "packages/core/node_modules/dep": {"name": "dep"},
                    "node_modules/core": {"name": "installed"},
                    "packages/.cache": {"name": "cached"},
                },
            ),
            "packages/core/index.ts": "",
            "packages/private/index.ts": "",
            "packages/core/node_modules/dep/index.js": "",
            "node_modules/core/index.js": "",
            "packages/.cache/index.ts": "",
            "a.ts": importing("core", "private", "dep", "installed", "cached"),
        },
    )

    assert resolved(root, "a.ts") == {"core": "packages/core/index.ts"}


def test_a_checkout_without_workspaces_is_not_searched_for_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = checkout(
        tmp_path,
        {"package.json": '{"name": "shop"}', "a.ts": importing("core", "./b"), "b.ts": ""},
    )
    walked: list[object] = []

    def walk(top: object) -> list[object]:
        walked.append(top)
        return []

    monkeypatch.setattr("os.walk", walk)

    assert resolved(root, "a.ts") == {"./b": "b.ts"}
    assert walked == []


def test_without_workspaces_no_package_is_found_by_name(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "package.json": '{"name": "shop"}',
            **workspace({"packages/core": {"name": "core"}}),
            "packages/core/index.ts": "",
            "a.ts": importing("core"),
        },
    )
    bare = checkout(tmp_path / "bare", {"a.ts": importing("core"), "core/index.ts": ""})

    assert resolved(root, "a.ts") == {}
    assert resolved(bare, "a.ts") == {}


@pytest.mark.parametrize(
    ("manifest", "expected"),
    [
        ({"source": "./lib/source.ts", "main": "./lib/main.ts"}, "lib/source.ts"),
        ({"source": "./lib/gone.ts", "main": "./lib/main.ts"}, "lib/main.ts"),
        ({"main": "lib/main"}, "lib/main.ts"),
        ({"main": "./dist/main.js", "exports": "./lib/exported.ts"}, "lib/exported.ts"),
        ({"main": "./lib/main.js", "exports": "./lib/exported.ts"}, "lib/main.ts"),
        ({"exports": {".": "./lib/exported.ts"}}, "lib/exported.ts"),
        (
            {"exports": {"import": "./dist/x.mjs", "default": "./lib/exported.ts"}},
            "lib/exported.ts",
        ),
        (
            {
                "exports": {
                    ".": {"types": "./dist/x.d.ts", "import": ["./dist/x.js", "./lib/main.ts"]}
                }
            },
            "lib/main.ts",
        ),
        ({"exports": {"./other": "./lib/main.ts"}}, "src/index.ts"),
        ({"main": "./dist/index.js"}, "src/index.ts"),
        ({"main": 3, "exports": None}, "src/index.ts"),
    ],
)
def test_a_package_name_leads_to_the_package_entry(
    tmp_path: Path, manifest: Mapping[str, object], expected: str
) -> None:
    root = checkout(
        tmp_path,
        {
            "package.json": '{"workspaces": ["packages/*"]}',
            "packages/core/package.json": json.dumps({"name": "@shop/core", **manifest}),
            "packages/core/lib/source.ts": "",
            "packages/core/lib/main.ts": "",
            "packages/core/lib/exported.ts": "",
            "packages/core/src/index.ts": "",
            "packages/core/index.ts": "",
            "a.ts": importing("@shop/core"),
        },
    )

    assert resolved(root, "a.ts") == {"@shop/core": f"packages/core/{expected}"}


def test_a_package_without_an_entry_falls_back_to_its_index(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "package.json": '{"workspaces": ["packages/*"]}',
            **workspace({"packages/core": {"name": "core"}, "packages/none": {"name": "none"}}),
            "packages/core/index.js": "",
            "packages/none/lib/index.js": "",
            "a.ts": importing("core", "none"),
        },
    )

    assert resolved(root, "a.ts") == {"core": "packages/core/index.js"}


def test_a_path_inside_a_package_is_resolved(tmp_path: Path) -> None:
    exports = {
        ".": "./src/index.ts",
        "./button": "./src/components/button.tsx",
        "./icons/*": {"default": "./assets/svg/*.tsx"},
        "./gone": "./dist/gone.js",
    }
    root = checkout(
        tmp_path,
        {
            "package.json": '{"workspaces": ["packages/*"]}',
            "packages/ui/package.json": json.dumps({"name": "@shop/ui", "exports": exports}),
            "packages/ui/src/index.ts": "",
            "packages/ui/src/components/button.tsx": "",
            "packages/ui/assets/svg/close.tsx": "",
            "packages/ui/theme.ts": "",
            "packages/ui/src/hooks/index.ts": "",
            "packages/ui/src/gone.ts": "",
            "packages/ui/button.ts": "",
            "packages/ui/kit.ts": "",
            "a.ts": importing(
                "@shop/ui/button",
                "@shop/ui/icons/close",
                "@shop/ui/theme",
                "@shop/ui/hooks",
                "@shop/ui/gone",
                "@shop/ui/missing",
                "@shop/ui-kit",
            ),
        },
    )

    assert resolved(root, "a.ts") == {
        "@shop/ui/button": "packages/ui/src/components/button.tsx",
        "@shop/ui/icons/close": "packages/ui/assets/svg/close.tsx",
        "@shop/ui/theme": "packages/ui/theme.ts",
        "@shop/ui/hooks": "packages/ui/src/hooks/index.ts",
        "@shop/ui/gone": "packages/ui/src/gone.ts",
    }


def test_an_alias_wins_over_a_workspace_package_of_the_same_name(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "package.json": '{"workspaces": ["packages/*"]}',
            "tsconfig.json": '{"compilerOptions": {"paths": {"core": ["./local/core.ts"]}}}',
            **workspace({"packages/core": {"name": "core"}, "packages/ui": {"name": "ui"}}),
            "packages/core/index.ts": "",
            "packages/ui/index.ts": "",
            "local/core.ts": "",
            "a.ts": importing("core", "ui"),
        },
    )

    assert resolved(root, "a.ts") == {"core": "local/core.ts", "ui": "packages/ui/index.ts"}


def test_an_alias_whose_targets_are_missing_falls_through_to_the_package(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "package.json": '{"workspaces": ["packages/*"]}',
            "tsconfig.json": '{"compilerOptions": {"paths": {"core": ["./gone/core.ts"]}}}',
            **workspace({"packages/core": {"name": "core"}}),
            "packages/core/index.ts": "",
            "a.ts": importing("core"),
        },
    )

    assert resolved(root, "a.ts") == {"core": "packages/core/index.ts"}


@pytest.mark.parametrize(
    ("name", "text", "problem"),
    [
        ("package.json", '{"workspaces": ', "cannot be read as JSON"),
        ("packages/core/package.json", "nope", "cannot be read as JSON"),
        ("pnpm-workspace.yaml", "packages: [", "cannot be read as YAML"),
    ],
)
def test_a_workspace_file_that_cannot_be_read_stops_with_its_name(
    tmp_path: Path, name: str, text: str, problem: str
) -> None:
    files = {
        "package.json": '{"workspaces": ["packages/*"]}',
        "packages/core/package.json": '{"name": "core"}',
        "a.ts": importing("core"),
    }
    root = checkout(tmp_path, {**files, name: text})

    with pytest.raises(UsageError) as raised:
        ast_engine.resolve_imports(root, ["a.ts"])

    assert str(root / name) in str(raised.value)
    assert problem in str(raised.value)


def test_a_pnpm_file_without_a_package_list_names_no_package(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "pnpm-workspace.yaml": "- packages/*\n",
            "packages/core/package.json": '{"name": "core"}',
            "packages/core/index.ts": "",
            "a.ts": importing("core", "./packages/core"),
        },
    )

    assert resolved(root, "a.ts") == {"./packages/core": "packages/core/index.ts"}


PYTHON_PACKAGE = {
    "shop/__init__.py": "",
    "shop/cart.py": "",
    "shop/prices/__init__.py": "",
    "shop/prices/tax.py": "",
    "shop/prices/deep/__init__.py": "",
    "shop/prices/deep/leaf.py": "",
}


def python_edges(root: Path, name: str) -> list[tuple[str, str]]:
    return [(edge.specifier, edge.target) for edge in ast_engine.resolve_imports(root, [name])]


def test_relative_python_imports_start_at_the_importing_file(tmp_path: Path) -> None:
    source = (
        "from . import tax\n"
        "from .tax import rate\n"
        "from .deep import leaf\n"
        "from .deep.leaf import value\n"
        "from .. import cart\n"
        "from ..cart import total\n"
        "from ..prices import tax as again\n"
        "from . import missing\n"
        "from .missing import thing\n"
    )
    root = checkout(tmp_path, {**PYTHON_PACKAGE, "shop/prices/user.py": source})

    assert python_edges(root, "shop/prices/user.py") == [
        (".", "shop/prices/tax.py"),
        (".tax", "shop/prices/tax.py"),
        (".deep", "shop/prices/deep/leaf.py"),
        (".deep.leaf", "shop/prices/deep/leaf.py"),
        ("..", "shop/cart.py"),
        ("..cart", "shop/cart.py"),
        ("..prices", "shop/prices/tax.py"),
        (".", "shop/prices/__init__.py"),
    ]


def test_a_name_that_is_no_module_leads_to_the_package_itself(tmp_path: Path) -> None:
    source = (
        "from .prices import RATE\n"
        "from .prices import tax, RATE\n"
        "from .prices import *\n"
        "from .prices import deep\n"
        "from . import cart, VERSION\n"
    )
    root = checkout(tmp_path, {**PYTHON_PACKAGE, "shop/user.py": source})

    assert python_edges(root, "shop/user.py") == [
        (".prices", "shop/prices/__init__.py"),
        (".prices", "shop/prices/tax.py"),
        (".prices", "shop/prices/__init__.py"),
        (".prices", "shop/prices/__init__.py"),
        (".prices", "shop/prices/deep/__init__.py"),
        (".", "shop/cart.py"),
        (".", "shop/__init__.py"),
    ]


def test_a_relative_import_never_leaves_the_root(tmp_path: Path) -> None:
    root = checkout(
        tmp_path / "repo",
        {"shop/user.py": "from ... import outside\nfrom ...outside import x\n", "top.py": ""},
    )
    checkout(tmp_path, {"outside.py": "", "__init__.py": ""})
    checkout(root, {"at_root.py": "from . import top\nfrom .. import outside\n"})

    assert python_edges(root, "shop/user.py") == []
    assert python_edges(root, "at_root.py") == [(".", "top.py")]


def test_absolute_python_imports_are_found_under_the_root(tmp_path: Path) -> None:
    source = (
        "import os\n"
        "import shop\n"
        "import shop.cart\n"
        "import shop.prices.tax as tax, json\n"
        "import shop.prices.deep\n"
        "from shop import cart\n"
        "from shop.prices import tax, deep\n"
        "from shop.prices.tax import rate\n"
        "import shop.missing\n"
        "from requests import get\n"
        "import cart\n"
    )
    root = checkout(tmp_path, {**PYTHON_PACKAGE, "tests/test_user.py": source})

    assert python_edges(root, "tests/test_user.py") == [
        ("shop", "shop/__init__.py"),
        ("shop.cart", "shop/cart.py"),
        ("shop.prices.tax", "shop/prices/tax.py"),
        ("shop.prices.deep", "shop/prices/deep/__init__.py"),
        ("shop", "shop/cart.py"),
        ("shop.prices", "shop/prices/tax.py"),
        ("shop.prices", "shop/prices/deep/__init__.py"),
        ("shop.prices.tax", "shop/prices/tax.py"),
    ]


def test_absolute_python_imports_are_found_under_a_src_folder(tmp_path: Path) -> None:
    files = {f"src/{name}": text for name, text in PYTHON_PACKAGE.items()}
    root = checkout(
        tmp_path,
        {
            **files,
            "tests/test_cart.py": "from shop.cart import total\nimport shop.prices.tax\n",
            "src/shop/user.py": "from shop import cart\nimport shop.prices\n",
        },
    )

    assert python_edges(root, "tests/test_cart.py") == [
        ("shop.cart", "src/shop/cart.py"),
        ("shop.prices.tax", "src/shop/prices/tax.py"),
    ]
    assert python_edges(root, "src/shop/user.py") == [
        ("shop", "src/shop/cart.py"),
        ("shop.prices", "src/shop/prices/__init__.py"),
    ]


def test_the_src_folder_of_a_nested_project_is_searched_from_inside_it(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "services/api/src/api/__init__.py": "",
            "services/api/src/api/models.py": "",
            "services/api/src/api/views.py": "import api.models\n",
            "services/api/tests/test_models.py": "from api import models\n",
            "services/web/tests/test_web.py": "from api import models\n",
            "tests/test_all.py": "import api.models\n",
        },
    )

    assert python_edges(root, "services/api/src/api/views.py") == [
        ("api.models", "services/api/src/api/models.py")
    ]
    assert python_edges(root, "services/api/tests/test_models.py") == [
        ("api", "services/api/src/api/models.py")
    ]
    assert python_edges(root, "services/web/tests/test_web.py") == []
    assert python_edges(root, "tests/test_all.py") == []


def test_the_root_wins_over_a_src_folder_and_a_sibling_never_shadows(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "shop/__init__.py": "",
            "shop/cart.py": "",
            "src/shop/__init__.py": "",
            "src/shop/cart.py": "",
            "app/json.py": "",
            "app/user.py": "import json\nimport shop.cart\n",
        },
    )

    assert python_edges(root, "app/user.py") == [("shop.cart", "shop/cart.py")]


def test_a_folder_without_an_init_file_still_holds_modules(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "plugins/first.py": "",
            "user.py": "from plugins import first\nimport plugins.first\nimport plugins\n"
            "from plugins import second\n",
        },
    )

    assert python_edges(root, "user.py") == [
        ("plugins", "plugins/first.py"),
        ("plugins.first", "plugins/first.py"),
    ]


def test_a_package_that_imports_from_itself_gets_no_edge_to_itself(tmp_path: Path) -> None:
    root = checkout(
        tmp_path,
        {
            "shop/__init__.py": "from shop import cart, VERSION\nfrom . import NAME\n",
            "shop/cart.py": "",
        },
    )

    assert python_edges(root, "shop/__init__.py") == [("shop", "shop/cart.py")]


def test_python_edges_carry_the_line_of_the_import(tmp_path: Path) -> None:
    root = checkout(
        tmp_path, {**PYTHON_PACKAGE, "user.py": "import os\n\nfrom shop import (\n    cart,\n)\n"}
    )

    assert ast_engine.resolve_imports(root, ["user.py"]) == [
        ast_engine.Edge("user.py", "shop/cart.py", "shop", 3)
    ]


def test_symlinked_root_and_resolved_subfolder_find_aliases_without_error(tmp_path: Path) -> None:
    from gauntlet.gate.ast_engine.project import Project

    real = checkout(
        tmp_path / "real",
        {
            "tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["src/*"]}}}',
            "src/cart.ts": "export const total = 0;\n",
        },
    )
    link = tmp_path / "linked"
    link.symlink_to(real)

    found = list(Project(link).aliases(real.resolve() / "src").candidates("@/cart"))

    assert found == [real.resolve() / "src" / "cart"]
