"""build_host_udfs.sh keeps its cargo output out of posthog/user_scripts, and moves an old one
aside without deleting it, also when the binaries are already up to date.
"""

import os
import platform
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[3] / "infra/clickhouse/build_host_udfs.sh"


@unittest.skipUnless(platform.system() == "Darwin", "the script does nothing on Linux")
class HostUdfBuildDirTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for path in ("clickhouse-udfs/util", "funnel-udf", "posthog/user_scripts", "infra/clickhouse", "bin"):
            (self.root / path).mkdir(parents=True)
        shutil.copy(SCRIPT, self.root / "infra/clickhouse")
        # `go build -o <file>` and `cargo build --target-dir <dir>` that only write their output.
        self.tool("go", 'while [ "$1" != -o ]; do shift; done; echo go >"$2"; chmod +x "$2"')
        self.tool(
            "cargo",
            'while [ "$1" != --target-dir ]; do shift; done; mkdir -p "$2/release"; '
            'echo cargo >"$2/release/funnels"; chmod +x "$2/release/funnels"; echo built >>"$BUILDS"',
        )

    def tool(self, name: str, body: str) -> None:
        path = self.root / "bin" / name
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def build(self) -> int:
        builds = self.root / "builds"
        env = {**os.environ, "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}", "BUILDS": str(builds)}
        subprocess.run(["bash", str(self.root / "infra/clickhouse/build_host_udfs.sh")], env=env, check=True)
        return len(builds.read_text().splitlines())

    def test_builds_outside_user_scripts_and_moves_the_old_directory_aside(self) -> None:
        scripts, state = self.root / "posthog/user_scripts", self.root / ".enact/state/clickhouse"
        self.assertEqual(self.build(), 1)
        self.assertTrue((state / "funnel-udf-target/release/funnels").is_file())
        self.assertFalse((scripts / "funnel-udf-target").exists())

        for content in ("first", "second"):
            (scripts / "funnel-udf-target").mkdir()
            (scripts / "funnel-udf-target/keep").write_text(content)
            self.assertEqual(self.build(), 1, "up to date: nothing is built again")
            self.assertFalse((scripts / "funnel-udf-target").exists())
        kept = {path.read_text() for path in state.glob("old-funnel-udf-target.*/funnel-udf-target/keep")}
        self.assertEqual(kept, {"first", "second"})


if __name__ == "__main__":
    unittest.main()
