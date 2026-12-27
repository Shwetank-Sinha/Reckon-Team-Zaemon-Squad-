"""Small, deterministic community analysis for the local RECKON graph."""

from collections import Counter, defaultdict
from pathlib import Path


def partition(nodes, edges):
    """Greedily merge communities while weighted modularity increases."""
    members = {key: [key] for key in nodes}
    neighbors = {key: Counter() for key in nodes}
    weights = {"calls": 3, "requests": 4, "dispatches": 4, "imports": 0.6, "defines": 1.5}
    for edge in edges:
        a, b = edge["source"], edge["target"]
        weight = weights.get(edge["kind"], 1)
        neighbors[a][b] += weight
        neighbors[b][a] += weight
    strength = {key: sum(links.values()) for key, links in neighbors.items()}
    total = sum(strength.values()) or 1
    for key, links in neighbors.items():
        nodes[key]["degree"] = len(links)
    while True:
        gain, a, b = max(
            ((weight - strength[a] * strength[b] / total, a, b)
             for a, links in neighbors.items() for b, weight in links.items() if a < b),
            default=(0, "", ""),
        )
        if gain <= 0:
            break
        members[a].extend(members.pop(b))
        strength[a] += strength.pop(b)
        del neighbors[a][b]
        for other, weight in neighbors.pop(b).items():
            if other != a:
                del neighbors[other][b]
                neighbors[other][a] += weight
                neighbors[a][other] += weight

    groups = []
    singles = []
    for keys in members.values():
        if len(keys) == 1:
            singles.extend(keys)
        else:
            groups.append(keys)
    groups.sort(key=lambda keys: -len(keys))
    if singles:
        groups.append(singles)
    labels = []
    for index, keys in enumerate(groups):
        for key in keys:
            nodes[key]["group"] = index
        hubs = sorted(keys, key=lambda key: -nodes[key]["degree"])
        name = "Unlinked files" if keys is singles else group_name(nodes, hubs)
        if name in labels:
            name = nodes[hubs[0]]["name"]
        labels.append(name)
    return labels


def group_name(nodes, hubs):
    """Use the dominant source or a recognizable RECKON hub as the legend label."""
    path = Counter(nodes[key]["path"] for key in hubs).most_common(1)[0][0]
    names = {nodes[key]["name"] for key in hubs}
    if path.startswith("tools/codebase-map/"):
        return "Map · " + Path(path).stem
    if path == "backend/engine.py":
        for symbol, label in [
            ("answer_query", "Query engine"), ("_parse_itinerary", "Travel itineraries"),
            ("_try_python_calculator", "Policy calculator"), ("_generate_with_retry_and_fallback", "Model routing"),
            ("_lookup_semantic_cache", "Semantic cache"), ("_save_session_state", "Session state"),
        ]:
            if symbol in names:
                return label
    if path.endswith(".md"):
        return "Documentation"
    return {
        "static/index.html": "Chat dashboard", "backend/main.py": "API routes",
        "backend/ingest.py": "Policy ingestion", "backend/retrieval.py": "Hybrid retrieval",
        "backend/policy.py": "Policy rules", "tests/test_eval_suite.py": "Evaluation cases",
        "tests/test_itinerary.py": "Itinerary tests", "tests/eval_models.py": "Offline provider",
        "tests/eval_runner.py": "Evaluation runner", "temp/audit_replay.py": "Audit replay",
    }.get(path, Path(path).stem.replace("_", " ").capitalize())


def report(graph):
    nodes = {node["id"]: node for node in graph["nodes"]}
    by_group = defaultdict(list)
    for node in sorted(nodes.values(), key=lambda node: -node["degree"]):
        by_group[node["group"]].append(node)
    lines = [
        "# RECKON knowledge graph", "",
        f"{len(nodes)} nodes and {len(graph['edges'])} directed relationships. Open [the map](index.html) to inspect source lines.",
        "", "## Communities", "",
    ]
    for i, name in enumerate(graph["groups"]):
        group = by_group[i]
        leaders = ", ".join(f"`{node['name']}` ({node['degree']})" for node in group[:3])
        lines.append(f"- **{name}** · {len(group)} nodes · {leaders}")
    lines += ["", "Numbers in parentheses count distinct neighbors.", "", "## Connections across communities", ""]
    for edge in graph["edges"]:
        source, target = nodes[edge["source"]], nodes[edge["target"]]
        if source["group"] != target["group"] and edge["kind"] not in {"defines", "references"}:
            lines.append(f"- `{source['name']}` {edge['kind']} `{target['name']}` "
                         f"({edge['evidence']}, {source['path']}:{edge['lines'][0]})")
    return "\n".join(lines) + "\n"
