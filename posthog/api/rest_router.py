from rest_framework import decorators, exceptions

from posthog.api.routing import DefaultRouterPlusPlus, RouterRegistry
from posthog.products import load_product_modules
from posthog.settings import EE_AVAILABLE


@decorators.api_view(["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"])
@decorators.authentication_classes([])
@decorators.permission_classes([])
def api_not_found(request):
    raise exceptions.NotFound(detail="Endpoint not found.")


router = DefaultRouterPlusPlus()
routers = RouterRegistry()
routers.set_root(router)
projects_router = routers.add(
    "projects", router.register("projects", "posthog.api.project:RootProjectViewSet", "projects")
)
projects_router.register(
    "environments", "posthog.api.team.viewsets:ProjectEnvironmentsViewSet", "project_environments", ["project_id"]
)
projects_router.register("sdk_health", "posthog.api.sdk_health:SdkHealthViewSet", "project_sdk_health", ["project_id"])
projects_router.register(
    "activity_log",
    "posthog.api.advanced_activity_logs.viewset:ActivityLogViewSet",
    "project_activity_log",
    ["project_id"],
)
projects_router.register(
    "advanced_activity_logs",
    "posthog.api.advanced_activity_logs.viewset:AdvancedActivityLogsViewSet",
    "project_advanced_activity_logs",
    ["project_id"],
)
projects_router.register(
    "my_notifications",
    "posthog.api.my_notifications:MyNotificationsViewSet",
    "project_my_notifications",
    ["project_id"],
)
projects_router.register(
    "terminal_netplay",
    "posthog.api.terminal_netplay:TerminalNetplayViewSet",
    "project_terminal_netplay",
    ["project_id"],
)
projects_router.register("quota_limits", "ee.api.quota_limits:QuotaLimitsViewSet", "project_quota_limits", ["team_id"])
projects_router.register(
    "product_enablement",
    "posthog.api.product_enablement:ProductEnablementViewSet",
    "project_product_enablement",
    ["team_id"],
)
projects_router.register(
    "column_configurations",
    "posthog.api.column_configuration:ColumnConfigurationViewSet",
    "project_column_configurations",
    ["team_id"],
)
projects_router.register(
    "event_filter", "posthog.api.event_filter_config:EventFilterConfigViewSet", "project_event_filter", ["team_id"]
)
projects_router.register(
    "health_issues", "posthog.api.health_issue:HealthIssueViewSet", "project_health_issues", ["team_id"]
)
projects_router.register("llm_prompts", "posthog.api.llm_prompt:LLMPromptViewSet", "project_llm_prompts", ["team_id"])
projects_router.register(
    "integrations", "posthog.api.integration:IntegrationViewSet", "project_integrations", ["team_id"]
)
projects_router.register(
    "posthog_connections",
    "posthog.api.posthog_connection:PostHogConnectionViewSet",
    "project_posthog_connections",
    ["team_id"],
)
projects_router.register(
    "ingestion_warnings",
    "posthog.api.ingestion_warnings:IngestionWarningsViewSet",
    "project_ingestion_warnings",
    ["team_id"],
)
projects_router.register(
    "ingestion_warnings_v2",
    "posthog.api.ingestion_warnings_v2:IngestionWarningsV2ViewSet",
    "project_ingestion_warnings_v2",
    ["team_id"],
)
projects_router.register(
    "data_management", "posthog.api.data_management:DataManagementViewSet", "project_data_management", ["project_id"]
)
projects_router.register(
    "materialized_column_slots",
    "posthog.api.materialized_column_slot:MaterializedColumnSlotViewSet",
    "project_materialized_column_slots",
    ["team_id"],
)
projects_router.register(
    "file_system", "posthog.api.file_system.file_system:FileSystemViewSet", "project_file_system", ["team_id"]
)
projects_router.register(
    "file_system_shortcut",
    "posthog.api.file_system.file_system_shortcut:FileSystemShortcutViewSet",
    "project_file_system_shortcut",
    ["team_id"],
)
projects_router.register(
    "event_definitions",
    "posthog.api.event_definition:EventDefinitionViewSet",
    "project_event_definitions",
    ["project_id"],
)
projects_router.register(
    "property_definitions",
    "posthog.taxonomy.property_definition_api:PropertyDefinitionViewSet",
    "project_property_definitions",
    ["project_id"],
)
projects_router.register(
    "taxonomic_search_intent",
    "posthog.api.taxonomic_search_intent:SearchIntentViewSet",
    "project_taxonomic_search_intent",
    ["team_id"],
)
projects_router.register(
    "emoji_search", "posthog.api.emoji_search:EmojiSearchViewSet", "project_emoji_search", ["team_id"]
)
projects_router.register(
    "schema_property_groups",
    "posthog.api.schema_property_group:SchemaPropertyGroupViewSet",
    "project_schema_property_groups",
    ["project_id"],
)
projects_router.register(
    "event_schemas", "posthog.api.event_schema:EventSchemaViewSet", "project_event_schemas", ["project_id"]
)
projects_router.register("uploaded_media", "posthog.api.uploaded_media:MediaViewSet", "project_media", ["project_id"])
projects_router.register(
    "object_media_previews",
    "posthog.api.object_media_preview:ObjectMediaPreviewViewSet",
    "project_object_media_previews",
    ["project_id"],
)
projects_router.register("tags", "posthog.api.tagged_item:TaggedItemViewSet", "project_tags", ["project_id"])
projects_router.register(
    "tag_definitions", "posthog.api.tag_definition:TagDefinitionViewSet", "project_tag_definitions", ["project_id"]
)
projects_router.register("query", "posthog.api.query:QueryViewSet", "project_query", ["team_id"])
projects_router.register(
    "data_deletion_requests",
    "posthog.api.data_deletion_request:DataDeletionRequestViewSet",
    "project_data_deletion_requests",
    ["team_id"],
)
organizations_router = routers.add(
    "organizations", router.register("organizations", "posthog.api.organization:OrganizationViewSet", "organizations")
)
organizations_router.register(
    "projects", "posthog.api.project:ProjectViewSet", "organization_projects", ["organization_id"]
)
organizations_router.register(
    "notification_locks",
    "posthog.api.organization_notification_locks:OrganizationNotificationLockViewSet",
    "organization_notification_locks",
    ["organization_id"],
)
organizations_router.register(
    "integrations",
    "posthog.api.organization_integration:OrganizationIntegrationViewSet",
    "organization_integrations",
    ["organization_id"],
)
organizations_router.register(
    "oauth_applications",
    "posthog.api.oauth.application:OrganizationOAuthApplicationViewSet",
    "organization_oauth_applications",
    ["organization_id"],
)
organizations_router.register(
    "service_accounts",
    "posthog.api.service_account:ServiceAccountViewSet",
    "organization_service_accounts",
    ["organization_id"],
)
organizations_router.register(
    "members", "posthog.api.organization_member:OrganizationMemberViewSet", "organization_members", ["organization_id"]
)
organizations_router.register(
    "invites", "posthog.api.organization_invite:OrganizationInviteViewSet", "organization_invites", ["organization_id"]
)
organizations_router.register(
    "domains", "posthog.api.organization_domain:OrganizationDomainViewset", "organization_domains", ["organization_id"]
)
organizations_router.register(
    "identity_provider_configs",
    "posthog.api.identity_provider_config:IdentityProviderConfigViewSet",
    "organization_identity_provider_configs",
    ["organization_id"],
)
organizations_router.register(
    "personal_api_keys",
    "posthog.api.organization_personal_api_key:OrganizationPersonalAPIKeyViewSet",
    "organization_personal_api_keys",
    ["organization_id"],
)
organizations_router.register(
    "cimd_verification_tokens",
    "posthog.api.cimd_verification_token:CIMDVerificationTokenViewSet",
    "organization_cimd_verification_tokens",
    ["organization_id"],
)
organizations_router.register(
    "proxy_records", "posthog.api.proxy_record:ProxyRecordViewset", "proxy_records", ["organization_id"]
)
organizations_router.register(
    "resource_transfers",
    "posthog.api.resource_transfer:ResourceTransferViewSet",
    "organization_resource_transfers",
    ["organization_id"],
)
organizations_router.register(
    "role_external_references",
    "posthog.api.role_external_reference:RoleExternalReferenceViewSet",
    "organization_role_external_references",
    ["organization_id"],
)
organizations_router.register(
    "welcome", "posthog.api.welcome:WelcomeViewSet", "organization_welcome", ["organization_id"]
)
organizations_router.register(
    "advanced_activity_logs",
    "posthog.api.advanced_activity_logs.viewset:OrganizationAdvancedActivityLogsViewSet",
    "organization_advanced_activity_logs",
    ["organization_id"],
)
router.register("login", "posthog.api.authentication:LoginViewSet", "login")
router.register("login/dev", "posthog.api.authentication:DevLoginViewSet", "login_dev")
router.register("login/token", "posthog.api.authentication:TwoFactorViewSet", "login_token")
router.register("login/precheck", "posthog.api.authentication:LoginPrecheckViewSet", "login_precheck")
router.register(
    "login/code-based-verification",
    "posthog.api.authentication:CodeBasedVerificationViewSet",
    "login_code_based_verification",
)
router.register("login/2fa/passkey", "posthog.api.authentication:TwoFactorPasskeyViewSet", "login_2fa_passkey")
router.register("webauthn/register", "posthog.api.webauthn:WebAuthnRegistrationViewSet", "webauthn_register")
router.register(
    "webauthn/signup-register", "posthog.api.webauthn:WebAuthnSignupRegistrationViewSet", "webauthn_signup_register"
)
router.register("webauthn/login", "posthog.api.webauthn:WebAuthnLoginViewSet", "webauthn_login")
router.register("webauthn/credentials", "posthog.api.webauthn:WebAuthnCredentialViewSet", "webauthn_credentials")
router.register("reset", "posthog.api.authentication:PasswordResetViewSet", "password_reset")
users_router = router.register("users", "posthog.api.user:UserViewSet", "users")
users_router.register(
    "integrations", "posthog.api.user_integration:UserIntegrationViewSet", "user_integration", ["uuid"]
)
users_router.register("push_tokens", "posthog.api.user_push_token:UserPushTokenViewSet", "user_push_token", ["uuid"])
router.register("user_home_settings", "posthog.api.user_home_settings:UserHomeSettingsViewSet", "user_home_settings")
router.register(
    "user_facet_settings", "posthog.api.user_facet_settings:UserFacetSettingsViewSet", "user_facet_settings"
)
router.register("personal_api_keys", "posthog.api.personal_api_key:PersonalAPIKeyViewSet", "personal_api_keys")
router.register("cli-auth", "posthog.api.cli_auth:CLIAuthViewSet", "cli_auth")
router.register("oauth_device", "posthog.api.oauth.device:OAuthDeviceViewSet", "oauth_device")
router.register("instance_status", "posthog.api.instance_status:InstanceStatusViewSet", "instance_status")
router.register("dead_letter_queue", "posthog.api.dead_letter_queue:DeadLetterQueueViewSet", "dead_letter_queue")
router.register("instance_settings", "posthog.api.instance_settings:InstanceSettingsViewset", "instance_settings")
router.register("debug_ch_queries", "posthog.api.debug_ch_queries:DebugCHQueries", "debug_ch_queries")
router.register(
    "query_performance_proxy",
    "posthog.api.query_performance_proxy:QueryPerformanceProxyViewSet",
    "query_performance_proxy",
)
router.register("cohort", "posthog.api.cohort:LegacyCohortViewSet", basename="cohort")
router.register("element", "posthog.api.element:LegacyElementViewSet", basename="element")
router.register("event", "posthog.api.event:LegacyEventViewSet", basename="event")
projects_router.register("events", "posthog.api.event:EventViewSet", "project_events", ["team_id"])
projects_router.register("cohorts", "posthog.api.cohort:CohortViewSet", "project_cohorts", ["project_id"])
projects_router.register("elements", "posthog.api.element:ElementViewSet", "project_elements", ["team_id"])
projects_router.register("sessions", "posthog.api.session:SessionViewSet", "project_sessions", ["team_id"])
if EE_AVAILABLE:
    projects_router.register(
        "persons", "ee.clickhouse.views.person:EnterprisePersonViewSet", "project_persons", ["team_id"]
    )
    router.register("person", "ee.clickhouse.views.person:LegacyEnterprisePersonViewSet", "persons")
    vercel_installations_router = router.register(
        "vercel/v1/installations", "ee.api.vercel.vercel_installation:VercelInstallationViewSet", "vercel_installations"
    )
    vercel_installations_router.register(
        "resources",
        "ee.api.vercel.vercel_resource:VercelResourceViewSet",
        "vercel_installation_resources",
        ["installation_id"],
    )
    router.register("vercel/v1/products", "ee.api.vercel.vercel_product:VercelProductViewSet", "vercel_products")
    router.register("vercel/proxy", "ee.api.vercel.vercel_proxy:VercelProxyViewSet", "vercel_proxy")
else:
    projects_router.register("persons", "posthog.api.person:PersonViewSet", "project_persons", ["team_id"])
    router.register("person", "posthog.api.person:LegacyPersonViewSet", "persons")
projects_router.register(
    "quick_filters", "posthog.api.quick_filters:QuickFilterViewSet", "project_quick_filters", ["team_id"]
)
projects_router.register("comments", "posthog.api.comments:CommentViewSet", "project_comments", ["project_id"])
projects_router.register("hog", "posthog.api.hog:HogViewSet", "hog", ["team_id"])
projects_router.register("metalytics", "posthog.api.metalytics:MetalyticsViewSet", "project_metalytics", ["team_id"])
projects_router.register("search", "posthog.api.search:SearchViewSet", "project_search", ["project_id"])
projects_router.register(
    "project_secret_api_keys",
    "posthog.api.project_secret_api_key:ProjectSecretAPIKeyViewSet",
    "project_project_secret_api_keys",
    ["team_id"],
)
projects_router.register(
    "workload_trust_policies",
    "posthog.workload_identity.trust_policy:WorkloadTrustPolicyViewSet",
    "project_workload_trust_policies",
    ["project_id"],
)
projects_router.register(
    "workload_trust_policy_requests",
    "posthog.workload_identity.trust_policy:WorkloadTrustPolicyRequestViewSet",
    "project_workload_trust_policy_requests",
    ["project_id"],
)
projects_router.register(
    "data_color_themes", "posthog.api.data_color_theme:DataColorThemeViewSet", "project_data_color_themes", ["team_id"]
)
projects_router.register("web_vitals", "posthog.api.web_vitals:WebVitalsViewSet", "project_web_vitals", ["team_id"])
router.register("wizard", "posthog.api.wizard.http:SetupWizardViewSet", "wizard")
projects_router.register(
    "csp-reporting", "posthog.api.csp_reporting:CSPReportingViewSet", "project_csp_reporting", ["team_id"]
)
projects_router.register("js-snippet", "posthog.api.js_snippet:JsSnippetViewSet", "project_js_snippet", ["team_id"])
projects_router.register("core_events", "posthog.api.core_event:CoreEventViewSet", "project_core_events", ["team_id"])
for _routes_module in load_product_modules("routes"):
    _register_routes = getattr(_routes_module, "register_routes", None)
    if callable(_register_routes):
        _register_routes(routers)
