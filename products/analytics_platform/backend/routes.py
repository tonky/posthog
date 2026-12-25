from posthog.api.routing import RouterRegistry

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('precompute_debug', 'products.analytics_platform.backend.api.precompute_debug:PrecomputeDebugViewSet', 'project_precompute_debug', ['team_id'])
