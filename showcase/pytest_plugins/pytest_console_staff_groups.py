"""pytest plugin: setting up the test database reads the admin console's staff groups from source,
without importing every product's console module.

`ensure_migration_defaults` creates a Django group per `Owner.staff_group` of a registered panel or
tool. `console.staff_groups()` finds them by importing every contribution module, and with them
most of the products' backends: thousands of files each pytest session loads before its first
test, and which every database test's footprint then holds.

While that command runs inside `django_db_setup`, this plugin answers from the modules' syntax
trees. It reads the declarations it fully understands: a class at the top of its module decorated with
`console.register_panel` or `console.register_tool` whose body sets `owner` once, to None or to a
name bound once at the top of a module to `Owner(...)` with keyword arguments and a literal
`staff_group`, there or in a module it is imported from. Anything else, in any contribution
module, and the command runs the real discovery as without the plugin.

Outside that command `console` is untouched: a test that asks it for panels, tools or groups runs
the real discovery. `posthog/admin/test_console_staff_group_scan.py` compares the scan with the real
`console.staff_groups()`; it loads every contribution module, so a change to any selects it.
"""

import ast
import importlib
import importlib.util
from contextlib import contextmanager
from pathlib import Path

import pytest

SETUP_FIXTURE = "django_db_setup"
COMMAND = "posthog.management.commands.ensure_migration_defaults"
OWNER_MODULE = "posthog.admin.console.panels"
REGISTRY_MODULE = "posthog.admin.console.registry"
REGISTRARS = ("register_panel", "register_tool")


class Unsupported(Exception):
    """A declaration only the real discovery can answer for."""


def _module_path(name: str) -> Path:
    spec = importlib.util.find_spec(name)
    if spec is None or not spec.origin or not spec.origin.endswith(".py"):
        raise Unsupported(f"no source for {name}")
    return Path(spec.origin)


class _Module:
    def __init__(self, name: str, tree: ast.Module):
        self.name = name
        self.tree = tree
        # Every binding of a name anywhere in the module, so a rebound name is never trusted.
        self.stores: dict[str, int] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                self._bind(node.id)
            elif isinstance(node, ast.alias):
                self._bind((node.asname or node.name).split(".")[0])
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self._bind(node.name)
        self.assigned = {
            node.targets[0].id: node.value
            for node in tree.body
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
        }
        self.imported = {
            alias.asname or alias.name: (node.module, alias.name)
            for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module
            for alias in node.names
        }

    def _bind(self, name: str) -> None:
        self.stores[name] = self.stores.get(name, 0) + 1

    def fail(self, why: str, node: ast.AST) -> Unsupported:
        return Unsupported(f"{self.name}:{getattr(node, 'lineno', 0)}: {why}")

    def is_import_of(self, node: ast.AST, module: str, name: str) -> bool:
        return isinstance(node, ast.Name) and self.stores.get(node.id) == 1 and self.imported.get(node.id) == (module, name)


class _Scan:
    def __init__(self, path_of=_module_path):
        self._path_of = path_of
        self._modules: dict[str, _Module] = {}

    def module(self, name: str) -> _Module:
        if name not in self._modules:
            path = self._path_of(name)
            try:
                tree = ast.parse(path.read_bytes(), str(path))
            except (OSError, SyntaxError, ValueError) as error:
                raise Unsupported(f"{name}: {error}") from error
            self._modules[name] = _Module(name, tree)
        return self._modules[name]

    def groups(self, names) -> set[str]:
        found = set()
        for name in names:
            module = self.module(name)
            for owner in self._registered_owners(module):
                group = self._staff_group(module, owner, set())
                if group is not None:
                    found.add(group)
        return found

    def _registered_owners(self, module: _Module):
        decorators = set()
        for node in ast.walk(module.tree):
            if not isinstance(node, ast.ClassDef):
                continue
            registered = [d for d in node.decorator_list if self._registers(module, d)]
            if not registered:
                continue
            if node not in module.tree.body:
                raise module.fail(f"{node.name} is registered below the top level", node)
            decorators.update(map(id, registered))
            values = [
                statement.value
                for statement in node.body
                if (isinstance(statement, ast.Assign) and [ast.unparse(t) for t in statement.targets] == ["owner"])
                or (isinstance(statement, ast.AnnAssign) and ast.unparse(statement.target) == "owner")
            ]
            bindings = sum(
                isinstance(inner, ast.Name) and inner.id == "owner" and isinstance(inner.ctx, ast.Store)
                for statement in node.body
                for inner in ast.walk(statement)
            )
            if len(values) != 1 or bindings != 1 or values[0] is None or len(node.decorator_list) != 1:
                raise module.fail(f"{node.name} doesn't set its owner once, by itself", node)
            yield values[0]
        for node in ast.walk(module.tree):
            if isinstance(node, ast.Attribute) and node.attr in REGISTRARS and id(node) not in decorators:
                raise module.fail(f"{node.attr} is not a class decorator here", node)
        if any(isinstance(node, ast.alias) and node.name == "*" for node in ast.walk(module.tree)):
            raise module.fail("a star import", module.tree)

    def _registers(self, module: _Module, node: ast.AST) -> bool:
        return (
            isinstance(node, ast.Attribute)
            and node.attr in REGISTRARS
            and module.is_import_of(node.value, REGISTRY_MODULE, "console")
        )

    def _staff_group(self, module: _Module, node: ast.AST, seen: set) -> str | None:
        if isinstance(node, ast.Constant) and node.value is None:
            return None
        if not isinstance(node, ast.Name) or module.stores.get(node.id) != 1 or (module.name, node.id) in seen:
            raise module.fail(f"owner {ast.unparse(node)}", node)
        seen.add((module.name, node.id))
        if node.id in module.imported:
            source, name = module.imported[node.id]
            return self._staff_group(self.module(source), ast.Name(name, ast.Load()), seen)
        call = module.assigned.get(node.id)
        if not isinstance(call, ast.Call) or not module.is_import_of(call.func, OWNER_MODULE, "Owner"):
            raise module.fail(f"{node.id} is not an Owner(...) of this module", node)
        if call.args or any(keyword.arg is None for keyword in call.keywords):
            raise module.fail(f"{node.id} passes positional or unpacked arguments", call)
        group = next((k.value for k in call.keywords if k.arg == "staff_group"), ast.Constant(None))
        if not isinstance(group, ast.Constant) or not isinstance(group.value, (str, type(None))):
            raise module.fail(f"{node.id} has a computed staff_group", call)
        return group.value


def scan_staff_groups(module_names, path_of=_module_path) -> set[str]:
    """The staff groups the registered panels and tools of `module_names` name, from source.

    Raises `Unsupported` when any of them needs the real discovery."""
    return _Scan(path_of).groups(module_names)


@contextmanager
def _scanned_groups(console):
    """`console.staff_groups()` answers from source, unless the console is already loaded or a module needs importing."""
    if getattr(console, "_discovered", True) or "staff_groups" in vars(console):
        yield
        return
    try:
        groups = scan_staff_groups(console.contribution_modules())
    except Unsupported as reason:
        print(f"pytest_console_staff_groups: importing the admin console: {reason}")
        yield
        return
    console.staff_groups = lambda: set(groups)
    try:
        yield
    finally:
        del console.staff_groups


@contextmanager
def _command_scans(command_module):
    command = command_module.Command
    original = command.handle

    def handle(self, *args, **options):
        with _scanned_groups(command_module.console):
            return original(self, *args, **options)

    command.handle = handle
    try:
        yield
    finally:
        command.handle = original


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(fixturedef, request):
    if fixturedef.argname != SETUP_FIXTURE or importlib.util.find_spec("posthog") is None:
        return (yield)
    module = importlib.import_module(COMMAND)
    with _command_scans(module):
        return (yield)
