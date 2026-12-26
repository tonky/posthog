from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('identity_matching_links', 'products.growth.backend.api.identity_matching:IdentityMatchingLinkViewSet', 'project_identity_matching_links', ['team_id'])
    routers.organizations.register('product_push_campaign', 'products.growth.backend.api.product_push:ProductPushCampaignViewSet', 'organization_product_push_campaign', ['organization_id'])
    routers.root.register('growth_ai_enrichment', 'products.growth.backend.api.ai_enrichment:AIEnrichmentViewSet', 'growth_ai_enrichment')
    routers.root.register('growth_enrichment_scoring', 'products.growth.backend.presentation.views.scoring:ScoringViewSet', 'growth_enrichment_scoring')
    routers.root.register('growth_enrichment', 'products.growth.backend.presentation.views.rescore:GrowthEnrichmentViewSet', 'growth_enrichment')
