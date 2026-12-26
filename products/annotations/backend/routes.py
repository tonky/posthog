from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('annotations', 'products.annotations.backend.presentation.views.annotation:AnnotationsViewSet', 'project_annotations', ['project_id'])
    routers.projects.register('change_feed', 'products.annotations.backend.presentation.views.change_feed:ChangeFeedViewSet', 'project_change_feed', ['project_id'])
