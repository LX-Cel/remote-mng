"""Map explicit runtime-package Python imports without loading application code."""
from __future__ import annotations

import argparse
import ast
from importlib.util import resolve_name
import json
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[1] / "src"
PACKAGE = "remote_mng"


def import_graph(source=SOURCE):
    modules = {}
    for path in sorted((source / PACKAGE).rglob("*.py")):
        name = ".".join(path.relative_to(source).with_suffix("").parts)
        modules[name.removesuffix(".__init__")] = path

    graph = {name: set() for name in modules}
    for name, path in modules.items():
        parent = name if path.name == "__init__.py" else name.rpartition(".")[0]
        tree = ast.parse(path.read_bytes(), filename=str(path))
        for statement in ast.walk(tree):
            if isinstance(statement, ast.Import):
                graph[name].update(alias.name for alias in statement.names if alias.name in modules)
            elif isinstance(statement, ast.ImportFrom):
                module = statement.module or ""
                prefix = resolve_name("." * statement.level + module, parent) if statement.level else module
                if prefix in modules:
                    graph[name].add(prefix)
                graph[name].update(f"{prefix}.{alias.name}" for alias in statement.names
                                   if f"{prefix}.{alias.name}" in modules)
        graph[name].discard(name)
    return graph


def cycles(graph):
    """Return strongly connected groups, including dependencies imported lazily."""
    def reachable(start):
        visited, pending = set(), list(graph[start])
        while pending:
            node = pending.pop()
            if node not in visited:
                visited.add(node)
                pending.extend(graph[node] - visited)
        return visited

    reach = {node: reachable(node) for node in graph}
    groups, accounted = [], set()
    for node in sorted(graph):
        if node in accounted or node not in reach[node]:
            continue
        group = {other for other in reach[node] if node in reach[other]}
        groups.append(tuple(sorted(group)))
        accounted.update(group)
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    formats = parser.add_mutually_exclusive_group()
    formats.add_argument("--dot", action="store_true", help="emit the complete directed graph in DOT format")
    formats.add_argument("--json", action="store_true", help="emit the complete sorted adjacency mapping")
    options = parser.parse_args()
    graph = import_graph()
    if options.json:
        print(json.dumps({name: sorted(deps) for name, deps in graph.items()}, indent=2))
    elif options.dot:
        print("digraph imports {")
        for name in graph:
            print(f"  {json.dumps(name)};")
            for dependency in sorted(graph[name]):
                print(f"  {json.dumps(name)} -> {json.dumps(dependency)};")
        print("}")
    else:
        print(f"{len(graph)} modules, {sum(map(len, graph.values()))} explicit import edges")
        for cycle in cycles(graph):
            print("Cycle:", ", ".join(cycle))


if __name__ == "__main__":
    main()
