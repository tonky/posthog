import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SETUP_PYTHON_SH = Path(__file__).resolve().parents[1] / "setup_python.sh"


def _extract_relocated_helper() -> str:
    text = SETUP_PYTHON_SH.read_text(encoding="utf-8")
    assert "find \"$WORK_VENV\" -name '*.pth'" not in text, "blanket .pth deletion must be removed"
    start = text.index("import glob, json, os, sys")
    end = text.index("\nPY\n", start)
    return text[start:end]


class TestVenvRelocatedEditables(unittest.TestCase):
    def test_non_editable_pth_survives_and_finder_editable_detected(self) -> None:
        helper_src = _extract_relocated_helper()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "checkout"
            repo.mkdir()
            other_repo = root / "producer-checkout"
            other_repo.mkdir()

            sp = root / "venv" / "lib" / "python3.14" / "site-packages"
            sp.mkdir(parents=True)

            # 1. Third-party non-editable .pth must survive untouched
            third_party_pth = sp / "_virtualenv.pth"
            third_party_bytes = b"import _virtualenv\n"
            third_party_pth.write_bytes(third_party_bytes)

            # 2. Relocated editable whose .pth only imports a finder (no producer path in .pth)
            (sp / "__editable__.hogli-0.2.0.pth").write_text("import __editable___hogli_0_2_0_finder; __editable___hogli_0_2_0_finder.install()\n", encoding="utf-8")
            reloc_info = sp / "hogli-0.2.0.dist-info"
            reloc_info.mkdir()
            (reloc_info / "METADATA").write_text("Metadata-Version: 2.1\nName: hogli\nVersion: 0.2.0\n\n", encoding="utf-8")
            (reloc_info / "direct_url.json").write_text(
                json.dumps({"url": f"file://{other_repo}/tools/hogli", "dir_info": {"editable": True}}),
                encoding="utf-8",
            )

            # 3. Local editable already inside current checkout must NOT be flagged
            local_info = sp / "owners_yaml-0.3.0.dist-info"
            local_info.mkdir()
            (local_info / "METADATA").write_text("Metadata-Version: 2.1\nName: owners-yaml\nVersion: 0.3.0\n\n", encoding="utf-8")
            (local_info / "direct_url.json").write_text(
                json.dumps({"url": f"file://{repo}/packages/owners-yaml", "dir_info": {"editable": True}}),
                encoding="utf-8",
            )

            proc = subprocess.run(
                [sys.executable, "-c", helper_src, str(root / "venv"), str(repo)],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.stdout.strip().splitlines(), ["hogli"])
            self.assertEqual(third_party_pth.read_bytes(), third_party_bytes)


if __name__ == "__main__":
    unittest.main()
