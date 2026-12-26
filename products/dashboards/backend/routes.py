from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    # Legacy flat endpoints — should be unused, but kept until callers are confirmed dead.
    routers.root.register(
        r"dashboard",
        "products.dashboards.backend.presentation.views.dashboard:LegacyDashboardsViewSet",
        "legacy_dashboards",
    )
    routers.root.register(
        r"dashboard_item",
        "products.dashboards.backend.presentation.views.dashboard:LegacyInsightViewSet",
        "legacy_insights",
    )

    routers.projects.register(
        r"dashboard_templates",
        "products.dashboards.backend.presentation.views.dashboard_templates:DashboardTemplateViewSet",
        "project_dashboard_templates",
        ["project_id"],
    )

    routers.projects.register(
        r"dashboard_v2/boards",
        "products.dashboards.backend.presentation.views.dashboard_v2_boards:DashboardV2BoardViewSet",
        "project_dashboard_v2_boards",
        ["team_id"],
    )
    routers.projects.register(
        r"dashboard_v2",
        "products.dashboards.backend.presentation.views.dashboard_v2:DashboardV2ViewSet",
        "project_dashboard_v2",
        ["team_id"],
    )

    dashboards_router = routers.projects.register(
        r"dashboards",
        "products.dashboards.backend.presentation.views.dashboard:DashboardsViewSet",
        "project_dashboards",
        ["team_id"],
    )

    # SharingConfigurationViewSet is shared (core), but the route lives under
    # dashboards/<id>/sharing — the dashboards product owns the sub-route.
    dashboards_router.register(
        r"sharing",
        "posthog.api.sharing:SharingConfigurationViewSet",
        "project_dashboard_sharing",
        ["team_id", "dashboard_id"],
    )
