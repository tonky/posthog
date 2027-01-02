"""Tests for py_cdp CDP_API_URL key-preserving unset after DB provisioning."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parents[3]
_RSP_PATH = _ROOT / "showcase" / "scripts" / "run_sharded_pytest.py"
_CDP_CUE = _ROOT / ".enact" / "comp_py_cdp.cue"


def _load_rsp():
    spec = importlib.util.spec_from_file_location("run_sharded_pytest_cdp_test", _RSP_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


_RSP = _load_rsp()


class PyCdpUnsetEnvTest(unittest.TestCase):
    def test_comp_py_cdp_defers_cdp_api_url_unset_via_env_flag(self) -> None:
        text = _CDP_CUE.read_text(encoding="utf-8")
        self.assertNotIn("unset CDP_API_URL", text)
        self.assertEqual(text.count("ENACT_PYTEST_UNSET_ENV=CDP_API_URL"), 2)
        self.assertEqual(text.count("ENACT_PYTEST_UNSET_ENV=CDP_API_URL bash showcase/scripts/run_sharded_pytest.sh"), 2)

    def test_apply_pytest_unset_env_handles_multiple_and_missing(self) -> None:
        env = {"A": "1", "B": "2", "C": "3", "ENACT_PYTEST_UNSET_ENV": "A, MISSING  B"}
        removed = _RSP.apply_pytest_unset_env(env)
        self.assertEqual(removed, ["A", "B"])
        self.assertNotIn("A", env)
        self.assertNotIn("B", env)
        self.assertEqual(env["C"], "3")

        untouched = {"CDP_API_URL": "http://127.0.0.1:1"}
        self.assertEqual(_RSP.apply_pytest_unset_env(untouched), [])
        self.assertEqual(untouched["CDP_API_URL"], "http://127.0.0.1:1")

    def test_main_keeps_cdp_api_url_for_db_prep_and_unsets_before_pytest(self) -> None:
        for unset_flag in ("CDP_API_URL", None):
            with self.subTest(unset_flag=unset_flag):
                with tempfile.TemporaryDirectory() as td:
                    tmp = Path(td)
                    seen_provision: dict[str, str | None] = {}
                    seen_plan: dict[str, str | None] = {}
                    seen_pytest: dict[str, str | None] = {}

                    def fake_provision(_root: Path, env: dict[str, str], _shard: str) -> str:
                        seen_provision["CDP_API_URL"] = env.get("CDP_API_URL")
                        # Mirror db-env.json reload restoring the declared env value.
                        env["CDP_API_URL"] = "http://127.0.0.1:1"
                        env["ENACT_WORKER_ID"] = "py_cdp_test_shard1"
                        return "py_cdp_test_shard1"

                    def fake_subproc(cmd, **_kwargs):
                        if "product_pytest.py" in cmd[1]:
                            seen_plan["CDP_API_URL"] = _kwargs["env"].get("CDP_API_URL")
                            return subprocess.CompletedProcess(
                                cmd,
                                0,
                                stdout="cdp\t.\tproducts/cdp/backend/test_ok.py\n",
                                stderr="",
                            )
                        raise AssertionError(f"unexpected subprocess: {cmd}")

                    def fake_execute(_runs, **kwargs) -> int:
                        seen_pytest["CDP_API_URL"] = kwargs["base_env"].get("CDP_API_URL")
                        return 0

                    base_env = {
                        "PATH": os.environ.get("PATH", ""),
                        "PGPORT": "5432",
                        "CDP_API_URL": "http://127.0.0.1:1",
                        "ENACT_SERVICES_ACTIVE": "1",
                    }
                    if unset_flag is not None:
                        base_env["ENACT_PYTEST_UNSET_ENV"] = unset_flag

                    cwd_before = os.getcwd()
                    try:
                        os.chdir(tmp)
                        with (
                            mock.patch.dict(os.environ, base_env, clear=True),
                            mock.patch.object(_RSP, "_bootstrap_postgres_if_unmanaged"),
                            mock.patch.object(_RSP, "ensure_needed_files"),
                            mock.patch.object(_RSP, "provision_worker_databases", side_effect=fake_provision),
                            mock.patch.object(_RSP, "_maybe_generate_shard_rsa_keys"),
                            mock.patch.object(_RSP, "detect_os_name", return_value="Linux"),
                            mock.patch.object(_RSP, "maybe_build_tz_shim", return_value=""),
                            mock.patch.object(_RSP, "_install_compiled_modules"),
                            mock.patch.object(_RSP, "clamp_stack_rlimit", return_value=None),
                            mock.patch.object(_RSP.subprocess, "run", side_effect=fake_subproc),
                            mock.patch.object(_RSP, "execute_planned_runs", side_effect=fake_execute),
                        ):
                            rc = _RSP.main(["products/cdp/backend/test_ok.py"])
                    finally:
                        os.chdir(cwd_before)

                    self.assertEqual(rc, 0)
                    # DB prep / template key always sees the declared CDP_API_URL.
                    self.assertEqual(seen_provision["CDP_API_URL"], "http://127.0.0.1:1")
                    if unset_flag is not None:
                        self.assertIsNone(seen_plan["CDP_API_URL"])
                        self.assertIsNone(seen_pytest["CDP_API_URL"])
                    else:
                        self.assertEqual(seen_plan["CDP_API_URL"], "http://127.0.0.1:1")
                        self.assertEqual(seen_pytest["CDP_API_URL"], "http://127.0.0.1:1")


if __name__ == "__main__":
    unittest.main()
