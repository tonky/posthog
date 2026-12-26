from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register(
        r"desktop_feedback",
        "products.surveys.backend.presentation.desktop_feedback:DesktopFeedbackViewSet",
        "project_desktop_feedback",
        ["team_id"],
    )
    routers.projects.register(
        r"surveys",
        "products.surveys.backend.api.survey:SurveyViewSet",
        "project_surveys",
        ["project_id"],
    )
