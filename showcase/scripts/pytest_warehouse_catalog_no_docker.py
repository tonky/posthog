"""Pytest plugin for `py_warehouse_sources_catalog` (daemonless zero-Docker execution).

Marks any collected test whose transitive fixture closure includes `mysql_container`
with `pytest.mark.skip(...)` rather than deselecting it, so:
- mixed files (`test_mysql_source.py`, `test_end_to_end.py`) keep all non-MySQL tests
  runnable (including the 5 config tests in `test_mysql_source.py`), and
- Enact's recorder sees explicit skips rather than unattested deselections.
"""

from __future__ import annotations

import pytest

_SKIP_REASON = "Requires Docker/testcontainers MySQL daemon (absent in daemonless Enact)"
_DOCKER_FIXTURES = frozenset({"mysql_container"})


def _uses_docker_fixture(item: pytest.Item) -> bool:
    # Pytest's `item.fixturenames` already holds the item's resolved transitive fixture closure,
    # so checking it directly avoids following same-named fixtures from unrelated modules.
    return bool(_DOCKER_FIXTURES.intersection(getattr(item, "fixturenames", ())))


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    skip_mark = pytest.mark.skip(reason=_SKIP_REASON)
    for item in items:
        if _uses_docker_fixture(item):
            item.add_marker(skip_mark)
