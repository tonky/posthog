from django.conf import settings
from django.urls import include, path, re_path
from django.views.decorators.csrf import csrf_exempt
from django.views.generic.base import RedirectView

from posthog.api import api_not_found, router
from posthog.api.routing import lazy_factory, lazy_include, lazy_view
from posthog.ee_urls import ee_urlpatterns
from posthog.oauth2_urls import urlpatterns as oauth2_urls
from posthog.product_urls import ProductRootRoutes

from products.signals.backend.facade.urls import (
    internal_urlpatterns as signals_internal_urlpatterns,
    user_urlpatterns as signals_user_urlpatterns,
)

from .utils import opt_slash_path


def _login_required_decorator(view_func):
    from .views import login_required  # noqa: PLC0415

    return login_required(view_func)


def _build_github_app_webhook():
    from posthog.ingress.github.provider import build_github_provider  # noqa: PLC0415
    from posthog.ingress.views import build_webhook_view  # noqa: PLC0415

    return build_webhook_view(build_github_provider("posthog"))


def _build_linear_webhook():
    from posthog.ingress.linear.provider import build_linear_provider  # noqa: PLC0415
    from posthog.ingress.views import build_webhook_view  # noqa: PLC0415

    return build_webhook_view(build_linear_provider("posthog"))


def _build_provisioning_slack_webhook():
    from posthog.ingress.slack.provider import (  # noqa: PLC0415
        PROVISIONING_REVIEW_INTERACTIVITY_APP,
        build_slack_interactivity_provider,
    )
    from posthog.ingress.views import build_webhook_view  # noqa: PLC0415

    return build_webhook_view(
        build_slack_interactivity_provider(
            secret_getter=lambda: settings.PROVISIONING_REVIEW_SLACK_SIGNING_SECRET,
            app=PROVISIONING_REVIEW_INTERACTIVITY_APP,
        )
    )


def __getattr__(name: str):
    if name == "handler500":
        from .views import handler500 as _handler500  # noqa: PLC0415

        return _handler500
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# One view for both paths, so the provider is built once per process rather than once per route.
github_app_webhook = lazy_factory(_build_github_app_webhook, name="github_app_webhook")

_CONVERSATIONS_VIEW_NAMES = (
    "widget-message-v1",
    "widget-messages-v1",
    "widget-mark-read-v1",
    "widget-attachments-v1",
    "widget-tickets-v1",
    "widget-restore-request-v1",
    "widget-restore-v1",
    "supporthog-slack-events",
    "supporthog-slack-interactivity",
    "supporthog-slack-authorize",
    "supporthog-slack-callback",
    "supporthog-slack-disconnect",
    "slack-channels",
    "supporthog-teams-events",
    "supporthog-teams-authorize",
    "supporthog-teams-callback",
    "supporthog-teams-disconnect",
    "teams-teams",
    "teams-channels",
    "teams-install",
    "teams-select-channel",
    "email-capture",
    "email-inbound",
    "email-outbound",
    "email-sender-status",
    "github-status",
    "github-connect",
    "github-disconnect",
    "github-repos",
    "github-select-repos",
    "github-create-issue",
    "external-ticket",
)

_HOME = lazy_view("posthog.frontend_views:home")

urlpatterns = [
    path(
        "api/livestream/authorize/",
        lazy_view("posthog.api.livestream:LivestreamAuthorizationView", as_view=True),
        name="livestream-authorize",
    ),
    # EU spend must precede both the API router and the API fallback.
    *(
        [
            path(
                "api/llm_analytics/@me/spend/",
                lazy_view(
                    "products.ai_observability.backend.api.personal_spend:PersonalSpendEUProxyViewSet",
                    as_view_actions={"get": "list"},
                ),
                name="personal_spend_eu",
            )
        ]
        if settings.CLOUD_DEPLOYMENT == "EU"
        else []
    ),
    path(
        "api/schema/",
        lazy_view("drf_spectacular.views:SpectacularAPIView", as_view=True),
        name="schema",
    ),
    # Optional UI:
    path(
        "api/schema/swagger-ui/",
        # The split view serves its init script from this URL with ?script. The plain view inlines
        # that script without a nonce, and the app policy refuses it.
        lazy_view(
            "drf_spectacular.views:SpectacularSwaggerSplitView",
            as_view_kwargs={"url_name": "schema"},
        ),
        name="swagger-ui",
    ),
    path(
        "api/schema/redoc/",
        lazy_view("drf_spectacular.views:SpectacularRedocView", as_view=True),
        name="redoc",
    ),
    # Health check probe endpoints for K8s
    # NOTE: We have _health, livez, and _readyz. _health is deprecated and
    # is only included for compatability with old installations. For new
    # operations livez and readyz should be used.
    # Same-origin shell the session replay player mounts rrweb into. Unauthenticated because
    # shared recordings render the player too; it carries no data of its own. The path ends in
    # index.html so Storybook's static server, which does no directory-index resolution, serves the
    # same file at the same URL.
    path("replay_player_frame/index.html", lazy_view("posthog.views:replay_player_frame")),
    opt_slash_path("_health", lazy_view("posthog.views:health")),
    opt_slash_path("_stats", lazy_view("posthog.views:stats")),
    opt_slash_path("_preflight", lazy_view("posthog.views:preflight_check")),
    opt_slash_path(r"(?:project/\d+/)?_app_context", lazy_view("posthog.frontend_views:app_context")),
    # ee
    *ee_urlpatterns,
    path(
        "scim/v2/<str:scim_slug>/Users",
        lazy_view("posthog.api.scim.views:SCIMUsersView", as_view=True, decorators=(csrf_exempt,)),
        name="scim_users",
    ),
    path(
        "scim/v2/<str:scim_slug>/Users/<int:user_id>",
        lazy_view("posthog.api.scim.views:SCIMUserDetailView", as_view=True, decorators=(csrf_exempt,)),
        name="scim_user_detail",
    ),
    path(
        "scim/v2/<str:scim_slug>/Groups",
        lazy_view("posthog.api.scim.views:SCIMGroupsView", as_view=True, decorators=(csrf_exempt,)),
        name="scim_groups",
    ),
    path(
        "scim/v2/<str:scim_slug>/Groups/<uuid:group_id>",
        lazy_view("posthog.api.scim.views:SCIMGroupDetailView", as_view=True, decorators=(csrf_exempt,)),
        name="scim_group_detail",
    ),
    path(
        "scim/v2/<str:scim_slug>/ServiceProviderConfig",
        lazy_view("posthog.api.scim.views:SCIMServiceProviderConfigView", as_view=True, decorators=(csrf_exempt,)),
        name="scim_service_provider_config",
    ),
    path(
        "scim/v2/<str:scim_slug>/ResourceTypes",
        lazy_view("posthog.api.scim.views:SCIMResourceTypesView", as_view=True, decorators=(csrf_exempt,)),
        name="scim_resource_types",
    ),
    path(
        "scim/v2/<str:scim_slug>/Schemas",
        lazy_view("posthog.api.scim.views:SCIMSchemasView", as_view=True, decorators=(csrf_exempt,)),
        name="scim_schemas",
    ),
    # Same SCIM resources without the tenant slug in the path: the bearer token alone identifies the
    # IdP config. Both shapes are supported permanently; the slugged URLs stay the canonical ones.
    path(
        "scim/v2/Users",
        lazy_view("posthog.api.scim.views:SCIMUsersView", as_view=True, decorators=(csrf_exempt,)),
        name="scim_users_token",
    ),
    path(
        "scim/v2/Users/<int:user_id>",
        lazy_view("posthog.api.scim.views:SCIMUserDetailView", as_view=True, decorators=(csrf_exempt,)),
        name="scim_user_detail_token",
    ),
    path(
        "scim/v2/Groups",
        lazy_view("posthog.api.scim.views:SCIMGroupsView", as_view=True, decorators=(csrf_exempt,)),
        name="scim_groups_token",
    ),
    path(
        "scim/v2/Groups/<uuid:group_id>",
        lazy_view("posthog.api.scim.views:SCIMGroupDetailView", as_view=True, decorators=(csrf_exempt,)),
        name="scim_group_detail_token",
    ),
    path(
        "scim/v2/ServiceProviderConfig",
        lazy_view("posthog.api.scim.views:SCIMServiceProviderConfigView", as_view=True, decorators=(csrf_exempt,)),
        name="scim_service_provider_config_token",
    ),
    path(
        "scim/v2/ResourceTypes",
        lazy_view("posthog.api.scim.views:SCIMResourceTypesView", as_view=True, decorators=(csrf_exempt,)),
        name="scim_resource_types_token",
    ),
    path(
        "scim/v2/Schemas",
        lazy_view("posthog.api.scim.views:SCIMSchemasView", as_view=True, decorators=(csrf_exempt,)),
        name="scim_schemas_token",
    ),
    # api
    path("api/unsubscribe", lazy_view("posthog.api.unsubscribe:unsubscribe")),
    path("api/alerts/github", lazy_view("posthog.api.github:SecretAlert", as_view=True)),
    opt_slash_path("api/revoke_leaked_key", lazy_view("posthog.api.leaked_key:PublicLeakedKeyReport", as_view=True)),
    *signals_user_urlpatterns,
    path(
        "api/projects/<int:team_id>/messaging/customerio/webhook/",
        lazy_view(
            "products.messaging.backend.presentation.views.customerio_webhook:CustomerIOWebhookView",
            as_view=True,
            decorators=(csrf_exempt,),
        ),
    ),
    path("api/sdk_health/", lazy_view("posthog.api.sdk_health:sdk_health")),
    path("api/cli/catalog.json", lazy_view("posthog.api.cli_catalog:cli_catalog")),
    # Conversations serves its widget and channel API from backend/api/, which its routes module
    # may not import (Hoglint rule `presentation-uses-facade`), so the mount
    # stays here until those views move into presentation/.
    lazy_include(
        "api/conversations/",
        "products.conversations.backend.api.urls",
        view_names=_CONVERSATIONS_VIEW_NAMES,
    ),
    # Routes the security hub calls from outside the cluster (auth: scoped service JWT)
    lazy_include(
        "api/security/",
        "products.security.backend.presentation.hub_api:urlpatterns",
        view_names=(),
    ),
    lazy_include(
        "api/projects/<int:parent_lookup_team_id>/mcp_analytics/",
        "products.mcp_analytics.backend.presentation.urls",
        view_name_prefixes=("mcp-analytics-",),
    ),
    lazy_include(
        "api/projects/<int:parent_lookup_team_id>/property_access_controls/",
        "products.access_control.backend.presentation.urls",
        view_name_prefixes=("property-access-controls-",),
    ),
    path(
        "api/streamlit_bridge/query/",
        lazy_view(
            "products.streamlit_apps.backend.presentation.bridge_views:StreamlitBridgeView",
            as_view=True,
            decorators=(csrf_exempt,),
        ),
        name="streamlit_bridge_query",
    ),
    path("api/", include(router.urls)),
    # Cache-aware 2FA setup QR code view (handles session race conditions)
    path(
        "account/two_factor/qrcode/",
        lazy_view("posthog.api.two_factor_qrcode:CacheAwareQRGeneratorView", as_view=True),
    ),
    opt_slash_path(
        "api/user/prepare_toolbar_preloaded_flags",
        lazy_view("posthog.api.user:prepare_toolbar_preloaded_flags"),
    ),
    opt_slash_path(
        "api/user/get_toolbar_preloaded_flags",
        lazy_view("posthog.api.user:get_toolbar_preloaded_flags"),
    ),
    opt_slash_path(
        "api/user/toolbar_entitlements",
        lazy_view("posthog.api.user:get_toolbar_entitlements"),
    ),
    opt_slash_path(
        "api/user/toolbar_oauth_refresh",
        lazy_view("posthog.api.user:toolbar_oauth_refresh"),
    ),
    path(
        "toolbar_oauth/authorize/",
        lazy_view("posthog.api.user:toolbar_oauth_authorize", decorators=(_login_required_decorator,)),
    ),
    path("toolbar_oauth/callback", lazy_view("posthog.api.user:toolbar_oauth_callback")),
    path("toolbar_oauth/check", lazy_view("posthog.api.user:toolbar_oauth_check")),
    path(
        "toolbar_oauth/error",
        lazy_view("posthog.api.oauth.toolbar_views:toolbar_oauth_error", decorators=(_login_required_decorator,)),
    ),
    opt_slash_path("api/user/redirect_to_site", lazy_view("posthog.api.user:redirect_to_site")),
    opt_slash_path("api/user/redirect_to_website", lazy_view("posthog.api.user:redirect_to_website")),
    opt_slash_path(
        "api/early_access_features",
        lazy_view("products.early_access_features.backend.api:early_access_features"),
    ),
    opt_slash_path(
        "api/web_experiments",
        lazy_view("products.experiments.backend.presentation.web_experiments:web_experiments"),
    ),
    opt_slash_path("api/product_tours", lazy_view("posthog.api.product_tours:product_tours")),
    re_path(
        r"^external_surveys/(?P<survey_id>[^/]+)/?$",
        lazy_view("products.surveys.backend.api.survey:public_survey_page"),
    ),
    opt_slash_path(
        "api/signup/precheck",
        lazy_view("posthog.api.signup:SignupEmailPrecheckViewset", as_view=True),
    ),
    opt_slash_path(
        "api/signup/resend-invite",
        lazy_view("posthog.api.signup:SignupResendInviteViewset", as_view=True),
    ),
    opt_slash_path("api/signup", lazy_view("posthog.api.signup:SignupViewset", as_view=True)),
    opt_slash_path("api/social_signup", lazy_view("posthog.api.signup:SocialSignupViewset", as_view=True)),
    path("api/signup/<str:invite_id>/", lazy_view("posthog.api.signup:InviteSignupViewset", as_view=True)),
    path(
        "api/reset/<str:user_uuid>/",
        lazy_view(
            "posthog.api.authentication:PasswordResetCompleteViewSet",
            as_view_actions={"get": "retrieve", "post": "create"},
        ),
    ),
    path(
        "api/reset_2fa/<str:user_uuid>/",
        lazy_view(
            "posthog.api.two_factor_reset:TwoFactorResetViewSet",
            as_view_actions={"get": "retrieve", "post": "create"},
        ),
    ),
    opt_slash_path(
        "api/public_hog_function_templates",
        lazy_view(
            "products.cdp.backend.api.hog_function_template:PublicHogFunctionTemplateViewSet",
            as_view_actions={"get": "list"},
        ),
    ),
    opt_slash_path(
        "api/public_source_configs",
        lazy_view(
            "products.warehouse_sources.backend.presentation.views.public_source_configs:PublicSourceConfigViewSet",
            as_view_actions={"get": "list"},
        ),
    ),
    # Internal agent-proxy side-effect callback (auth: sandbox event ingest JWT)
    path(
        "internal/tasks/runs/<str:run_id>/agent-proxy-callback/",
        lazy_view("products.tasks.backend.facade.agent_proxy:agent_proxy_callback", decorators=(csrf_exempt,)),
    ),
    path(
        "internal/teams/<int:team_id>/task_runs/<str:run_id>/generation_requests/<str:request_id>/",
        lazy_view(
            "products.tasks.backend.presentation.views.gateway_generation_requests:gateway_generation_request",
            decorators=(csrf_exempt,),
        ),
    ),
    # Internal SQLV2 run result callback (auth: signed callback token)
    path(
        "internal/notebooks/runs/<str:run_id>/result/",
        lazy_view("products.notebooks.backend.facade.sql_v2:notebook_sql_v2_callback", decorators=(csrf_exempt,)),
    ),
    # Internal SQLV2 data plane — the sandbox's HogQL read path (auth: signed data-plane token)
    path(
        "internal/notebooks/data_plane/query/",
        lazy_view("products.notebooks.backend.facade.sql_v2:notebook_sql_v2_data_plane", decorators=(csrf_exempt,)),
    ),
    path(
        "internal/notebooks/data_plane/query/<str:query_id>/",
        lazy_view(
            "products.notebooks.backend.facade.sql_v2:notebook_sql_v2_data_plane_status",
            decorators=(csrf_exempt,),
        ),
    ),
    # Internal service-to-service endpoints (authenticated with POSTHOG_INTERNAL_SERVICE_TOKEN)
    path(
        "api/projects/<str:team_id>/internal/hog_flows/user_blast_radius",
        lazy_view(
            "products.workflows.backend.presentation.views.hog_flow:InternalHogFlowViewSet",
            as_view_actions={"post": "internal_user_blast_radius"},
            decorators=(csrf_exempt,),
        ),
    ),
    path(
        "api/projects/<str:team_id>/internal/hog_flows/account_audience",
        lazy_view(
            "products.workflows.backend.presentation.views.hog_flow:InternalHogFlowViewSet",
            as_view_actions={"post": "internal_account_audience"},
            decorators=(csrf_exempt,),
        ),
    ),
    path(
        "api/internal/hog_flows/process_due_schedules",
        lazy_view(
            "products.workflows.backend.presentation.views.hog_flow:InternalHogFlowViewSet",
            as_view_actions={"post": "internal_process_due_schedules"},
            decorators=(csrf_exempt,),
        ),
    ),
    path(
        "api/projects/<str:team_id>/internal/hog_flows/batch_jobs/<str:batch_job_id>/status",
        lazy_view(
            "products.workflows.backend.presentation.views.hog_flow:InternalHogFlowViewSet",
            as_view_actions={"put": "internal_update_batch_job_status"},
            decorators=(csrf_exempt,),
        ),
    ),
    path(
        "api/projects/<str:team_id>/internal/hog_flows/batch_jobs/<str:batch_job_id>/audience_snapshot",
        lazy_view(
            "products.workflows.backend.presentation.views.hog_flow:InternalHogFlowViewSet",
            as_view_actions={"post": "internal_batch_job_audience_snapshot"},
            decorators=(csrf_exempt,),
        ),
    ),
    path(
        "api/projects/<str:team_id>/internal/hog_flows/batch_jobs/<str:batch_job_id>/audience_page",
        lazy_view(
            "products.workflows.backend.presentation.views.hog_flow:InternalHogFlowViewSet",
            as_view_actions={"post": "internal_batch_job_audience_page"},
            decorators=(csrf_exempt,),
        ),
    ),
    *signals_internal_urlpatterns,
    path(
        "api/projects/<int:team_id>/internal/agent_egress/runs/<uuid:run_id>/executions/<uuid:execution_id>",
        lazy_view(
            "products.tasks.backend.presentation.views.agent_egress:AgentEgressRegistrationView",
            as_view=True,
        ),
        name="agent-egress-registration",
    ),
    # Ticket route for the CDP worker's workflow actions (auth: scoped service JWT)
    path(
        "api/projects/<str:team_id>/internal/conversations/tickets/<uuid:ticket_id>",
        lazy_view(
            "products.conversations.backend.api.internal:InternalTicketView",
            as_view=True,
            decorators=(csrf_exempt,),
        ),
    ),
    # Account routes for the CDP worker's workflow actions (auth: scoped service JWT)
    path(
        "api/projects/<str:team_id>/internal/customer_analytics/account",
        lazy_view(
            "products.customer_analytics.backend.presentation.views.internal:InternalAccountView",
            as_view=True,
            decorators=(csrf_exempt,),
        ),
    ),
    path(
        "api/projects/<str:team_id>/internal/customer_analytics/account/custom_property_values",
        lazy_view(
            "products.customer_analytics.backend.presentation.views.internal:InternalAccountCustomPropertiesView",
            as_view=True,
            decorators=(csrf_exempt,),
        ),
    ),
    # Test setup endpoint (only available in TEST mode)
    path(
        "api/setup_test/<str:test_name>/",
        lazy_view("posthog.api.playwright_setup:setup_test", decorators=(csrf_exempt,)),
    ),
    opt_slash_path(
        "api/oauth/connected-apps",
        lazy_view("posthog.api.oauth.connected_apps:ConnectedAppsViewSet", as_view_actions={"get": "list"}),
    ),
    path(
        "api/oauth/connected-apps/<uuid:pk>/revoke/",
        lazy_view("posthog.api.oauth.connected_apps:ConnectedAppsViewSet", as_view_actions={"post": "revoke"}),
    ),
    # The one slot for root routes products declare themselves, after every core api/ route and
    # before the API fallback and the frontend catch-all. See docs/internal/url-routing.md.
    *ProductRootRoutes.collect(),
    re_path(r"^api.+", api_not_found),
    path(
        "authorize_and_redirect/",
        lazy_view("posthog.api.oauth.toolbar_views:authorize_and_redirect", decorators=(_login_required_decorator,)),
    ),
    path(
        "integrations/connect/<str:kind>/",
        lazy_view(
            "posthog.api.integration_connect:integration_connect_redirect",
            decorators=(_login_required_decorator,),
        ),
    ),
    path(
        "shared_dashboard/<str:access_token>",
        lazy_view(
            "posthog.api.sharing:SharingViewerPageViewSet", as_view_actions={"get": "retrieve", "post": "retrieve"}
        ),
    ),
    path(
        "shared/<str:access_token>",
        lazy_view(
            "posthog.api.sharing:SharingViewerPageViewSet", as_view_actions={"get": "retrieve", "post": "retrieve"}
        ),
    ),
    path(
        "embedded/<str:access_token>",
        lazy_view(
            "posthog.api.sharing:SharingViewerPageViewSet", as_view_actions={"get": "retrieve", "post": "retrieve"}
        ),
    ),
    path("render_query", lazy_view("posthog.views:render_query"), name="render_query"),
    path(
        "exporter",
        lazy_view("posthog.api.sharing:SharingViewerPageViewSet", as_view_actions={"get": "retrieve"}),
    ),
    path(
        "exporter/<str:access_token>",
        lazy_view("posthog.api.sharing:SharingViewerPageViewSet", as_view_actions={"get": "retrieve"}),
    ),
    path("site_app/<int:id>/<str:token>/<str:hash>/", lazy_view("posthog.api.site_app:get_site_app")),
    path("", include((oauth2_urls, "oauth2_provider"), namespace="oauth2_provider")),
    # ingestion
    # NOTE: When adding paths here that should be public make sure to update ALWAYS_ALLOWED_ENDPOINTS in middleware.py
    opt_slash_path("report", lazy_view("posthog.api.report:get_csp_event")),  # CSP violation reports
    opt_slash_path("robots.txt", lazy_view("posthog.views:robots_txt")),
    opt_slash_path("llms.txt", lazy_view("posthog.views:llms_txt")),
    # Without these, the catch-all route answers with the app's HTML page, which agents read as a broken catalog
    opt_slash_path("ai-catalog.json", lazy_view("posthog.views:not_found")),
    opt_slash_path(".well-known/ai-catalog.json", lazy_view("posthog.views:not_found")),
    # posthog.com keeps the one maintained copy, so the contact and expiry date cannot go stale here.
    opt_slash_path(
        ".well-known/security.txt",
        RedirectView.as_view(url="https://posthog.com/.well-known/security.txt", permanent=True),
    ),
    opt_slash_path(
        ".well-known/http-message-signatures-directory",
        lazy_view("posthog.web_bot_auth:http_message_signatures_directory"),
    ),
    opt_slash_path(
        ".well-known/apple-app-site-association",
        lazy_view("posthog.mobile_app_links:apple_app_site_association"),
    ),
    opt_slash_path(
        ".well-known/assetlinks.json",
        lazy_view("posthog.mobile_app_links:android_asset_links"),
    ),
    # auth
    opt_slash_path("logout", lazy_view("posthog.api.authentication:logout"), name="logout"),
    opt_slash_path(
        "reauth/complete",
        lazy_view("posthog.api.authentication:sso_reauth_complete"),
        name="sso_reauth_complete",
    ),
    path(
        "login/<str:backend>/",
        lazy_view("posthog.api.authentication:sso_login"),
        name="social_begin",
    ),  # overrides from `social_django.urls` to validate proper license
    # GitHub account linking (identity-only, separate from the login pipeline).
    # Must precede `social_django.urls` so the latter's `complete/<str:backend>/` doesn't swallow it.
    path(
        "complete/github-link/",
        lazy_view("posthog.api.github_callback.views:github_oauth_callback"),
        name="github_link_complete",
    ),
    opt_slash_path(
        "integrations/github/callback",
        lazy_view("posthog.api.github_callback.views:github_setup_callback"),
        name="github_team_integration_setup_callback",
    ),
    # Slack user-identity linking — mirrors the GitHub per-user pattern above,
    # and likewise must precede `social_django.urls` for the same reason.
    path(
        "complete/slack-link/start/",
        lazy_view("products.slack_app.backend.views:slack_user_link_authorize"),
        name="slack_link_start",
    ),
    path(
        "complete/slack-link/",
        lazy_view("products.slack_app.backend.views:slack_user_link_callback"),
        name="slack_link_complete",
    ),
    path(
        "complete/slack-tool-connect/",
        lazy_view("products.slack_app.backend.views:slack_tool_connect"),
        name="slack_tool_connect",
    ),
    path(
        "complete/slack-tool-connected/",
        lazy_view("products.slack_app.backend.views:slack_tool_connected"),
        name="slack_tool_connected",
    ),
    path("", include("social_django.urls", namespace="social")),
    path("uploaded_media/<str:image_uuid>", lazy_view("posthog.api.uploaded_media:download")),
    opt_slash_path(
        "slack/interactivity-callback",
        lazy_view("products.slack_app.backend.api:posthog_code_interactivity_handler"),
    ),
    opt_slash_path(
        "slack/event-callback",
        lazy_view("products.slack_app.backend.api:posthog_code_event_handler"),
    ),
    opt_slash_path(
        "slack/command-callback",
        lazy_view("products.slack_app.backend.views:slack_app_command_handler"),
    ),
    opt_slash_path(
        "slack/workspace/claims",
        lazy_view("products.slack_app.backend.api:slack_workspace_claims_view"),
    ),
    # GitHub App webhook — ingress fans it out to the registered product consumers.
    # It stays in core because the App is shared: no single product owns its registration.
    opt_slash_path("webhooks/github/pr", github_app_webhook),
    opt_slash_path("webhooks/github", github_app_webhook),
    # Linear App webhook. It stays in core for the same reason: the Linear integration is shared.
    opt_slash_path("webhooks/linear", lazy_factory(_build_linear_webhook, name="linear_webhook")),
    opt_slash_path(
        "webhooks/provisioning-reviews/slack/interactivity",
        lazy_factory(_build_provisioning_slack_webhook, name="provisioning_reviews_slack_webhook"),
    ),
    # Message preferences
    path(
        "messaging-preferences/<str:token>/",
        lazy_view("products.messaging.backend.presentation.views.recipient_preferences:preferences_page"),
        name="message_preferences",
    ),
    opt_slash_path(
        "messaging-preferences/update",
        lazy_view("products.messaging.backend.presentation.views.recipient_preferences:update_preferences"),
        name="message_preferences_update",
    ),
    # In production metrics use a separate port (8001), so external clients cannot
    # see them. See bin/granian_metrics.py for the production metrics setup.
    *(
        [
            path("_metrics", lazy_view("posthog.views:metrics_view")),
            path("decode", lazy_view("posthog.temporal.codec_server:decode_payloads"), name="temporal_decode"),
        ]
        if settings.DEBUG
        else []
    ),
    # Used in posthog-js e2e tests.
    *([path("delete_events/", lazy_view("posthog.api.playwright_setup:delete_events"))] if settings.TEST else []),
    # Temporal UI decryption is needed in tests even when DEBUG is off.
    *(
        [path("decode", lazy_view("posthog.temporal.codec_server:decode_payloads"), name="temporal_decode")]
        if settings.TEST and not settings.DEBUG
        else []
    ),
    # Precedes the artifact route, which would otherwise read "sandbox" as a token.
    re_path(
        r"^canvas-artifacts/sandbox/(?P<content_hash>[0-9a-f]{64})/index\.html$",
        lazy_view("products.canvas.backend.presentation.views:canvas_sandbox_document"),
        name="canvas-sandbox-document",
    ),
    re_path(
        r"^canvas-artifacts/task-preview/(?P<token>[A-Za-z0-9_-]+)/index\.html$",
        lazy_view("products.tasks.backend.presentation.views.artifact_preview:task_artifact_preview"),
        name="task-artifact-preview",
    ),
    re_path(
        r"^canvas-artifacts/(?P<token>[^/]+)/(?P<artifact_path>.+)$",
        lazy_view("products.canvas.backend.presentation.views:canvas_artifact"),
        name="canvas-artifact",
    ),
    # Preserve the host and query when redirecting the legacy signup URL.
    opt_slash_path("sign-up", RedirectView.as_view(url="/signup", permanent=True, query_string=True)),
    # Public frontend routes must precede the authenticated catch-all.
    re_path("preflight", _HOME),
    re_path("signup", _HOME),
    re_path(r"signup\/[A-Za-z0-9\-]*", _HOME),
    re_path("reset", _HOME),
    re_path("organization/billing/subscribed", _HOME),
    re_path("organization/confirm-creation", _HOME),
    re_path("login", _HOME),
    re_path("unsubscribe", _HOME),
    # Public bridges for desktop-app share links — deep-link into PostHog Desktop.
    re_path(r"code/canvas/[^/]+/[^/]+", _HOME),
    re_path(r"code/task/[^/]+", _HOME),
    re_path("verify_email", _HOME),
    re_path(r"agentic/account-mismatch", _HOME),
    # OAuth redirect target when logging the local frontend into a remote cloud region;
    # the SPA handles the code→token exchange client-side, so it must load without auth.
    re_path(r"^oauth/callback", _HOME),
    opt_slash_path("device", lazy_view("posthog.frontend_views:device_approval_page")),
    re_path(r"^.*", lazy_view("posthog.frontend_views:home_with_region_redirect")),
]
