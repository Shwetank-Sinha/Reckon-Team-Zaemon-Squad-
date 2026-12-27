"""Generate RECKON's local source graph without importing application code."""

import ast
import json
import posixpath
import re
import subprocess
from pathlib import Path

from communities import partition, report

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TEXT_FILES = {".py", ".html", ".md", ".txt", ".example", ".css", ".js"}
APPLICATION_FILES = {"static/index.html", "data/policies.md"}


class Graph:
    def __init__(self):
        self.files = {}
        self.nodes = {}
        self.edges = {}
        self.routes = {}

    def node(self, key, name, kind, path, start=1, end=None, doc=""):
        self.nodes[key] = dict(id=key, name=name, kind=kind, path=path, start=start, end=end, doc=doc)

    def link(self, source, target, kind, line, inferred=False):
        if source == target or target not in self.nodes:
            return
        edge = self.edges.setdefault((source, target, kind), dict(
            source=source, target=target, kind=kind, lines=[],
            evidence="inferred" if inferred else "direct",
        ))
        if line not in edge["lines"]:
            edge["lines"].append(line)


class PythonIndex(ast.NodeVisitor):
    def __init__(self, path, graph):
        self.path = path
        self.graph = graph
        self.symbols = graph.nodes
        self.scope = []
        self.imports = {}
        self.calls = []
        self.tables = []

    def module_path(self, module):
        path = module.replace(".", "/") + ".py"
        if path in self.graph.files:
            return path
        return posixpath.join(posixpath.dirname(self.path), path)

    def visit_ImportFrom(self, node):
        module = node.module or ""
        for alias in node.names:
            if alias.name != "*":
                submodule = f"{module}.{alias.name}"
                if self.module_path(submodule) in self.graph.files:
                    self.imports[alias.asname or alias.name] = (submodule, None)
                    self.graph.link(self.path, self.module_path(submodule), "imports", node.lineno)
                else:
                    self.imports[alias.asname or alias.name] = (module, alias.name)
                    self.graph.link(self.path, self.module_path(module), "imports", node.lineno)

    def visit_Import(self, node):
        for alias in node.names:
            self.graph.link(self.path, self.module_path(alias.name), "imports", node.lineno)
            if alias.asname or "." not in alias.name:
                self.imports[alias.asname or alias.name] = (alias.name, None)

    def definition(self, node):
        qualified = ".".join([*self.scope, node.name])
        key = f"{self.path}::{qualified}"
        start = min([node.lineno, *(item.lineno for item in node.decorator_list)])
        kind = "Class" if isinstance(node, ast.ClassDef) else "Function"
        self.graph.node(key, qualified, kind, self.path, start, node.end_lineno, ast.get_docstring(node) or "")
        for decorator in node.decorator_list:
            if (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
                    and decorator.func.attr in {"get", "post", "put", "delete"} and decorator.args
                    and isinstance(decorator.args[0], ast.Constant)):
                url = decorator.args[0].value
                self.graph.routes[url] = key
                self.symbols[key]["route"] = f"{decorator.func.attr.upper()} {url}"
        parent = f"{self.path}::{'.'.join(self.scope)}" if self.scope else self.path
        self.graph.link(parent, key, "defines", start)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for default in node.args.defaults:
                if isinstance(default, ast.Name) and default.id == "POLICIES_PATH":
                    self.graph.link(key, "data/policies.md", "defaults to", default.lineno, inferred=True)
        self.scope.append(node.name)
        for child in node.body:
            self.visit(child)
        self.scope.pop()

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = definition

    def visit_Call(self, node):
        if self.scope:
            caller = f"{self.path}::{'.'.join(self.scope)}"
            self.calls.append((caller, node.func, node.lineno, "calls"))
            if isinstance(node.func, ast.Attribute) and node.args:
                if node.func.attr in ("to_thread", "submit"):
                    self.calls.append((caller, node.args[0], node.lineno, "dispatches"))
                if node.func.attr in ("execute", "executemany"):
                    self.sql(caller, node.args[0])
        self.generic_visit(node)

    def visit_BinOp(self, node):
        if (isinstance(node.op, ast.Div) and isinstance(node.left, ast.Name)
                and isinstance(node.right, ast.Constant) and isinstance(node.right.value, str)):
            directory = {"DATA_DIR": "data", "STATIC_DIR": "static"}.get(node.left.id)
            if directory:
                caller = f"{self.path}::{'.'.join(self.scope)}" if self.scope else self.path
                self.graph.link(caller, directory + "/" + node.right.value, "references", node.lineno)
        self.generic_visit(node)

    def sql(self, caller, argument):
        if isinstance(argument, ast.JoinedStr) and argument.values:
            argument = argument.values[0]
        if not isinstance(argument, ast.Constant) or not isinstance(argument.value, str):
            return
        sql = argument.value.strip()
        create = re.match(r"CREATE (?:VIRTUAL )?TABLE (?:IF NOT EXISTS )?(\w+)", sql, re.I)
        if create:
            key = "sqlite::" + create[1]
            self.graph.node(key, create[1], "Table", self.path, argument.lineno, argument.end_lineno)
            self.graph.link(caller, key, "creates", argument.lineno)
        elif match := re.search(r"\b(?:FROM|INTO|UPDATE|ALTER TABLE)\s+(\w+)", sql, re.I):
            kind = "reads" if sql.upper().startswith("SELECT") else "writes"
            self.tables.append((caller, "sqlite::" + match[1], kind, argument.lineno))

    def resolve(self, node, caller):
        if isinstance(node, ast.Name):
            name = node.id
            scopes = caller.split("::", 1)[1].split(".")
            for depth in range(len(scopes), -1, -1):
                target = f"{self.path}::{'.'.join([*scopes[:depth], name])}"
                if target in self.symbols:
                    return target
            module, name = self.imports.get(name, ("", None))
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            owner, name = node.value.id, node.attr
            if owner in ("self", "cls"):
                parent = caller.rpartition(".")[0]
                return f"{parent}.{name}"
            module, imported = self.imports.get(owner, ("", None))
            if imported:
                name = f"{imported}.{name}"
        else:
            return None
        if not module or not name:
            return None
        return f"{self.module_path(module)}::{name}"


def javascript(graph, path, code):
    """Index indented JavaScript declarations, including named arrow functions."""
    lines = code.splitlines()
    declaration = re.compile(
        r"^(\s*)(?:(?:async )?function ([\w$]+)\s*\(|const ([\w$]+)\s*=\s*(?:async )?(?:\([^)]*\)|\w+)\s*=>)"
    )
    scopes, functions = [], {}
    for line_no, line in enumerate(lines, 1):
        match = declaration.match(line)
        if not match:
            continue
        indent, fn, arrow = match.groups()
        while scopes and scopes[-1][1] < line_no:
            scopes.pop()
        end = line_no
        if not line.rstrip().endswith(";"):
            closing = re.compile(r"^" + indent + r"\}\)?;?\s*$")
            end = next((i + 1 for i in range(line_no, len(lines)) if closing.match(lines[i])), line_no)
        name = fn or arrow
        parent = scopes[-1][0] if scopes else path
        key = parent + ("." if scopes else "::") + name
        functions[name] = key
        graph.node(key, key.split("::")[1], "JavaScript", path, line_no, end)
        graph.link(parent, key, "defines", line_no)
        scopes.append((key, end))

    for number, line in enumerate(lines, 1):
        owner = next((key for key in reversed(functions.values())
                      if graph.nodes[key]["start"] <= number <= graph.nodes[key]["end"]), None)
        if not owner:
            continue
        for called in re.findall(r"(?<![\w.$])([\w$]+)\s*\(", line):
            if called in functions:
                graph.link(owner, functions[called], "calls", number, inferred=True)
        for url in re.findall(r"""fetchJson\(["'](/api/[^?"']+)""", line):
            if url in graph.routes:
                graph.link(owner, graph.routes[url], "requests", number, inferred=True)


def build():
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode("utf-8")
    paths = {
        path for path in tracked.split("\0")
        if path in APPLICATION_FILES or (path.startswith("backend/") and path.endswith(".py"))
    }
    graph = Graph()
    for path in sorted(paths):
        source = ROOT / path
        if source.name.startswith(".env") and source.name != ".env.example":
            continue
        if source.is_symlink() or not source.is_file() or not source.resolve().is_relative_to(ROOT):
            continue
        readable = source.suffix in TEXT_FILES or source.name in {"LICENSE", ".gitignore", ".gitattributes"}
        code = source.read_text(encoding="utf-8", errors="replace") if readable else None
        graph.files[path] = code
        graph.node(path, source.name, "File", path)

    indexes = []
    for path, code in graph.files.items():
        if path.endswith(".py"):
            visitor = PythonIndex(path, graph)
            visitor.visit(ast.parse(code, filename=path))
            indexes.append(visitor)
        elif path.endswith(".md"):
            for number, line in enumerate(code.splitlines(), 1):
                for link in re.findall(r"\]\(([^)#\s]+)", line):
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(path), link))
                    graph.link(path, target, "references", number)

    for visitor in indexes:
        for caller, call, line, kind in visitor.calls:
            target = visitor.resolve(call, caller)
            if target:
                graph.link(caller, target, kind, line, inferred=isinstance(call, ast.Attribute))
        for edge in visitor.tables:
            graph.link(*edge)
    for path, code in graph.files.items():
        if path == "static/index.html" or path.endswith(".js"):
            javascript(graph, path, code)
    groups = partition(graph.nodes, graph.edges.values())
    return graph.files, dict(nodes=list(graph.nodes.values()), edges=list(graph.edges.values()), groups=groups)


if __name__ == "__main__":
    files, graph = build()
    template = (HERE / "template.html").read_text(encoding="utf-8")
    script = (HERE / "graph.js").read_text(encoding="utf-8")
    payload = json.dumps(dict(files=files, **graph), ensure_ascii=False).replace("<", "\\u003c")
    page = template.replace("{{SCRIPT}}", script).replace("{{DATA}}", payload)
    graph_json = json.dumps(graph, indent=2, ensure_ascii=False)
    (HERE / "graph.json").write_text(graph_json, encoding="utf-8")
    (HERE / "KNOWLEDGE_GRAPH.json").write_text(graph_json, encoding="utf-8")
    (HERE / "GRAPH_REPORT.md").write_text(report(graph), encoding="utf-8")
    (HERE / "index.html").write_text(page, encoding="utf-8")
    print(f"Built {len(files)} files, {len(graph['nodes'])} nodes and {len(graph['edges'])} relationships.")
