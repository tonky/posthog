from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('data_catalog/metrics', 'products.data_catalog.backend.presentation.views:MetricViewSet', 'environment_data_catalog_metrics', ['team_id'])
    routers.projects.register('data_catalog/certifications', 'products.data_catalog.backend.presentation.views:CertificationViewSet', 'environment_data_catalog_certifications', ['team_id'])
    routers.projects.register('data_catalog/relationship_proposals', 'products.data_catalog.backend.presentation.views:RelationshipProposalViewSet', 'environment_data_catalog_relationship_proposals', ['team_id'])
    routers.projects.register('data_catalog/usage', 'products.data_catalog.backend.presentation.views:UsageSnapshotViewSet', 'environment_data_catalog_usage', ['team_id'])
    routers.projects.register('data_catalog/metric_suggestions', 'products.data_catalog.backend.presentation.views:MetricSuggestionViewSet', 'project_data_catalog_metric_suggestions', ['team_id'])
    routers.projects.register('data_catalog', 'products.data_catalog.backend.presentation.views:CatalogViewSet', 'environment_data_catalog', ['team_id'])
    routers.projects.register('data_catalog', 'products.data_catalog.backend.presentation.views:CatalogAttentionViewSet', 'environment_data_catalog_attention', ['team_id'])
