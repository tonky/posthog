from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('data_modeling_usage', 'products.data_modeling.backend.presentation.views.usage:ModelUsageViewSet', 'project_data_modeling_usage', ['team_id'])
    routers.projects.register('data_modeling_nodes', 'products.data_modeling.backend.presentation.views.node:NodeViewSet', 'project_data_modeling_nodes', ['team_id'])
    routers.projects.register('data_modeling_edges', 'products.data_modeling.backend.presentation.views.edge:EdgeViewSet', 'project_data_modeling_edges', ['team_id'])
