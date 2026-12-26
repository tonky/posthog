from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register(
        r"llm_skills",
        "products.skills.backend.api.skills:LLMSkillViewSet",
        "project_llm_skills",
        ["team_id"],
    )
    # Instance-global community skills catalog (browse/install/vote). New endpoint, projects-only.
    routers.projects.register(
        r"community_skills",
        "products.skills.backend.api.community_skills:CommunitySkillViewSet",
        "project_community_skills",
        ["team_id"],
    )
    # Git Smart HTTP marketplace. The prefix is the clone repo root: a client appends
    # /info/refs and /git-upload-pack, which map to the viewset's two actions. New endpoint,
    # so projects-only (no legacy environments alias).
    routers.projects.register(
        r"llm_skills/marketplace.git",
        "products.skills.backend.api.marketplace_views:LLMSkillMarketplaceViewSet",
        "project_llm_skills_marketplace",
        ["team_id"],
    )
