from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('metrics', 'products.metrics.backend.presentation.api:MetricsViewSet', 'project_metrics', ['team_id'])
    routers.projects.register('metrics/prometheus', 'products.metrics.backend.presentation.prometheus_api:PrometheusQueryViewSet', 'project_metrics_prometheus', ['team_id'])
    routers.projects.register('metrics/dashboard_imports', 'products.metrics.backend.presentation.dashboard_import_api:MetricsDashboardImportViewSet', 'project_metrics_dashboard_imports', ['team_id'])
    routers.projects.register('metrics/suggested_dashboards', 'products.metrics.backend.presentation.suggested_dashboards_api:MetricsSuggestedDashboardViewSet', 'project_metrics_suggested_dashboards', ['team_id'])
    routers.projects.register('metrics/dashboard_templates', 'products.metrics.backend.presentation.suggested_dashboards_api:MetricsDashboardTemplateViewSet', 'project_metrics_dashboard_templates', ['team_id'])
    routers.projects.register('metrics/recording_rules', 'products.metrics.backend.presentation.recording_rules_api:MetricsRecordingRuleViewSet', 'project_metrics_recording_rules', ['team_id'])
