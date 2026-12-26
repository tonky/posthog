from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('heatmap_screenshot', 'products.web_analytics.backend.presentation.views.screenshot_settings:HeatmapScreenshotSettingsViewSet', 'project_heatmap_screenshot_settings', ['team_id'])
    routers.projects.register('heatmap_capture', 'products.web_analytics.backend.presentation.views.capture_settings:HeatmapCaptureSettingsViewSet', 'project_heatmap_capture_settings', ['team_id'])
    routers.root.register('heatmap', 'products.web_analytics.backend.api.heatmaps_api:LegacyHeatmapViewSet', basename='heatmap')
    routers.projects.register('heatmaps', 'products.web_analytics.backend.api.heatmaps_api:HeatmapViewSet', 'project_heatmaps', ['team_id'])
    routers.projects.register('heatmap_screenshots', 'products.web_analytics.backend.api.heatmaps_api:HeatmapScreenshotViewSet', 'project_heatmap_screenshots', ['team_id'])
    routers.projects.register('saved', 'products.web_analytics.backend.api.heatmaps_api:SavedHeatmapViewSet', 'project_saved', ['team_id'])
    routers.projects.register('web_analytics_filter_presets', 'products.web_analytics.backend.api.web_analytics_filter_preset:WebAnalyticsFilterPresetViewSet', 'project_web_analytics_filter_preset', ['team_id'])
    routers.projects.register('web_analytics', 'products.web_analytics.backend.api.api:WebAnalyticsViewSet', 'project_web_analytics', ['team_id'])
    routers.projects.register('web_analytics_content_autopilot_profiles', 'products.web_analytics.backend.presentation.views.content_autopilot:ContentAutopilotSiteProfileViewSet', 'project_web_analytics_content_autopilot_profiles', ['team_id'])
    routers.projects.register('web_analytics_content_autopilot_runs', 'products.web_analytics.backend.presentation.views.content_autopilot:ContentAutopilotRunViewSet', 'project_web_analytics_content_autopilot_runs', ['team_id'])
    routers.projects.register('web_analytics_content_autopilot_proposals', 'products.web_analytics.backend.presentation.views.content_autopilot:ContentAutopilotProposalViewSet', 'project_web_analytics_content_autopilot_proposals', ['team_id'])
    routers.projects.register('web_analytics_content_autopilot_opportunities', 'products.web_analytics.backend.presentation.views.content_autopilot:ContentAutopilotOpportunityViewSet', 'project_web_analytics_content_autopilot_opportunities', ['team_id'])
    routers.projects.register('web_analytics_achievements', 'products.web_analytics.backend.api.web_analytics_achievements:WebAnalyticsAchievementsViewSet', 'project_web_analytics_achievements', ['team_id'])
    routers.projects.register('web_analytics_path_cleaning_suggestions', 'products.web_analytics.backend.api.web_analytics_path_cleaning_suggestions:WebAnalyticsPathCleaningSuggestionViewSet', 'project_web_analytics_path_cleaning_suggestions', ['team_id'])
    routers.projects.register('web_analytics_bot_rules', 'products.web_analytics.backend.api.custom_bot_rules:CustomBotRuleViewSet', 'project_web_analytics_bot_rules', ['team_id'])
