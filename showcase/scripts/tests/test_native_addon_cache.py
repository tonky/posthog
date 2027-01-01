import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

OVERLAY_DIR = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = OVERLAY_DIR / "showcase" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import native_addon_cache  # noqa: E402


class RestoreAddonFilesTest(unittest.TestCase):
    def _setup_cached_addon(
        self,
        root: Path,
        *,
        payload: bytes = b"fake-node-binary-v1",
        companion: bytes = b"module.exports = {};\n",
        mode: int = 0o755,
    ) -> tuple[Path, Path, Path, native_addon_cache.AddonSpec, native_addon_cache.AbiIdentity, str]:
        spec = native_addon_cache.AddonSpec(
            name="test-addon",
            pkg_dir="pkg",
            required_outputs=("index.node",),
            optional_outputs=("dist",),
            inputs=("input.txt",),
        )
        abi = native_addon_cache.AbiIdentity(os="linux", arch="x64", node_modules_abi="127")
        (root / "input.txt").write_text("v1\n", encoding="utf-8")
        pkg_dir = root / spec.pkg_dir
        (pkg_dir / "dist").mkdir(parents=True)
        node_bin = pkg_dir / "index.node"
        node_bin.write_bytes(payload)
        os.chmod(node_bin, mode)
        dist_js = pkg_dir / "dist" / "index.js"
        dist_js.write_bytes(companion)
        os.chmod(dist_js, 0o644)

        cache_root = root / "cache"
        digest = native_addon_cache.compute_input_digest(root, spec)
        edir = native_addon_cache.entry_path(cache_root, spec, abi, digest)
        native_addon_cache.save_addon_to_cache(edir, pkg_dir, spec, abi, digest, build_env={})
        return cache_root, edir, pkg_dir, spec, abi, digest

    def test_matching_files_preserve_inode_and_mtime_on_hit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cache_root, _edir, pkg_dir, spec, abi, _digest = self._setup_cached_addon(root)
            node_bin = pkg_dir / "index.node"
            dist_js = pkg_dir / "dist" / "index.js"
            old_ts = 1_700_000_000
            os.utime(node_bin, (old_ts, old_ts))
            os.utime(dist_js, (old_ts, old_ts))
            before_node = node_bin.lstat()
            before_dist = dist_js.lstat()
            before_pkg_dir = pkg_dir.stat()

            with (
                mock.patch.object(native_addon_cache, "collect_build_env", return_value={}),
                mock.patch.object(native_addon_cache, "build_addon_via_cargo", side_effect=AssertionError("unexpected build")),
            ):
                status, reason = native_addon_cache.ensure_addon(root, [cache_root], spec, abi)

            self.assertEqual((status, reason), ("hit", "verified"))
            after_node = node_bin.lstat()
            after_dist = dist_js.lstat()
            self.assertEqual(after_node.st_ino, before_node.st_ino)
            self.assertEqual(after_node.st_mtime_ns, before_node.st_mtime_ns)
            self.assertEqual(after_dist.st_ino, before_dist.st_ino)
            self.assertEqual(after_dist.st_mtime_ns, before_dist.st_mtime_ns)
            self.assertEqual(pkg_dir.stat().st_mtime_ns, before_pkg_dir.st_mtime_ns)

    def test_mismatched_content_size_mode_missing_and_symlink_restore_cleanly(self) -> None:
        expected_node = b"fake-node-binary-v1"
        expected_dist = b"module.exports = {};\n"
        cases = (
            ("same_size_bad_byte", b"X" + expected_node[1:], 0o755),
            ("wrong_size", b"short", 0o755),
            ("wrong_mode", expected_node, 0o644),
            ("missing", None, 0o755),
            ("symlink", "symlink", 0o755),
        )
        for label, node_state, mode in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                cache_root, _edir, pkg_dir, spec, abi, _digest = self._setup_cached_addon(
                    root, payload=expected_node, companion=expected_dist, mode=0o755
                )
                dist_js = pkg_dir / "dist" / "index.js"
                old_ts = 1_700_000_000
                os.utime(dist_js, (old_ts, old_ts))
                before_dist = dist_js.lstat()

                node_bin = pkg_dir / "index.node"
                if node_state is None:
                    node_bin.unlink()
                elif node_state == "symlink":
                    target = root / "identical.node"
                    target.write_bytes(expected_node)
                    os.chmod(target, 0o755)
                    node_bin.unlink()
                    os.symlink(target, node_bin)
                else:
                    node_bin.write_bytes(node_state)
                    os.chmod(node_bin, mode)

                with (
                    mock.patch.object(native_addon_cache, "collect_build_env", return_value={}),
                    mock.patch.object(native_addon_cache, "build_addon_via_cargo", side_effect=AssertionError("unexpected build")),
                ):
                    status, reason = native_addon_cache.ensure_addon(root, [cache_root], spec, abi)

                self.assertEqual((status, reason), ("hit", "verified"))
                after_node = node_bin.lstat()
                self.assertTrue(stat.S_ISREG(after_node.st_mode))
                self.assertEqual(node_bin.read_bytes(), expected_node)
                self.assertEqual(after_node.st_mode & 0o777, 0o755)
                # Unchanged sibling file still stays untouched.
                after_dist = dist_js.lstat()
                self.assertEqual(after_dist.st_ino, before_dist.st_ino)
                self.assertEqual(after_dist.st_mtime_ns, before_dist.st_mtime_ns)

    def test_missing_companion_dist_file_restores_without_touching_matching_binary(self) -> None:
        expected_node = b"fake-node-binary-v1"
        expected_dist = b"module.exports = {};\n"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cache_root, _edir, pkg_dir, spec, abi, _digest = self._setup_cached_addon(
                root, payload=expected_node, companion=expected_dist, mode=0o755
            )
            node_bin = pkg_dir / "index.node"
            dist_js = pkg_dir / "dist" / "index.js"
            old_ts = 1_700_000_000
            os.utime(node_bin, (old_ts, old_ts))
            before_node = node_bin.lstat()
            dist_js.unlink()

            with (
                mock.patch.object(native_addon_cache, "collect_build_env", return_value={}),
                mock.patch.object(native_addon_cache, "build_addon_via_cargo", side_effect=AssertionError("unexpected build")),
            ):
                status, reason = native_addon_cache.ensure_addon(root, [cache_root], spec, abi)

            self.assertEqual((status, reason), ("hit", "verified"))
            self.assertEqual(dist_js.read_bytes(), expected_dist)
            self.assertEqual(dist_js.lstat().st_mode & 0o777, 0o644)
            after_node = node_bin.lstat()
            self.assertEqual(after_node.st_ino, before_node.st_ino)
            self.assertEqual(after_node.st_mtime_ns, before_node.st_mtime_ns)


if __name__ == "__main__":
    unittest.main()
