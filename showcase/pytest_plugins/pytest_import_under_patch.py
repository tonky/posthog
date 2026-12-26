"""pytest plugin: a module first imported while a `unittest.mock` patch was active gets the real
object back once the test is over.

`from posthog.permissions import posthog_feature_flag_enabled` binds whatever the source module
holds at that moment. When a test patches the function at its source and makes the process's first
request, Django loads the views inside the patch: each view that imports the function by name keeps
the mock for the rest of the process, and a later test of that view fails or passes for the wrong
reason. Which test comes first depends on the selection and on how the shards are cut.

After each test's teardown, every patch of a module's attribute that has ended is looked at: the
modules imported since that patch began are searched for names that still hold exactly the patched
object, and those get what the source holds now. The test itself sees no difference. Test modules
are left out, because they may keep a mock on purpose. A replacement that isn't a mock counts only
under the patched name and when it is callable: small values such as `True` are shared by everyone.

Not covered: `monkeypatch`, a module that was reloaded in place, and copies made at import time
(a decorator, a class attribute).

Repository-neutral. It wraps `unittest.mock._patch.__enter__` and `__exit__`; a patch without a new
import costs one look at the end of `sys.modules`.
"""

from __future__ import annotations

import re
import sys
from types import ModuleType
from typing import NamedTuple

from unittest import mock

try:
    import pytest
except ImportError:  # pragma: no cover - pure unit tests without pytest installed
    pytest = None  # type: ignore[assignment]

_MISSING = object()
_STATE = "_enact_import_under_patch"
_TEST_MODULE = re.compile(r"(^|\.)(tests?|test_[^.]*|[^.]*_test|conftest)(\.|$)")


class _Patch(NamedTuple):
    last_before: str | None
    target: ModuleType
    attribute: str
    fake: object


_ended: list[_Patch] = []
rebound: list[str] = []


def _last_module() -> str | None:
    return next(reversed(sys.modules), None)


def _new_modules(last_before: str | None) -> list[tuple[str, ModuleType]]:
    """The non-test modules imported after `last_before`, or all of them when it is gone."""
    found = []
    for name in reversed(list(sys.modules)):
        if name == last_before:
            break
        module = sys.modules.get(name)
        if isinstance(module, ModuleType) and not _TEST_MODULE.search(name):
            found.append((name, module))
    return found


def _holds(name: str, value: object, patch: _Patch) -> bool:
    if value is not patch.fake:
        return False
    return isinstance(patch.fake, mock.NonCallableMock) or (name == patch.attribute and callable(patch.fake))


def _restore(patch: _Patch) -> None:
    current = getattr(patch.target, patch.attribute, _MISSING)
    if current is _MISSING or current is patch.fake:
        return
    for module_name, module in _new_modules(patch.last_before):
        if module is patch.target:
            continue
        for name, value in list(vars(module).items()):
            if _holds(name, value, patch):
                setattr(module, name, current)
                rebound.append(f"{module_name}.{name}")


def restore_ended() -> None:
    while _ended:
        _restore(_ended.pop(0))


def install() -> None:
    enter, leave = mock._patch.__enter__, mock._patch.__exit__
    if getattr(enter, _STATE, False):
        return

    def entered(self):
        last_before = _last_module()
        result = enter(self)
        target = getattr(self, "target", None)
        if isinstance(target, ModuleType):
            fake = getattr(target, self.attribute, _MISSING)
            setattr(self, _STATE, _Patch(last_before, target, self.attribute, fake))
        return result

    def left(self, *exc_info):
        patch = self.__dict__.pop(_STATE, None)
        if patch is not None and _last_module() != patch.last_before:
            _ended.append(patch)
        return leave(self, *exc_info)

    setattr(entered, _STATE, True)
    mock._patch.__enter__, mock._patch.__exit__ = entered, left


def pytest_configure(config):
    install()


if pytest is not None:

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_teardown():
        try:
            return (yield)
        finally:
            restore_ended()


def pytest_terminal_summary(terminalreporter):
    if rebound:
        more = f" and {len(rebound) - 20} more" if len(rebound) > 20 else ""
        terminalreporter.write_line(
            f"pytest_import_under_patch: {len(rebound)} name(s) imported during a patch got the real object back: "
            f"{', '.join(rebound[:20])}{more}"
        )
