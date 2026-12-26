from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('ml_inference/decisions', 'products.ml_inference.backend.presentation.views:DecisionViewSet', 'project_ml_inference_decisions', ['team_id'])
