from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('logs', 'products.logs.backend.presentation.views.api:LogsViewSet', 'project_logs', ['team_id'])
    routers.projects.register('logs/anomalies', 'products.logs.backend.presentation.views.anomalies_api:LogsAnomalyScanViewSet', 'project_logs_anomalies', ['team_id'])
    routers.projects.register('logs/loki', 'products.logs.backend.presentation.views.loki_api:LokiQueryViewSet', 'project_logs_loki', ['team_id'])
    routers.projects.register('logs/natural_language_query', 'products.logs.backend.presentation.views.natural_language_api:LogsNaturalLanguageQueryViewSet', 'project_logs_natural_language_query', ['team_id'])
    routers.projects.register('logs/alerts', 'products.logs.backend.presentation.views.alerts_api:LogsAlertViewSet', 'project_logs_alerts', ['team_id'])
    routers.projects.register('logs/sampling_rules', 'products.logs.backend.presentation.views.sampling_api:LogsSamplingRuleViewSet', 'project_logs_sampling_rules', ['team_id'])
    routers.projects.register('logs/retention_rules', 'products.logs.backend.presentation.views.retention_api:LogsRetentionRuleViewSet', 'project_logs_retention_rules', ['team_id'])
    routers.projects.register('logs/metric_rules', 'products.logs.backend.presentation.views.metric_rules_api:LogsMetricRuleViewSet', 'project_logs_metric_rules', ['team_id'])
    routers.projects.register('logs/views', 'products.logs.backend.presentation.views.views_api:LogsViewViewSet', 'project_logs_views', ['team_id'])
    routers.projects.register('logs/explainLogWithAI', 'products.logs.backend.presentation.views.explain:LogExplainViewSet', 'project_logs_explain_with_ai', ['team_id'])
    routers.projects.register('logs/signing_secret', 'products.logs.backend.presentation.views.signing_secret_api:LogsSigningSecretViewSet', 'project_logs_signing_secret', ['team_id'])
