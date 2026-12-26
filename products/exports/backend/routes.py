from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('exports', 'products.exports.backend.api.exports:ExportedAssetViewSet', 'project_exports', ['team_id'])
