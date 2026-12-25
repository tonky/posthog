from django.urls import path, re_path
from django.views.generic.base import RedirectView

from posthog.api.routing import lazy_view
from posthog.utils import opt_slash_path

# Keep inline to match posthog.api.oauth.metadata.AGENT_AUTH_SKILL_URL without eagerly
# importing posthog.api.oauth at URLconf load time.
_AGENT_AUTH_SKILL_URL = "https://posthog.com/auth.md"

app_name = "oauth2_provider"  # We need this to match the namepace of django-oauth-toolkit for reverse lookups within their views to work

urlpatterns = [
    opt_slash_path(
        "oauth/authorize",
        lazy_view("posthog.api.oauth:OAuthAuthorizationView", as_view=True),
        name="authorize",
    ),
    opt_slash_path(
        "oauth/token",
        lazy_view("posthog.api.oauth:OAuthTokenView", as_view=True),
        name="token",
    ),
    opt_slash_path(
        "oauth/revoke",
        lazy_view("posthog.api.oauth:OAuthRevokeTokenView", as_view=True),
        name="revoke",
    ),
    opt_slash_path(
        "oauth/introspect",
        lazy_view("posthog.api.oauth:OAuthIntrospectTokenView", as_view=True),
        name="introspect",
    ),
    opt_slash_path(
        "oauth/device-authorization",
        lazy_view("posthog.api.oauth:OAuthDeviceAuthorizationView", as_view=True),
        name="device-authorization",
    ),
    re_path(
        r"^\.well-known/openid-configuration/?$",
        lazy_view("posthog.api.oauth:OAuthConnectDiscoveryInfoView", as_view=True),
        name="oidc-connect-discovery-info",
    ),
    re_path(
        r"^\.well-known/oauth-authorization-server/?$",
        lazy_view("posthog.api.oauth:OAuthAuthorizationServerMetadataView", as_view=True),
        name="oauth-authorization-server-metadata",
    ),
    re_path(
        r"^\.well-known/oauth-protected-resource/?$",
        lazy_view("posthog.api.oauth:OAuthProtectedResourceMetadataView", as_view=True),
        name="oauth-protected-resource-metadata",
    ),
    # Agents that look for the manifest at the service root, the auth.md convention, reach the shared copy.
    path("auth.md", RedirectView.as_view(url=_AGENT_AUTH_SKILL_URL, permanent=True), name="auth-md-manifest"),
    path(
        ".well-known/jwks.json",
        lazy_view("posthog.api.oauth:OAuthJwksInfoView", as_view=True),
        name="jwks-info",
    ),
    opt_slash_path(
        "oauth/userinfo",
        lazy_view("posthog.api.oauth:OAuthUserInfoView", as_view=True),
        name="user-info",
    ),
    opt_slash_path(
        "oauth/register",
        lazy_view("posthog.api.oauth:DynamicClientRegistrationView", as_view=True),
        name="register",
    ),
    opt_slash_path(
        "oauth/scopes",
        lazy_view("posthog.api.oauth.scope_reference:OAuthScopeReferenceView", as_view=True),
        name="scopes",
    ),
    opt_slash_path(
        "oauth/cimd/verification-token-check",
        lazy_view("posthog.api.oauth.cimd_verification_check:CIMDVerificationCheckView", as_view=True),
        name="cimd-verification-token-check",
    ),
    opt_slash_path(
        "oauth/ema/trusted-issuer",
        lazy_view("posthog.api.oauth.ema_issuer:EmaTrustedIssuerView", as_view=True),
        name="ema-trusted-issuer",
    ),
]
