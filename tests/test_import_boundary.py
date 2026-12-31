"""AST-based import-boundary and stdlib-only dependency tests for Graphyra-Core."""

import ast
import tomllib
import unittest
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PACKAGE_ROOT / "src"
TESTS_DIR = PACKAGE_ROOT / "tests"

FORBIDDEN_TOP_LEVEL = {
    "graphyra",
    "networkx",
    "numpy",
    "sentence_transformers",
    "torch",
    "scipy",
}


# Optional [hybrid] extra (`numpy`) is allowed ONLY inside dense_index.py and its test
OPTIONAL_HYBRID_FILES = {"dense_index.py", "test_hybrid_and_seeding.py"}


class TestImportBoundary(unittest.TestCase):
    def test_no_forbidden_imports_in_src_or_tests(self):
        py_files = sorted(list(SRC_DIR.rglob("*.py")) + list(TESTS_DIR.rglob("*.py")))
        self.assertGreater(len(py_files), 0)
        for path in py_files:
            forbidden = (
                FORBIDDEN_TOP_LEVEL - {"numpy"}
                if path.name in OPTIONAL_HYBRID_FILES
                else FORBIDDEN_TOP_LEVEL
            )
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertNotIn(
                            top,
                            forbidden,
                            f"Forbidden import '{alias.name}' in {path}",
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0]
                    self.assertNotIn(
                        top,
                        forbidden,
                        f"Forbidden from-import '{node.module}' in {path}",
                    )

    def test_pyproject_has_zero_external_runtime_dependencies(self):
        data = tomllib.loads((PACKAGE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(data["project"]["dependencies"], [])


if __name__ == "__main__":
    unittest.main()
