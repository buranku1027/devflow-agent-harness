# 文件用途：验证 tree-sitter 多语言 AST 符号大纲、语义引用分类、注释过滤与只读工具约束。
import json

import pytest
from devflow.analysis.tool_gateway import ToolGateway, definitions
from devflow.code.ast_index import detect_language, extract_symbols, find_references_in_file
from devflow.code.mcp_contract import CONTRACT_VERSION, MAPPING, validate_result
from devflow.core.errors import DomainError


def test_python_ast_symbols_and_references_ignore_comments_and_strings():
    source = (
        "# generate_definitions in comment\n"
        "from schema import BaseGenerator\n"
        "\n"
        "class CustomGenerator(BaseGenerator):\n"
        "    @classmethod\n"
        "    def generate_definitions(cls, inputs):\n"
        '        note = "generate_definitions"\n'
        "        return helper(inputs)\n"
        "\n"
        "def helper(items):\n"
        "    return CustomGenerator.generate_definitions(items)\n"
    )
    lang, syms = extract_symbols("pkg/custom.py", source)
    assert lang == "python"
    assert [(s["qualified_name"], s["kind"], s["start_line"], s["end_line"]) for s in syms] == [
        ("CustomGenerator", "class", 4, 8),
        ("CustomGenerator.generate_definitions", "method", 5, 8),
        ("helper", "function", 10, 11),
    ]

    refs = find_references_in_file("pkg/custom.py", source, "generate_definitions")
    assert [(r["line"], r["role"], r["enclosing_symbol"]) for r in refs] == [
        (6, "definition", "CustomGenerator.generate_definitions"),
        (11, "call", "helper"),
    ]

    base_refs = find_references_in_file("pkg/custom.py", source, "BaseGenerator")
    assert [(r["line"], r["role"], r["enclosing_symbol"]) for r in base_refs] == [
        (2, "import", None),
        (4, "inheritance", "CustomGenerator"),
    ]


def test_typescript_and_go_ast_symbols_and_references():
    ts_code = (
        "// AuthService comment\n"
        "import { BaseAuth } from './base';\n"
        "export interface Token { raw: string }\n"
        "export class AuthService extends BaseAuth {\n"
        "  verify(tok: Token) { return this.check(tok); }\n"
        "}\n"
        "const run = () => new AuthService().verify({ raw: 'AuthService' });\n"
    )
    lang, syms = extract_symbols("src/auth.ts", ts_code)
    assert lang == "typescript"
    names = {s["qualified_name"]: s["kind"] for s in syms}
    assert names["Token"] == "interface"
    assert names["AuthService"] == "class"
    assert names["AuthService.verify"] == "method"
    assert names["run"] == "function"

    ts_refs = find_references_in_file("src/auth.ts", ts_code, "AuthService")
    assert [(r["line"], r["role"]) for r in ts_refs] == [(4, "definition"), (7, "call")]
    base_refs = find_references_in_file("src/auth.ts", ts_code, "BaseAuth")
    assert [(r["line"], r["role"]) for r in base_refs] == [(2, "import"), (4, "inheritance")]

    go_code = (
        "package worker\n"
        "type Runner struct{}\n"
        "func (r *Runner) Execute() error { return dispatch() }\n"
        "func dispatch() error { return nil }\n"
    )
    lang_go, go_syms = extract_symbols("worker.go", go_code)
    assert lang_go == "go"
    assert [(s["qualified_name"], s["kind"]) for s in go_syms] == [
        ("Runner", "class"),
        ("Runner.Execute", "method"),
        ("dispatch", "function"),
    ]
    go_refs = find_references_in_file("worker.go", go_code, "dispatch")
    assert [(r["line"], r["role"], r["enclosing_symbol"]) for r in go_refs] == [
        (3, "call", "Runner.Execute"),
        (4, "definition", None),
    ]


def test_unsupported_language_returns_none():
    assert detect_language("README.md") is None
    assert extract_symbols("README.md", "# title\n") == (None, [])
    assert find_references_in_file("README.md", "title\n", "title") == []


def test_tool_gateway_hides_ast_tools_in_precollected_only_mode_and_validates_symbol():
    normal_names = {item["function"]["name"] for item in definitions(precollected_code_only=False)}
    restricted_names = {
        item["function"]["name"] for item in definitions(precollected_code_only=True)
    }
    assert {"list_code_symbols", "find_code_references"} <= normal_names
    assert not ({"list_code_symbols", "find_code_references"} & restricted_names)
    assert CONTRACT_VERSION == "code-evidence-v2"
    assert MAPPING["list_code_symbols"] == "repo_symbols"
    assert MAPPING["find_code_references"] == "repo_references"

    gateway = ToolGateway("repo-1", [], {}, code_access=lambda name, args: {"ok": True})
    bad = gateway.execute(
        "find_code_references",
        json.dumps({"repo_id": "repo-1", "commit": "a" * 40, "symbol": "not valid!"}),
    )
    assert bad["ok"] is False and bad["error"]["code"] == "invalid_tool_arguments"

    with pytest.raises(DomainError) as error:
        validate_result("repo_symbols", {"ok": True, "data": {"bad": 1}, "error": None}, False)
    assert error.value.code == "mcp_result_invalid"
