from typing import Any

from posthog.api.routing import RouterRegistry, lazy_routes
from posthog.settings import EE_AVAILABLE

__all__ = ["register_routes", "web_experiments"]  # noqa: F822


def __getattr__(name: str) -> Any:
    if name == "web_experiments":
        from products.experiments.backend.presentation.web_experiments import web_experiments  # noqa: PLC0415

        return web_experiments
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register(
        "web_experiments",
        "products.experiments.backend.presentation.web_experiments:WebExperimentViewSet",
        "web_experiments",
        ["project_id"],
    )
    if not EE_AVAILABLE:
        return
    routers.projects.register(
        "experiments",
        "products.experiments.backend.presentation.views:EnterpriseExperimentsViewSet",
        "project_experiments",
        ["project_id"],
    )
    routers.projects.register(
        "experiment_holdouts",
        "ee.clickhouse.views.experiment_holdouts:ExperimentHoldoutViewSet",
        "project_experiment_holdouts",
        ["project_id"],
    )
    routers.projects.register(
        "experiment_saved_metrics",
        "products.experiments.backend.presentation.saved_metrics:ExperimentSavedMetricViewSet",
        "project_experiment_saved_metrics",
        ["project_id"],
    )
