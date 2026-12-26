from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    insights_router = routers.projects.register('insights', 'products.product_analytics.backend.presentation.insight:InsightViewSet', 'project_insights', ['team_id'])
    insights_router.register('sharing', 'posthog.api.sharing:SharingConfigurationViewSet', 'project_insight_sharing', ['team_id', 'insight_id'])
    insights_router.register('explanations', 'products.product_analytics.backend.presentation.insight_explanation:InsightExplanationViewSet', 'project_insight_explanations', ['team_id', 'insight_id'])
    insights_router.register('thresholds', 'products.alerts.backend.presentation.views.alert:ThresholdViewSet', 'project_insight_thresholds', ['team_id', 'insight_id'])
    routers.projects.register('insight_variables', 'products.product_analytics.backend.presentation.insight_variable:InsightVariableViewSet', 'project_insight_variables', ['team_id'])
    routers.projects.register('paths_v2', 'products.product_analytics.backend.presentation.paths_v2:PathsV2ViewSet', 'project_paths_v2', ['team_id'])
    routers.projects.register('events_retention', 'products.product_analytics.backend.presentation.events_retention:EventsRetentionViewSet', 'project_events_retention', ['team_id'])
    routers.organizations.register('events_retention_setting', 'products.product_analytics.backend.presentation.events_retention:OrganizationEventsRetentionViewSet', 'organization_events_retention_setting', ['organization_id'])
