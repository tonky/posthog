from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('error_tracking/releases', 'products.error_tracking.backend.presentation.views.releases:ErrorTrackingReleaseViewSet', 'project_error_tracking_release', ['project_id'])
    routers.projects.register('error_tracking/symbol_sets', 'products.error_tracking.backend.presentation.views.symbol_sets:ErrorTrackingSymbolSetViewSet', 'project_error_tracking_symbol_set', ['project_id'])
    routers.projects.register('error_tracking/assignment_rules', 'products.error_tracking.backend.presentation.views.assignment_rules:ErrorTrackingAssignmentRuleViewSet', 'project_error_tracking_assignment_rule', ['team_id'])
    routers.projects.register('error_tracking/severity_rules', 'products.error_tracking.backend.presentation.views.severity_rules:ErrorTrackingSeverityRuleViewSet', 'project_error_tracking_severity_rule', ['team_id'])
    routers.projects.register('error_tracking/tag_rules', 'products.error_tracking.backend.presentation.views.issue_tag_rules:ErrorTrackingIssueTagRuleViewSet', 'project_error_tracking_tag_rule', ['team_id'])
    routers.projects.register('error_tracking/grouping_rules', 'products.error_tracking.backend.presentation.views.grouping_rules:ErrorTrackingGroupingRuleViewSet', 'project_error_tracking_grouping_rule', ['team_id'])
    routers.projects.register('error_tracking/suppression_rules', 'products.error_tracking.backend.presentation.views.suppression_rules:ErrorTrackingSuppressionRuleViewSet', 'project_error_tracking_suppression_rule', ['team_id'])
    routers.projects.register('error_tracking/bypass_rules', 'products.error_tracking.backend.presentation.views.bypass_rules:ErrorTrackingBypassRuleViewSet', 'project_error_tracking_bypass_rule', ['team_id'])
    routers.projects.register('error_tracking/built_in_filters', 'products.error_tracking.backend.presentation.views.built_in_filters:ErrorTrackingBuiltInFilterViewSet', 'project_error_tracking_built_in_filter', ['team_id'])
    routers.projects.register('error_tracking/recommendations', 'products.error_tracking.backend.presentation.views.recommendations:ErrorTrackingRecommendationViewSet', 'project_error_tracking_recommendation', ['team_id'])
    routers.projects.register('error_tracking/fingerprints', 'products.error_tracking.backend.presentation.views.fingerprints:ErrorTrackingFingerprintViewSet', 'project_error_tracking_fingerprint', ['team_id'])
    routers.projects.register('error_tracking/issues', 'products.error_tracking.backend.presentation.views.issues:ErrorTrackingIssueViewSet', 'project_error_tracking_issue', ['team_id'])
    routers.projects.register('error_tracking/query', 'products.error_tracking.backend.presentation.views.query:ErrorTrackingQueryViewSet', 'project_error_tracking_query', ['team_id'])
    routers.projects.register('error_tracking/external_references', 'products.error_tracking.backend.presentation.views.external_references:ErrorTrackingExternalReferenceViewSet', 'project_error_tracking_external_references', ['team_id'])
    routers.projects.register('error_tracking/stack_frames', 'products.error_tracking.backend.presentation.views.stack_frames:ErrorTrackingStackFrameViewSet', 'project_error_tracking_stack_frames', ['team_id'])
    routers.projects.register('error_tracking/spike_detection_config', 'products.error_tracking.backend.presentation.views.spike_detection_config:ErrorTrackingSpikeDetectionConfigViewSet', 'project_error_tracking_spike_detection_config', ['team_id'])
    routers.projects.register('error_tracking/settings', 'products.error_tracking.backend.presentation.views.settings:ErrorTrackingSettingsViewSet', 'project_error_tracking_settings', ['team_id'])
    routers.projects.register('error_tracking/sentry_migration', 'products.error_tracking.backend.presentation.views.sentry_migration:ErrorTrackingSentryMigrationViewSet', 'project_error_tracking_sentry_migration', ['team_id'])
    routers.projects.register('error_tracking/spike_events', 'products.error_tracking.backend.presentation.views.spike_events:ErrorTrackingSpikeEventViewSet', 'project_error_tracking_spike_events', ['team_id'])
    routers.projects.register('error_tracking/git-provider-file-links', 'products.error_tracking.backend.presentation.views.git_provider_file_link_resolver:GitProviderFileLinksViewSet', 'project_error_tracking_git_provider_file_links', ['team_id'])
    routers.projects.register('error_tracking/alerts', 'products.error_tracking.backend.presentation.views.alerts:ErrorTrackingAlertViewSet', 'project_error_tracking_alerts', ['team_id'])
