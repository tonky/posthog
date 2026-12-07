"""Unit tests for compact canonical boot-surface hashing and ordered URL reorder detection."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import boot_surface_dump as bsd  # noqa: E402
import diff_boot_surface as dbs  # noqa: E402


class TestBootSurfaceCompactHashes(unittest.TestCase):
    def test_url_reorder_caught_even_when_canonical_keys_match(self) -> None:
        base_surface = {
            "urls": [
                {"order": 0, "pattern": "items/special/", "namespace": "", "name": "special", "callback": "app.special"},
                {"order": 1, "pattern": "items/<slug>/", "namespace": "", "name": "detail", "callback": "app.detail"},
            ]
        }
        head_surface = {
            "urls": [
                {"order": 0, "pattern": "items/<slug>/", "namespace": "", "name": "detail", "callback": "app.detail"},
                {"order": 1, "pattern": "items/special/", "namespace": "", "name": "special", "callback": "app.special"},
            ]
        }
        b_compact = bsd.compact_surface_hashes(base_surface)
        h_compact = bsd.compact_surface_hashes(head_surface)

        self.assertEqual(
            b_compact["surfaces"]["urls"]["canonical_keys_digest"],
            h_compact["surfaces"]["urls"]["canonical_keys_digest"],
        )
        self.assertNotEqual(
            b_compact["surfaces"]["urls"]["ordered_resolution_digest"],
            h_compact["surfaces"]["urls"]["ordered_resolution_digest"],
        )

        with tempfile.TemporaryDirectory() as td:
            bp = Path(td) / "base.compact.json"
            hp = Path(td) / "head.compact.json"
            bp.write_text(json.dumps(b_compact), encoding="utf-8")
            hp.write_text(json.dumps(h_compact), encoding="utf-8")
            diff = dbs.analyze(bp, hp, "items")

        self.assertEqual(diff["classification"], "surface-crosses-products")
        self.assertEqual(diff["changed_surfaces"], ["urls"])
        self.assertIn("urls:reordered:resolution_order_changed", diff["cross_product_reasons"])

    def test_warehouse_source_config_change_caught_as_surface_local(self) -> None:
        base_surface = {
            "warehouse_sources": {
                "PeecAI": {
                    "class": "products.warehouse_sources.sources.peec_ai.source.PeecAISource",
                    "source_config": {"label": "Peec AI", "iconPath": "/static/services/peec.png"},
                }
            }
        }
        head_surface = {
            "warehouse_sources": {
                "PeecAI": {
                    "class": "products.warehouse_sources.sources.peec_ai.source.PeecAISource",
                    "source_config": {"label": "Peec AI", "iconPath": "/static/services/missing.png"},
                }
            }
        }
        with tempfile.TemporaryDirectory() as td:
            bp = Path(td) / "base.compact.json"
            hp = Path(td) / "head.compact.json"
            bp.write_text(json.dumps(bsd.compact_surface_hashes(base_surface)), encoding="utf-8")
            hp.write_text(json.dumps(bsd.compact_surface_hashes(head_surface)), encoding="utf-8")
            diff = dbs.analyze(bp, hp, "warehouse_sources")

        self.assertEqual(diff["classification"], "surface-local")
        self.assertEqual(diff["changed_surfaces"], ["warehouse_sources"])
        self.assertEqual(diff["local_changes"], ["warehouse_sources:changed:PeecAI(source_config)"])


class TestBootSurfaceConfirmMode(unittest.TestCase):
    def test_confirm_emits_provenance_bound_artifact_for_equal_and_changed_surfaces(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td).resolve() / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
            (repo / ".enact/env/py").mkdir(parents=True)
            lock_file = repo / ".enact/env/py/enve.lock"
            lock_file.write_text('{"locked":1}\n', encoding="utf-8")
            (repo / "surface.txt").write_text("v1\n", encoding="utf-8")
            (repo / "showcase/scripts").mkdir(parents=True)
            shadow_sh = repo / "showcase/scripts/boot_surface_shadow.sh"
            shutil.copy2(SCRIPTS_DIR / "boot_surface_shadow.sh", shadow_sh)
            shadow_sh.chmod(0o755)
            dumper = repo / "showcase/scripts/fake_dumper.py"
            dumper.write_text(
                "import argparse, hashlib, json\n"
                "from pathlib import Path\n"
                "p = argparse.ArgumentParser()\n"
                "p.add_argument('--compact-hashes', action='store_true')\n"
                "p.add_argument('--out', required=True)\n"
                "p.add_argument('--meta', required=True)\n"
                "a = p.parse_args()\n"
                "val = Path('surface.txt').read_text().strip()\n"
                "Path(a.out).write_text(json.dumps({'surfaces': {'urls': val}}, sort_keys=True))\n"
                "h = hashlib.sha256(val.encode()).hexdigest()\n"
                "Path(a.meta).write_text(json.dumps({'per_surface_sha256': {'urls': h}, 'errors': {}}))\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)

            # Commit 2: unchanged boot surface (only non-surface file edited).
            (repo / "unrelated.txt").write_text("hello\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "equal"], cwd=repo, check=True)

            out_eq = Path(td) / "confirm-eq.json"
            env = {
                **os.environ,
                "ENACT_BOOT_SURFACE_CONFIRMATION_OUT": str(out_eq),
                "ENACT_BOOT_SURFACE_RUN_ID": "9001",
                "ENACT_BOOT_SURFACE_RUN_ATTEMPT": "2",
                "ENACT_BOOT_SURFACE_DUMPER_SCHEMA_VERSION": "boot-surface/v2",
                "ENACT_BOOT_SURFACE_FIXTURE_PROFILE": "posthog.settings",
                "ENACT_BOOT_SURFACE_LOCKED_ENV_FILE": ".enact/env/py/enve.lock",
                "ENACT_BOOT_SURFACE_DUMPER_BIN": sys.executable,
                "ENACT_BOOT_SURFACE_DUMPER_SCRIPT": str(dumper),
            }
            subprocess.run(["bash", str(shadow_sh), "--confirm"], cwd=repo, env=env, check=True, capture_output=True, text=True)
            doc = json.loads(out_eq.read_text(encoding="utf-8"))
            self.assertEqual(doc["schema_version"], 1)
            self.assertEqual(doc["run_id"], 9001)
            self.assertEqual(doc["run_attempt"], 2)
            self.assertTrue(doc["equal"])
            self.assertEqual(doc["base_digest"], doc["head_digest"])
            self.assertEqual(doc["changed_surfaces"], [])
            expected_lock = f"sha256:{hashlib.sha256(lock_file.read_bytes()).hexdigest()}"
            self.assertEqual(doc["provenance"]["locked_env_digest"], expected_lock)
            self.assertEqual(doc["provenance"]["dumper_schema_version"], "boot-surface/v2")
            self.assertEqual(doc["provenance"]["fixture_profile"], "posthog.settings")

            # Commit 3: changed boot surface -> equal=False, changed_surfaces=['urls'].
            (repo / "surface.txt").write_text("v2\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "changed"], cwd=repo, check=True)
            out_diff = Path(td) / "confirm-diff.json"
            env["ENACT_BOOT_SURFACE_CONFIRMATION_OUT"] = str(out_diff)
            subprocess.run(["bash", str(shadow_sh), "--confirm"], cwd=repo, env=env, check=True, capture_output=True, text=True)
            doc2 = json.loads(out_diff.read_text(encoding="utf-8"))
            self.assertFalse(doc2["equal"])
            self.assertNotEqual(doc2["base_digest"], doc2["head_digest"])
            self.assertEqual(doc2["changed_surfaces"], ["urls"])


if __name__ == "__main__":
    unittest.main()
