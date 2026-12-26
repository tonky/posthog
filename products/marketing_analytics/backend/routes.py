from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('marketing_analytics', 'products.marketing_analytics.backend.api:MarketingAnalyticsViewSet', 'project_marketing_analytics', ['team_id'])
    routers.projects.register('marketing_analytics_recommendation_resolutions', 'products.marketing_analytics.backend.presentation.recommendation_resolutions:RecommendationResolutionViewSet', 'project_marketing_analytics_recommendation_resolutions', ['team_id'])
