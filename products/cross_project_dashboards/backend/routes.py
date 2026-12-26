from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    dashboards_router = routers.organizations.register('cross_project_dashboards', 'products.cross_project_dashboards.backend.presentation.views:CrossProjectDashboardViewSet', 'organization_cross_project_dashboards', ['organization_id'])
    dashboards_router.register('tiles', 'products.cross_project_dashboards.backend.presentation.views:CrossProjectDashboardTileViewSet', 'organization_cross_project_dashboard_tiles', ['organization_id', 'dashboard_id'])
