from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('early_access_feature', 'products.early_access_features.backend.api:EarlyAccessFeatureViewSet', 'project_early_access_feature', ['project_id'])
