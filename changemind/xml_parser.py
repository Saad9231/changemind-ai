"""Android XML parser: layouts, manifest, values/resources."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import PurePosixPath

from .models import FileNode

_ID = re.compile(r"@\+?id/(\w+)")
_REF = re.compile(r"@(layout|drawable|string|color|dimen|style|menu)/([\w.]+)")
_ANDROID_NS = "{http://schemas.android.com/apk/res/android}"


def classify_xml(name: str, path: str) -> str:
    lower = path.lower()
    if name == "AndroidManifest.xml":
        return "manifest"
    if "/layout" in lower:
        return "layout"
    if "/values" in lower or "/drawable" in lower or "/menu" in lower:
        return "resource"
    return "resource"


def parse_xml(rel_path: str, content: str) -> FileNode:
    name = PurePosixPath(rel_path).name
    node = FileNode(path=rel_path, name=name, content=content, language="xml")
    node.kind = classify_xml(name, rel_path)
    node.view_ids = sorted(set(_ID.findall(content)))

    for ref_type, ref_name in _REF.findall(content):
        node.resource_refs.append(f"{ref_type}/{ref_name}")
        if ref_type == "layout":
            node.include_refs.append(ref_name)
    node.resource_refs = sorted(set(node.resource_refs))
    node.include_refs = sorted(set(node.include_refs))

    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        # Imperfect XML: regex signals above still give us ids/refs.
        node.manifest_activities = sorted(set(re.findall(
            r'android:name="\.?([\w.]+)"', content))) if node.kind == "manifest" else []
        return node

    for element in root.iter():
        tag = element.tag.split("}")[-1]
        if "." in tag:  # custom view class, e.g. com.example.MyView
            node.custom_views.append(tag.split(".")[-1])
        el_name = element.attrib.get(f"{_ANDROID_NS}name") or element.attrib.get("name")
        if node.kind == "manifest" and tag in ("activity", "activity-alias", "service") and el_name:
            node.manifest_activities.append(el_name.split(".")[-1])
        if node.kind == "resource" and el_name and tag in (
                "string", "color", "dimen", "style", "item", "plurals", "string-array"):
            node.resource_names.append(el_name)

    node.custom_views = sorted(set(node.custom_views))
    node.manifest_activities = sorted(set(node.manifest_activities))
    node.resource_names = sorted(set(node.resource_names))
    return node
