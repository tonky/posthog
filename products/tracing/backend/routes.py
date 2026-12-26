from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('tracing/spans', 'products.tracing.backend.presentation.views:SpansViewSet', 'project_tracing_spans', ['team_id'])
    routers.projects.register('tracing/views', 'products.tracing.backend.presentation.views_api:TracingViewViewSet', 'project_tracing_views', ['team_id'])
    routers.projects.register('tracing/retention_rules', 'products.tracing.backend.presentation.retention_api:TracingRetentionRuleViewSet', 'project_tracing_retention_rules', ['team_id'])
