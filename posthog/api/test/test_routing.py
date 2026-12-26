import re
import sys
import types
import random
import pathlib
import threading
import importlib.util
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from posthog.test.base import APIBaseTest, count_organization_access_cache_round_trips

from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.db.models import Count
from django.db.models.functions import Lower
from django.test import Client, RequestFactory, SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import NoReverseMatch, URLResolver, clear_url_caches, get_resolver, include, path, resolve, reverse
from django.utils import timezone

import structlog
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from parameterized import parameterized
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from posthog.api.current_alias_deprecation import (
    CURRENT_ALIAS_DEPRECATION,
    CURRENT_ALIAS_DOCS_URL,
    CURRENT_ALIAS_SUNSET,
)
from posthog.api.request_scope import ScopeLevel, resolve_request_scope
from posthog.api.routing import (
    DefaultRouterPlusPlus,
    LazyPrefixResolver,
    PathParameter,
    RouterRegistry,
    TeamAndOrgViewSetMixin,
    lazy_routes,
    lazy_view,
)
from posthog.api.scope_resolution import STATE_DEPENDENT_VIEWS, reads_user_state, view_name
from posthog.auth import ProjectSecretAPIKeyAuthentication
from posthog.models.file_system.file_system import FileSystem
from posthog.models.oauth import OAuthAccessToken, OAuthApplication
from posthog.models.organization import Organization
from posthog.models.personal_api_key import PersonalAPIKey
from posthog.models.project import Project
from posthog.models.scoping import get_current_team_id
from posthog.models.team.team import Team
from posthog.models.uploaded_media import UploadedMedia
from posthog.models.user_facet_settings import UserFacetSettings
from posthog.models.utils import generate_random_token_personal, hash_key_value
from posthog.permissions import APIScopePermission
from posthog.products import product_app_names
from posthog.queryset_paging import stable_queryset_ordering

from products.access_control.backend.models.access_control import AccessControl


class FooSerializer(serializers.ModelSerializer):
    class Meta:
        model = UploadedMedia
        fields = ["id", "file_name", "archived_at"]


class FooViewSet(TeamAndOrgViewSetMixin, viewsets.ModelViewSet):
    scope_object = "INTERNAL"
    queryset = UploadedMedia.objects.all()
    serializer_class = FooSerializer

    @action(detail=False, methods=["get"])
    def current_scope(self, request, **kwargs):
        return Response({"team_id": get_current_team_id()})

    @action(detail=False, methods=["get"])
    def facet_products(self, request: Request, **kwargs: Any) -> Response:
        facet_settings = UserFacetSettings.objects.for_team(self.team_id)
        return Response({"products": list(facet_settings.values_list("product", flat=True))})


class OrganizationFooViewSet(FooViewSet):
    filter_rewrite_rules = {"organization_id": "team__organization_id"}


class ScopedFooViewSet(TeamAndOrgViewSetMixin, viewsets.ModelViewSet):
    scope_object = "annotation"
    scope_object_read_actions = ["list", "retrieve", "log_context"]
    queryset = UploadedMedia.objects.all()
    serializer_class = FooSerializer

    @action(detail=False, methods=["get"])
    def log_context(self, request, **kwargs):
        return Response({"team_id": structlog.contextvars.get_contextvars().get("team_id")})


class ScopedOrganizationFooViewSet(ScopedFooViewSet):
    filter_rewrite_rules = {"organization_id": "team__organization_id"}


class OrderedFooViewSet(TeamAndOrgViewSetMixin, viewsets.ModelViewSet):
    scope_object = "INTERNAL"
    queryset = UploadedMedia.objects.filter(archived_at__isnull=False).order_by("archived_at")
    serializer_class = FooSerializer


class TypedPathFooViewSet(TeamAndOrgViewSetMixin, viewsets.GenericViewSet):
    scope_object = "INTERNAL"
    path_parameters = {
        "pk": PathParameter(type=UUID, description="A UUID string identifying this foo."),
        "number": int,
        "foo_id": UUID,
    }

    def list(self, request: Request, **kwargs: Any) -> Response:
        return Response({"kwargs": {name: type(value).__name__ for name, value in kwargs.items()}})

    def retrieve(self, request: Request, pk: UUID, **kwargs: Any) -> Response:
        return Response({"pk_type": type(pk).__name__})

    @action(detail=True, methods=["get"], url_path=r"numbers/(?P<number>[^/]+)")
    def numbers(self, request: Request, pk: UUID, number: int, **kwargs: Any) -> Response:
        return Response({"pk_type": type(pk).__name__, "number": number})


@pytest.mark.parametrize(
    "path_parameters",
    [
        {"parent_lookup_team_id": int},
        {"parent_lookup_foo_id": UUID},
        {"project_id": int},
        {"organization_id": UUID},
        {"pk": float},
        {"pk": PathParameter(type=float)},  # type: ignore[arg-type]
    ],
)
def test_path_parameters_reject_parent_lookups_and_unsupported_types(path_parameters: dict[str, Any]) -> None:
    with pytest.raises(ImproperlyConfigured):
        type("BadPathViewSet", (TeamAndOrgViewSetMixin, viewsets.GenericViewSet), {"path_parameters": path_parameters})


def test_stable_queryset_ordering_adds_a_primary_key_tiebreaker() -> None:
    queryset = stable_queryset_ordering(UploadedMedia.objects.order_by("archived_at"))

    assert queryset.query.order_by == ("archived_at", "pk")

    expression_queryset = stable_queryset_ordering(FileSystem.objects.order_by(Lower("path")))

    assert expression_queryset.query.order_by[-1] == "pk"

    annotated_queryset = stable_queryset_ordering(
        UploadedMedia.objects.annotate(count=Count("id")).order_by("file_name")
    )

    assert annotated_queryset.query.order_by == ("file_name", "pk")


def test_stable_queryset_ordering_leaves_sliced_and_values_grouped_querysets_unchanged() -> None:
    sliced_queryset = UploadedMedia.objects.order_by("archived_at")[:1]

    assert stable_queryset_ordering(sliced_queryset) is sliced_queryset

    grouped_queryset = UploadedMedia.objects.values("team_id").annotate(count=Count("id")).order_by("team_id")

    assert stable_queryset_ordering(grouped_queryset).query.order_by == ("team_id",)


test_router = DefaultRouterPlusPlus()

# A team_id-nested parent (distinct from the project_id-nested one below) so the mixin's
# team_id vs project_id filtering can be exercised. Deliberately NOT named `environments`:
# EnvironmentsRewriteMiddleware rewrites any `/api/environments/*` path onto `/api/projects/*`,
# which would mask the team_id-lookup behavior these tests cover.
test_team_nested_router = test_router.register(r"team_nested", FooViewSet, "team_nested")
test_team_nested_router.register(r"foos", FooViewSet, "team_nested_foos", ["team_id"])
test_ordered_router = test_router.register(r"team_ordered", OrderedFooViewSet, "team_ordered")
test_ordered_router.register(r"foos", OrderedFooViewSet, "team_ordered_foos", ["team_id"])

test_projects_router = test_router.register(r"projects", FooViewSet, "projects")
test_projects_router.register(r"foos", FooViewSet, "project_foos", ["project_id"])
test_typed_foos_router = test_projects_router.register(
    r"typed_foos", TypedPathFooViewSet, "project_typed_foos", ["project_id"]
)
test_typed_foos_router.register(r"bars", TypedPathFooViewSet, "project_typed_foo_bars", ["project_id", "foo_id"])

test_organizations_router = test_router.register(r"organizations", FooViewSet, "organizations")
test_organizations_router.register(r"foos", OrganizationFooViewSet, "organization_foos", ["organization_id"])

scoped_test_environments_router = test_router.register(r"scoped_environments", ScopedFooViewSet, "scoped_environments")
scoped_test_environments_router.register(r"scoped_foos", ScopedFooViewSet, "scoped_environment_foos", ["team_id"])

scoped_test_projects_router = test_router.register(r"scoped_projects", ScopedFooViewSet, "scoped_projects")
scoped_test_projects_router.register(r"scoped_foos", ScopedFooViewSet, "scoped_project_foos", ["project_id"])

scoped_test_organizations_router = test_router.register(
    r"scoped_organizations", ScopedFooViewSet, "scoped_organizations"
)
scoped_test_organizations_router.register(
    r"scoped_foos", ScopedOrganizationFooViewSet, "scoped_organization_foos", ["organization_id"]
)


urlpatterns = [
    path("api/", include(test_router.urls)),
]


@override_settings(ROOT_URLCONF=__name__)
class TestTeamAndOrgViewSetMixinSpanTagging(APIBaseTest):
    """The request (root) span should be tagged with team_id for team/project views."""

    def _recording_tracer(self):
        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        return provider.get_tracer("test"), exporter

    def _root_span(self, exporter):
        spans = [s for s in exporter.get_finished_spans() if s.name == "test-request-root"]
        self.assertEqual(len(spans), 1)
        return spans[0]

    def test_team_view_tags_request_span_with_team_id(self):
        tracer, exporter = self._recording_tracer()
        with tracer.start_as_current_span("test-request-root"):
            response = self.client.get(f"/api/team_nested/{self.team.id}/foos/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._root_span(exporter).attributes["team_id"], self.team.id)

    def test_organization_view_does_not_tag_team_id(self):
        # Org-scoped views have no single team, so the stamp must not fire.
        tracer, exporter = self._recording_tracer()
        with tracer.start_as_current_span("test-request-root"):
            response = self.client.get(f"/api/organizations/{self.organization.id}/foos/")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("team_id", self._root_span(exporter).attributes or {})


@override_settings(ROOT_URLCONF=__name__)
class TestTeamAndOrgViewSetMixinLogContext(APIBaseTest):
    """Every log line of a team-scoped request should name the team the view resolved."""

    def setUp(self):
        super().setUp()
        self.key_value = generate_random_token_personal()
        PersonalAPIKey.objects.create(
            label="Test key",
            user=self.user,
            secure_value=hash_key_value(self.key_value),
            scopes=["*"],
        )

    def test_a_key_authenticated_request_binds_the_team(self):
        # A fresh client carries no session, so `request.user` is anonymous for the whole
        # middleware chain and DRF authenticates inside the view. That is the shape of every
        # API-key call, and the middleware that reads `request.user` binds nothing for it.
        response = Client().get(
            f"/api/scoped_environments/{self.team.id}/scoped_foos/log_context/",
            HTTP_AUTHORIZATION=f"Bearer {self.key_value}",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["team_id"], self.team.id)

    def test_a_session_request_binds_the_url_team_over_the_users_current_team(self):
        other_team = Team.objects.create(organization=self.organization, project=self.project)
        self.user.current_team = self.team
        self.user.save()

        response = self.client.get(f"/api/scoped_environments/{other_team.id}/scoped_foos/log_context/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["team_id"], other_team.id)


@override_settings(ROOT_URLCONF=__name__)  # Use `urlpatterns` from this file and not from `posthog.urls`
class TestTeamAndOrgViewSetMixin(APIBaseTest):
    def setUp(self):
        super().setUp()
        _, _, other_org_team = Organization.objects.bootstrap(user=self.user)
        self.other_org_media = UploadedMedia.objects.create(team=other_org_team)
        _, other_project_team = Project.objects.create_with_team(
            initiating_user=self.user, organization=self.organization
        )
        self.other_project_media = UploadedMedia.objects.create(team=other_project_team)
        other_team = Team.objects.create(organization=self.organization, project=self.project)
        self.other_team_media = UploadedMedia.objects.create(team=other_team)
        self.current_team_media = UploadedMedia.objects.create(team=self.team)

    def test_team_nested_filtering(self):
        response = self.client.get(f"/api/team_nested/{self.team.id}/foos/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)  # Just current_team_media

    def test_team_nested_pagination_adds_primary_key_tiebreaker(self):
        marker = timezone.now()
        first = UploadedMedia.objects.create(team=self.team, archived_at=marker)
        second = UploadedMedia.objects.create(team=self.team, archived_at=marker)

        first_page = self.client.get(f"/api/team_ordered/{self.team.id}/foos/?limit=1")
        second_page = self.client.get(f"/api/team_ordered/{self.team.id}/foos/?limit=1&offset=1")

        self.assertEqual(first_page.status_code, 200)
        self.assertEqual(second_page.status_code, 200)
        self.assertEqual(first_page.json()["results"][0]["id"], str(first.id))
        self.assertEqual(second_page.json()["results"][0]["id"], str(second.id))

    def test_project_nested_filtering(self):
        response = self.client.get(f"/api/projects/{self.team.id}/foos/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 2)  # Both current_team_media and other_team_media

    @parameterized.expand(
        [
            ("project_view", "projects", False),
            ("team_view", "team_nested", False),
            ("child_environment", "team_nested", True),
        ]
    )
    def test_scoped_request_reads_the_team_row_once(self, _name: str, prefix: str, child_environment: bool) -> None:
        UserFacetSettings.objects.unscoped().create(
            team=self.team, user=self.user, product=UserFacetSettings.Product.LOGS
        )
        url_team = (
            Team.objects.create(organization=self.organization, project=self.project, parent_team=self.team)
            if child_environment
            else self.team
        )

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(f"/api/{prefix}/{url_team.id}/foos/facet_products/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"products": [UserFacetSettings.Product.LOGS]})
        tables_read = [match.group(1) for q in queries if (match := re.search(r'FROM "(\w+)"', q["sql"]))]
        self.assertEqual(tables_read.count("posthog_team"), 1, tables_read)
        self.assertNotIn("posthog_project", tables_read)

    @parameterized.expand([("missing_project", False), ("child_environment_id", True)])
    def test_project_view_for_an_id_that_names_no_project_is_not_found(
        self, _name: str, child_environment: bool
    ) -> None:
        url_id = (
            Team.objects.create(organization=self.organization, project=self.project, parent_team=self.team).id
            if child_environment
            else self.team.id + 10_000
        )

        response = self.client.get(f"/api/projects/{url_id}/foos/")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["detail"], "Project not found.")

    def test_organization_nested_filtering(self):
        response = self.client.get(f"/api/organizations/{self.organization.id}/foos/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 3)  # All except other_org_media

    def test_team_scope_context_set_from_url_team_not_user_current_team(self):
        # User's "current" team is set to self.team, but the URL targets another
        # team in the same org. The team scope context inside the view must reflect
        # the URL's team, not user.current_team_id (otherwise queries would silently
        # mismatch — same class of bug as #50899).
        other_team = Team.objects.create(organization=self.organization, project=self.project)
        self.user.current_team = self.team
        self.user.save()

        # Capture the scope before the request — `dispatch()` resets via
        # ContextVar.reset(token), which restores whatever was in scope before
        # the view fired. Some test runners may have leftover scope from
        # earlier tests on the same thread; we just assert the wrapper
        # restored the pre-request value, not unconditionally None.
        pre_request_scope = get_current_team_id()

        response = self.client.get(f"/api/team_nested/{other_team.id}/foos/current_scope/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["team_id"], other_team.id)
        self.assertEqual(get_current_team_id(), pre_request_scope)

    def test_team_scope_context_set_from_url_for_project_view(self):
        response = self.client.get(f"/api/projects/{self.team.id}/foos/current_scope/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["team_id"], self.team.id)

    @override_settings(ORGANIZATION_ACCESS_CACHE_ENABLED=True)
    def test_scoped_request_reads_membership_once_and_skips_access_controls_without_the_feature(self) -> None:
        url = f"/api/scoped_projects/{self.team.id}/scoped_foos/"
        self.client.get(url)

        with (
            count_organization_access_cache_round_trips() as cache_round_trips,
            CaptureQueriesContext(connection) as queries,
        ):
            response = self.client.get(url)

        assert response.status_code == 200
        assert cache_round_trips("organization_access:") == 1
        assert cache_round_trips("ip_restrictions:") == 2
        assert cache_round_trips(None) == 3
        assert not [query for query in queries.captured_queries if AccessControl._meta.db_table in query["sql"]]

    @parameterized.expand(
        [
            ("uuid", "{id}/", 200, {"pk_type": "UUID"}),
            ("second_capture", "{id}/numbers/7/", 200, {"pk_type": "UUID", "number": 7}),
            ("list_route_has_no_pk", "", 200, {"kwargs": {"parent_lookup_project_id": "str"}}),
            (
                "parent_lookup",
                "{id}/bars/",
                200,
                {"kwargs": {"parent_lookup_project_id": "str", "parent_lookup_foo_id": "UUID"}},
            ),
            ("malformed_parent_lookup", "not-a-uuid/bars/", 404, None),
            ("malformed_uuid", "not-a-uuid/", 404, None),
            ("malformed_second_capture", "{id}/numbers/seven/", 404, None),
            ("max_bigint", "{id}/numbers/9223372036854775807/", 200, {"pk_type": "UUID", "number": 2**63 - 1}),
            ("above_bigint", "{id}/numbers/9223372036854775808/", 404, None),
            ("underscore_separator", "{id}/numbers/1_000/", 404, None),
            ("leading_space", "{id}/numbers/%207/", 404, None),
            ("negative", "{id}/numbers/-7/", 404, None),
            ("non_ascii_digit", "{id}/numbers/%D9%A7/", 404, None),
        ]
    )
    def test_path_parameters_reach_the_handler_parsed(
        self, _name: str, suffix: str, expected_status: int, expected_body: dict | None
    ) -> None:
        url = f"/api/projects/{self.team.id}/typed_foos/{suffix.format(id='3f1c9f0e-2b7a-4a5f-9c1d-8e6b2a4f7d31')}"

        response = self.client.get(url)

        self.assertEqual(response.status_code, expected_status)
        if expected_body is not None:
            self.assertEqual(response.json(), expected_body)

    def test_path_parameters_parse_after_authentication(self) -> None:
        self.client.logout()

        response = self.client.get(f"/api/projects/{self.team.id}/typed_foos/not-a-uuid/")

        self.assertEqual(response.status_code, 401)

    def test_cannot_override_special_methods(self):
        with pytest.raises(Exception) as e:

            class _TestViewSet1(TeamAndOrgViewSetMixin):
                def get_permissions(self):
                    pass

        assert (
            str(e.value)
            == "Method get_permissions is protected and should not be overridden. Add additional 'permission_classes' via the class attribute instead. Or in exceptional use cases use dangerously_get_permissions instead"
        )

        with pytest.raises(Exception) as e:

            class _TestViewSet2(TeamAndOrgViewSetMixin):
                def get_authenticators(self):
                    pass

        assert (
            str(e.value)
            == "Method get_authenticators is protected and should not be overridden. Add additional 'authentication_classes' via the class attribute instead"
        )

        with pytest.raises(Exception) as e:

            class _TestViewSet3(TeamAndOrgViewSetMixin):
                def get_queryset(self):
                    pass

        assert (
            str(e.value)
            == "Method get_queryset is protected and should not be overridden. Use safely_get_queryset instead"
        )

        with pytest.raises(Exception) as e:

            class _TestViewSet4(TeamAndOrgViewSetMixin):
                def get_object(self):
                    pass

        assert str(e.value) == (
            "Method get_object is protected and should not be overridden. "
            "Use safely_get_object, or read_object for a view without a queryset, instead"
        )


@override_settings(ROOT_URLCONF=__name__)
class TestDeactivatedOrganizationBlocksRequests(APIBaseTest):
    def setUp(self):
        super().setUp()
        self.key_value = generate_random_token_personal()
        PersonalAPIKey.objects.create(
            label="Test key",
            user=self.user,
            secure_value=hash_key_value(self.key_value),
            scopes=["*"],
        )
        UploadedMedia.objects.create(team=self.team)

    def _get_with_key(self):
        return self.client.get(
            f"/api/scoped_environments/{self.team.id}/scoped_foos/",
            HTTP_AUTHORIZATION=f"Bearer {self.key_value}",
        )

    def _deactivate(self, reason=None):
        self.organization.is_active = False
        self.organization.is_not_active_reason = reason
        self.organization.save(update_fields=["is_active", "is_not_active_reason"])

    def test_personal_api_key_is_refused_once_the_organization_is_deactivated(self):
        self.assertEqual(self._get_with_key().status_code, 200)

        self._deactivate(reason="Access revoked due to unpaid balance.")

        response = self._get_with_key()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "organization_deactivated")
        self.assertIn("Access revoked due to unpaid balance.", response.json()["detail"])

    @parameterized.expand([(False, 403), (True, 200), (None, 200)])
    def test_session_auth_checks_organization_activation(self, is_active, expected_status):
        self.organization.is_active = is_active
        self.organization.save(update_fields=["is_active"])

        response = self.client.get(f"/api/scoped_environments/{self.team.id}/scoped_foos/")

        self.assertEqual(response.status_code, expected_status)
        if expected_status == 403:
            self.assertEqual(response.json()["code"], "organization_deactivated")
            self.organization.is_active = True
            self.organization.save(update_fields=["is_active"])
            self.assertEqual(self.client.get(f"/api/scoped_environments/{self.team.id}/scoped_foos/").status_code, 200)

    def test_a_key_still_reaches_an_active_organization_of_the_same_user(self):
        self._deactivate()
        _, _, other_team = Organization.objects.bootstrap(user=self.user)
        # bootstrap makes the new organization current, which would let a check that reads
        # current_organization pass for the wrong reason. Put the deactivated one back.
        self.user.current_organization = self.organization
        self.user.save()

        response = self.client.get(
            f"/api/scoped_environments/{other_team.id}/scoped_foos/",
            HTTP_AUTHORIZATION=f"Bearer {self.key_value}",
        )

        self.assertEqual(response.status_code, 200)

    def test_a_root_write_is_refused_for_a_deactivated_current_organization(self):
        # A 400 here would mean the request reached the serializer, which is the bypass this guards.
        self._deactivate()

        response = self.client.post("/api/scoped_projects/", {}, HTTP_AUTHORIZATION=f"Bearer {self.key_value}")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "organization_deactivated")

    def test_a_root_read_still_works_so_a_member_can_switch_organization(self):
        self._deactivate()

        response = self.client.get("/api/scoped_projects/", HTTP_AUTHORIZATION=f"Bearer {self.key_value}")

        self.assertEqual(response.status_code, 200)


@override_settings(ROOT_URLCONF=__name__)
class TestOAuthAccessTokenAuthentication(APIBaseTest):
    """Test that OAuth access tokens work through the routing layer with proper permissions"""

    def setUp(self):
        super().setUp()

        self.oauth_app = OAuthApplication.objects.create(
            name="Test App",
            client_type=OAuthApplication.CLIENT_CONFIDENTIAL,
            authorization_grant_type=OAuthApplication.GRANT_AUTHORIZATION_CODE,
            redirect_uris="https://example.com/callback",
            algorithm="RS256",
            skip_authorization=False,
            organization=self.organization,
            user=self.user,
        )

        self.access_token = OAuthAccessToken.objects.create(
            user=self.user,
            application=self.oauth_app,
            token="pha_test_oauth_access_token_123",
            expires=timezone.now() + timedelta(hours=1),
            scope="annotation:read",
        )

    def test_oauth_token_can_access_team_resources(self):
        media = UploadedMedia.objects.create(team=self.team, file_name="Test note")

        response = self.client.get(
            f"/api/scoped_environments/{self.team.id}/scoped_foos/",
            headers={"authorization": f"Bearer {self.access_token.token}"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)
        self.assertEqual(response.json()["results"][0]["id"], str(media.id))

    def test_oauth_token_cannot_access_other_team_resources(self):
        """Test that OAuth tokens respect team boundaries"""
        # Create a different user and their organization (user is NOT a member of this org)
        from posthog.models import User

        other_user = User.objects.create(email="other@example.com")
        _, _, other_team = Organization.objects.bootstrap(user=other_user)
        UploadedMedia.objects.create(team=other_team)

        response = self.client.get(
            f"/api/scoped_environments/{other_team.id}/scoped_foos/",
            headers={"authorization": f"Bearer {self.access_token.token}"},
        )

        # Should not have access to other org's team (self.user is not a member of other_org)
        self.assertEqual(response.status_code, 403)

    def test_oauth_token_can_access_organization_resources(self):
        """Test that OAuth tokens can access organization-scoped resources"""
        UploadedMedia.objects.create(team=self.team)

        response = self.client.get(
            f"/api/scoped_organizations/{self.organization.id}/scoped_foos/",
            headers={"authorization": f"Bearer {self.access_token.token}"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)

    def test_oauth_token_fails_with_expired_token(self):
        """Test that expired OAuth tokens are rejected"""
        expired_token = OAuthAccessToken.objects.create(
            user=self.user,
            application=self.oauth_app,
            token="pha_expired_oauth_token_123",
            expires=timezone.now() - timedelta(hours=1),
            scope="annotation:read",
        )

        response = self.client.get(
            f"/api/scoped_environments/{self.team.id}/scoped_foos/",
            headers={"authorization": f"Bearer {expired_token.token}"},
        )

        self.assertEqual(response.status_code, 401)

    def test_oauth_token_works_alongside_session_auth(self):
        """Test that OAuth authentication is part of the authentication chain"""
        # First, verify session auth works
        UploadedMedia.objects.create(team=self.team)
        response = self.client.get(f"/api/scoped_environments/{self.team.id}/scoped_foos/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)

        # Logout and verify OAuth token works
        self.client.logout()
        response = self.client.get(f"/api/scoped_environments/{self.team.id}/scoped_foos/")
        self.assertEqual(response.status_code, 401)

        # Now use OAuth token
        response = self.client.get(
            f"/api/scoped_environments/{self.team.id}/scoped_foos/",
            headers={"authorization": f"Bearer {self.access_token.token}"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)


def test_router_registry_add_returns_item_and_resolves_by_name():
    registry = RouterRegistry()
    item = DefaultRouterPlusPlus().register(r"things", FooViewSet, "things")
    assert registry.add("things", item) is item
    assert registry.get("things") is item


def test_router_registry_rejects_duplicate_name():
    registry = RouterRegistry()
    item = DefaultRouterPlusPlus().register(r"things", FooViewSet, "things")
    registry.add("things", item)
    with pytest.raises(ValueError):
        registry.add("things", item)


def test_router_registry_get_unknown_name_lists_known():
    registry = RouterRegistry()
    registry.add("things", DefaultRouterPlusPlus().register(r"things", FooViewSet, "things"))
    with pytest.raises(KeyError, match="things"):
        registry.get("missing")


# --- Product route auto-discovery -----------------------------------------------------
# Mirrors the discovery loop in posthog/api/__init__.py so the tests exercise the same
# filter (products.* app whose `.routes` module exists).


def _discover_product_route_modules():
    modules = []
    for app_name in product_app_names():
        module_name = f"{app_name}.routes"
        if importlib.util.find_spec(module_name) is None:
            continue
        modules.append(importlib.import_module(module_name))
    return modules


def _build_product_routes(modules):
    router = DefaultRouterPlusPlus()
    registry = RouterRegistry()
    registry.set_root(router)
    registry.add("projects", router.register(r"projects", FooViewSet, "projects"))
    registry.add("organizations", router.register(r"organizations", FooViewSet, "organizations"))
    for module in modules:
        module.register_routes(registry)
    return router


def _url_signature(router):
    return sorted((str(pattern.pattern), pattern.name) for pattern in router.materialize_all())


def _iter_router_viewset_actions(router):
    for pattern in router.materialize_all():
        callback = getattr(pattern, "callback", None)
        viewset_class = getattr(callback, "cls", None)
        actions = getattr(callback, "actions", None)
        if viewset_class is None or actions is None:
            continue
        yield pattern.name, viewset_class, set(actions.values())


def test_lazy_router_materialize_all_resolves_every_registered_viewset():
    """Canary: materialize_all() imports every lazy 'module:Class' string, rejects name collisions,
    and checks static object_names registry parity."""
    from posthog.api import router

    from products.access_control.backend.facade.object_names import (
        _discover_resources_with_object_access_controls_from_routes,
        resources_with_object_access_controls,
    )

    patterns = router.materialize_all()
    assert patterns, "expected materialized URL patterns from the main API router"
    assert all(resolver.is_materialized for resolver in router._lazy_resolvers)
    assert router.check_no_eager_lazy_name_collisions() == []
    assert resources_with_object_access_controls() == _discover_resources_with_object_access_controls_from_routes()


def test_import_posthog_urls_stays_under_file_budget():
    """Guard against upstream syncs re-introducing eager product/view imports into posthog.urls."""
    import os
    import json
    import subprocess

    repo_root = str(pathlib.Path(__file__).resolve().parents[3])
    probe = (
        "import json, os, sys, django\n"
        f"REPO = os.path.realpath({repo_root!r})\n"
        "def repo_files():\n"
        "    out = set()\n"
        "    for mod in list(sys.modules.values()):\n"
        "        fn = getattr(mod, '__file__', None)\n"
        "        if not fn:\n"
        "            continue\n"
        "        real = os.path.realpath(fn)\n"
        "        if real.startswith(REPO + '/') and real.endswith('.py'):\n"
        "            rel = real[len(REPO) + 1:]\n"
        "            if rel.startswith(('.venv/', 'node_modules/')) or '/site-packages/' in rel:\n"
        "                continue\n"
        "            out.add(rel)\n"
        "    return out\n"
        "django.setup()\n"
        "s1 = repo_files()\n"
        "import posthog.urls\n"
        "from django.urls import get_resolver\n"
        "_ = get_resolver().url_patterns\n"
        "s2 = repo_files()\n"
        "added = sorted(s2 - s1)\n"
        "print(json.dumps({'setup': len(s1), 'urls_total': len(s2), 'added': len(added), 'sample_added': added[:25]}))\n"
    )
    env = os.environ.copy()
    env.update(
        {
            "DJANGO_SETTINGS_MODULE": "posthog.settings",
            "DEBUG": "1",
            "TEST": "1",
            "SKIP_SERVICE_VERSION_REQUIREMENTS": "1",
        }
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    json_lines = [line for line in proc.stdout.splitlines() if line.startswith("{")]
    assert json_lines, f"expected JSON output from import-budget probe, got stderr:\n{proc.stderr}"
    counts = json.loads(json_lines[-1])
    max_total_files = 2100
    max_added_by_urls = 200
    assert counts["urls_total"] <= max_total_files, (
        f"import posthog.urls loaded {counts['urls_total']} repo .py files "
        f"(budget <= {max_total_files}; setup={counts['setup']}, added={counts['added']}, "
        f"sample_added={counts['sample_added']})"
    )
    assert counts["added"] <= max_added_by_urls, (
        f"import posthog.urls added {counts['added']} repo .py files beyond django.setup() "
        f"(budget <= {max_added_by_urls}; sample_added={counts['sample_added']})"
    )


def test_product_route_discovery_is_order_independent():
    modules = _discover_product_route_modules()
    assert modules, "expected to discover product route modules"
    in_order = _url_signature(_build_product_routes(modules))
    shuffled = modules[:]
    random.Random(20240601).shuffle(shuffled)
    out_of_order = _url_signature(_build_product_routes(shuffled))
    assert in_order == out_of_order


def test_discovery_covers_every_product_with_a_routes_module():
    # Every routes.py on disk must be reachable through INSTALLED_APPS, otherwise the loop
    # would silently drop it. parents[3] of .../posthog/api/test/test_routing.py is the repo root.
    repo_root = pathlib.Path(__file__).resolve().parents[3]
    on_disk = {
        f"products.{path.parent.parent.name}.backend.routes" for path in repo_root.glob("products/*/backend/routes.py")
    }
    discovered = {module.__name__ for module in _discover_product_route_modules()}
    assert discovered == on_disk


def test_every_discovered_routes_module_is_callable():
    modules = _discover_product_route_modules()
    missing = [m.__name__ for m in modules if not callable(getattr(m, "register_routes", None))]
    assert not missing, f"routes modules without a register_routes callable: {missing}"


def test_project_secret_api_key_authentication_routes_include_api_scope_permission():
    from posthog.api import router

    _assert_project_secret_api_key_routes_include_api_scope_permission(router)


def _assert_project_secret_api_key_routes_include_api_scope_permission(router):
    missing = []
    authenticator = ProjectSecretAPIKeyAuthentication()
    for route_name, viewset_class, actions in _iter_router_viewset_actions(router):
        if ProjectSecretAPIKeyAuthentication not in viewset_class.authentication_classes:
            continue

        for action_name in actions:
            view = viewset_class()
            view.action = action_name
            view.request = type("Request", (), {"successful_authenticator": authenticator})()
            view.kwargs = {}
            permissions = view.get_permissions()
            if not any(isinstance(permission, APIScopePermission) for permission in permissions):
                missing.append(f"{route_name}:{viewset_class.__name__}.{action_name}")

    assert not missing, (
        "ProjectSecretAPIKeyAuthentication routes must include APIScopePermission from get_permissions(): "
        + ", ".join(sorted(missing))
    )


def test_project_secret_api_key_route_contract_fails_without_api_scope_permission():
    class MisconfiguredPSAKViewSet(viewsets.GenericViewSet):
        authentication_classes = [ProjectSecretAPIKeyAuthentication]

        def list(self, request):
            return Response({})

    router = DefaultRouterPlusPlus()
    router.register(r"misconfigured-psak", MisconfiguredPSAKViewSet, "misconfigured_psak")

    with pytest.raises(AssertionError, match="misconfigured_psak-list:MisconfiguredPSAKViewSet.list"):
        _assert_project_secret_api_key_routes_include_api_scope_permission(router)


def test_project_secret_api_key_route_contract_passes_with_team_and_org_mixin():
    class ConfiguredPSAKViewSet(TeamAndOrgViewSetMixin, viewsets.GenericViewSet):
        authentication_classes = [ProjectSecretAPIKeyAuthentication]
        scope_object = "endpoint"

        def list(self, request):
            return Response({})

    router = DefaultRouterPlusPlus()
    router.register(r"configured-psak", ConfiguredPSAKViewSet, "configured_psak")

    _assert_project_secret_api_key_routes_include_api_scope_permission(router)


def test_router_registry_add_rejects_products_caller():
    registry = RouterRegistry()
    item = DefaultRouterPlusPlus().register(r"things", FooViewSet, "things")
    # Give the calling frame a products.* __name__ so the guard sees a product caller.
    namespace = {"registry": registry, "item": item, "__name__": "products.fake.backend.routes"}
    source = "def _caller():\n    registry.add('things', item)\n_caller()"
    with pytest.raises(RuntimeError, match="core-owned"):
        exec(compile(source, "products/fake/backend/routes.py", "exec"), namespace)


class TestCurrentAliasDeprecationHeaders(APIBaseTest):
    @parameterized.expand(
        [
            ("project_route", "/api/projects/@current/feature_flags/", "/api/projects/{project_id}/feature_flags/"),
            (
                "query_string_kept",
                "/api/projects/@current/feature_flags/?limit=1",
                "/api/projects/{project_id}/feature_flags/?limit=1",
            ),
            (
                "environment_route",
                "/api/environments/@current/feature_flags/",
                "/api/projects/{team_id}/feature_flags/",
            ),
            (
                "organization_route",
                "/api/organizations/@current/members/",
                "/api/organizations/{organization_id}/members/",
            ),
            ("detail_route_has_no_parent_to_resolve", "/api/projects/@current/", None),
        ]
    )
    def test_current_alias_response_is_deprecated_with_resolved_successor(
        self, _name: str, url: str, successor: str | None
    ) -> None:
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Deprecation"], CURRENT_ALIAS_DEPRECATION)
        self.assertEqual(response["Sunset"], CURRENT_ALIAS_SUNSET)
        docs_link = f'<{CURRENT_ALIAS_DOCS_URL}>; rel="deprecation"'
        if successor is None:
            self.assertEqual(response["Link"], docs_link)
        else:
            expected = successor.format(
                project_id=self.team.project_id, team_id=self.team.id, organization_id=self.organization.id
            )
            self.assertEqual(response["Link"], f'<{expected}>; rel="successor-version", {docs_link}')

    def test_refused_current_alias_request_gets_no_successor(self) -> None:
        other_team = Team.objects.create(organization=self.organization, project=self.project)
        key_value = generate_random_token_personal()
        PersonalAPIKey.objects.create(
            label="Other team key",
            user=self.user,
            secure_value=hash_key_value(key_value),
            scopes=["*"],
            scoped_teams=[other_team.id],
        )

        response = self.client.get(
            "/api/projects/@current/feature_flags/", headers={"Authorization": f"Bearer {key_value}"}
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response["Deprecation"], CURRENT_ALIAS_DEPRECATION)
        self.assertEqual(response["Link"], f'<{CURRENT_ALIAS_DOCS_URL}>; rel="deprecation"')

    def test_successor_keeps_the_path_encoded_and_leaves_out_credentials(self) -> None:
        key_value = generate_random_token_personal()
        PersonalAPIKey.objects.create(
            label="Query string key", user=self.user, secure_value=hash_key_value(key_value), scopes=["*"]
        )
        self.client.logout()

        response = self.client.options(
            f"/api/projects/@current/feature_flags/1%3Fa%0Ab/?limit=1&personal_api_key={key_value}"
        )

        self.assertEqual(response.status_code, 200)
        successor = f"/api/projects/{self.team.project_id}/feature_flags/1%3Fa%0Ab/?limit=1"
        self.assertEqual(
            response["Link"], f'<{successor}>; rel="successor-version", <{CURRENT_ALIAS_DOCS_URL}>; rel="deprecation"'
        )

    def test_request_naming_its_project_is_not_deprecated(self) -> None:
        response = self.client.get(f"/api/projects/{self.team.project_id}/feature_flags/")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Deprecation", response)


class TestStateDependentViews(SimpleTestCase):
    def test_every_entry_names_a_routed_view(self) -> None:
        routed: set[str] = set()
        patterns = list(get_resolver().url_patterns)
        while patterns:
            pattern = patterns.pop()
            if isinstance(pattern, URLResolver):
                patterns.extend(pattern.url_patterns)
                continue
            name = view_name(pattern.callback)
            routed.add(name)
            routed.update(f"{name}.{action}" for action in (getattr(pattern.callback, "actions", None) or {}).values())

        assert sorted(STATE_DEPENDENT_VIEWS - routed) == []

    @parameterized.expand(
        [
            ("github_without_a_team", "github", {}, True),
            ("github_with_a_blank_team", "github", {"team_id": ""}, True),
            ("github_with_a_team", "github", {"team_id": 5}, False),
            ("slack_with_a_team", "slack", {"team_id": 5, "slack_team_id": "T1"}, False),
        ]
    )
    def test_integration_start_reads_user_state_only_without_a_team_in_the_body(
        self, _name: str, provider: str, body: dict[str, Any], expected: bool
    ) -> None:
        request = RequestFactory().post(f"/api/users/@me/integrations/{provider}/start/")
        request.resolver_match = resolve(request.path)

        assert reads_user_state(request, SimpleNamespace(data=body)) is expected


class TestResolveRequestScope(SimpleTestCase):
    path_team = Team(id=11, project_id=10, organization_id=UUID("00000000-0000-0000-0000-00000000000a"))
    token_team = Team(id=21, project_id=20, organization_id=UUID("00000000-0000-0000-0000-00000000000b"))
    key_team = Team(id=31, project_id=30, organization_id=UUID("00000000-0000-0000-0000-00000000000c"))

    @parameterized.expand(
        [
            ("path_id", ScopeLevel.TEAM, {"team_id": "11"}, False, False, ("path", "11")),
            ("path_wins_over_token_and_key", ScopeLevel.TEAM, {"team_id": "11"}, True, True, ("path", "11")),
            ("alias_takes_token", ScopeLevel.TEAM, {"team_id": "@current"}, True, False, ("token", "21")),
            ("token_names_project", ScopeLevel.PROJECT, {"project_id": "@current"}, True, False, ("token", "20")),
            ("token_before_secret_key", ScopeLevel.TEAM, {"team_id": "@current"}, True, True, ("token", "21")),
            (
                "view_without_token_takes_key",
                ScopeLevel.TEAM,
                {"team_id": "@current"},
                False,
                True,
                ("secret_key", "31"),
            ),
            (
                "organization_from_key",
                ScopeLevel.ORGANIZATION,
                {"organization_id": "@current"},
                False,
                True,
                ("secret_key", "00000000-0000-0000-0000-00000000000c"),
            ),
            (
                "organization_path",
                ScopeLevel.ORGANIZATION,
                {"organization_id": "00000000-0000-0000-0000-00000000000a"},
                False,
                True,
                ("path", "00000000-0000-0000-0000-00000000000a"),
            ),
            ("flat_route_without_credential", ScopeLevel.TEAM, {}, False, False, None),
            ("alias_without_credential", ScopeLevel.PROJECT, {"project_id": "@current"}, False, False, None),
        ]
    )
    def test_resolves_scope_from_the_request_only(
        self,
        _name: str,
        level: ScopeLevel,
        path_kwargs: dict[str, str],
        accepts_token: bool,
        has_secret_key: bool,
        expected: tuple[str, str] | None,
    ) -> None:
        resolved = resolve_request_scope(
            level,
            path_kwargs=path_kwargs,
            token_team=(lambda: self.token_team) if accepts_token else None,
            secret_key_team=self.key_team if has_secret_key else None,
        )

        assert (None if resolved is None else (resolved.source.value, resolved.scope_id)) == expected


class TestLazyDRFRouting(SimpleTestCase):
    def test_lazy_prefix_resolve_reverse_and_isolation(self) -> None:
        """Lazy ViewSet registrations materialize only the matching prefix on resolve() and reverse()."""
        imported: list[str] = []

        class AlphaViewSet(viewsets.ViewSet):
            def list(self, request: Request, **kwargs: Any) -> Response:
                return Response({"ok": "alpha"})

            @action(detail=True, methods=["post"])
            def duplicate_to_projects(self, request: Request, pk: str | None = None, **kwargs: Any) -> Response:
                return Response({"pk": pk})

        class BetaViewSet(viewsets.ViewSet):
            def list(self, request: Request, **kwargs: Any) -> Response:
                return Response({"ok": "beta"})

        class BetaChildViewSet(viewsets.ViewSet):
            def list(self, request: Request, **kwargs: Any) -> Response:
                return Response({"ok": "beta-child"})

        def _plain_view(request: Any) -> Any:
            return Response({"plain": True})

        _plain_view.csrf_exempt = True  # type: ignore[attr-defined]
        _plain_view.ip_restrictions_exempt = True  # type: ignore[attr-defined]

        fake_alpha_mod = types.ModuleType("_test_lazy_alpha_mod")
        fake_alpha_mod.AlphaViewSet = AlphaViewSet  # type: ignore[attr-defined]
        fake_beta_mod = types.ModuleType("_test_lazy_beta_mod")
        fake_beta_mod.BetaViewSet = BetaViewSet  # type: ignore[attr-defined]
        fake_beta_mod.BetaChildViewSet = BetaChildViewSet  # type: ignore[attr-defined]
        fake_plain_mod = types.ModuleType("_test_lazy_plain_mod")
        fake_plain_mod.plain_view = _plain_view  # type: ignore[attr-defined]

        def _fake_import(dotted_path: str) -> Any:
            imported.append(dotted_path)
            mod_name, _, attr = dotted_path.partition(":")
            mods = {
                "_test_lazy_alpha_mod": fake_alpha_mod,
                "_test_lazy_beta_mod": fake_beta_mod,
                "_test_lazy_plain_mod": fake_plain_mod,
            }
            return getattr(mods[mod_name], attr)

        lazy_router = DefaultRouterPlusPlus()
        projects = lazy_router.register(r"projects", FooViewSet, "projects")
        projects.register(r"alphas", "_test_lazy_alpha_mod:AlphaViewSet", "project_alphas", ["project_id"])
        beta = projects.register(r"betas", "_test_lazy_beta_mod:BetaViewSet", "project_betas", ["team_id"])
        beta.register(
            r"sharing", "_test_lazy_beta_mod:BetaChildViewSet", "project_beta_sharing", ["team_id", "beta_id"]
        )

        urlconf_mod = types.ModuleType("_test_lazy_urlconf")
        urlconf_mod.urlpatterns = [  # type: ignore[attr-defined]
            path("health/", lambda req: None, name="unrelated_health"),
            path("plain/", lazy_view("_test_lazy_plain_mod:plain_view"), name="lazy_plain"),
            path("api/", include(lazy_router.urls)),
        ]
        sys.modules["_test_lazy_urlconf"] = urlconf_mod
        clear_url_caches()
        try:
            with (
                override_settings(ROOT_URLCONF="_test_lazy_urlconf"),
                pytest.MonkeyPatch.context() as mp,
            ):
                mp.setattr("posthog.api.routing._import_lazy_target", _fake_import)

                # 1. Building URL patterns imported nothing.
                assert imported == []
                assert all(
                    isinstance(r, LazyPrefixResolver) and not r.is_materialized for r in lazy_router._lazy_resolvers
                )

                # 2. Unrelated reverse() must NOT materialize any lazy prefix or lazy_view.
                assert reverse("unrelated_health") == "/health/"
                assert reverse("lazy_plain") == "/plain/"
                assert imported == []

                # 3. Resolving & reversing alpha materializes ONLY alpha (not beta/sharing/plain).
                match = resolve("/api/projects/7/alphas/99/duplicate_to_projects/")
                assert match.url_name == "project_alphas-duplicate-to-projects"
                assert imported == ["_test_lazy_alpha_mod:AlphaViewSet"]

                # Interleaved reverse -> resolve -> reverse must still work after root._populate() already ran.
                assert (
                    reverse("project_alphas-duplicate-to-projects", kwargs={"parent_lookup_project_id": 7, "pk": 99})
                    == "/api/projects/7/alphas/99/duplicate_to_projects"
                )
                assert imported == ["_test_lazy_alpha_mod:AlphaViewSet"]

                # 4. Reversing a nested lazy route materializes ONLY that nested prefix.
                assert (
                    reverse(
                        "project_beta_sharing-list", kwargs={"parent_lookup_team_id": 7, "parent_lookup_beta_id": 3}
                    )
                    == "/api/projects/7/betas/3/sharing"
                )
                assert imported == ["_test_lazy_alpha_mod:AlphaViewSet", "_test_lazy_beta_mod:BetaChildViewSet"]

                # 5. Unknown reverse raises NoReverseMatch without materializing remaining prefixes.
                with pytest.raises(NoReverseMatch):
                    reverse("does_not_exist-list")
                assert imported == ["_test_lazy_alpha_mod:AlphaViewSet", "_test_lazy_beta_mod:BetaChildViewSet"]

                # 6. lazy_view stays unimported across unrelated reverse/resolve and materializes
                # on matching resolve(), preserving exact view identity and middleware attributes.
                assert "_test_lazy_plain_mod:plain_view" not in imported
                plain_match = resolve("/plain/")
                assert "_test_lazy_plain_mod:plain_view" in imported
                assert getattr(plain_match.func, "csrf_exempt", False) is True
                assert getattr(plain_match.func, "ip_restrictions_exempt", False) is True
        finally:
            sys.modules.pop("_test_lazy_urlconf", None)
            clear_url_caches()

    def test_lazy_prefix_materialization_is_thread_safe_and_reentrant(self) -> None:
        build_count = 0
        barrier = threading.Barrier(4)

        class ThreadSafeViewSet(viewsets.ViewSet):
            def list(self, request: Request, **kwargs: Any) -> Response:
                return Response({})

        router = DefaultRouterPlusPlus()
        router.register(r"concurrent", "_fake:ThreadSafeViewSet", "concurrent")
        resolver = router._lazy_resolvers[0] if router._lazy_resolvers else router.urls[0]
        assert isinstance(resolver, LazyPrefixResolver)

        orig_build = router._build_urls_for_entry

        def _counting_build(*args: Any, **kwargs: Any) -> Any:
            nonlocal build_count
            build_count += 1
            return orig_build(*args, **kwargs)

        results: list[list[Any]] = []
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("posthog.api.routing._import_lazy_target", lambda _p: ThreadSafeViewSet)
            mp.setattr(router, "_build_urls_for_entry", _counting_build)

            def _worker() -> None:
                barrier.wait()
                results.append(resolver.materialize())

            threads = [threading.Thread(target=_worker) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

        assert build_count == 1
        assert len(results) == 4
        assert all(r is results[0] for r in results)

        # Re-entrant import (e.g. module body triggers resolve/materialize on the same resolver) must not deadlock.
        reentrant_router = DefaultRouterPlusPlus()
        reentrant_router.register(r"reentrant", "_fake:ReentrantViewSet", "reentrant")
        reentrant_resolver = reentrant_router.urls[0]
        assert isinstance(reentrant_resolver, LazyPrefixResolver)
        reentered = False

        def _reentrant_import(_path: str) -> Any:
            nonlocal reentered
            if not reentered:
                reentered = True
                # Re-entering materialize() while the outer import is unlocked must succeed cleanly.
                reentrant_resolver.materialize()
            return ThreadSafeViewSet

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("posthog.api.routing._import_lazy_target", _reentrant_import)
            pats = reentrant_resolver.materialize()
        assert reentered is True
        assert pats

    def test_materialize_all_rejects_eager_lazy_route_name_collision(self) -> None:
        class DummyViewSet(viewsets.ViewSet):
            def list(self, request: Request, **kwargs: Any) -> Response:
                return Response({})

        router = DefaultRouterPlusPlus()
        router.register(r"eager_dup", DummyViewSet, "shared_basename")
        router.register(r"lazy_dup", "_fake:DummyViewSet", "shared_basename")

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("posthog.api.routing._import_lazy_target", lambda _p: DummyViewSet)
            assert router.check_no_eager_lazy_name_collisions() == ["shared_basename-list"]
            with pytest.raises(ImproperlyConfigured, match="shared_basename-list"):
                router.materialize_all()

    def test_parent_child_segment_guard_skips_parent_materialization(self) -> None:
        from django.urls import include, path

        class ParentVS(viewsets.ViewSet):
            def list(self, request: Request, **kwargs: Any) -> Response:
                return Response({})

        class ChildVS(viewsets.ViewSet):
            def list(self, request: Request, **kwargs: Any) -> Response:
                return Response({})

        router = DefaultRouterPlusPlus()
        parent = router.register(r"parents", "_fake:ParentVS", "parents")
        parent.register(r"children", "_fake:ChildVS", "parent_children", ["parent_id"])

        mod = types.ModuleType("_test_lazy_parent_child")
        mod.urlpatterns = [path("api/", include(router.urls))]  # type: ignore[attr-defined]
        sys.modules["_test_lazy_parent_child"] = mod
        clear_url_caches()
        try:
            targets = {"_fake:ParentVS": ParentVS, "_fake:ChildVS": ChildVS}
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr("posthog.api.routing._import_lazy_target", targets.__getitem__)
                match = resolve("/api/parents/42/children/", urlconf="_test_lazy_parent_child")
                assert match.url_name == "parent_children-list"
                parent_res, child_res = router._lazy_resolvers
                assert not parent_res.is_materialized
                assert child_res.is_materialized
        finally:
            sys.modules.pop("_test_lazy_parent_child", None)
            clear_url_caches()

    def test_lazy_include_and_lazy_factory_defer_imports_and_preserve_converters(self) -> None:
        from django.http import HttpResponse
        from django.urls import path, reverse
        from django.views.decorators.csrf import csrf_exempt

        from posthog.api.routing import lazy_factory, lazy_include, lazy_view

        sub_mod = types.ModuleType("_test_lazy_inc_sub")
        sub_mod.urlpatterns = [  # type: ignore[attr-defined]
            path("items/<int:item_id>/", lambda _req, **_kw: HttpResponse("ok"), name="sub-item-detail")
        ]

        factory_calls = 0

        def _make_view():
            nonlocal factory_calls
            factory_calls += 1
            return csrf_exempt(lambda _req: HttpResponse("hook"))

        inc = lazy_include(
            "api/projects/<int:team_id>/sub/",
            "_test_lazy_inc_sub:urlpatterns",
            view_name_prefixes=("sub-",),
        )
        hook_cb = lazy_factory(_make_view, name="test_hook")
        plain_cb = lazy_view("_test_lazy_plain:DummyCBV", as_view=True, decorators=(csrf_exempt,))

        plain_mod = types.ModuleType("_test_lazy_plain")

        class DummyCBV:
            @classmethod
            def as_view(cls, **_kw: Any):
                return lambda _req: HttpResponse("cbv")

        plain_mod.DummyCBV = DummyCBV  # type: ignore[attr-defined]

        root_mod = types.ModuleType("_test_lazy_inc_root")
        root_mod.urlpatterns = [  # type: ignore[attr-defined]
            path("ping/", lambda _req: HttpResponse("pong"), name="root-ping"),
            path("hook/", hook_cb, name="root-hook"),
            path("cbv/", plain_cb, name="root-cbv"),
            inc,
        ]
        sys.modules["_test_lazy_inc_root"] = root_mod
        sys.modules["_test_lazy_inc_sub"] = sub_mod
        sys.modules["_test_lazy_plain"] = plain_mod
        clear_url_caches()
        try:
            # Unrelated reverse must not materialize LazyIncludeResolver or call factory.
            assert reverse("root-ping", urlconf="_test_lazy_inc_root") == "/ping/"
            assert not inc.is_materialized
            assert factory_calls == 0

            # Reversing matching view name materializes LazyIncludeResolver and preserves <int:team_id>.
            assert (
                reverse("sub-item-detail", kwargs={"team_id": 7, "item_id": 9}, urlconf="_test_lazy_inc_root")
                == "/api/projects/7/sub/items/9/"
            )
            assert inc.is_materialized

            # Factory invoked at most once and preserves csrf_exempt.
            assert getattr(hook_cb, "csrf_exempt", False) is True
            assert hook_cb(None).content == b"hook"
            assert factory_calls == 1
            assert getattr(plain_cb, "csrf_exempt", False) is True
        finally:
            for name in ("_test_lazy_inc_root", "_test_lazy_inc_sub", "_test_lazy_plain"):
                sys.modules.pop(name, None)
            clear_url_caches()

    def test_console_staff_groups_ast_matches_discover(self) -> None:
        from posthog.admin.console.registry import ConsoleRegistry, console

        ast_groups = ConsoleRegistry().staff_groups()
        console.discover()
        discovered_groups = console.staff_groups()
        assert ast_groups == discovered_groups
        assert len(ast_groups) > 0

    def test_lazy_view_materializes_on_external_cls_access_but_not_lookup_str(self) -> None:
        from rest_framework.views import APIView

        class _WalkedAPIView(APIView):
            def get(self, request):
                return Response({"ok": True})

        mod = types.ModuleType("_test_lazy_walk_view")
        mod.WalkedAPIView = _WalkedAPIView  # type: ignore[attr-defined]
        sys.modules["_test_lazy_walk_view"] = mod
        try:
            cb = lazy_view("_test_lazy_walk_view:WalkedAPIView", as_view=True)
            pat = path("walked/", cb, name="walked-view")
            # Django's URLPattern.lookup_str must NOT materialize the lazy view.
            assert pat.lookup_str == "_test_lazy_walk_view.WalkedAPIView"
            assert cb._view is None  # type: ignore[attr-defined]
            # Any external route walker inspecting callback.cls / view_class MUST materialize it.
            assert getattr(pat.callback, "cls", None) is _WalkedAPIView
            assert getattr(pat.callback, "view_class", None) is _WalkedAPIView
            assert cb._view is not None  # type: ignore[attr-defined]
        finally:
            sys.modules.pop("_test_lazy_walk_view", None)

    def test_router_registry_resolves_lazy_viewset_classes_on_read(self) -> None:
        class _DummyViewSet(viewsets.ViewSet):
            def list(self, request):
                return Response([])

        mod = types.ModuleType("_test_lazy_registry_mod")
        mod.DummyViewSet = _DummyViewSet  # type: ignore[attr-defined]
        sys.modules["_test_lazy_registry_mod"] = mod
        try:
            r = DefaultRouterPlusPlus()
            r.register("dummies", "_test_lazy_registry_mod:DummyViewSet", "dummy")
            # Building URLs and reading len() stay lazy.
            urls = r.urls
            assert len(r.registry) == 1
            assert isinstance(urls[0], LazyPrefixResolver)
            assert not urls[0].is_materialized

            # Reading entries via indexing, slicing, or iteration returns the real class.
            prefix, viewset, basename = r.registry[0]
            assert (prefix, viewset, basename) == ("dummies", _DummyViewSet, "dummy")
            assert list(r.registry) == [("dummies", _DummyViewSet, "dummy")]
            assert r.registry[:] == [("dummies", _DummyViewSet, "dummy")]
        finally:
            sys.modules.pop("_test_lazy_registry_mod", None)

    def test_lazy_routes_resolves_classes_for_mock_collector_but_keeps_registry_lazy(self) -> None:
        class _ParentVS(viewsets.ViewSet):
            def list(self, request):
                return Response([])

        class _ChildVS(viewsets.ViewSet):
            def list(self, request):
                return Response([])

        mod = types.ModuleType("_test_lazy_mock_collector_mod")
        mod.ParentVS = _ParentVS  # type: ignore[attr-defined]
        mod.ChildVS = _ChildVS  # type: ignore[attr-defined]
        sys.modules["_test_lazy_mock_collector_mod"] = mod
        try:
            @lazy_routes
            def _register(routers: RouterRegistry) -> None:
                parent = routers.projects.register(
                    "parents", "_test_lazy_mock_collector_mod:ParentVS", "parents", ["team_id"]
                )
                parent.register(
                    "children", "_test_lazy_mock_collector_mod:ChildVS", "children", ["team_id", "parent_id"]
                )

            class _MockCollector:
                def __init__(self) -> None:
                    self.projects = self
                    self.seen: list[Any] = []

                def register(self, _prefix: str, viewset: Any, _basename: str, _parents: list[str]) -> "_MockCollector":
                    self.seen.append(viewset)
                    return self

            collector = _MockCollector()
            _register(collector)  # type: ignore[arg-type]
            assert collector.seen == [_ParentVS, _ChildVS]

            # Real RouterRegistry stays lazy (no Resolver materialization).
            real_router = DefaultRouterPlusPlus()
            reg = RouterRegistry()
            reg.add("projects", real_router.register("projects", _ParentVS, "projects"))
            _register(reg)
            lazy_entries = [u for u in real_router.urls if isinstance(u, LazyPrefixResolver)]
            assert len(lazy_entries) == 2
            assert all(not u.is_materialized for u in lazy_entries)
        finally:
            sys.modules.pop("_test_lazy_mock_collector_mod", None)

    def test_endpoint_enumerator_materializes_and_unwraps_lazy_views(self) -> None:
        from rest_framework.schemas.generators import EndpointEnumerator
        from rest_framework.views import APIView

        class _EnumAPIView(APIView):
            def get(self, request):
                return Response({"ok": True})

        mod = types.ModuleType("_test_lazy_enum_mod")
        mod.EnumAPIView = _EnumAPIView  # type: ignore[attr-defined]
        sys.modules["_test_lazy_enum_mod"] = mod
        try:
            cb = lazy_view("_test_lazy_enum_mod:EnumAPIView", as_view=True)
            pat = path("api/enum-test/", cb, name="enum-test")
            endpoints = EndpointEnumerator(patterns=[pat]).get_api_endpoints()
            assert len(endpoints) == 1
            ep_path, method, callback = endpoints[0]
            assert ep_path == "/api/enum-test/"
            assert method == "GET"
            assert callback.cls is _EnumAPIView
            assert not hasattr(callback, "_dotted_path")
        finally:
            sys.modules.pop("_test_lazy_enum_mod", None)
