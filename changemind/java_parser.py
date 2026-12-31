"""AST-lite Java parser: regex based, robust to imperfect/incomplete code.

This is deliberately not a full Java compiler front-end. It extracts the
signals change-impact analysis needs: package, imports, declared types,
inheritance, referenced types, methods, Android resource references,
Intent targets and Retrofit-style annotations.
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath

from .models import FileNode

_PACKAGE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.M)
_IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([\w.*]+)\s*;", re.M)
_TYPE_DECL = re.compile(
    r"\b(?:class|interface|enum|record)\s+(\w+)"
    r"(?:\s+extends\s+([\w.]+(?:<[^>]*>)?))?"
    r"(?:\s+implements\s+([\w.,\s<>]+?))?(?=\s*\{)")
_METHOD = re.compile(
    r"^\s*(?:public|private|protected)\s+(?:static\s+|final\s+|synchronized\s+)*"
    r"[\w<>\[\].,?]+\s+(\w+)\s*\(", re.M)
_ANNOTATION = re.compile(r"@(\w+)(?:\s*\(([^)]*)\))?")
_RESOURCE = re.compile(r"\bR\.(\w+)\.(\w+)")
_INTENT = re.compile(r"\b(\w+)\.class\b")
_CAPITAL = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\b")

JAVA_BUILTINS = {
    "String", "Integer", "Long", "Double", "Float", "Boolean", "Object",
    "List", "ArrayList", "Map", "HashMap", "Set", "HashSet", "Override",
    "Deprecated", "SuppressWarnings", "Exception", "RuntimeException",
    "Override", "Void", "Character", "Byte", "Short", "Class", "Enum",
    "StringBuilder", "Math", "System", "Thread", "Runnable", "Comparable",
}


def classify_java(name: str, path: str, extends: list[str]) -> str:
    lower_path = path.lower()
    stem = name[:-5] if name.endswith(".java") else name
    if "test" in lower_path.split("/") or stem.endswith(("Test", "Tests")):
        return "test"
    ext = " ".join(extends)
    if stem.endswith("Activity") or "Activity" in ext:
        return "activity"
    if stem.endswith("Fragment") or "Fragment" in ext:
        return "fragment"
    if stem.endswith("ViewModel") or "ViewModel" in ext:
        return "viewmodel"
    if stem.endswith("Repository"):
        return "repository"
    if stem.endswith(("ApiService", "APIService", "Api", "Client")) or "Retrofit" in ext:
        return "api"
    if stem.endswith(("Database", "Dao", "DAO")) or "RoomDatabase" in ext:
        return "database"
    if stem.endswith("Adapter") or "Adapter" in ext:
        return "adapter"
    if stem.endswith(("Service", "Manager", "Helper", "Provider")):
        return "service"
    if "/model/" in lower_path or "/models/" in lower_path or "/entity/" in lower_path:
        return "model"
    return "other"


def _simple(type_name: str) -> str:
    return type_name.split("<")[0].strip().split(".")[-1]


def parse_java(rel_path: str, content: str) -> FileNode:
    name = PurePosixPath(rel_path).name
    node = FileNode(path=rel_path, name=name, content=content, language="java")

    match = _PACKAGE.search(content)
    node.package = match.group(1) if match else ""
    node.imports = _IMPORT.findall(content)

    for decl in _TYPE_DECL.finditer(content):
        node.class_names.append(decl.group(1))
        if decl.group(2):
            node.extends.append(_simple(decl.group(2)))
        if decl.group(3):
            node.implements.extend(
                _simple(t) for t in decl.group(3).split(",") if t.strip())

    node.methods = sorted(set(_METHOD.findall(content)))
    node.annotations = sorted({a for a, _ in _ANNOTATION.findall(content)})

    for res_type, res_name in _RESOURCE.findall(content):
        ref = f"{res_type}/{res_name}"
        node.resource_refs.append(ref)
        if res_type == "layout":
            node.layout_refs.append(res_name)
    node.resource_refs = sorted(set(node.resource_refs))
    node.layout_refs = sorted(set(node.layout_refs))

    # Intent targets: `new Intent(this, MainActivity.class)` and similar.
    if "Intent" in content:
        node.intent_targets = sorted({
            t for t in _INTENT.findall(content)
            if t not in node.class_names and t.endswith(("Activity", "Service"))})

    referenced = {t for t in _CAPITAL.findall(content)}
    referenced -= JAVA_BUILTINS
    referenced -= set(node.class_names)
    node.referenced_types = sorted(referenced)
    node.kind = classify_java(name, rel_path, node.extends)
    return node
