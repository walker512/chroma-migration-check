import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("chroma_migration_check.py")
HEADER = '{"format":"dense-record-snapshot/v1"}\n'


def record(key, **updates):
    return {"id": key, "document": "private text", "metadata": {"x": 1, "y": [1, 2]}, "embedding": [0.0, 1], **updates}


class Integration(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, SCRIPT, *args], capture_output=True, text=True, timeout=5
        )

    def put(self, path, rows):
        (self.root / path).write_text(HEADER + "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def comparison(self, a, b, x=None, y=None):
        self.put("a", a)
        self.put("b", b)
        return self.run_cli("compare", self.root/"a", self.root/"b",
                            "--source-count", str(len(a) if x is None else x),
                            "--target-count", str(len(b) if y is None else y))

    def test_order_independent_and_signed_zero(self):
        result = self.comparison(
            [record("a"), record("b")],
            [record("b", metadata={"y":[1, 2], "x":1}), record("a", embedding=[-0.0, 1.0])],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["shared"], 2)

    def test_equal_counts_hide_drift(self):
        result = self.comparison(
            [record("sensitive-source"), record("sensitive-id")],
            [record("sensitive-id", document="sensitive-change", embedding=[0.1, 1], metadata={"x":1.0,"y":[1,2]}),
             record("sensitive-target")],
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["missing_from_target"], 1)
        self.assertEqual(report["extra_in_target"], 1)
        self.assertEqual(report["changed_shared_records"], 1)
        self.assertEqual(report["changed_fields"], {"document":1,"metadata":1,"embedding":1})
        self.assertNotIn("sensitive", result.stdout + result.stderr)

    def test_duplicate_and_truncation_rejected(self):
        self.assertEqual(self.comparison([record("x"), record("x")], []).returncode, 2)
        self.assertEqual(self.comparison([], [], 1, 1).returncode, 2)

    def test_invalid_vectors_rejected(self):
        for bad in ([], [True, 0], [float("nan"), 0], [float("inf"), 0]):
            with self.subTest(bad=bad):
                self.assertEqual(self.comparison([record("x", embedding=bad)], []).returncode, 2)
        self.assertEqual(self.comparison([record("x"), record("y", embedding=[1])], []).returncode, 2)

    def test_sparse_or_missing_dense_fields_do_not_pass(self):
        row = record("secret")
        del row["embedding"]
        result = self.comparison([row], [])
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("secret", result.stderr)

    def test_duplicate_keys_rejected(self):
        (self.root/"a").write_text(HEADER + '{"id":"private","id":"also-private"}\n')
        self.put("b", [])
        result = self.run_cli("compare", self.root/"a", self.root/"b",
                              "--source-count", "1", "--target-count", "0")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("private", result.stdout + result.stderr)

    def test_real_cli_conversion_is_atomic_and_refuses_overwrite(self):
        page, output = self.root/"page.json", self.root/"snapshot.ndjson"
        page.write_text('{"ids":["a"],"documents":[null],"metadatas":[null],"embeddings":[[1,2]]}')
        args = ("snapshot", page, "--output", output)
        self.assertEqual(self.run_cli(*args, "--count", "2").returncode, 2)
        self.assertFalse(output.exists())
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["page.json"])
        self.assertEqual(self.run_cli(*args, "--count", "1").returncode, 0)
        original = output.read_bytes()
        self.assertEqual(self.run_cli(*args, "--count", "1").returncode, 2)
        self.assertEqual(output.read_bytes(), original)
        same = self.run_cli("compare", output, output, "--source-count", "1", "--target-count", "1")
        self.assertEqual(same.returncode, 0)

    def test_bad_pages_leave_no_snapshot(self):
        paths = [self.root/"page1", self.root/"page2"]
        valid = '{"ids":["a"],"documents":[null],"metadatas":[null],"embeddings":[[1]]}'
        paths[0].write_text(valid)
        output = self.root/"output"
        for bad in (valid, valid.replace('[null]', 'null', 1), valid.replace('[null]', '[]', 1)):
            paths[1].write_text(bad)
            result = self.run_cli("snapshot", *paths, "--output", output, "--count", "2")
            self.assertEqual(result.returncode, 2)
            self.assertFalse(output.exists())

    def test_long_line_is_rejected_without_echo(self):
        result = self.comparison([record("a", document="A"*1024*1024)], [])
        self.assertEqual(result.returncode, 2)
        self.assertLess(len(result.stderr), 150)


if __name__ == "__main__":
    unittest.main()
