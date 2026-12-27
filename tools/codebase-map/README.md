# RECKON knowledge graph

Run the following commands in PowerShell from the repo root. The builder needs Git and Python 3.10+ with the standard library.

```powershell
python tools/codebase-map/build.py
Start-Process .\tools\codebase-map\index.html
```

Rebuild after editing the source. Each build replaces the local explorer outputs and the tracked knowledge graph export.

- `index.html` runs offline and embeds readable repository source. Share it only with readers who have access to that source.
- `KNOWLEDGE_GRAPH.json` contains the tracked graph export with node metadata, docstrings, groups and directed relationships with file line numbers.
- `graph.json` is the local working copy used by the browser.
- `GRAPH_REPORT.md` lists community hubs and links between communities.

## Explore

Choose **Find path** to trace the dashboard’s `sendQuery` through FastAPI to `hybrid_search`. Choose `chat_dual` and `cost_ledger` to see where a dual request writes its costs. The default search follows calls, dispatches, HTTP requests, reads and writes. All directed links also include schema creation, definitions, imports and references. Either direction lets you cross incoming links.

Press `/` to search names, paths, routes, documentation and source. Select a node to see its relationships, open its source or isolate its neighbors. Scroll to zoom, drag empty space to pan, or drag a node to reposition it. A community name isolates that group. Its checkbox changes its visibility. **Show all** restores the complete graph.

## How to read the graph

Circle size reflects the number of distinct neighbors in the full graph. Colors indicate communities computed by greedy modularity, giving calls and HTTP connections more weight than file imports. Labels use prominent symbols and files. The sidebar groups isolated files together for convenience.

Python syntax, explicit SQLite statements, relative Markdown links and repository paths supply relationships. The builder marks attribute resolution, default policy paths, JavaScript calls and matches between dashboard URLs and FastAPI routes as inferred. These links appear dashed when highlighted. Static paths show possible connections. Runtime branches, dynamic imports, anonymous callbacks and computed queries can change what actually executes.

The builder reads tracked Python files under `backend/`, the dashboard at `static/index.html`, and the policy data at `data/policies.md`. Supporting files stay outside the graph and its exports. The design takes inspiration from [Graphify](https://github.com/Graphify-Labs/graphify).
