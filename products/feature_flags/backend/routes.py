from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.root.register('feature_flag', 'products.feature_flags.backend.api.feature_flag:LegacyFeatureFlagViewSet', 'featureflag')
    routers.root.register('feature_flags_staff_teams', 'products.feature_flags.backend.api.staff_teams:FeatureFlagsStaffTeamSearchViewSet', 'feature_flags_staff_teams')
    routers.root.register('feature_flags_staff_cache', 'products.feature_flags.backend.api.staff_cache:FeatureFlagsStaffCacheViewSet', 'feature_flags_staff_cache')
    routers.root.register('feature_flags_staff_team_config', 'products.feature_flags.backend.api.staff_team_config:FeatureFlagsStaffTeamConfigViewSet', 'feature_flags_staff_team_config')
    routers.projects.register('feature_flags', 'products.feature_flags.backend.api.feature_flag:FeatureFlagViewSet', 'project_feature_flags', ['project_id'])
    routers.projects.register('feature_flag_request_usage', 'products.feature_flags.backend.presentation.request_usage:FeatureFlagRequestUsageViewSet', 'project_feature_flag_request_usage', ['project_id'])
    routers.projects.register('scheduled_changes', 'products.feature_flags.backend.api.scheduled_change:ScheduledChangeViewSet', 'project_scheduled_changes', ['project_id'])
    routers.projects.register('flag_value', 'products.feature_flags.backend.api.flag_value:FlagValueViewSet', 'project_flag_value', ['project_id'])
    routers.projects.register('feature_flag_replication_links', 'products.feature_flags.backend.presentation.replication_links:FeatureFlagReplicationLinkViewSet', 'project_feature_flag_replication_links', ['project_id'])
    routers.organizations.register('feature_flags', 'products.feature_flags.backend.api.organization_feature_flag:OrganizationFeatureFlagView', 'organization_feature_flags', ['organization_id'])
