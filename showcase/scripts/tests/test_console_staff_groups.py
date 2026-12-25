"""The admin console's staff groups read from source (pytest_console_staff_groups.py): the
declarations the scan understands, each kind it hands to the real discovery, and that the console
is answered from source only while the command runs. Needs neither Django nor PostHog.
"""

import sys
import tempfile
import textwrap
import types
import unittest
from pathlib import Path

PLUGINS = Path(__file__).resolve().parents[2] / "pytest_plugins"
sys.path.insert(0, str(PLUGINS))

import pytest_console_staff_groups as plugin  # noqa: E402

HEAD = """
from posthog.admin.console.panels import Owner, Panel
from posthog.admin.console.registry import console
"""
PANEL = """
@console.register_panel
class P(Panel):
    owner = TEAM
"""


class ScanTest(unittest.TestCase):
    def scan(self, *names: str, **modules: str) -> set[str]:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for name, source in modules.items():
            (Path(directory.name) / f"{name}.py").write_text(source)

        def path_of(name: str) -> Path:
            path = Path(directory.name) / f"{name.removeprefix('app.')}.py"
            if not path.is_file():
                raise plugin.Unsupported(name)
            return path

        return plugin.scan_staff_groups([f"app.{name}" for name in names], path_of)

    def test_reads_what_registered_panels_and_tools_use(self) -> None:
        team = 'TEAM = Owner(name="T", crest="t", staff_group="T Team")\n'
        cases = {
            "literal group": (HEAD + team + PANEL, {"T Team"}),
            "tool": (HEAD + team + PANEL.replace("register_panel", "register_tool"), {"T Team"}),
            "annotated owner": (HEAD + team + PANEL.replace("owner =", "owner: Owner | None ="), {"T Team"}),
            "no group": (HEAD + 'TEAM = Owner(name="T", crest="t")\n' + PANEL, set()),
            "group None": (HEAD + 'TEAM = Owner(name="T", crest="t", staff_group=None)\n' + PANEL, set()),
            "owner None": (HEAD + PANEL.replace("TEAM", "None"), set()),
            "unused owner": (HEAD + team, set()),
            "imported owner": (HEAD + "from app.b import TEAM\n" + PANEL, {"B Team"}),
            "renamed import": (HEAD + "from app.b import TEAM as OTHER\n" + PANEL.replace("TEAM", "OTHER"), {"B Team"}),
        }
        for name, (source, want) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.scan("a", a=source, b=HEAD + team.replace("T Team", "B Team")), want)

    def test_hands_anything_else_to_the_real_discovery(self) -> None:
        team = 'TEAM = Owner(name="T", crest="t", staff_group="T Team")\n'
        cases = {
            "positional group": HEAD + 'TEAM = Owner("T", "t", "T Team")\n' + PANEL,
            "unpacked arguments": HEAD + 'TEAM = Owner(**{"staff_group": "T Team"})\n' + PANEL,
            "computed group": HEAD + 'TEAM = Owner(name="T", crest="t", staff_group="T" + " Team")\n' + PANEL,
            "rebound owner": HEAD + team + team + PANEL,
            "rebound in a function": HEAD + team + "def f():\n    global TEAM\n    TEAM = None\n" + PANEL,
            "owner built in the class": HEAD + PANEL.replace("TEAM", 'Owner(name="T", crest="t")'),
            "inherited owner": HEAD + team + PANEL.replace("owner = TEAM", "key = 'k'"),
            "owner set twice": HEAD + team + PANEL + "    owner = None\n",
            "conditional owner": HEAD + team + PANEL.replace("    owner = TEAM", "    if True:\n        owner = TEAM"),
            "registered in a condition": HEAD + team + "if False:\n" + textwrap.indent(PANEL.strip(), "    ") + "\n",
            "registered in a function": HEAD + team + "def f():\n" + textwrap.indent(PANEL.strip(), "    ") + "\n",
            "another decorator": HEAD + team + PANEL.replace("class P", "@other\nclass P"),
            "registered by a call": HEAD + team + "class P(Panel):\n    owner = TEAM\nconsole.register_panel(P)\n",
            "registered under another name": HEAD + team + "r = console.register_panel\n@r\nclass P(Panel):\n    owner = TEAM\n",
            "another console": HEAD.replace("import console", "import console as c") + "console = c\n" + team + PANEL,
            "another Owner": HEAD.replace("import Owner, Panel", "import Panel") + "def Owner(**k): ...\n" + team + PANEL,
            "star import": HEAD + "from app.b import *\n" + team + PANEL,
            "relative import": HEAD + "from .b import TEAM\n" + PANEL,
            "import cycle": HEAD + "from app.a import TEAM\n" + PANEL,
            "missing module": HEAD + "from app.gone import TEAM\n" + PANEL,
            "syntax error": "def",
        }
        for name, source in cases.items():
            with self.subTest(name), self.assertRaises(plugin.Unsupported):
                self.scan("a", a=source, b="")


class Console:
    def __init__(self) -> None:
        self._discovered = False

    def staff_groups(self) -> set[str]:
        self._discovered = True
        return {"discovered"}

    def contribution_modules(self) -> list[str]:
        return []


class CommandTest(unittest.TestCase):
    def command(self, console: Console, seen: list, error: Exception | None = None) -> types.SimpleNamespace:
        class Command:
            def handle(self, *args, **options):
                seen.append(console.staff_groups())
                if error:
                    raise error

        return types.SimpleNamespace(Command=Command, console=console)

    def test_scans_only_while_the_command_runs(self) -> None:
        console, seen = Console(), []
        module = self.command(console, seen)
        handle = module.Command.handle
        with plugin._command_scans(module):
            module.Command().handle()
            self.assertFalse(console._discovered)
            self.assertNotIn("staff_groups", vars(console))
        self.assertEqual(seen, [set()])
        self.assertIs(module.Command.handle, handle)
        self.assertEqual(console.staff_groups(), {"discovered"})

    def test_restores_the_console_when_the_command_fails(self) -> None:
        console = Console()
        module = self.command(console, [], RuntimeError("boom"))
        handle = module.Command.handle
        with self.assertRaises(RuntimeError), plugin._command_scans(module):
            module.Command().handle()
        self.assertNotIn("staff_groups", vars(console))
        self.assertIs(module.Command.handle, handle)

    def test_a_loaded_console_or_an_unsupported_module_uses_the_real_discovery(self) -> None:
        loaded, unsupported = Console(), Console()
        loaded._discovered = True
        unsupported.contribution_modules = lambda: ["no_such_module_for_the_scan"]
        for console in (loaded, unsupported):
            seen: list = []
            module = self.command(console, seen)
            with plugin._command_scans(module):
                module.Command().handle()
            self.assertEqual(seen, [{"discovered"}])


if __name__ == "__main__":
    unittest.main()
