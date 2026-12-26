"""Modules imported while a mock patch is active (pytest_import_under_patch.py): they get the real
object back when the patch ends, and nothing else is touched."""

import os
import sys
import textwrap
import importlib
import subprocess
from pathlib import Path

import pytest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pytest_plugins"))

import pytest_import_under_patch as plugin  # noqa: E402

SOURCE = "iup_source"
VIEW = "iup_view"
FILES = {
    SOURCE: """
        def enabled():
            return "real"

        def other():
            return "other"

        LIMIT = 5
    """,
    VIEW: """
        from iup_source import LIMIT, enabled, enabled as renamed, other

        OWN = True
    """,
    "iup_early": "from iup_source import enabled",
    "test_iup_helper": "from iup_source import enabled",
}


@pytest.fixture(autouse=True)
def modules(tmp_path, monkeypatch):
    for name, text in FILES.items():
        (tmp_path / f"{name}.py").write_text(textwrap.dedent(text))
    monkeypatch.syspath_prepend(str(tmp_path))
    enter, leave = mock._patch.__enter__, mock._patch.__exit__
    plugin.install()
    plugin.rebound.clear()
    plugin._ended.clear()
    yield
    mock._patch.__enter__, mock._patch.__exit__ = enter, leave
    plugin.rebound.clear()
    for name in FILES:
        sys.modules.pop(name, None)


def load_source():
    return importlib.import_module("iup_source")


def load_view():
    return importlib.import_module("iup_view")


def load_early():
    return importlib.import_module("iup_early")


def load_test_helper():
    return importlib.import_module("test_iup_helper")


def test_the_real_function_comes_back_after_the_test_and_not_before():
    with mock.patch(f"{SOURCE}.enabled", return_value="fake"):
        view = load_view()
    assert (view.enabled(), view.renamed(), plugin.rebound) == ("fake", "fake", [])
    plugin.restore_ended()
    assert (view.enabled(), view.renamed(), view.other()) == ("real", "real", "other")
    assert sorted(plugin.rebound) == [f"{VIEW}.enabled", f"{VIEW}.renamed"]


@pytest.mark.parametrize("how", ["start_stop", "stopall", "decorator", "object", "multiple"])
def test_every_way_to_patch_a_module(how):
    seen = {}

    def run(*_args, **_kwargs):
        seen["view"] = load_view()
        seen["during"] = seen["view"].enabled()

    if how in ("start_stop", "stopall"):
        patcher = mock.patch(f"{SOURCE}.enabled", return_value="fake")
        patcher.start()
        run()
        patcher.stop() if how == "start_stop" else mock.patch.stopall()
    elif how == "decorator":
        mock.patch(f"{SOURCE}.enabled", return_value="fake")(run)()
    elif how == "object":
        with mock.patch.object(load_source(), "enabled", return_value="fake"):
            run()
    else:
        with mock.patch.multiple(SOURCE, enabled=mock.Mock(return_value="fake"), other=mock.DEFAULT):
            run()
    plugin.restore_ended()
    assert seen["during"] == "fake"
    assert (seen["view"].enabled(), seen["view"].other()) == ("real", "other")


def test_an_inner_patch_ends_while_the_outer_one_goes_on():
    outer = mock.patch(f"{SOURCE}.enabled", return_value="outer")
    outer.start()
    with mock.patch(f"{SOURCE}.enabled", return_value="inner"):
        view = load_view()
    plugin.restore_ended()
    assert view.enabled() == "outer"
    outer.stop()
    plugin.restore_ended()
    assert view.enabled() == "real"


def test_the_real_object_comes_back_when_the_test_raises():
    with pytest.raises(ValueError):
        with mock.patch(f"{SOURCE}.enabled", return_value="fake"):
            view = load_view()
            raise ValueError
    plugin.restore_ended()
    assert view.enabled() == "real"


def test_a_plain_function_as_the_replacement():
    with mock.patch(f"{SOURCE}.enabled", lambda: "fake"):
        view = load_view()
    plugin.restore_ended()
    assert view.enabled() == "real"


def test_a_shared_value_is_left_alone():
    with mock.patch(f"{SOURCE}.LIMIT", True):
        view = load_view()
    plugin.restore_ended()
    assert (view.OWN, plugin.rebound) == (True, [])


def test_a_module_imported_before_the_patch_is_left_alone():
    early = load_early()
    early.enabled = keep = mock.Mock()
    with mock.patch(f"{SOURCE}.enabled", keep):
        load_view()
    plugin.restore_ended()
    assert early.enabled is keep


def test_a_test_module_may_keep_the_mock():
    with mock.patch(f"{SOURCE}.enabled", return_value="fake"):
        helper = load_test_helper()
    plugin.restore_ended()
    assert helper.enabled() == "fake"


def test_a_module_that_was_given_its_own_mock_is_left_alone():
    with mock.patch(f"{SOURCE}.enabled", return_value="source"):
        view = load_view()
    own = view.enabled = mock.Mock(return_value="own")
    plugin.restore_ended()
    assert view.enabled is own


def test_installing_twice_wraps_once():
    wrapped = mock._patch.__enter__
    plugin.install()
    assert mock._patch.__enter__ is wrapped


ORDER = """
    from unittest import mock


    @mock.patch("iup_source.enabled", return_value="fake")
    def test_a_first_import_under_the_patch(_flag):
        import iup_view

        assert iup_view.enabled() == "fake"


    def test_b_the_view_later():
        import iup_view

        assert iup_view.enabled() == "real"
"""


CLASSES = """
    from unittest import TestCase, mock


    class TestA(TestCase):
        @classmethod
        def setUpClass(cls):
            super().setUpClass()
            patcher = mock.patch("iup_source.enabled", return_value="class")
            patcher.start()
            cls.addClassCleanup(patcher.stop)

        @mock.patch("iup_source.enabled", return_value="method")
        def test_1_first_import_under_both(self, _flag):
            import iup_view

            assert iup_view.enabled() == "method"

        def test_2_the_class_patch_goes_on(self):
            import iup_view

            assert iup_view.enabled() == "class"


    class TestB(TestCase):
        def test_the_next_class_sees_the_real_function(self):
            import iup_view

            assert iup_view.enabled() == "real"
"""


def run_pytest(tmp_path, text, with_plugin):
    (tmp_path / "test_order.py").write_text(textwrap.dedent(text))
    plugins = str(Path(plugin.__file__).parent)
    args = ["-p", "pytest_import_under_patch"] if with_plugin else []
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--noconftest",
            "-c",
            "/dev/null",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:django",
            f"--rootdir={tmp_path}",
            *args,
            str(tmp_path / "test_order.py"),
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([plugins, str(tmp_path)]), "PYTEST_ADDOPTS": ""},
    )


@pytest.mark.parametrize(
    ("text", "with_plugin", "code", "line"),
    [
        (ORDER, True, 0, "2 passed"),
        (ORDER, False, 1, "1 failed, 1 passed"),
        (CLASSES, True, 0, "3 passed"),
        (CLASSES, False, 1, "2 failed, 1 passed"),
    ],
    ids=["order", "order-control", "classes", "classes-control"],
)
def test_in_a_real_pytest_run(tmp_path, text, with_plugin, code, line):
    run = run_pytest(tmp_path, text, with_plugin)
    assert run.returncode == code, run.stdout + run.stderr
    assert line in run.stdout
    assert ("got the real object back: iup_view.enabled, iup_view.renamed" in run.stdout) is with_plugin
