"""URL patterns that core mounts outside the project router.

Core splices each list into ``posthog/urls.py`` at a fixed position, because the order of
``urlpatterns`` decides which pattern matches first.
"""

from django.urls import URLPattern, path
from django.views.decorators.csrf import csrf_exempt

from posthog.api.routing import lazy_view

user_urlpatterns: list[URLPattern] = [
    path(
        "api/users/<str:user_id>/signal_autonomy/",
        lazy_view("products.signals.backend.views:SignalUserAutonomyConfigView", as_view=True),
        name="user_signal_autonomy",
    ),
]

internal_urlpatterns: list[URLPattern] = [
    path(
        "api/projects/<str:team_id>/internal/signals/emit",
        lazy_view(
            "products.signals.backend.views:InternalSignalViewSet",
            as_view_actions={"post": "emit"},
            decorators=(csrf_exempt,),
        ),
    ),
]
