from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('context_layer/selection', 'products.context_layer.backend.presentation.selection:ContextSelectionViewSet', 'context_selection', ['team_id'])
    routers.organizations.register('context_layer', 'products.context_layer.backend.presentation.views:ContextLayerViewSet', 'organization_context_layer', ['organization_id'])
    routers.projects.register('context_layer/agent', 'products.context_layer.backend.presentation.views:ContextLayerAgentViewSet', 'project_context_layer', ['team_id'])
