"""Unit tests for pytest_attested_exclusions + pytest_empty_operand_guard interaction."""

from __future__ import annotations

import pathlib
import sys
import types
import unittest

PLUGINS_DIR = pathlib.Path(__file__).resolve().parents[2] / "pytest_plugins"
if str(PLUGINS_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGINS_DIR))

import pytest_attested_exclusions as attested_plugin  # noqa: E402
import pytest_empty_operand_guard as guard_plugin  # noqa: E402


class _FakeOption:
    keyword = ""
    markexpr = ""
    deselect: list[str] = []


class _FakeHook:
    def __init__(self, on_deselected) -> None:
        self._on_deselected = on_deselected

    def pytest_deselected(self, *, items) -> None:
        self._on_deselected(items)


class _FakeConfig:
    def __init__(self) -> None:
        self.option = _FakeOption()
        self.observed_attested: list[dict[str, tuple[str, str]]] = []

        def _on_deselected(items) -> None:
            self.observed_attested.append(
                dict(getattr(self, "_enact_attested_deselections", {}))
            )
            guard_plugin.pytest_deselected(items)

        self.hook = _FakeHook(_on_deselected)


class _FakeItem:
    def __init__(self, nodeid: str, config: _FakeConfig) -> None:
        self.nodeid = nodeid
        self.config = config


class TestAttestedExclusionsPluginOrder(unittest.TestCase):
    def _configure_pair(self, order: tuple[types.ModuleType, types.ModuleType]) -> _FakeConfig:
        cfg = _FakeConfig()
        for mod in order:
            mod.pytest_configure(cfg)
        return cfg

    def test_both_plugin_orders_preserve_policy_and_attest_all_five(self) -> None:
        expected_entry = (attested_plugin.POLICY_ID, attested_plugin.POLICY_DIGEST)
        orders = [
            (guard_plugin, attested_plugin),
            (attested_plugin, guard_plugin),
        ]
        for order in orders:
            with self.subTest(order=[m.__name__ for m in order]):
                cfg = self._configure_pair(order)
                self.assertEqual(
                    cfg._enact_active_collection_policies.get(attested_plugin.POLICY_ID),
                    attested_plugin.POLICY_DIGEST,
                )
                self.assertEqual(cfg._enact_attested_deselections, {})

                kept_id = "posthog/helpers/test_markdown_safety.py::test_normal_case"
                items = [
                    _FakeItem(nid, cfg)
                    for nid in sorted(attested_plugin.EXACT_EXCLUDED_NODEIDS)
                ] + [_FakeItem(kept_id, cfg)]

                attested_plugin.pytest_collection_modifyitems(cfg, items)

                self.assertEqual([it.nodeid for it in items], [kept_id])
                self.assertEqual(len(cfg.observed_attested), 1)
                for nid in attested_plugin.EXACT_EXCLUDED_NODEIDS:
                    self.assertEqual(cfg.observed_attested[0].get(nid), expected_entry)
                # Scoped attestation must be restored after pytest_deselected returns.
                self.assertEqual(cfg._enact_attested_deselections, {})

    def test_earlier_unrelated_deselection_is_not_falsely_attributed(self) -> None:
        cfg = self._configure_pair((attested_plugin, guard_plugin))
        target_nid = sorted(attested_plugin.EXACT_EXCLUDED_NODEIDS)[0]
        # Simulate another hook/flag deselecting target_nid before pytest_attested_exclusions runs.
        cfg.hook.pytest_deselected(items=[_FakeItem(target_nid, cfg)])

        self.assertEqual(len(cfg.observed_attested), 1)
        self.assertNotIn(
            target_nid,
            cfg.observed_attested[0],
            "unrelated deselection was falsely attributed to quarantine policy",
        )


if __name__ == "__main__":
    unittest.main()
