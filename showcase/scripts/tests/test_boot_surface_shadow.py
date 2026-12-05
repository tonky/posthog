"""Unit tests for compact canonical boot-surface hashing and ordered URL reorder detection."""

from __future__ import annotations

import json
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


if __name__ == "__main__":
    unittest.main()
