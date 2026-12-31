"""Data models for ChangeMind AI (standard library only)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class FileNode:
    path: str                      # project-relative, forward slashes
    name: str
    kind: str = "other"
    package: str = ""
    class_names: list[str] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)
    extends: list[str] = field(default_factory=list)
    implements: list[str] = field(default_factory=list)
    referenced_types: list[str] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)
    annotations: list[str] = field(default_factory=list)
    layout_refs: list[str] = field(default_factory=list)
    resource_refs: list[str] = field(default_factory=list)
    intent_targets: list[str] = field(default_factory=list)
    view_ids: list[str] = field(default_factory=list)
    custom_views: list[str] = field(default_factory=list)
    manifest_activities: list[str] = field(default_factory=list)
    resource_names: list[str] = field(default_factory=list)
    include_refs: list[str] = field(default_factory=list)
    language: str = ""             # java | kotlin | xml
    is_compose: bool = False
    content: str = field(default="", repr=False)

    def public(self) -> dict:
        data = asdict(self)
        data.pop("content", None)
        return data


@dataclass
class Edge:
    source: str
    target: str
    type: str
    weight: float

    def public(self) -> dict:
        return asdict(self)


@dataclass
class AffectedFile:
    path: str
    name: str
    kind: str
    risk: float
    band: str
    structural: float
    semantic: float
    history: float
    distance: int | None
    reasons: list[str] = field(default_factory=list)

    def public(self) -> dict:
        return asdict(self)
