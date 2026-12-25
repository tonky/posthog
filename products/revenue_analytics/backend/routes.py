from posthog.api.routing import RouterRegistry

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('revenue_analytics/taxonomy', 'products.revenue_analytics.backend.api:RevenueAnalyticsTaxonomyViewSet', 'project_revenue_analytics_taxonomy', ['team_id'])
    routers.projects.register('revenue_analytics/joins', 'products.revenue_analytics.backend.api:RevenueAnalyticsJoinViewSet', 'project_revenue_analytics_joins', ['team_id'])
