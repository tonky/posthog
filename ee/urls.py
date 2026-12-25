from typing import Any

from django.conf import settings
from django.urls import include, path, re_path

from posthog.api.routing import lazy_factory, lazy_include, lazy_view


def _build_vercel_webhook():
    from posthog.ingress.vercel.provider import build_vercel_provider  # noqa: PLC0415
    from posthog.ingress.views import build_webhook_view  # noqa: PLC0415

    return build_webhook_view(build_vercel_provider())


def extend_api_router() -> None:
    from posthog.api import (  # noqa: PLC0415
        organizations_router,
        projects_router,
        router as root_router,
    )

    root_router.register("billing", "ee.api.billing:BillingViewset", "billing")
    organizations_router.register(
        "billing", "ee.api.organization_billing:OrganizationBillingViewSet", "organization_billing", ["organization_id"]
    )
    organizations_router.register(
        "billing", "ee.api.billing:OrganizationPathBillingViewset", "billing_organization", ["organization_id"]
    )
    projects_router.register("billing", "ee.api.project_billing:ProjectBillingViewSet", "project_billing", ["team_id"])
    projects_router.register(
        "billing", "ee.api.billing:ProjectBillingPeriodViewSet", "project_billing_period", ["team_id"]
    )
    root_router.register("integrations", "ee.api.integration:PublicIntegrationViewSet", "integration")
    projects_router.register("hooks", "products.cdp.backend.api.hooks:HookViewSet", "project_hooks", ["team_id"])
    projects_router.register(
        "conversations", "ee.api.conversation:ConversationViewSet", "project_conversations", ["team_id"]
    )
    projects_router.register(
        "core_memory", "ee.api.core_memory:MaxCoreMemoryViewSet", "project_core_memory", ["team_id"]
    )
    projects_router.register("max_tools", "ee.api.max_tools:MaxToolsViewSet", "project_max_tools", ["team_id"])


def _ensure_admin_registered() -> None:
    from django.contrib import admin  # noqa: PLC0415
    from django.contrib.admin.exceptions import NotRegistered  # noqa: PLC0415

    from django_otp.plugins.otp_static.models import StaticDevice  # noqa: PLC0415
    from django_otp.plugins.otp_totp.models import TOTPDevice  # noqa: PLC0415

    from posthog.admin import register_all_admin  # noqa: PLC0415

    register_all_admin()
    for model in (StaticDevice, TOTPDevice):
        try:
            admin.site.unregister(model)
        except NotRegistered:
            pass


def _get_admin_portal_patterns() -> list[Any]:
    from django.views.generic import RedirectView  # noqa: PLC0415

    from posthog.admin.console.urls import urlpatterns as console_urlpatterns  # noqa: PLC0415
    from posthog.admin.oauth2 import admin_oauth2_callback  # noqa: PLC0415
    from posthog.admin.oauth_views import admin_auth_check, admin_oauth_success  # noqa: PLC0415
    from posthog.middleware import impersonated_session_logout  # noqa: PLC0415

    from ee.admin.loginas_views import loginas_user, upgrade_impersonation  # noqa: PLC0415

    _ensure_admin_registered()
    return [
        path("admin/oauth2/callback", admin_oauth2_callback, name="admin_oauth2_callback"),
        path("admin/oauth2/success", admin_oauth_success, name="admin_oauth2_success"),
        path("admin/auth_check", admin_auth_check, name="admin_auth_check"),
        path("admin/logout/", impersonated_session_logout, name="loginas-logout"),
        path("admin/login/user/<str:user_id>/", loginas_user, name="loginas-user-login"),
        path("admin/impersonation/upgrade/", upgrade_impersonation, name="impersonation-upgrade"),
        path(
            "admin/posthog/duckgresserver/",
            RedirectView.as_view(url="/admin/managed_warehouse/duckgresserver/", permanent=False, query_string=True),
        ),
        path(
            "admin/posthog/duckgresserver/<path:url_suffix>",
            RedirectView.as_view(
                url="/admin/managed_warehouse/duckgresserver/%(url_suffix)s", permanent=False, query_string=True
            ),
        ),
        *console_urlpatterns,
        path("admin/", include("loginas.urls")),
    ]


def _get_django_admin_patterns() -> list[Any]:
    from django.contrib import admin  # noqa: PLC0415

    _ensure_admin_registered()
    return list(admin.site.get_urls())


if settings.ADMIN_PORTAL_ENABLED:
    from django.views.generic import RedirectView

    admin_urlpatterns: list[Any] = [
        path("admin", RedirectView.as_view(url="/admin/", permanent=False, query_string=True)),
        lazy_include(
            "",
            "ee.urls:_get_admin_portal_patterns",
            prefix_guard="admin/",
            view_name_prefixes=("admin_", "loginas-", "impersonation-"),
        ),
        lazy_include(
            "admin/",
            "ee.urls:_get_django_admin_patterns",
            app_name="admin",
            namespace="admin",
        ),
    ]
else:
    admin_urlpatterns = []

urlpatterns: list[Any] = [
    path("api/saml/metadata/", lazy_view("posthog.api.sso:saml_metadata_view")),
    re_path(
        r"^login/vercel/?$",
        lazy_view("ee.api.vercel.vercel_sso:VercelSSOViewSet", as_view_actions={"get": "sso_redirect"}),
    ),
    re_path(
        r"^login/vercel/continue/?$",
        lazy_view("ee.api.vercel.vercel_sso:VercelSSOViewSet", as_view_actions={"get": "sso_continue"}),
    ),
    re_path(
        r"^connect/vercel/callback/?$",
        lazy_view("ee.api.vercel.vercel_connect:VercelConnectCallbackViewSet", as_view_actions={"get": "callback"}),
    ),
    re_path(
        r"^api/vercel/connect/complete/?$",
        lazy_view("ee.api.vercel.vercel_connect:VercelConnectLinkViewSet", as_view_actions={"post": "complete"}),
    ),
    re_path(
        r"^api/vercel/connect/session/?$",
        lazy_view("ee.api.vercel.vercel_connect:VercelConnectLinkViewSet", as_view_actions={"get": "session_info"}),
    ),
    path("webhooks/vercel", lazy_factory(_build_vercel_webhook, name="vercel_webhooks"), name="vercel_webhooks"),
    lazy_include(
        "api/partners/stripe/",
        "ee.partners.stripe.api.provisioning.urls",
        view_name_prefixes=("stripe_provisioning_",),
    ),
    path("", include("ee.api.agentic_provisioning.urls")),
    *admin_urlpatterns,
]
