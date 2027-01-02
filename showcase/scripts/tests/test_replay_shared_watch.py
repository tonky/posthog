import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

OVERLAY_DIR = Path(__file__).resolve().parents[3]
ENACT_DIR = OVERLAY_DIR / ".enact"
SCRIPTS_DIR = OVERLAY_DIR / "showcase" / "scripts"
BUILD_REPLAY_HEADLESS = SCRIPTS_DIR / "build_replay_headless.sh"
BUILD_E2E = SCRIPTS_DIR / "build_e2e.sh"
RUN_NODEJS = SCRIPTS_DIR / "run_nodejs_tests.sh"


def _write_exec(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class ReplaySharedWatchAndBuildTest(unittest.TestCase):
    def test_nodejs_replay_depends_on_replay_shared_and_owns_replay_headless_watch(self) -> None:
        replay_cue = (ENACT_DIR / "comp_nodejs_replay.cue").read_text(encoding="utf-8")
        base_cue = (ENACT_DIR / "comp_nodejs_base.cue").read_text(encoding="utf-8")
        e2e_cue = (ENACT_DIR / "comp_e2e.cue").read_text(encoding="utf-8")
        rh_cue = (ENACT_DIR / "comp_replay_headless.cue").read_text(encoding="utf-8")

        self.assertIn(
            'depends_on:       ["nodejs_ingestion_core", "test_db", "nodejs_addons", "replay_shared", "replay_headless"]',
            replay_cue,
        )
        self.assertIn('"replay_headless:build"', replay_cue)
        self.assertIn('ENACT_REPLAY_HEADLESS_MANAGED: "1"', replay_cue)
        self.assertIn('"common/replay-headless/**"', replay_cue)
        self.assertIn('"showcase/scripts/build_replay_headless.sh"', replay_cue)
        self.assertNotIn('"common/replay-headless/**"', base_cue)

        # Sole-writer split: replay_headless:build owns common/replay-headless/dist with no nodejs/rust inputs.
        self.assertIn('"common/replay-headless/dist"', rh_cue)
        self.assertIn('"common/replay-headless/dist/.enact-build-key"', rh_cue)
        self.assertIn('"common/replay-headless/**"', rh_cue)
        self.assertIn('"common/replay-shared/**"', rh_cue)
        self.assertIn('"showcase/scripts/build_replay_headless.sh"', rh_cue)
        self.assertIn('"showcase/scripts/build_once.sh"', rh_cue)
        self.assertNotIn("nodejs/src", rh_cue)
        self.assertNotIn("rust/", rh_cue)

        e2e_node_paths = e2e_cue.split("let _e2eNodePaths =", 1)[1].split("let _e2eRustBins =", 1)[0]
        self.assertIn('"common/replay-headless/src/protocol.ts"', e2e_node_paths)
        self.assertNotIn("common/replay-headless/**", e2e_node_paths)
        self.assertNotIn("common/replay-headless/src/**", e2e_node_paths)
        self.assertNotIn("common/replay-headless/{", e2e_node_paths)
        self.assertNotIn("common/replay-headless/build.mjs", e2e_node_paths)
        e2e_build_outputs = e2e_cue.split('"e2e_build":', 1)[1].split("tasks:", 1)[0]
        self.assertNotIn('"common/replay-headless/dist"', e2e_build_outputs)
        self.assertNotIn('"showcase/scripts/build_replay_headless.sh"', e2e_build_outputs)
        self.assertIn('ENACT_REPLAY_HEADLESS_MANAGED: "1"', e2e_cue)
        self.assertIn('"replay_headless:build"', e2e_cue)

    def test_non_replay_components_skip_replay_headless_build(self) -> None:
        text = RUN_NODEJS.read_text(encoding="utf-8")
        self.assertIn("nodejs_logs | nodejs_base | nodejs_ingestion_core | nodejs_ingestion)", text)
        self.assertIn(
            "nodejs_servers | nodejs_cdp | nodejs_cdp_quarantine_core | nodejs_cdp_quarantine_hog)",
            text,
        )

    def test_build_replay_headless_bypasses_turbo_and_guards_stale_key(self) -> None:
        script_text = BUILD_REPLAY_HEADLESS.read_text(encoding="utf-8")
        self.assertIn("common/replay-headless common/replay-shared", script_text)
        self.assertIn("showcase/scripts/build_replay_headless.sh", script_text)
        self.assertIn("pnpm --filter=@posthog/replay-headless build", script_text)
        self.assertNotIn("bin/turbo", script_text)

        for caller in ("run_nodejs_tests.sh", "build_e2e.sh"):
            caller_text = (SCRIPTS_DIR / caller).read_text(encoding="utf-8")
            self.assertIn("showcase/scripts/build_replay_headless.sh", caller_text, caller)
            self.assertNotIn("--filter=@posthog/replay-headless", caller_text, caller)

        build_e2e_text = BUILD_E2E.read_text(encoding="utf-8")
        self.assertIn('ENACT_REPLAY_HEADLESS_MANAGED:-0', build_e2e_text)
        self.assertIn("--filter=!@posthog/replay-headless --only build --force", build_e2e_text)
        build_once_block = build_e2e_text.split("showcase/scripts/build_once.sh e2e-nodejs-build", 1)[1].split(" -- ", 1)[0]
        self.assertIn("common/replay-headless/src/protocol.ts", build_once_block)
        self.assertNotIn("common/replay-headless/src ", build_once_block)
        self.assertNotIn("common/replay-headless/build.mjs", build_once_block)
        self.assertLess(
            build_e2e_text.index("showcase/scripts/build_replay_headless.sh"),
            build_e2e_text.index("showcase/scripts/build_once.sh e2e-nodejs-build"),
            "build_e2e.sh must invoke build_replay_headless.sh before the outer e2e-nodejs-build build_once.sh",
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "showcase" / "scripts").mkdir(parents=True)
            shutil.copy2(BUILD_REPLAY_HEADLESS, root / "showcase" / "scripts" / "build_replay_headless.sh")
            _write_exec(
                root / "showcase" / "scripts" / "build_once.sh",
                "#!/usr/bin/env bash\n"
                'if [ -f common/replay-headless/dist/.enact-build-key ]; then echo KEPT; else echo DROPPED; fi\n',
            )
            dist = root / "common" / "replay-headless" / "dist"
            dist.mkdir(parents=True)
            required = ("player.html", "protocol.js")
            for name in (*required, ".enact-build-key"):
                (dist / name).write_text("ok", encoding="utf-8")

            p_keep = subprocess.run(
                ["bash", "showcase/scripts/build_replay_headless.sh"],
                cwd=root,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(p_keep.stdout.strip(), "KEPT")

            for missing in required:
                for name in (*required, ".enact-build-key"):
                    (dist / name).write_text("ok", encoding="utf-8")
                (dist / missing).unlink()
                p_drop = subprocess.run(
                    ["bash", "showcase/scripts/build_replay_headless.sh"],
                    cwd=root,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(p_drop.stdout.strip(), "DROPPED", f"missing={missing}")

    def test_build_e2e_rebuilds_replay_headless_after_a_to_b_to_a_outer_hit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            scripts = root / "showcase" / "scripts"
            scripts.mkdir(parents=True)
            shutil.copy2(BUILD_E2E, scripts / "build_e2e.sh")
            shutil.copy2(BUILD_REPLAY_HEADLESS, scripts / "build_replay_headless.sh")
            _write_exec(scripts / "build_hogvm.sh", "#!/usr/bin/env bash\nexit 0\n")
            _write_exec(scripts / "build_plugin_transpiler.sh", "#!/usr/bin/env bash\nexit 0\n")
            _write_exec(scripts / "exclusive.sh", '#!/usr/bin/env bash\nshift\nexec "$@"\n')
            _write_exec(
                scripts / "native_addon_cache.py",
                "#!/usr/bin/env python3\n"
                "from pathlib import Path\n"
                "for p in ('rust/replay-anonymizer-node/dist/index.js', 'rust/replay-anonymizer-node/index.node', 'rust/common/hogvm/node/index.node'):\n"
                "    fp = Path(p); fp.parent.mkdir(parents=True, exist_ok=True); fp.write_text('ok')\n",
            )
            _write_exec(
                scripts / "build_once.sh",
                "#!/usr/bin/env python3\n"
                "import hashlib, subprocess, sys\n"
                "from pathlib import Path\n"
                "name, stamp = sys.argv[1], Path(sys.argv[2])\n"
                "sep = sys.argv.index('--')\n"
                "inputs, cmd = sys.argv[3:sep], sys.argv[sep+1:]\n"
                "h = hashlib.sha256()\n"
                "for inp in inputs:\n"
                "    p = Path(inp)\n"
                "    if p.is_file():\n"
                "        h.update(inp.encode()); h.update(p.read_bytes())\n"
                "    elif p.is_dir():\n"
                "        for f in sorted(x for x in p.rglob('*') if x.is_file() and 'dist' not in x.parts and x.suffix != '.node'):\n"
                "            h.update(str(f).encode()); h.update(f.read_bytes())\n"
                "key = h.hexdigest()\n"
                "if stamp.exists() and stamp.read_text().strip() == key:\n"
                "    print(f'{name} HIT {key[:8]}')\n"
                "    sys.exit(0)\n"
                "subprocess.run(cmd, check=True)\n"
                "stamp.parent.mkdir(parents=True, exist_ok=True)\n"
                "stamp.write_text(key)\n"
                "print(f'{name} BUILT {key[:8]}')\n",
            )
            fake_bin = root / "fake-bin"
            _write_exec(
                fake_bin / "pnpm",
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "from pathlib import Path\n"
                "if '--filter=@posthog/replay-headless' in sys.argv and 'build' in sys.argv:\n"
                "    d = Path('common/replay-headless/dist'); d.mkdir(parents=True, exist_ok=True)\n"
                "    (d / 'player.html').write_text('PLAYER:' + Path('common/replay-headless/build.mjs').read_text())\n"
                "    (d / 'protocol.js').write_text('ok')\n"
                "elif '--filter=@posthog/nodejs' in sys.argv and 'build' in sys.argv:\n"
                "    d = Path('nodejs/dist'); d.mkdir(parents=True, exist_ok=True)\n"
                "    (d / 'index.js').write_text('ok')\n"
                "    with open('turbo-nodejs.count', 'a') as f: f.write('1\\n')\n",
            )
            _write_exec(
                root / "bin" / "turbo",
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "raise SystemExit('unexpected bin/turbo call: ' + ' '.join(sys.argv))\n",
            )
            for rel, body in (
                ("common/replay-headless/build.mjs", "STATE_A"),
                ("common/replay-shared/src/index.ts", "shared"),
                ("common/plugin_transpiler/index.js", "ok"),
                ("nodejs/src/index.ts", "ok"),
                ("package.json", "{}"),
                ("pnpm-lock.yaml", "lock"),
                ("pnpm-workspace.yaml", "ws"),
                ("turbo.json", "{}"),
                ("tsconfig.json", "{}"),
            ):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(body, encoding="utf-8")

            env = os.environ.copy()
            env["PATH"] = f"{fake_bin}:{env['PATH']}"

            # State A: full build_e2e.sh -> player.html=STATE_A, outer stamp=A, inner stamp=A
            subprocess.run(["bash", "showcase/scripts/build_e2e.sh"], cwd=root, env=env, check=True)
            player = root / "common" / "replay-headless" / "dist" / "player.html"
            self.assertEqual(player.read_text(encoding="utf-8"), "PLAYER:STATE_A")
            self.assertEqual(len((root / "turbo-nodejs.count").read_text().splitlines()), 1)

            # State B: edit build.mjs and run only build_replay_headless.sh -> player.html=STATE_B
            (root / "common" / "replay-headless" / "build.mjs").write_text("STATE_B", encoding="utf-8")
            subprocess.run(["bash", "showcase/scripts/build_replay_headless.sh"], cwd=root, env=env, check=True)
            self.assertEqual(player.read_text(encoding="utf-8"), "PLAYER:STATE_B")

            # Revert to A and run build_e2e.sh: outer e2e-nodejs-build hits without re-running turbo,
            # yet build_replay_headless.sh runs before it and restores player.html to STATE_A.
            (root / "common" / "replay-headless" / "build.mjs").write_text("STATE_A", encoding="utf-8")
            res = subprocess.run(
                ["bash", "showcase/scripts/build_e2e.sh"],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("e2e-nodejs-build HIT", res.stdout)
            self.assertEqual(len((root / "turbo-nodejs.count").read_text().splitlines()), 1)
            self.assertEqual(player.read_text(encoding="utf-8"), "PLAYER:STATE_A")

    def test_build_e2e_skips_replay_headless_when_managed(self) -> None:
        for with_addon_cache in (True, False):
            with self.subTest(with_addon_cache=with_addon_cache), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                scripts = root / "showcase" / "scripts"
                scripts.mkdir(parents=True)
                shutil.copy2(BUILD_E2E, scripts / "build_e2e.sh")
                _write_exec(
                    scripts / "build_replay_headless.sh",
                    "#!/usr/bin/env bash\necho SHOULD_NOT_BUILD_REPLAY_HEADLESS >&2\nexit 99\n",
                )
                _write_exec(scripts / "build_hogvm.sh", "#!/usr/bin/env bash\nexit 0\n")
                _write_exec(scripts / "build_plugin_transpiler.sh", "#!/usr/bin/env bash\nexit 0\n")
                _write_exec(scripts / "exclusive.sh", '#!/usr/bin/env bash\nshift\nexec "$@"\n')
                _write_exec(
                    scripts / "build_once.sh",
                    "#!/usr/bin/env python3\n"
                    "import subprocess, sys\n"
                    "sep = sys.argv.index('--')\n"
                    "subprocess.run(sys.argv[sep+1:], check=True)\n",
                )
                if with_addon_cache:
                    _write_exec(
                        scripts / "native_addon_cache.py",
                        "#!/usr/bin/env python3\nraise SystemExit(0)\n",
                    )
                fake_bin = root / "fake-bin"
                _write_exec(fake_bin / "pnpm", "#!/usr/bin/env bash\nexit 0\n")
                turbo_log = root / "turbo.log"
                _write_exec(
                    root / "bin" / "turbo",
                    f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> {str(turbo_log)!r}\n",
                )
                stamp = root / "common" / "replay-headless" / "dist" / ".enact-build-key"
                stamp.parent.mkdir(parents=True)
                stamp.write_text("MANAGED_KEY\n", encoding="utf-8")

                env = os.environ.copy()
                env["PATH"] = f"{fake_bin}:{env['PATH']}"
                env["ENACT_REPLAY_HEADLESS_MANAGED"] = "1"
                res = subprocess.run(
                    ["bash", "showcase/scripts/build_e2e.sh"],
                    cwd=root,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(stamp.read_text(encoding="utf-8"), "MANAGED_KEY\n")
                if not with_addon_cache:
                    args = turbo_log.read_text(encoding="utf-8").strip()
                    self.assertIn("--filter=!@posthog/replay-headless", args)
                    self.assertIn("--only", args)
                    self.assertIn("--force", args)

    def test_nodejs_base_and_cdp_build_phase_skips_replay_headless_in_reduced_checkout(self) -> None:
        lines = RUN_NODEJS.read_text(encoding="utf-8").splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith("_has_prebuilt_addons()"))
        end = next(i for i, line in enumerate(lines[start:], start) if line.strip() == "esac")
        build_case = "\n".join(lines[start : end + 1])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Reduced checkout: common/replay-headless/ is completely absent!
            _write_exec(
                root / "showcase" / "scripts" / "build_replay_headless.sh",
                "#!/usr/bin/env bash\necho SHOULD_NOT_RUN >&2\nexit 99\n",
            )
            for rel in (
                "rust/common/hogvm/node/index.node",
                "rust/replay-anonymizer-node/index.node",
                "rust/replay-anonymizer-node/dist/index.js",
                "rust/ai-research/replay-core-v4-node/index.node",
            ):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("ok", encoding="utf-8")

            for comp in ("nodejs_base", "nodejs_cdp"):
                env = os.environ.copy()
                env["ENACT_COMPONENT"] = comp
                res = subprocess.run(
                    ["bash", "-euo", "pipefail", "-c", build_case],
                    cwd=root,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, f"{comp}: {res.stderr}")
                self.assertFalse((root / "common" / "replay-headless").exists())

    def test_every_replay_headless_consumer_component_needs_producer_and_sets_managed_flag(self) -> None:
        text = RUN_NODEJS.read_text(encoding="utf-8")
        lines = text.splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith("_has_prebuilt_addons()"))
        end = next(i for i, line in enumerate(lines[start:], start) if line.strip() == "esac")
        skip_arms = set()
        for line in lines[start : end + 1]:
            s = line.strip()
            if s.startswith("nodejs_") and s.endswith(")"):
                for part in s[:-1].split("|"):
                    skip_arms.add(part.strip())

        checked = 0
        for cue_path in sorted(ENACT_DIR.glob("comp_nodejs_*.cue")):
            cue = cue_path.read_text(encoding="utf-8")
            if "run_nodejs_tests.sh" not in cue:
                continue
            comp_name = cue_path.stem.removeprefix("comp_")
            # comp_nodejs_cdp.cue defines multiple components sharing the skip arms.
            if comp_name in skip_arms:
                continue
            if comp_name == "nodejs_cdp":
                self.assertIn("nodejs_cdp_quarantine_core", skip_arms)
                self.assertIn("nodejs_cdp_quarantine_hog", skip_arms)
                continue
            checked += 1
            self.assertIn('"replay_headless:build"', cue, f"{cue_path.name} must need replay_headless:build")
            self.assertIn(
                'ENACT_REPLAY_HEADLESS_MANAGED: "1"',
                cue,
                f"{cue_path.name} must set ENACT_REPLAY_HEADLESS_MANAGED=1",
            )
        self.assertGreaterEqual(checked, 1)

    def test_nodejs_replay_managed_mode_verifies_without_building_across_all_branches(self) -> None:
        lines = RUN_NODEJS.read_text(encoding="utf-8").splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith("_has_prebuilt_addons()"))
        end = next(i for i, line in enumerate(lines[start:], start) if line.strip() == "esac")
        build_case = "\n".join(lines[start : end + 1])

        def _make_root(td: str, mode: str) -> tuple[Path, Path]:
            root = Path(td)
            rh_log = root / "rh.log"
            _write_exec(
                root / "showcase" / "scripts" / "build_replay_headless.sh",
                f"#!/usr/bin/env bash\necho BUILT >> {str(rh_log)!r}\n",
            )
            _write_exec(root / "showcase" / "scripts" / "exclusive.sh", '#!/usr/bin/env bash\nshift\nexec "$@"\n')
            if mode == "prebuilt":
                for rel in (
                    "rust/common/hogvm/node/index.node",
                    "rust/replay-anonymizer-node/index.node",
                    "rust/replay-anonymizer-node/dist/index.js",
                    "rust/ai-research/replay-core-v4-node/index.node",
                ):
                    p = root / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text("ok", encoding="utf-8")
            elif mode == "addon_cache":
                _write_exec(root / "showcase" / "scripts" / "native_addon_cache.py", "#!/usr/bin/env python3\n")
            elif mode == "turbo":
                _write_exec(
                    root / "bin" / "turbo",
                    f"#!/usr/bin/env bash\necho TURBO >> {str(root / 'turbo.log')!r}\n",
                )
            return root, rh_log

        for mode in ("prebuilt", "addon_cache", "turbo"):
            with self.subTest(mode=mode, case="managed_present"), tempfile.TemporaryDirectory() as td:
                root, rh_log = _make_root(td, mode)
                dist = root / "common" / "replay-headless" / "dist"
                dist.mkdir(parents=True)
                player = dist / "player.html"
                protocol = dist / "protocol.js"
                player.write_text("ok", encoding="utf-8")
                protocol.write_text("ok", encoding="utf-8")
                stamp = dist / ".enact-build-key"
                stamp.write_text("MANAGED\n", encoding="utf-8")
                env = os.environ.copy()
                env["ENACT_COMPONENT"] = "nodejs_replay"
                env["ENACT_REPLAY_HEADLESS_MANAGED"] = "1"
                res = subprocess.run(["bash", "-euo", "pipefail", "-c", build_case], cwd=root, env=env, capture_output=True, text=True)
                if mode == "turbo":
                    self.assertNotEqual(res.returncode, 0)
                    self.assertIn("refusing turbo prepare fallback", res.stderr)
                    self.assertFalse((root / "turbo.log").exists())
                else:
                    self.assertEqual(res.returncode, 0, res.stderr)
                self.assertFalse(rh_log.exists())
                self.assertEqual(player.read_text(encoding="utf-8"), "ok")
                self.assertEqual(protocol.read_text(encoding="utf-8"), "ok")
                self.assertEqual(stamp.read_text(encoding="utf-8"), "MANAGED\n")

            for missing in ("player.html", "protocol.js"):
                with self.subTest(mode=mode, case=f"managed_missing_{missing}"), tempfile.TemporaryDirectory() as td:
                    root, rh_log = _make_root(td, mode)
                    dist = root / "common" / "replay-headless" / "dist"
                    dist.mkdir(parents=True)
                    for fname in ("player.html", "protocol.js"):
                        if fname != missing:
                            (dist / fname).write_text("ok", encoding="utf-8")
                    env = os.environ.copy()
                    env["ENACT_COMPONENT"] = "nodejs_replay"
                    env["ENACT_REPLAY_HEADLESS_MANAGED"] = "1"
                    res = subprocess.run(["bash", "-euo", "pipefail", "-c", build_case], cwd=root, env=env, capture_output=True, text=True)
                    self.assertNotEqual(res.returncode, 0)
                    if mode == "turbo":
                        self.assertIn("refusing turbo prepare fallback", res.stderr)
                        self.assertFalse((root / "turbo.log").exists())
                    else:
                        self.assertIn(missing, res.stderr)
                    self.assertFalse(rh_log.exists())

            with self.subTest(mode=mode, case="unmanaged_builds"), tempfile.TemporaryDirectory() as td:
                root, rh_log = _make_root(td, mode)
                dist = root / "common" / "replay-headless" / "dist"
                dist.mkdir(parents=True)
                stamp = dist / ".enact-build-key"
                stamp.write_text("OLD\n", encoding="utf-8")
                env = os.environ.copy()
                env["ENACT_COMPONENT"] = "nodejs_replay"
                env.pop("ENACT_REPLAY_HEADLESS_MANAGED", None)
                res = subprocess.run(["bash", "-euo", "pipefail", "-c", build_case], cwd=root, env=env, capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(rh_log.read_text(encoding="utf-8").strip(), "BUILT")
                if mode == "turbo":
                    self.assertFalse(stamp.exists())
                else:
                    self.assertTrue(stamp.exists())


if __name__ == "__main__":
    unittest.main()
