"""AST-lite Kotlin parser for Android .kt files.

Extracts the same signals as the Java parser: package, imports, declared
types (class/object/interface/enum class/data class/sealed class), supertypes,
function names, referenced types, R.* references, Intent targets and
@Composable markers. Deliberately not a full Kotlin compiler front-end.
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath

from .java_parser import JAVA_BUILTINS, classify_java
from .models import FileNode

_PACKAGE = re.compile(r"^\s*package\s+([\w.]+)", re.M)
_IMPORT = re.compile(r"^\s*import\s+([\w.*]+)(?:\s+as\s+\w+)?", re.M)
_TYPE_DECL = re.compile(
    r"\b(?:data\s+class|sealed\s+class|enum\s+class|value\s+class|"
    r"abstract\s+class|open\s+class|class|interface|object)\s+(\w+)"
    r"(?:\s*\([^)]*\))?\s*(?::\s*([^\{]+))?")
_FUN = re.compile(r"\bfun\s+(?:<[^>]+>\s*)?(?:[\w.]+\.)?(\w+)\s*\(")
_ANNOTATION = re.compile(r"@(\w+)")
_RESOURCE = re.compile(r"\bR\.(\w+)\.(\w+)")
_INTENT = re.compile(r"\b(\w+)::class\b")
_CAPITAL = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\b")

KOTLIN_BUILTINS = JAVA_BUILTINS | {
    "Unit", "Any", "Nothing", "Int", "Long", "Double", "Float", "Boolean",
    "Char", "Byte", "Short", "List", "MutableList", "Map", "MutableMap",
    "Set", "MutableSet", "Pair", "Triple", "Array", "Result", "Flow",
    "StateFlow", "MutableStateFlow", "LiveData", "ViewModel", "Composable",
    "Modifier", "Context", "Intent", "Bundle", "View", "Activity",
    "Fragment", "String", "Override", "Deprecated", "Suppress",
}


def _simple(type_name: str) -> str:
    return type_name.split("<")[0].strip().split(".")[-1].strip("() ")


def parse_kotlin(rel_path: str, content: str) -> FileNode:
    name = PurePosixPath(rel_path).name
    node = FileNode(path=rel_path, name=name, content=content, language="kotlin")

    match = _PACKAGE.search(content)
    node.package = match.group(1) if match else ""
    node.imports = _IMPORT.findall(content)

    for decl in _TYPE_DECL.finditer(content):
        type_name = decl.group(1)
        if type_name not in node.class_names:
            node.class_names.append(type_name)
        supers = decl.group(2) or ""
        for super_type in supers.split(","):
            super_type = super_type.strip()
            if super_type:
                simple = _simple(super_type)
                if simple and simple not in node.extends:
                    node.extends.append(simple)

    node.methods = sorted(set(_FUN.findall(content)))
    node.annotations = sorted(set(_ANNOTATION.findall(content)))
    node.is_compose = ("Composable" in node.annotations
                       or any("androidx.compose" in imp for imp in node.imports))

    for res_type, res_name in _RESOURCE.findall(content):
        node.resource_refs.append(f"{res_type}/{res_name}")
        if res_type == "layout":
            node.layout_refs.append(res_name)
    node.resource_refs = sorted(set(node.resource_refs))
    node.layout_refs = sorted(set(node.layout_refs))

    if "Intent" in content:
        node.intent_targets = sorted({
            t for t in _INTENT.findall(content)
            if t not in node.class_names and t.endswith(("Activity", "Service"))})

    referenced = {t for t in _CAPITAL.findall(content)}
    referenced -= KOTLIN_BUILTINS
    referenced -= set(node.class_names)
    node.referenced_types = sorted(referenced)

    stem = name[:-3] if name.endswith(".kt") else name
    kind = classify_java(stem + ".java", rel_path, node.extends)
    if kind == "other" and node.is_compose:
        kind = "compose"
    node.kind = kind
    return node
