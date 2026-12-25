from posthog.api.routing import RouterRegistry
from posthog.settings import EE_AVAILABLE
from products.customer_analytics.backend.presentation.views import urls as external_api_urls
api_urlpatterns = external_api_urls.urlpatterns

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('accounts/(?P<id>[^/.]+)/persons', 'products.customer_analytics.backend.presentation.views.account_persons_query:AccountPersonsViewSet', 'project_account_persons', ['team_id'])
    routers.projects.register('accounts_table_query', 'products.customer_analytics.backend.presentation.views.accounts_table_query:AccountsTableQueryViewSet', 'project_accounts_table_query', ['team_id'])
    routers.projects.register('account_track_rules', 'products.customer_analytics.backend.presentation.views.views:AccountTrackRuleViewSet', 'project_account_track_rules', ['team_id'])
    routers.projects.register('announcements', 'products.customer_analytics.backend.presentation.views.announcements:AnnouncementViewSet', 'project_announcements', ['team_id'])
    routers.projects.register('organization_members', 'products.customer_analytics.backend.presentation.views.organization_members:OrganizationMembersForAccountViewSet', 'project_organization_members', ['team_id'])
    routers.projects.register('customer_profile_configs', 'products.customer_analytics.backend.presentation.views.views:CustomerProfileConfigViewSet', 'project_customer_profile_configs', ['team_id'])
    routers.projects.register('customer_journeys', 'products.customer_analytics.backend.presentation.views.views:CustomerJourneyViewSet', 'project_customer_journeys', ['team_id'])
    routers.projects.register('feature_request_product_areas', 'products.customer_analytics.backend.presentation.views.views:FeatureRequestProductAreaViewSet', 'project_feature_request_product_areas', ['team_id'])
    routers.projects.register('feature_requests', 'products.customer_analytics.backend.presentation.views.views:FeatureRequestViewSet', 'project_feature_requests', ['team_id'])
    routers.projects.register('custom_property_definitions', 'products.customer_analytics.backend.presentation.views.views:CustomPropertyDefinitionViewSet', 'project_custom_property_definitions', ['team_id'])
    routers.projects.register('custom_property_sources', 'products.customer_analytics.backend.presentation.views.views:CustomPropertySourceViewSet', 'project_custom_property_sources', ['team_id'])
    routers.projects.register('account_relationship_definitions', 'products.customer_analytics.backend.presentation.views.views:AccountRelationshipDefinitionViewSet', 'project_account_relationship_definitions', ['team_id'])
    routers.projects.register('account_notes', 'products.customer_analytics.backend.presentation.views.views:AccountNotesViewSet', 'project_account_notes', ['team_id'])
    routers.projects.register('event_streams', 'products.customer_analytics.backend.presentation.views.views:EventStreamViewSet', 'project_event_streams', ['team_id'])
    routers.projects.register('calendar_sync', 'products.customer_analytics.backend.presentation.views.views:CalendarSyncViewSet', 'project_calendar_sync', ['team_id'])
    routers.projects.register('user_customer_analytics_config', 'products.customer_analytics.backend.presentation.views.views:UserCustomerAnalyticsConfigViewSet', 'project_user_customer_analytics_config', ['team_id'])
    routers.projects.register('account_views', 'products.customer_analytics.backend.presentation.views.views:AccountViewTemplateViewSet', 'project_account_views', ['team_id'])
    project_accounts_router = routers.projects.register('accounts', 'products.customer_analytics.backend.presentation.views.views:AccountViewSet', 'project_accounts', ['team_id'])
    project_accounts_router.register('notebooks', 'products.customer_analytics.backend.presentation.views.views:AccountNotebookViewSet', 'project_account_notebooks', ['team_id', 'account_id'])
    project_accounts_router.register('custom_property_values', 'products.customer_analytics.backend.presentation.views.views:CustomPropertyValueViewSet', 'project_account_custom_property_values', ['team_id', 'account_id'])
    project_accounts_router.register('relationships', 'products.customer_analytics.backend.presentation.views.views:AccountRelationshipViewSet', 'project_account_relationships', ['team_id', 'account_id'])
    routers.projects.register('customer_tasks', 'products.customer_analytics.backend.presentation.views.customer_tasks:CustomerTaskViewSet', 'project_customer_tasks', ['team_id'])
    routers.projects.register('workflow_customer_tasks', 'products.customer_analytics.backend.presentation.views.workflow_customer_tasks:WorkflowCustomerTaskViewSet', 'project_workflow_customer_tasks', ['team_id'])
    if EE_AVAILABLE:
        routers.projects.register('groups_types/(?P<parent_lookup_group_type_index>[^/.]+)/metrics', 'products.customer_analytics.backend.presentation.views.usage_metrics:GroupUsageMetricViewSet', 'project_groups_metrics', ['project_id'])
