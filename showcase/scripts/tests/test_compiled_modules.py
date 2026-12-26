"""Unit tests for compiled_modules: an old or foreign file must never replace the source's content."""

from __future__ import annotations

import io
import os
import sys
import tarfile
import tempfile
import subprocess
from pathlib import Path

import unittest
import unittest.mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import compiled_modules  # noqa: E402


class CompiledModulesTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "app").mkdir()
        (self.root / ".enact" / "state").mkdir(parents=True)
        self.module = self.root / "app" / "thing.py"
        self.module.write_text("VALUE = 'one'\n")
        self.archive = self.root / compiled_modules.TEMPLATES / "key" / compiled_modules.ARCHIVE_NAME
        self.archive.parent.mkdir(parents=True)

    def pack(self, *names: str) -> int:
        return compiled_modules.pack([Path(n) for n in names], self.root, self.archive)

    def value(self) -> str:
        code = "import app.thing as t; print(t.VALUE, t.__cached__ is not None, t.f() if hasattr(t, 'f') else '')"
        run = subprocess.run([sys.executable, "-B", "-c", code], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.split()[0]

    def test_only_the_checkouts_own_sources_are_packed(self) -> None:
        names = ["app/thing.py", ".venv/lib/x.py", "node_modules/y.py", "app/fast.so"]
        files = [str(self.root / n) for n in names] + ["/usr/lib/python/os.py", None]
        self.assertEqual(compiled_modules.repo_sources(files, self.root), [Path("app/thing.py")])

    def test_a_file_that_does_not_compile_is_left_out(self) -> None:
        (self.root / "app" / "broken.py").write_text("def (:\n")
        self.assertEqual(self.pack("app/thing.py", "app/broken.py", "app/gone.py"), 1)

    def test_unpacked_once_and_an_edited_source_wins(self) -> None:
        self.pack("app/thing.py")
        self.assertEqual(compiled_modules.install(self.root), 1)
        self.assertIsNone(compiled_modules.install(self.root))
        self.assertEqual(self.value(), "one")
        # Same length and time as before: only the content tells them apart.
        stat = self.module.stat()
        self.module.write_text("VALUE = 'two'\n")
        os.utime(self.module, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(self.value(), "two")

    def test_existing_files_and_missing_folders_are_left_alone(self) -> None:
        self.pack("app/thing.py")
        with tarfile.open(self.archive) as tar:
            cached = self.root / tar.getnames()[0]
        cached.parent.mkdir()
        cached.write_bytes(b"mine")
        self.assertEqual(compiled_modules.install(self.root), 0)
        self.assertEqual(cached.read_bytes(), b"mine")
        cached.unlink()
        cached.parent.rmdir()
        self.module.unlink()
        (self.root / "app").rmdir()
        self.assertEqual(compiled_modules.unpack(self.archive, self.root), 0)
        self.assertFalse((self.root / "app").exists())

    def test_nothing_but_compiled_files_inside_the_checkout(self) -> None:
        with tarfile.open(self.archive, "w:") as tar:
            for name in ("app/evil.py", "../__pycache__/up.pyc", "/tmp/__pycache__/abs.pyc", "app/loose.pyc"):
                info = tarfile.TarInfo(name)
                info.size = 1
                tar.addfile(info, io.BytesIO(b"x"))
        self.assertEqual(compiled_modules.unpack(self.archive, self.root), 0)

    def test_the_newest_archive_is_used_and_none_is_fine(self) -> None:
        self.assertIsNone(compiled_modules.install(self.root))
        older = self.archive.parent.with_name("older") / compiled_modules.ARCHIVE_NAME
        older.parent.mkdir()
        tarfile.open(older, "w:").close()
        os.utime(older, ns=(1, 1))
        self.pack("app/thing.py")
        self.assertEqual(compiled_modules.install(self.root), 1)

    def test_the_cache_prefix_of_the_caller_does_not_matter(self) -> None:
        with unittest.mock.patch.object(sys, "pycache_prefix", "/elsewhere"):
            self.pack("app/thing.py")
        self.assertEqual(compiled_modules.install(self.root), 1)


if __name__ == "__main__":
    unittest.main()
