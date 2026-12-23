import ast
from importlib.util import resolve_name
from pathlib import Path
import unittest


class DocumentDependencyTests(unittest.TestCase):
    def test_document_imports_do_not_return_to_their_caller(self):
        root = Path(__file__).resolve().parents[1] / "src" / "jarvis"
        modules = {}
        for path in root.rglob("*.py"):
            parts = path.relative_to(root).with_suffix("").parts
            name = ".".join(("jarvis", *(parts[:-1] if parts[-1] == "__init__" else parts)))
            modules[name] = path

        graph = {}
        for name, path in modules.items():
            package = name if path.name == "__init__.py" else name.rpartition(".")[0]
            targets = set()
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom):
                    module = resolve_name("." * node.level + (node.module or ""), package)
                    targets.add(module)
                    targets.update(f"{module}.{alias.name}" for alias in node.names)
                elif isinstance(node, ast.Import):
                    targets.update(alias.name for alias in node.names)
            graph[name] = sorted(targets.intersection(modules) - {name})

        self.assertNotIn("jarvis.documents.structured_documents", graph["jarvis.file_documents"])
        self.assertIn("jarvis.file_documents", graph["jarvis.documents.structured_documents"])

        self.assertIn("jarvis.file_identity", graph)
        self.assertEqual([], graph["jarvis.file_identity"])
        for owner in ("document_index", "document_runtime.package_verification", "windows.windows_file_notification"):
            with self.subTest(owner=owner):
                edges = graph[f"jarvis.{owner}"]
                self.assertIn("jarvis.file_identity", edges)
                self.assertNotIn("jarvis.file_documents", edges)
                self.assertNotIn("jarvis.file_changes", edges)

        for owner in ("file_changes", "file_documents", "windows.windows_file_effects"):
            with self.subTest(cycle_owner=owner):
                start = f"jarvis.{owner}"
                pending = list(graph[start])
                seen = set()
                while pending:
                    target = pending.pop()
                    self.assertNotEqual(start, target, f"Import cycle returns to {start}")
                    if target not in seen:
                        seen.add(target)
                        pending.extend(graph[target])
