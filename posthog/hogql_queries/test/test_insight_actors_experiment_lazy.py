import sys
import subprocess


def _run_cold(code: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, (
        f"cold subprocess failed:\nSTDOUT:\n{result.stdout[-1500:]}\nSTDERR:\n{result.stderr[-2000:]}"
    )


def test_insight_actors_import_does_not_load_experiments_queries() -> None:
    _run_cold(
        """
import os, sys
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "posthog.settings")
import django
django.setup()
from posthog.hogql_queries.insight_actors_query_runner import InsightActorsQueryRunner  # noqa: F401
assert "products.experiments.backend.facade.queries" not in sys.modules
assert "products.experiments.backend.hogql_queries.experiment_query_runner" not in sys.modules
"""
    )


def test_direct_experiment_query_runner_without_facade_queries_loaded() -> None:
    _run_cold(
        """
import os, sys
from unittest.mock import MagicMock
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "posthog.settings")
import django
django.setup()
from posthog.hogql_queries.insight_actors_query_runner import InsightActorsQueryRunner
from posthog.schema import (
    ExperimentActorsQuery,
    ExperimentMeanMetric,
    ExperimentQuery,
    HogQLQueryModifiers,
    PersonsOnEventsMode,
)
from products.experiments.backend.hogql_queries.experiment_query_runner import ExperimentQueryRunner

assert "products.experiments.backend.facade.queries" not in sys.modules

exp_query = ExperimentQuery(
    experiment_id=1,
    metric=ExperimentMeanMetric(source={"kind": "EventsNode", "event": "$pageview"}),
)
actors_query = ExperimentActorsQuery(source=exp_query)
runner = InsightActorsQueryRunner(
    query=actors_query,
    team=MagicMock(modifiers=None),
    modifiers=HogQLQueryModifiers(
        personsOnEventsMode=PersonsOnEventsMode.PERSON_ID_OVERRIDE_PROPERTIES_ON_EVENTS,
        useNewEventsSchema=False,
    ),
)

fake_exp_runner = MagicMock(spec=ExperimentQueryRunner)
fake_exp_runner.group_type_index = 2
sentinel_ast = MagicMock()
fake_exp_runner.to_actors_query.return_value = sentinel_ast
runner.__dict__["source_runner"] = fake_exp_runner

assert runner.group_type_index == 2
assert runner.to_query() is sentinel_ast
assert fake_exp_runner.actors_query is actors_query
fake_exp_runner.to_actors_query.assert_called_once_with()
assert "products.experiments.backend.facade.queries" not in sys.modules
"""
    )
