from typing import Any

from django.urls import URLPattern

from posthog.api.routing import RouterRegistry, lazy_factory
from posthog.utils import opt_slash_path


def _build_docs_reports_webhook() -> Any:
    from posthog.ingress.posthog_docs.provider import build_posthog_docs_provider  # noqa: PLC0415
    from posthog.ingress.views import build_webhook_view  # noqa: PLC0415

    return build_webhook_view(build_posthog_docs_provider())


webhook_urlpatterns: list[URLPattern] = [
    opt_slash_path("docs-reports", lazy_factory(_build_docs_reports_webhook, name="docs_reports_webhook")),
]


def register_routes(routers: RouterRegistry) -> None:
    return None
