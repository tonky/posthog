from posthog.api.routing import RouterRegistry

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('warehouse_suggestions', 'products.warehouse_suggestions.backend.presentation.views:WarehouseSuggestionViewSet', 'project_warehouse_suggestions', ['team_id'])
