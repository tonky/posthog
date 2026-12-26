from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('releases', 'products.release.backend.presentation.views:ReleaseViewSet', 'project_releases', ['project_id'])
