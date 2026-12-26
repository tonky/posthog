from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    autoresearch_router = routers.projects.register('autoresearch', 'products.autoresearch.backend.presentation.views.views:AutoresearchPipelineViewSet', 'project_autoresearch_pipelines', ['project_id'])
    autoresearch_router.register('models', 'products.autoresearch.backend.presentation.views.views:AutoresearchModelViewSet', 'project_autoresearch_models', ['project_id', 'pipeline_id'])
    autoresearch_router.register('runs', 'products.autoresearch.backend.presentation.views.views:AutoresearchRunViewSet', 'project_autoresearch_runs', ['project_id', 'pipeline_id'])
    autoresearch_router.register('training_runs', 'products.autoresearch.backend.presentation.views.views:AutoresearchTrainingRunViewSet', 'project_autoresearch_training_runs', ['project_id', 'pipeline_id'])
    autoresearch_router.register('suggestions', 'products.autoresearch.backend.presentation.views.views:AutoresearchSuggestionViewSet', 'project_autoresearch_suggestions', ['project_id', 'pipeline_id'])
