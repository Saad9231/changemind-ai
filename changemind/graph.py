"""Dependency graph construction and structural impact traversal."""
from __future__ import annotations

import heapq
from collections import defaultdict

from .models import Edge, FileNode

EDGE_WEIGHTS = {
    "test_targets": 1.00,
    "layout_binding": 1.00,
    "intent_target": 0.95,
    "extends": 0.95,
    "uses_type": 0.90,
    "imports": 0.85,
    "manifest_declares": 0.80,
    "custom_view": 0.85,
    "xml_include": 0.85,
    "resource_ref": 0.60,
}

HOP_DECAY = 0.65  # each extra hop multiplies the structural score


class DependencyGraph:
    def __init__(self, nodes: dict[str, FileNode]):
        self.nodes = nodes
        self.edges: list[Edge] = []
        self._build()
        # Undirected adjacency for impact traversal: path -> {neighbour: (weight, type)}
        self.adjacency: dict[str, dict[str, tuple[float, str]]] = defaultdict(dict)
        for edge in self.edges:
            for a, b in ((edge.source, edge.target), (edge.target, edge.source)):
                current = self.adjacency[a].get(b)
                if current is None or edge.weight > current[0]:
                    self.adjacency[a][b] = (edge.weight, edge.type)

    def _add(self, source: str, target: str, edge_type: str) -> None:
        if source != target and target in self.nodes:
            self.edges.append(Edge(source, target, edge_type,
                                   EDGE_WEIGHTS.get(edge_type, 0.5)))

    def _build(self) -> None:
        by_class: dict[str, str] = {}
        by_layout: dict[str, str] = {}
        by_resource_name: dict[str, str] = {}
        for path, node in self.nodes.items():
            for cls in node.class_names:
                by_class.setdefault(cls, path)
            if node.kind == "layout":
                by_layout[node.name.removesuffix(".xml")] = path
            for res in node.resource_names:
                by_resource_name.setdefault(res, path)

        for path, node in self.nodes.items():
            imported_classes = {imp.split(".")[-1] for imp in node.imports}
            for cls in imported_classes:
                if cls in by_class:
                    self._add(path, by_class[cls], "imports")
            for cls in node.extends + node.implements:
                if cls in by_class:
                    self._add(path, by_class[cls], "extends")
            for cls in node.referenced_types:
                if cls in by_class and cls not in imported_classes:
                    self._add(path, by_class[cls], "uses_type")
            for layout in node.layout_refs:
                if layout in by_layout:
                    self._add(path, by_layout[layout], "layout_binding")
            for target in node.intent_targets:
                if target in by_class:
                    self._add(path, by_class[target], "intent_target")
            for activity in node.manifest_activities:
                if activity in by_class:
                    self._add(path, by_class[activity], "manifest_declares")
            for view in node.custom_views:
                if view in by_class:
                    self._add(path, by_class[view], "custom_view")
            for layout in node.include_refs:
                if layout in by_layout:
                    self._add(path, by_layout[layout], "xml_include")
            for ref in node.resource_refs:
                res_name = ref.split("/", 1)[-1]
                if res_name in by_resource_name:
                    self._add(path, by_resource_name[res_name], "resource_ref")
            if node.kind == "test":
                stem = node.name.removesuffix(".java").removesuffix(".kt")
                for suffix in ("Test", "Tests"):
                    target_cls = stem.removesuffix(suffix)
                    if target_cls in by_class:
                        self._add(path, by_class[target_cls], "test_targets")

        # Deduplicate identical edges.
        seen: set[tuple[str, str, str]] = set()
        unique: list[Edge] = []
        for edge in self.edges:
            key = (edge.source, edge.target, edge.type)
            if key not in seen:
                seen.add(key)
                unique.append(edge)
        self.edges = unique

    def structural_impact(self, changed: list[str]) -> dict[str, dict]:
        """Best-path structural score from any changed file to every file.

        Returns {path: {"score": float, "distance": int, "path": [names],
        "via": edge_type}} using a max-product Dijkstra variant.
        """
        best: dict[str, tuple[float, int, list[str], str]] = {}
        heap: list[tuple[float, str]] = []
        for start in changed:
            if start in self.nodes:
                best[start] = (1.0, 0, [start], "changed")
                heapq.heappush(heap, (-1.0, start))
        while heap:
            neg_score, current = heapq.heappop(heap)
            score, distance, path, _ = best[current]
            if -neg_score < score - 1e-9:
                continue
            for neighbour, (weight, edge_type) in self.adjacency.get(current, {}).items():
                candidate = score * weight * (1.0 if distance == 0 else HOP_DECAY)
                if neighbour not in best or candidate > best[neighbour][0] + 1e-9:
                    best[neighbour] = (candidate, distance + 1,
                                       path + [neighbour], edge_type)
                    heapq.heappush(heap, (-candidate, neighbour))
        return {
            path: {"score": round(score, 4), "distance": distance,
                   "path": path_list, "via": via}
            for path, (score, distance, path_list, via) in best.items()
        }
