# 文件用途：基于 tree-sitter 的只读多语言 AST 符号大纲与语义引用提取引擎。
import re
from functools import lru_cache
from pathlib import Path

import tree_sitter_go
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_typescript
from tree_sitter import Language, Parser

from devflow.core.security import redact

EXTENSION_LANGUAGE = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
}

ROLE_PRIORITY = {
    "definition": 0,
    "inheritance": 1,
    "call": 2,
    "reference": 3,
    "import": 4,
}

SYMBOL_IDENTIFIER_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")


def detect_language(path: str) -> str | None:
    return EXTENSION_LANGUAGE.get(Path(path).suffix.lower())


@lru_cache(maxsize=8)
def _language(name: str) -> Language:
    if name == "python":
        return Language(tree_sitter_python.language())
    if name == "javascript":
        return Language(tree_sitter_javascript.language())
    if name == "typescript":
        return Language(tree_sitter_typescript.language_typescript())
    if name == "tsx":
        return Language(tree_sitter_typescript.language_tsx())
    if name == "go":
        return Language(tree_sitter_go.language())
    raise ValueError(f"unsupported language: {name}")


def _parser(name: str) -> Parser:
    return Parser(_language(name))


def _node_text(raw: bytes, node) -> str:
    return raw[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _single_line(text: str, limit: int = 200) -> str:
    compact = " ".join(text.strip().split())
    return redact(compact)[:limit]


def _signature_from_lines(lines: list[str], start_line: int, end_line: int) -> str:
    header = lines[start_line - 1] if 1 <= start_line <= len(lines) else ""
    return _single_line(header, 200)


def _python_signature(raw: bytes, node, lines: list[str]) -> str:
    body = node.child_by_field_name("body")
    if body is not None and body.start_byte > node.start_byte:
        prefix = raw[node.start_byte : body.start_byte].decode("utf-8", errors="replace").rstrip()
        if prefix.endswith(":"):
            return _single_line(prefix, 200)
        return _single_line(prefix, 200)
    return _signature_from_lines(lines, node.start_point[0] + 1, node.end_point[0] + 1)


def _js_ts_signature(raw: bytes, node, lines: list[str]) -> str:
    body = node.child_by_field_name("body")
    if body is not None and body.start_byte > node.start_byte:
        prefix = raw[node.start_byte : body.start_byte].decode("utf-8", errors="replace").rstrip()
        return _single_line(prefix, 200)
    return _signature_from_lines(lines, node.start_point[0] + 1, node.end_point[0] + 1)


def _go_signature(raw: bytes, node, lines: list[str]) -> str:
    body = node.child_by_field_name("body")
    if body is not None and body.start_byte > node.start_byte:
        prefix = raw[node.start_byte : body.start_byte].decode("utf-8", errors="replace").rstrip()
        return _single_line(prefix, 200)
    return _signature_from_lines(lines, node.start_point[0] + 1, node.end_point[0] + 1)


def _go_receiver_type(raw: bytes, method_node) -> str | None:
    receiver = method_node.child_by_field_name("receiver")
    if receiver is None:
        return None
    stack = [receiver]
    while stack:
        current = stack.pop()
        if current.type in {"type_identifier", "generic_type"}:
            if current.type == "generic_type":
                base = current.child_by_field_name("type")
                if base is not None:
                    return _node_text(raw, base)
            return _node_text(raw, current)
        stack.extend(reversed(current.children))
    return None


def _extract_python_symbols(raw: bytes, root, lines: list[str]) -> list[dict]:
    items: list[dict] = []

    def walk(node, parents: tuple[str, ...], outer_start: int | None = None):
        if node.type == "decorated_definition":
            definition = node.child_by_field_name("definition")
            if definition is not None:
                walk(definition, parents, outer_start=node.start_point[0] + 1)
            return
        if node.type in {"class_definition", "function_definition"}:
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = _node_text(raw, name_node)
                start_line = outer_start or (node.start_point[0] + 1)
                end_line = node.end_point[0] + 1
                parent = ".".join(parents) if parents else None
                kind = (
                    "class"
                    if node.type == "class_definition"
                    else "method"
                    if parents
                    else "function"
                )
                qualified = f"{parent}.{name}" if parent else name
                items.append(
                    {
                        "name": name,
                        "qualified_name": qualified,
                        "kind": kind,
                        "parent": parent,
                        "start_line": start_line,
                        "end_line": end_line,
                        "signature": _python_signature(raw, node, lines),
                    }
                )
                body = node.child_by_field_name("body")
                if body is not None:
                    next_parents = (*parents, name)
                    for child in body.children:
                        walk(child, next_parents)
                return
        for child in node.children:
            walk(child, parents)

    walk(root, ())
    return items


def _extract_js_ts_symbols(raw: bytes, root, lines: list[str]) -> list[dict]:
    items: list[dict] = []

    def add(name: str, kind: str, parents: tuple[str, ...], node):
        parent = ".".join(parents) if parents else None
        qualified = f"{parent}.{name}" if parent else name
        items.append(
            {
                "name": name,
                "qualified_name": qualified,
                "kind": kind,
                "parent": parent,
                "start_line": node.start_point[0] + 1,
                "end_line": node.end_point[0] + 1,
                "signature": _js_ts_signature(raw, node, lines),
            }
        )

    def walk(node, parents: tuple[str, ...]):
        ntype = node.type
        if ntype in {"class_declaration", "abstract_class_declaration"}:
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = _node_text(raw, name_node)
                add(name, "class", parents, node)
                body = node.child_by_field_name("body")
                if body is not None:
                    for child in body.children:
                        walk(child, (*parents, name))
                return
        elif ntype == "interface_declaration":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                add(_node_text(raw, name_node), "interface", parents, node)
                return
        elif ntype == "type_alias_declaration":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                add(_node_text(raw, name_node), "type", parents, node)
                return
        elif ntype == "enum_declaration":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                add(_node_text(raw, name_node), "enum", parents, node)
                return
        elif ntype in {"function_declaration", "generator_function_declaration"}:
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = _node_text(raw, name_node)
                add(name, "method" if parents else "function", parents, node)
                return
        elif ntype == "method_definition":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = _node_text(raw, name_node)
                add(name, "method", parents, node)
                return
        elif ntype == "variable_declarator" and not parents:
            name_node = node.child_by_field_name("name")
            value_node = node.child_by_field_name("value")
            if (
                name_node is not None
                and name_node.type == "identifier"
                and value_node is not None
                and value_node.type in {"arrow_function", "function_expression", "function"}
            ):
                add(_node_text(raw, name_node), "function", parents, node)
                return
        for child in node.children:
            walk(child, parents)

    walk(root, ())
    return items


def _extract_go_symbols(raw: bytes, root, lines: list[str]) -> list[dict]:
    items: list[dict] = []

    def walk(node):
        ntype = node.type
        if ntype == "function_declaration":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = _node_text(raw, name_node)
                items.append(
                    {
                        "name": name,
                        "qualified_name": name,
                        "kind": "function",
                        "parent": None,
                        "start_line": node.start_point[0] + 1,
                        "end_line": node.end_point[0] + 1,
                        "signature": _go_signature(raw, node, lines),
                    }
                )
            return
        if ntype == "method_declaration":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = _node_text(raw, name_node)
                parent = _go_receiver_type(raw, node)
                items.append(
                    {
                        "name": name,
                        "qualified_name": f"{parent}.{name}" if parent else name,
                        "kind": "method",
                        "parent": parent,
                        "start_line": node.start_point[0] + 1,
                        "end_line": node.end_point[0] + 1,
                        "signature": _go_signature(raw, node, lines),
                    }
                )
            return
        if ntype == "type_spec":
            name_node = node.child_by_field_name("name")
            type_node = node.child_by_field_name("type")
            if name_node is not None:
                name = _node_text(raw, name_node)
                kind = (
                    "interface"
                    if type_node is not None and type_node.type == "interface_type"
                    else "class"
                    if type_node is not None and type_node.type == "struct_type"
                    else "type"
                )
                items.append(
                    {
                        "name": name,
                        "qualified_name": name,
                        "kind": kind,
                        "parent": None,
                        "start_line": node.start_point[0] + 1,
                        "end_line": node.end_point[0] + 1,
                        "signature": _signature_from_lines(
                            lines, node.start_point[0] + 1, node.end_point[0] + 1
                        ),
                    }
                )
            return
        for child in node.children:
            walk(child)

    walk(root)
    return items


def extract_symbols(path: str, content: str) -> tuple[str | None, list[dict]]:
    lang = detect_language(path)
    if lang is None:
        return None, []
    raw = content.encode("utf-8", errors="replace")
    tree = _parser(lang).parse(raw)
    lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lang == "python":
        items = _extract_python_symbols(raw, tree.root_node, lines)
    elif lang in {"javascript", "typescript", "tsx"}:
        items = _extract_js_ts_symbols(raw, tree.root_node, lines)
    else:
        items = _extract_go_symbols(raw, tree.root_node, lines)
    items.sort(key=lambda item: (item["start_line"], item["end_line"], item["qualified_name"]))
    return lang, items


def _enclosing_name(raw: bytes, node, lang: str) -> str | None:
    parts: list[str] = []
    current = node.parent
    while current is not None:
        ntype = current.type
        if lang == "python" and ntype in {"class_definition", "function_definition"}:
            name_node = current.child_by_field_name("name")
            if name_node is not None:
                parts.append(_node_text(raw, name_node))
        elif lang in {"javascript", "typescript", "tsx"} and ntype in {
            "class_declaration",
            "abstract_class_declaration",
            "function_declaration",
            "generator_function_declaration",
            "method_definition",
        }:
            name_node = current.child_by_field_name("name")
            if name_node is not None:
                parts.append(_node_text(raw, name_node))
        elif lang == "go" and ntype in {"function_declaration", "method_declaration"}:
            name_node = current.child_by_field_name("name")
            if name_node is not None:
                name = _node_text(raw, name_node)
                if ntype == "method_declaration":
                    receiver = _go_receiver_type(raw, current)
                    if receiver:
                        name = f"{receiver}.{name}"
                parts.append(name)
        current = current.parent
    return ".".join(reversed(parts)) if parts else None


def _classify_python_role(node) -> str:
    parent = node.parent
    if parent is None:
        return "reference"
    ptype = parent.type
    if ptype in {"class_definition", "function_definition"}:
        if parent.child_by_field_name("name") == node:
            return "definition"
    if ptype in {"import_statement", "import_from_statement", "aliased_import", "dotted_name"}:
        ancestor = parent
        while ancestor is not None:
            if ancestor.type in {"import_statement", "import_from_statement"}:
                return "import"
            if ancestor.type in {"class_definition", "function_definition", "module"}:
                break
            ancestor = ancestor.parent
    if ptype == "argument_list" and parent.parent is not None:
        if parent.parent.type == "class_definition":
            return "inheritance"
    if ptype == "call" and parent.child_by_field_name("function") == node:
        return "call"
    if ptype == "attribute" and parent.child_by_field_name("attribute") == node:
        grand = parent.parent
        if grand is not None:
            if grand.type == "call" and grand.child_by_field_name("function") == parent:
                return "call"
            if (
                grand.type == "argument_list"
                and grand.parent is not None
                and grand.parent.type == "class_definition"
            ):
                return "inheritance"
    return "reference"


def _classify_js_ts_role(node) -> str:
    parent = node.parent
    if parent is None:
        return "reference"
    ptype = parent.type
    if ptype in {
        "class_declaration",
        "abstract_class_declaration",
        "interface_declaration",
        "type_alias_declaration",
        "enum_declaration",
        "function_declaration",
        "generator_function_declaration",
        "method_definition",
    }:
        if parent.child_by_field_name("name") == node:
            return "definition"
    if ptype in {"class_heritage", "extends_clause", "implements_clause"}:
        return "inheritance"
    ancestor = parent
    while ancestor is not None:
        if ancestor.type in {"import_statement", "import_specifier", "namespace_import"}:
            return "import"
        if ancestor.type in {"class_heritage", "extends_clause", "implements_clause"}:
            return "inheritance"
        if ancestor.type in {
            "program",
            "statement_block",
            "class_body",
            "function_declaration",
            "call_expression",
        }:
            break
        ancestor = ancestor.parent
    if ptype in {"call_expression", "new_expression"}:
        fn = parent.child_by_field_name("function") or parent.child_by_field_name("constructor")
        if fn == node:
            return "call"
    if ptype == "member_expression" and parent.child_by_field_name("property") == node:
        grand = parent.parent
        if grand is not None and grand.type in {"call_expression", "new_expression"}:
            fn = grand.child_by_field_name("function") or grand.child_by_field_name("constructor")
            if fn == parent:
                return "call"
    return "reference"


def _classify_go_role(node) -> str:
    parent = node.parent
    if parent is None:
        return "reference"
    ptype = parent.type
    if ptype in {"function_declaration", "method_declaration", "type_spec"}:
        if parent.child_by_field_name("name") == node:
            return "definition"
    if ptype == "call_expression" and parent.child_by_field_name("function") == node:
        return "call"
    if ptype == "selector_expression" and parent.child_by_field_name("field") == node:
        grand = parent.parent
        if grand is not None and grand.type == "call_expression":
            if grand.child_by_field_name("function") == parent:
                return "call"
    return "reference"


IDENTIFIER_NODES = {
    "python": {"identifier"},
    "javascript": {"identifier", "property_identifier", "type_identifier"},
    "typescript": {"identifier", "property_identifier", "type_identifier"},
    "tsx": {"identifier", "property_identifier", "type_identifier"},
    "go": {"identifier", "field_identifier", "type_identifier"},
}


def find_references_in_file(path: str, content: str, symbol: str) -> list[dict]:
    lang = detect_language(path)
    if lang is None:
        return []
    raw = content.encode("utf-8", errors="replace")
    needle = symbol.encode("utf-8")
    if needle not in raw:
        return []
    tree = _parser(lang).parse(raw)
    lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    allowed = IDENTIFIER_NODES[lang]
    hits: list[dict] = []
    seen_lines: set[tuple[int, str]] = set()
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in allowed and raw[node.start_byte : node.end_byte] == needle:
            line_no = node.start_point[0] + 1
            if lang == "python":
                role = _classify_python_role(node)
            elif lang in {"javascript", "typescript", "tsx"}:
                role = _classify_js_ts_role(node)
            else:
                role = _classify_go_role(node)
            dedupe_key = (line_no, role)
            if dedupe_key not in seen_lines:
                seen_lines.add(dedupe_key)
                enclosing = _enclosing_name(raw, node, lang)
                if role == "definition" and enclosing == symbol:
                    enclosing = None
                preview = _single_line(
                    lines[line_no - 1] if 1 <= line_no <= len(lines) else "", 200
                )
                hits.append(
                    {
                        "path": path,
                        "language": lang,
                        "line": line_no,
                        "role": role,
                        "enclosing_symbol": enclosing,
                        "preview": preview,
                    }
                )
        else:
            stack.extend(reversed(node.children))
    return hits
