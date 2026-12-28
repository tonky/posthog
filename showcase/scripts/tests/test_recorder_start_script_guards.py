from __future__ import annotations

import fnmatch
import json
import re
import subprocess
import unittest
from pathlib import Path

OVERLAY_DIR = Path(__file__).resolve().parents[3]

SCRIPT_RE = re.compile(
    r"(?:\.\./)*((?:showcase|helpers|\.enact)/[\w./-]+\.(?:sh|py|mjs|cjs|js))"
)

# Pre- and around-recording helpers sourced or executed by own-recorder start scripts
# before `enact trace run` starts (or after it exits), keyed by start script.
START_SCRIPT_HELPERS: dict[str, tuple[str, ...]] = {
    "showcase/scripts/run_nodejs_tests.sh": (
        "showcase/scripts/create_test_kafka_topics.mjs",
        "showcase/scripts/snapshot_root.sh",
        "showcase/scripts/test_databases.sh",
        "showcase/scripts/template_lock.sh",
        "showcase/scripts/exclusive.sh",
        "showcase/scripts/build_once.sh",
        "showcase/scripts/build_hogvm.sh",
        "showcase/scripts/jest_clean_attempt_reporter.cjs",
    ),
    "showcase/scripts/run_frontend_tests.sh": (
        "showcase/scripts/jest_clean_attempt_reporter.cjs",
    ),
    "showcase/scripts/agent_vitest.sh": (
        ".enact/vitest/vitest.sh",
    ),
    ".enact/vitest/run_mcp_unit_tests.sh": (
        ".enact/vitest/vitest.sh",
        ".enact/vitest/mcp.noglobal.config.mts",
    ),
    "showcase/scripts/run_collab_pytest.sh": (
        "showcase/scripts/run_sharded_pytest.sh",
    ),
}

# Suite-specific pre-recording helpers gated by ENACT_COMPONENT inside run_nodejs_tests.sh.
SUITE_SPECIFIC_HELPERS: dict[str, tuple[str, ...]] = {
    "nodejs_cdp": ("showcase/scripts/native_addon_cache.py",),
    "nodejs_cdp_quarantine_core": ("showcase/scripts/native_addon_cache.py",),
    "nodejs_cdp_quarantine_hog": ("showcase/scripts/native_addon_cache.py",),
    "nodejs_servers": ("showcase/scripts/native_addon_cache.py",),
    "nodejs_replay": (
        "showcase/scripts/native_addon_cache.py",
        "showcase/scripts/build_replay_headless.sh",
    ),
}


def _load_components() -> dict[str, dict]:
    proc = subprocess.run(
        ["cue", "export", "--out", "json", "-e", "pipeline.components", "./.enact"],
        cwd=OVERLAY_DIR,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def _glob_matches(pattern: str, path: str) -> bool:
    pat = pattern.lstrip("./")
    p = path.lstrip("./")
    if pat == p:
        return True
    if pat.endswith("/**"):
        prefix = pat[:-3]
        return p == prefix or p.startswith(prefix + "/")
    # Convert glob (including **) to regex for accurate matching.
    regex_parts: list[str] = ["^"]
    i = 0
    while i < len(pat):
        if pat[i : i + 3] == "**/":
            regex_parts.append("(?:.+/)?")
            i += 3
        elif pat[i : i + 2] == "**":
            regex_parts.append(".*")
            i += 2
        elif pat[i] == "*":
            regex_parts.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            regex_parts.append("[^/]")
            i += 1
        else:
            regex_parts.append(re.escape(pat[i]))
            i += 1
    regex_parts.append("$")
    return re.match("".join(regex_parts), p) is not None or fnmatch.fnmatchcase(p, pat)


def _transitive_watch_paths(name: str, components: dict[str, dict]) -> list[str]:
    seen: set[str] = set()
    stack = [name]
    patterns: list[str] = []
    while stack:
        cur = stack.pop()
        if cur in seen or cur not in components:
            continue
        seen.add(cur)
        comp = components[cur]
        patterns.extend(comp.get("watch_paths") or [])
        stack.extend(comp.get("depends_on") or [])
    return patterns


def _required_scripts_for_job(comp_name: str, job: dict) -> set[str]:
    scripts: set[str] = set()
    for task in job.get("tasks") or []:
        cmd = task.get("command") or ""
        for match in SCRIPT_RE.findall(cmd):
            if (OVERLAY_DIR / match).exists():
                scripts.add(match)
    expanded = set(scripts)
    for script in list(scripts):
        expanded.update(START_SCRIPT_HELPERS.get(script, ()))
    expanded.update(SUITE_SPECIFIC_HELPERS.get(comp_name, ()))
    return expanded


class RecorderStartScriptGuardsTest(unittest.TestCase):
    def test_own_recorder_start_scripts_and_helpers_are_full_component_and_watched(self) -> None:
        components = _load_components()
        missing_full: list[str] = []
        missing_watch: list[str] = []
        checked_suites = 0

        for comp_name, comp in sorted(components.items()):
            comp_recorder = comp.get("recorder")
            comp_scope = comp.get("target_scope") or {}
            comp_full = list(comp_scope.get("full_component_paths") or [])
            watch_patterns = _transitive_watch_paths(comp_name, components)

            for job_name, job in sorted((comp.get("jobs") or {}).items()):
                if job.get("builds"):
                    continue
                recorder = job.get("recorder", comp_recorder)
                if recorder not in ("own", "own_linux"):
                    continue
                checked_suites += 1
                job_scope = job.get("target_scope") or {}
                full_paths = comp_full + list(job_scope.get("full_component_paths") or [])

                for script in sorted(_required_scripts_for_job(comp_name, job)):
                    if not any(_glob_matches(pat, script) for pat in full_paths):
                        missing_full.append(f"{comp_name}:{job_name} missing full_component_paths entry for {script}")
                    if not any(_glob_matches(pat, script) for pat in watch_patterns):
                        missing_watch.append(f"{comp_name}:{job_name} missing watch_paths/depends_on coverage for {script}")

        self.assertGreater(checked_suites, 50, "expected to audit all own/own_linux suites")
        self.assertEqual(missing_full, [], "Start scripts/helpers missing full_component_paths:\n" + "\n".join(missing_full))
        self.assertEqual(missing_watch, [], "Start scripts/helpers missing watch_paths/depends_on:\n" + "\n".join(missing_watch))

    def test_any_command_invoking_self_tracing_script_is_guarded(self) -> None:
        """Any non-build test job invoking a repo script that runs `enact trace run`
        directly or via a helper must cover that script in `full_component_paths`."""
        components = _load_components()

        def invokes_trace_run(rel_path: str, seen: set[str] | None = None) -> bool:
            seen = set() if seen is None else seen
            if rel_path in seen:
                return False
            seen.add(rel_path)
            fp = OVERLAY_DIR / rel_path
            if not fp.is_file():
                return False
            text = fp.read_text(encoding="utf-8", errors="ignore")
            if "trace run" in text or "enact trace" in text:
                return True
            for sub in SCRIPT_RE.findall(text):
                if invokes_trace_run(sub, seen):
                    return True
            return False

        unprotected: list[str] = []
        for comp_name, comp in sorted(components.items()):
            comp_full = list((comp.get("target_scope") or {}).get("full_component_paths") or [])
            for job_name, job in sorted((comp.get("jobs") or {}).items()):
                if job.get("builds"):
                    continue
                job_full = comp_full + list((job.get("target_scope") or {}).get("full_component_paths") or [])
                for task in job.get("tasks") or []:
                    cmd = task.get("command") or ""
                    # Skip commands that explicitly disable recording (e.g. ENACT_RECORD=off).
                    if "ENACT_RECORD=off" in cmd:
                        continue
                    for script in sorted(set(SCRIPT_RE.findall(cmd))):
                        if invokes_trace_run(script) and not any(_glob_matches(p, script) for p in job_full):
                            unprotected.append(f"{comp_name}:{job_name} invokes self-tracing {script} without full_component_paths")

        self.assertEqual(unprotected, [], "\n".join(unprotected))


if __name__ == "__main__":
    unittest.main()
