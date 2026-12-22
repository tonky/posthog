"""Keep the Rust CI environment watch on jobs that invoke Rust ingestion E2E."""

import json
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
RUST_ENV_SCRIPT = "showcase/scripts/rust_ci_env.sh"
RUST_INGESTION_FLAG = "--rust-ingestion-e2e"


def missing_rust_ingestion_watches(pipeline: dict) -> list[str]:
    return [
        f"{component_name}:{job_name}"
        for component_name, component in pipeline["components"].items()
        if RUST_ENV_SCRIPT not in component.get("watch_paths", [])
        for job_name, job in component.get("jobs", {}).items()
        if any(RUST_INGESTION_FLAG in task["command"] for task in job.get("tasks", []))
    ]


class RustIngestionWatchTest(unittest.TestCase):
    def assert_rust_ingestion_watches(self, pipeline: dict) -> None:
        missing = missing_rust_ingestion_watches(pipeline)
        self.assertFalse(missing, f"Add {RUST_ENV_SCRIPT} to the watches of {', '.join(missing)}")

    def test_resolved_pipeline(self) -> None:
        output = subprocess.check_output(
            ["enve", "cue", "export", "./.enact", "-e", "pipeline"],
            cwd=ROOT,
            text=True,
        )
        pipeline = json.loads(output)
        self.assert_rust_ingestion_watches(pipeline)

        component = pipeline["components"]["nodejs_base"]
        self.assertNotIn(RUST_ENV_SCRIPT, component.get("watch_paths", []))
        task = next(
            task for task in component["jobs"]["test"]["tasks"] if "run_nodejs_tests.sh" in task["command"]
        )
        task["command"] = task["command"].replace(
            "run_nodejs_tests.sh", f"run_nodejs_tests.sh {RUST_INGESTION_FLAG}", 1
        )
        with self.assertRaisesRegex(AssertionError, "nodejs_base:test"):
            self.assert_rust_ingestion_watches(pipeline)
        component.setdefault("watch_paths", []).append(RUST_ENV_SCRIPT)
        self.assert_rust_ingestion_watches(pipeline)


if __name__ == "__main__":
    unittest.main()
