"""Routes for the agentic provisioning namespace, included from ``ee/urls.py``.

Partner endpoints live under ``/api/agentic/`` and are ``csrf_exempt`` (they
authenticate with a signed client assertion, client credentials, PKCE, or an OAuth
access token, never a session cookie). The consent and login routes are
browser-facing and keep CSRF protection.
"""

from django.urls import path, re_path
from django.views.decorators.csrf import csrf_exempt

from posthog.api.routing import lazy_view

_VIEWS = "ee.api.agentic_provisioning.views"

urlpatterns = [
    path(
        "api/agentic/provisioning/client_registration",
        lazy_view(f"{_VIEWS}:ClientRegistrationView", as_view=True, decorators=(csrf_exempt,)),
        name="agentic_provisioning_client_registration",
    ),
    path(
        "api/agentic/provisioning/account_requests",
        lazy_view(f"{_VIEWS}:AccountRequestsView", as_view=True, decorators=(csrf_exempt,)),
        name="agentic_provisioning_account_requests",
    ),
    path(
        "api/agentic/oauth/token",
        lazy_view(f"{_VIEWS}:OAuthTokenView", as_view=True, decorators=(csrf_exempt,)),
        name="agentic_provisioning_oauth_token",
    ),
    path(
        "api/agentic/provisioning/resources",
        lazy_view(f"{_VIEWS}:ResourcesCreateView", as_view=True, decorators=(csrf_exempt,)),
        name="agentic_provisioning_resources_create",
    ),
    path(
        "api/agentic/provisioning/resources/<str:resource_id>/rotate_credentials",
        lazy_view(f"{_VIEWS}:RotateCredentialsView", as_view=True, decorators=(csrf_exempt,)),
        name="agentic_provisioning_rotate_credentials",
    ),
    path(
        "api/agentic/provisioning/resources/<str:resource_id>/remove",
        lazy_view(f"{_VIEWS}:ResourceRemoveView", as_view=True, decorators=(csrf_exempt,)),
        name="agentic_provisioning_resource_remove",
    ),
    path(
        "api/agentic/provisioning/resources/<str:resource_id>",
        lazy_view(f"{_VIEWS}:ResourceDetailView", as_view=True, decorators=(csrf_exempt,)),
        name="agentic_provisioning_resource_detail",
    ),
    path(
        "api/agentic/provisioning/limits",
        lazy_view(f"{_VIEWS}:LimitsView", as_view=True, decorators=(csrf_exempt,)),
        name="agentic_provisioning_limits",
    ),
    path(
        "api/agentic/provisioning/deep_links",
        lazy_view(f"{_VIEWS}:DeepLinksView", as_view=True, decorators=(csrf_exempt,)),
        name="agentic_provisioning_deep_links",
    ),
    path("api/agentic/authorize", lazy_view(f"{_VIEWS}:agentic_authorize"), name="agentic_authorize"),
    path(
        "api/agentic/authorize/pending/",
        lazy_view(f"{_VIEWS}:AuthorizePendingView", as_view=True),
        name="agentic_authorize_pending",
    ),
    path(
        "api/agentic/authorize/confirm/",
        lazy_view(f"{_VIEWS}:AuthorizeConfirmView", as_view=True),
        name="agentic_authorize_confirm",
    ),
    # APPEND_SLASH is off, so a link that gains a trailing slash would otherwise render the app with the token unspent.
    re_path(r"^agentic/+login/*$", lazy_view(f"{_VIEWS}:agentic_login"), name="agentic_login"),
]
