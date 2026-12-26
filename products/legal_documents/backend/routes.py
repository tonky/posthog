from django.urls import URLPattern, path

from posthog.api.routing import RouterRegistry, lazy_routes, lazy_view

api_urlpatterns: list[URLPattern] = [
    path(
        "pandadoc",
        lazy_view("products.legal_documents.backend.presentation.webhook:legal_document_pandadoc_webhook"),
        name="legal_document_pandadoc_webhook",
    )
]


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.organizations.register(
        "legal_documents",
        "products.legal_documents.backend.presentation.views:LegalDocumentViewSet",
        "organization_legal_documents",
        ["organization_id"],
    )
