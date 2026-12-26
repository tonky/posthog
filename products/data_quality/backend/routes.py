from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('data_quality_checks', 'products.data_quality.backend.presentation.views:DataQualityCheckViewSet', 'project_data_quality_checks', ['team_id'])
    routers.projects.register('data_quality_runs', 'products.data_quality.backend.presentation.views:DataQualityRunViewSet', 'project_data_quality_runs', ['team_id'])
