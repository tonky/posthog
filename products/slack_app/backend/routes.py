from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('slack_app_workspace_setup', 'products.slack_app.backend.presentation.views:SlackAppWorkspaceSetupViewSet', 'project_slack_app_workspace_setup', ['team_id'])
    routers.projects.register('slack_app_settings', 'products.slack_app.backend.presentation.views:SlackAppSettingsViewSet', 'project_slack_app_settings', ['team_id'])
