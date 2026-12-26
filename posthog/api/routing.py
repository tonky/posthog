import re
import sys
import functools
import importlib
import threading
from collections.abc import Callable, MutableSequence, Sequence
from functools import cached_property, lru_cache
from typing import TYPE_CHECKING, Any, Literal, Optional, cast
from uuid import UUID

from django.core.exceptions import ImproperlyConfigured
from django.db.models.query import QuerySet
from django.urls import NoReverseMatch, Resolver404, URLPattern, URLResolver, path
from django.urls.resolvers import RegexPattern, RoutePattern
from django.utils.datastructures import MultiValueDict
from django.utils.regex_helper import normalize
from django.utils.translation import get_language

import structlog
from opentelemetry import trace
from rest_framework.exceptions import AuthenticationFailed, NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.routers import DefaultRouter
from rest_framework.urlpatterns import format_suffix_patterns
from rest_framework.viewsets import GenericViewSet

from posthog.api.request_scope import ScopeLevel, record_request_scope_shadow
from posthog.api.scope_resolution import (
    CURRENT_ALIAS,
    is_flat_route,
    note_flat_route,
    record_scope_resolution,
    record_token_on_project_path,
)
from posthog.api.utils import get_token
from posthog.auth import (
    DelegatedOAuthAccessTokenAuthentication,
    DelegatedPersonalAPIKeyAuthentication,
    IDJagAccessTokenAuthentication,
    InternalAPIAuthentication,
    JwtAuthentication,
    OAuthAccessTokenAuthentication,
    PersonalAPIKeyAuthentication,
    ProjectSecretAPIKeyAuthentication,
    SessionAuthentication,
    SharingAccessTokenAuthentication,
    SharingPasswordProtectedAuthentication,
    WorkloadAccessTokenAuthentication,
)
from posthog.clickhouse.query_tagging import get_team_query_tags, tag_queries
from posthog.dataclasses import frozen
from posthog.ip_restrictions import IPRestrictionsPermission
from posthog.models.organization import Organization
from posthog.models.project import Project
from posthog.models.scoping import reset_current_team_id, set_current_team_id
from posthog.models.team import Team
from posthog.models.user import User
from posthog.permissions import (
    AccessControlPermission,
    ActiveOrganizationPermission,
    APIScopePermission,
    MCPAccessPermission,
    OrganizationMemberPermissions,
    SharingTokenPermission,
    TeamMemberAccessPermission,
    TwoFactorEnforcementPermission,
    VerifiedDomainEnforcementPermission,
    filter_visible_project_objects,
    is_service_auth,
)
from posthog.products import is_product_module
from posthog.queryset_paging import stable_queryset_ordering
from posthog.scopes.catalog import APIScopeObjectOrNotSupported
from posthog.user_permissions import UserPermissions

from products.access_control.backend.facade.contracts import ObjectAccessRef
from products.access_control.backend.facade.user_access_control import UserAccessControl
from products.authorization.backend.facade import api as authorization
from products.authorization.backend.presentation.querysets import can_filter_queryset

if TYPE_CHECKING:
    _GenericViewSet = GenericViewSet
else:
    _GenericViewSet = object


# Adapted from drf-extensions 0.8.0 (MIT, Copyright (c) 2013 Gennady Chibisov, github.com/chibisov/drf-extensions).
PARENT_LOOKUP_KWARG_PREFIX = "parent_lookup_"

PathParameterType = type[UUID] | type[int] | type[str]
PATH_PARAMETER_TYPES: tuple[PathParameterType, ...] = (UUID, int, str)
# parents_query_dict resolves these with token overrides and `@current`, so path_parameters must not parse them.
_PARENT_PATH_PARAMETERS = frozenset({"team_id", "project_id", "organization_id"})
_ASCII_DIGITS = re.compile(r"[0-9]+")
# Postgres bigint maximum. A larger id makes the database lookup fail with a 500.
_MAX_BIGINT = 2**63 - 1


@frozen
class PathParameter:
    """A URL kwarg type in TeamAndOrgViewSetMixin.path_parameters, with a description for the API docs."""

    type: PathParameterType
    description: str = ""


def as_path_parameter(declared: PathParameterType | PathParameter) -> PathParameter:
    if isinstance(declared, PathParameter):
        return declared
    return PathParameter(type=declared)


def _parse_path_parameter(raw_value: str, parameter_type: PathParameterType) -> UUID | int | str:
    if parameter_type is not int:
        return parameter_type(raw_value)
    # int() also accepts "1_000", " 7" and non-ASCII digits, which are not ids.
    if not _ASCII_DIGITS.fullmatch(raw_value):
        raise ValueError(f"{raw_value!r} is not a decimal id")
    value = int(raw_value)
    if value > _MAX_BIGINT:
        raise ValueError(f"{raw_value!r} is out of the bigint range")
    return value


def _import_lazy_target(dotted_path: str) -> Any:
    module_path, sep, attr_name = dotted_path.partition(":")
    if not sep or not module_path or not attr_name:
        raise ValueError(f"Lazy target path must be 'module.path:AttrName', got {dotted_path!r}")
    module = importlib.import_module(module_path)
    return getattr(module, attr_name)


# Attributes inspected by Django's URLPattern.lookup_str during URLResolver._populate()
# that must NOT trigger lazy view imports. Outside lookup_str (e.g. any route walker
# inspecting callback.cls / callback.view_class / callback.actions), accessing them
# materializes the view instead of silently returning None.
_LAZY_VIEW_STATIC_ATTRS: frozenset[str] = frozenset({"view_class", "cls", "actions", "initkwargs", "__wrapped__"})
_IN_LOOKUP_STR = threading.local()


def _is_in_lookup_str() -> bool:
    return getattr(_IN_LOOKUP_STR, "depth", 0) > 0


class _LazyView:
    """Defer importing a Django/DRF view callable or CBV until the route actually matches."""

    def __init__(
        self,
        dotted_path: str | None = None,
        *,
        as_view: bool = False,
        as_view_actions: dict[str, str] | None = None,
        as_view_kwargs: dict[str, Any] | None = None,
        decorators: Sequence[Callable[..., Any]] = (),
        factory: Callable[[], Callable[..., Any]] | None = None,
        name: str | None = None,
    ) -> None:
        if factory is not None:
            self._dotted_path = None
            self._factory = factory
            self.__module__ = getattr(factory, "__module__", __name__)
            self.__name__ = name or getattr(factory, "__name__", "lazy_factory")
            self.__qualname__ = self.__name__
        else:
            if dotted_path is None:
                raise ValueError("Either dotted_path or factory must be provided")
            module_path, sep, attr_name = dotted_path.partition(":")
            if not sep or not module_path or not attr_name:
                raise ValueError(f"Lazy view path must be 'module.path:view_name', got {dotted_path!r}")
            self._dotted_path = dotted_path
            self._factory = None
            self.__module__ = module_path
            self.__name__ = name or attr_name
            self.__qualname__ = self.__name__
        self._as_view = as_view or as_view_actions is not None or as_view_kwargs is not None
        self._as_view_actions = as_view_actions
        self._as_view_kwargs = as_view_kwargs or {}
        self._decorators = tuple(decorators)
        self._lock = threading.Lock()
        self._view: Callable[..., Any] | None = None
        _install_lazy_reverse_hook()

    def materialize(self) -> Callable[..., Any]:
        if self._view is not None:
            return self._view
        # Import/build outside self._lock to avoid AB-BA deadlock with Python's import lock
        # and self-deadlock on re-entrant view resolution.
        if self._factory is not None:
            view = self._factory()
        else:
            assert self._dotted_path is not None
            target = _import_lazy_target(self._dotted_path)
            if self._as_view:
                if self._as_view_actions is not None:
                    view = target.as_view(self._as_view_actions, **self._as_view_kwargs)
                else:
                    view = target.as_view(**self._as_view_kwargs)
            else:
                view = target
        for decorator in reversed(self._decorators):
            view = decorator(view)
        if not callable(view):
            label = self._dotted_path or self.__name__
            raise TypeError(f"Lazy view {label!r} resolved to non-callable {view!r}")
        with self._lock:
            if self._view is None:
                self._view = view
            return self._view

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.materialize()(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        if self._view is None and name in _LAZY_VIEW_STATIC_ATTRS and _is_in_lookup_str():
            raise AttributeError(name)
        return getattr(self.materialize(), name)

    def __repr__(self) -> str:
        state = "materialized" if self._view is not None else "lazy"
        label = self._dotted_path or self.__name__
        return f"<_LazyView {label!r} ({state})>"


def lazy_view(
    dotted_path: str,
    *,
    as_view: bool = False,
    as_view_actions: dict[str, str] | None = None,
    as_view_kwargs: dict[str, Any] | None = None,
    decorators: Sequence[Callable[..., Any]] = (),
) -> Callable[..., Any]:
    """Return a lazy view wrapper for plain ``path(...)`` / ``re_path(...)`` / ``opt_slash_path(...)`` entries."""
    return _LazyView(
        dotted_path,
        as_view=as_view,
        as_view_actions=as_view_actions,
        as_view_kwargs=as_view_kwargs,
        decorators=decorators,
    )


def lazy_factory(
    factory: Callable[[], Callable[..., Any]],
    *,
    name: str | None = None,
    decorators: Sequence[Callable[..., Any]] = (),
) -> Callable[..., Any]:
    """Return a lazy view wrapper backed by a zero-arg factory callable invoked at most once."""
    return _LazyView(factory=factory, name=name, decorators=decorators)


class LazyIncludeResolver(URLResolver):
    """URLResolver that defers importing an included urlconf module/attribute until its route prefix matches."""

    def __init__(
        self,
        route: str,
        target_dotted_path: str,
        *,
        is_regex: bool = False,
        default_kwargs: dict[str, Any] | None = None,
        app_name: str | None = None,
        namespace: str | None = None,
        view_names: Sequence[str] | None = None,
        view_name_prefixes: Sequence[str] = (),
        prefix_guard: str | None = None,
    ) -> None:
        pattern = RegexPattern(route, is_endpoint=False) if is_regex else RoutePattern(route, is_endpoint=False)
        super().__init__(
            pattern, urlconf_name=[], default_kwargs=default_kwargs, app_name=app_name, namespace=namespace
        )
        self._target_dotted_path = target_dotted_path
        self._view_names = frozenset(view_names) if view_names is not None else None
        self._view_name_prefixes = tuple(view_name_prefixes)
        self._prefix_guard = prefix_guard
        self._lock = threading.Lock()
        self._materialized = False
        self._skipped_populate = False
        self._materialized_patterns: list[URLPattern | URLResolver] | None = None
        _install_lazy_reverse_hook()

    @property
    def is_materialized(self) -> bool:
        return self._materialized

    def matches_viewname(self, lookup_view: Any) -> bool:
        if self._view_names is not None or self._view_name_prefixes:
            if not isinstance(lookup_view, str):
                return False
            if self._view_names is not None and lookup_view in self._view_names:
                return True
            if self._view_name_prefixes and any(lookup_view.startswith(p) for p in self._view_name_prefixes):
                return True
            return False
        # If view names weren't pre-declared, allow fallback materialization on reverse miss.
        return True

    def materialize(self) -> list[URLPattern | URLResolver]:
        if self._materialized:
            return self._materialized_patterns  # type: ignore[return-value]
        # Import outside self._lock to avoid import-lock AB-BA / self-deadlock.
        if ":" in self._target_dotted_path:
            raw = _import_lazy_target(self._target_dotted_path)
            patterns = list(raw() if callable(raw) else raw)
        else:
            mod = importlib.import_module(self._target_dotted_path)
            patterns = list(mod.urlpatterns)
        with self._lock:
            if self._materialized:
                return self._materialized_patterns  # type: ignore[return-value]
            self._materialized_patterns = patterns
            self.urlconf_name = patterns
            self._reverse_dict.clear()
            self._namespace_dict.clear()
            self._app_dict.clear()
            self._callback_strs.clear()
            self._populated = False
            self._materialized = True
            return patterns

    @property
    def url_patterns(self) -> list[URLPattern | URLResolver]:  # type: ignore[override]
        return self.materialize()

    def _populate(self) -> None:
        if not self._materialized:
            self._skipped_populate = True
            language_code = get_language()
            self._namespace_dict[language_code] = {}
            self._app_dict[language_code] = {}
            self._reverse_dict[language_code] = MultiValueDict()
            self._populated = True
            return
        super()._populate()

    def resolve(self, path_str: str):
        s = str(path_str)
        if not self._materialized:
            if self._prefix_guard is not None and not s.startswith(self._prefix_guard):
                raise Resolver404({"path": s})
            if self.pattern.match(s) is None:
                raise Resolver404({"path": s})
        self.materialize()
        return super().resolve(s)

    def __repr__(self) -> str:
        state = "materialized" if self._materialized else "lazy"
        return f"<LazyIncludeResolver {self._target_dotted_path!r} ({state}) pattern={self.pattern!r}>"


def lazy_include(
    route: str,
    target_dotted_path: str,
    *,
    is_regex: bool = False,
    kwargs: dict[str, Any] | None = None,
    app_name: str | None = None,
    namespace: str | None = None,
    view_names: Sequence[str] | None = None,
    view_name_prefixes: Sequence[str] = (),
    prefix_guard: str | None = None,
) -> LazyIncludeResolver:
    """Mount a module's ``urlpatterns`` (or ``module.path:attr_name``) lazily behind ``route``."""
    return LazyIncludeResolver(
        route,
        target_dotted_path,
        is_regex=is_regex,
        default_kwargs=kwargs,
        app_name=app_name,
        namespace=namespace,
        view_names=view_names,
        view_name_prefixes=view_name_prefixes,
        prefix_guard=prefix_guard,
    )


def _materialize_pattern_list(patterns: Sequence[URLPattern | URLResolver]) -> None:
    """Materialize every lazy resolver and unwrap every _LazyView callback in ``patterns``."""
    for pat in patterns:
        if isinstance(pat, (LazyPrefixResolver, LazyIncludeResolver)):
            pat.materialize()
        if isinstance(pat, URLResolver):
            _materialize_pattern_list(pat.url_patterns)
        elif isinstance(pat, URLPattern) and isinstance(pat.callback, _LazyView):
            pat.callback = pat.callback.materialize()


def materialize_all_lazy_urls(resolver: URLResolver | None = None) -> None:
    """Materialize every LazyPrefixResolver, LazyIncludeResolver, and _LazyView in the URLconf."""
    from django.urls import get_resolver  # noqa: PLC0415

    if resolver is None:
        from posthog.api import router  # noqa: PLC0415

        router.materialize_all()
        resolver = get_resolver()

    if isinstance(resolver, (LazyPrefixResolver, LazyIncludeResolver)):
        resolver.materialize()
    _materialize_pattern_list(resolver.url_patterns)


_REVERSE_MERGE_LOCK = threading.Lock()


def _iter_pending_lazy_resolvers(
    resolver: URLResolver,
    language_code: str | None,
    prefix: str = "",
    converters: dict[str, Any] | None = None,
    default_kwargs: dict[str, Any] | None = None,
    ancestors: tuple[tuple[URLResolver, str, dict[str, Any], dict[str, Any]], ...] = (),
):
    """Yield LazyPrefixResolvers not yet merged into ``resolver`` without triggering unmaterialized ones."""
    cur_converters = dict(converters or {})
    cur_converters.update(resolver.pattern.converters)
    cur_defaults = dict(default_kwargs or {})
    cur_defaults.update(resolver.default_kwargs)
    next_ancestors = (*ancestors, (resolver, prefix, cur_converters, cur_defaults))
    root_merged = next_ancestors[0][0].__dict__.get("_posthog_merged_lazy", {}).get(language_code, ())
    for pattern in resolver.url_patterns:
        if isinstance(pattern, (LazyPrefixResolver, LazyIncludeResolver)):
            if (not pattern._materialized or pattern._skipped_populate) and pattern not in root_merged:
                if isinstance(pattern, LazyIncludeResolver):
                    p_pat = pattern.pattern.regex.pattern.removeprefix("^")
                    p_converters = {**cur_converters, **pattern.pattern.converters}
                    p_defaults = {**cur_defaults, **pattern.default_kwargs}
                else:
                    p_pat = ""
                    p_converters = cur_converters
                    p_defaults = cur_defaults
                yield (pattern, prefix + p_pat, p_converters, p_defaults, next_ancestors)
        elif isinstance(pattern, URLResolver):
            if pattern.app_name:
                # Namespaced sub-resolvers are dispatched through namespace_dict by reverse().
                continue
            p_pat = pattern.pattern.regex.pattern.removeprefix("^")
            yield from _iter_pending_lazy_resolvers(
                pattern,
                language_code,
                prefix + p_pat,
                cur_converters,
                cur_defaults,
                next_ancestors,
            )


def _merge_lazy_into_ancestor(
    ancestor: URLResolver,
    lazy: "LazyPrefixResolver",
    rel_prefix: str,
    rel_converters: dict[str, Any],
    rel_defaults: dict[str, Any],
    language_code: str | None,
) -> None:
    if language_code not in ancestor._reverse_dict:
        return
    merged_by_lang = ancestor.__dict__.setdefault("_posthog_merged_lazy", {})
    merged_set = merged_by_lang.setdefault(language_code, set())
    if lazy in merged_set:
        return
    lookups = ancestor._reverse_dict[language_code]
    lazy_lookups = lazy.reverse_dict
    for name in lazy_lookups:
        for _matches, pat, defaults, converters in lazy_lookups.getlist(name):
            full_pat = rel_prefix + pat
            new_matches = normalize(full_pat)
            lookups.appendlist(
                name,
                (
                    new_matches,
                    full_pat,
                    {**defaults, **rel_defaults},
                    {**ancestor.pattern.converters, **rel_converters, **converters},
                ),
            )
    ancestor._callback_strs.update(lazy._callback_strs)
    merged_set.add(lazy)


def _materialize_matching_lazy_resolvers(resolver: URLResolver, lookup_view: Any) -> bool:
    # Handle reverse() dispatched directly onto a namespaced LazyIncludeResolver (e.g. reverse("admin:index")).
    if isinstance(resolver, LazyIncludeResolver) and not resolver._materialized:
        resolver.materialize()
        with _REVERSE_MERGE_LOCK:
            resolver._populate()
        return True
    language_code = get_language()
    pending = list(_iter_pending_lazy_resolvers(resolver, language_code))
    # Prefer exact basename-matched LazyPrefixResolvers first so an unrelated reverse() never
    # materializes LazyIncludeResolvers unless no prefix resolver matched.
    prefix_matches = [
        entry
        for entry in pending
        if isinstance(entry[0], LazyPrefixResolver) and entry[0].matches_viewname(lookup_view)
    ]
    if prefix_matches:
        matches = prefix_matches
    else:
        matches = [
            entry
            for entry in pending
            if isinstance(entry[0], LazyIncludeResolver) and entry[0].matches_viewname(lookup_view)
        ]
    if not matches:
        return False
    # Materialize outside _REVERSE_MERGE_LOCK to avoid import-lock AB-BA deadlock.
    for lazy, *_rest in reversed(matches):
        lazy.materialize()
    with _REVERSE_MERGE_LOCK:
        for lazy, full_prefix, full_converters, full_defaults, ancestors in reversed(matches):
            lazy._populate()
            for ancestor, anc_prefix, _anc_converters, _anc_defaults in ancestors:
                rel_prefix = full_prefix[len(anc_prefix) :]
                _merge_lazy_into_ancestor(
                    ancestor,
                    lazy,
                    rel_prefix,
                    full_converters,
                    full_defaults,
                    language_code,
                )
    return True


def _install_lazy_reverse_hook() -> None:
    """Install a lightweight root-resolver reverse fallback for LazyPrefixResolver.

    Django's URLResolver._populate() eagerly traverses every child URLResolver on the
    very first reverse() call in a process. Keeping unmaterialized LazyPrefixResolvers
    empty during _populate() and materializing only matching basename prefixes on a
    NoReverseMatch miss preserves full import isolation across products.
    """
    if getattr(URLResolver._reverse_with_prefix, "_posthog_lazy_hook", False):
        return
    original = URLResolver._reverse_with_prefix

    def _lazy_reverse_with_prefix(self: URLResolver, lookup_view: Any, _prefix: str, *args: Any, **kwargs: Any) -> str:
        try:
            return original(self, lookup_view, _prefix, *args, **kwargs)
        except NoReverseMatch:
            if not _materialize_matching_lazy_resolvers(self, lookup_view):
                raise
            return original(self, lookup_view, _prefix, *args, **kwargs)

    _lazy_reverse_with_prefix._posthog_lazy_hook = True  # type: ignore[attr-defined]
    URLResolver._reverse_with_prefix = _lazy_reverse_with_prefix  # type: ignore[method-assign]

    if not getattr(URLPattern.lookup_str, "_posthog_lazy_hook", False):
        orig_lookup_str = URLPattern.lookup_str.func

        def _lazy_lookup_str(self: URLPattern) -> str:
            _IN_LOOKUP_STR.depth = getattr(_IN_LOOKUP_STR, "depth", 0) + 1
            try:
                return orig_lookup_str(self)
            finally:
                _IN_LOOKUP_STR.depth -= 1

        wrapped_lookup_str = cached_property(_lazy_lookup_str)
        wrapped_lookup_str.__set_name__(URLPattern, "lookup_str")
        wrapped_lookup_str._posthog_lazy_hook = True  # type: ignore[attr-defined]
        URLPattern.lookup_str = wrapped_lookup_str  # type: ignore[assignment]

    if not getattr(URLPattern.resolve, "_posthog_lazy_hook", False):
        orig_pattern_resolve = URLPattern.resolve

        def _lazy_pattern_resolve(self: URLPattern, path: str):
            match = orig_pattern_resolve(self, path)
            if match is not None and isinstance(self.callback, _LazyView):
                real_cb = self.callback.materialize()
                self.callback = real_cb
                match.func = real_cb
            return match

        _lazy_pattern_resolve._posthog_lazy_hook = True  # type: ignore[attr-defined]
        URLPattern.resolve = _lazy_pattern_resolve  # type: ignore[method-assign]

    from django.conf import settings as django_settings  # noqa: PLC0415

    if django_settings.configured:
        from rest_framework.schemas.generators import EndpointEnumerator  # noqa: PLC0415

        if not getattr(EndpointEnumerator.get_api_endpoints, "_posthog_lazy_hook", False):
            orig_get_api_endpoints = EndpointEnumerator.get_api_endpoints

            def _lazy_get_api_endpoints(self: Any, patterns: Any = None, prefix: str = "") -> Any:
                if prefix == "":
                    target = self.patterns if patterns is None else patterns
                    if target is not None:
                        _materialize_pattern_list(target)
                return orig_get_api_endpoints(self, patterns=patterns, prefix=prefix)

            _lazy_get_api_endpoints._posthog_lazy_hook = True  # type: ignore[attr-defined]
            EndpointEnumerator.get_api_endpoints = _lazy_get_api_endpoints  # type: ignore[method-assign]


_NESTED_CHILD_PREFIX_RE = re.compile(r"^(.+?)/\(\?P<parent_lookup_[^>]+>[^)]+\)/([A-Za-z0-9_@.-]+)(?:$|/)")


class LazyPrefixResolver(URLResolver):
    """URLResolver proxy for a single lazy DRF ViewSet registration.

    Holds a compiled prefix guard regex so non-matching requests skip it without
    importing the ViewSet module, and leaves reverse_dict empty during URLResolver
    population until a matching ``reverse()`` or ``resolve()`` materializes it.
    """

    def __init__(
        self,
        router: "DefaultRouterPlusPlus",
        prefix: str,
        viewset_path: str,
        basename: str,
        *,
        child_segments: frozenset[str] = frozenset(),
    ) -> None:
        super().__init__(RegexPattern(r""), urlconf_name=[])
        self._router = router
        self._prefix = prefix
        self._viewset_path = viewset_path
        self._basename = basename
        self._prefix_re = re.compile(rf"^{prefix}(?=$|/|\.)") if prefix else None
        self._child_segments = child_segments
        self._child_seg_re = re.compile(rf"^{prefix}/[^/]+/(?P<seg>[^/]+)") if (prefix and child_segments) else None
        self._lock = threading.Lock()
        self._materialized = False
        self._skipped_populate = False
        self._materialized_patterns: list[URLPattern] | None = None
        _install_lazy_reverse_hook()

    @property
    def basename(self) -> str:
        return self._basename

    @property
    def is_materialized(self) -> bool:
        return self._materialized

    def matches_viewname(self, lookup_view: Any) -> bool:
        if isinstance(lookup_view, str):
            return lookup_view.startswith(f"{self._basename}-")
        module_name = getattr(lookup_view, "__module__", None)
        if module_name:
            return module_name == self._viewset_path.partition(":")[0]
        return False

    def materialize(self) -> list[URLPattern]:
        if self._materialized:
            return self._materialized_patterns  # type: ignore[return-value]
        # Import outside self._lock to avoid self-deadlock on re-entrant URL resolution
        # and AB-BA deadlock with Python's global import lock.
        viewset = _import_lazy_target(self._viewset_path)
        with self._lock:
            if self._materialized:
                return self._materialized_patterns  # type: ignore[return-value]
            patterns = self._router._build_urls_for_entry(self._prefix, viewset, self._basename)
            self._materialized_patterns = patterns
            self.urlconf_name = patterns
            # Clear empty _populate() caches so subsequent population reflects real patterns.
            self._reverse_dict.clear()
            self._namespace_dict.clear()
            self._app_dict.clear()
            self._callback_strs.clear()
            self._populated = False
            self._materialized = True
            return patterns

    @property
    def url_patterns(self) -> list[URLPattern]:  # type: ignore[override]
        return self.materialize()

    def _populate(self) -> None:
        if not self._materialized:
            self._skipped_populate = True
            language_code = get_language()
            self._namespace_dict[language_code] = {}
            self._app_dict[language_code] = {}
            self._reverse_dict[language_code] = MultiValueDict()
            self._populated = True
            return
        super()._populate()

    def resolve(self, path: str):
        path_str = str(path)
        if not self._materialized:
            if self._prefix_re is not None and not self._prefix_re.match(path_str):
                raise Resolver404({"path": path_str})
            if self._child_seg_re is not None:
                seg_match = self._child_seg_re.match(path_str)
                if seg_match is not None and seg_match.group("seg") in self._child_segments:
                    raise Resolver404({"path": path_str})
        self.materialize()
        return super().resolve(path_str)

    def __repr__(self) -> str:
        state = "materialized" if self._materialized else "lazy"
        return f"<LazyPrefixResolver {self._basename!r} ({state}) prefix={self._prefix!r}>"


class _ResolvingRegistryList(MutableSequence[tuple[str, Any, str]]):
    """DRF router registry list that stores lazy ``'module:Class'`` strings without importing
    them during registration or ``get_urls()``, and resolves each entry's viewset to the real
    class whenever external callers read ``router.registry``."""

    def __init__(self, entries: Sequence[tuple[str, Any, str]] = ()) -> None:
        self._raw: list[tuple[str, Any, str]] = list(entries)

    @staticmethod
    def _resolve(entry: tuple[str, Any, str]) -> tuple[str, Any, str]:
        prefix, viewset, basename = entry
        if isinstance(viewset, str):
            return (prefix, _import_lazy_target(viewset), basename)
        return entry

    def __getitem__(self, index: Any) -> Any:
        if isinstance(index, slice):
            return [self._resolve(e) for e in self._raw[index]]
        return self._resolve(self._raw[index])

    def __setitem__(self, index: Any, value: Any) -> None:
        self._raw[index] = value

    def __delitem__(self, index: Any) -> None:
        del self._raw[index]

    def __len__(self) -> int:
        return len(self._raw)

    def insert(self, index: int, value: tuple[str, Any, str]) -> None:
        self._raw.insert(index, value)

    def __iter__(self):
        for entry in self._raw:
            yield self._resolve(entry)

    def __repr__(self) -> str:
        return repr(self._raw)


class NestedRegistryItem:
    def __init__(
        self,
        router: "DefaultRouterPlusPlus",
        parent_prefix: str,
        parent_item: Optional["NestedRegistryItem"] = None,
        parent_viewset: Any = None,
        parent_lookup_value_regex: str | None = None,
    ) -> None:
        self.router = router
        self.parent_prefix = parent_prefix
        self.parent_item = parent_item
        self._parent_viewset = parent_viewset
        self.parent_lookup_value_regex = parent_lookup_value_regex

    @property
    def parent_viewset(self) -> Any:
        if isinstance(self._parent_viewset, str):
            return _import_lazy_target(self._parent_viewset)
        return self._parent_viewset

    @parent_viewset.setter
    def parent_viewset(self, value: Any) -> None:
        self._parent_viewset = value

    def register(
        self,
        prefix: str,
        viewset: Any,
        basename: str,
        parents_query_lookups: Sequence[str],
        *,
        lookup_value_regex: str | None = None,
    ) -> "NestedRegistryItem":
        self.router.register_flat(
            self.get_prefix(current_prefix=prefix, parents_query_lookups=parents_query_lookups), viewset, basename
        )
        return NestedRegistryItem(
            router=self.router,
            parent_prefix=prefix,
            parent_item=self,
            parent_viewset=viewset,
            parent_lookup_value_regex=lookup_value_regex,
        )

    def get_prefix(self, current_prefix: str, parents_query_lookups: Sequence[str]) -> str:
        return f"{self.get_parent_prefix(parents_query_lookups)}/{current_prefix}"

    def get_parent_prefix(self, parents_query_lookups: Sequence[str]) -> str:
        prefix = "/"
        current_item: Optional[NestedRegistryItem] = self
        i = len(parents_query_lookups) - 1
        while current_item:
            if current_item.parent_lookup_value_regex is not None:
                lookup_value_regex = current_item.parent_lookup_value_regex
            elif isinstance(current_item._parent_viewset, str):
                lookup_value_regex = "[^/.]+"
            else:
                lookup_value_regex = getattr(current_item._parent_viewset, "lookup_value_regex", "[^/.]+")
            kwarg_name = f"{PARENT_LOOKUP_KWARG_PREFIX}{parents_query_lookups[i]}"
            prefix = f"{current_item.parent_prefix}/(?P<{kwarg_name}>{lookup_value_regex})/{prefix}"
            i -= 1
            current_item = current_item.parent_item
        return prefix.strip("/")


class DefaultRouterPlusPlus(DefaultRouter):
    """DefaultRouter with optional trailing slash, nested registration, and lazy ViewSet strings."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.trailing_slash = r"/?"
        self._lazy_resolvers: list[LazyPrefixResolver] = []

    @property
    def registry(self) -> _ResolvingRegistryList:  # type: ignore[override]
        return self._registry

    @registry.setter
    def registry(self, value: Sequence[tuple[str, Any, str]]) -> None:  # type: ignore[override]
        self._registry = value if isinstance(value, _ResolvingRegistryList) else _ResolvingRegistryList(value)

    def register_flat(self, prefix: str, viewset: Any, basename: str | None = None) -> None:
        if isinstance(viewset, str):
            module_path, sep, attr_name = viewset.partition(":")
            if not sep or not module_path or not attr_name:
                raise ValueError(f"Lazy viewset path must be 'module.path:ClassName', got {viewset!r}")
            if basename is None:
                raise ValueError(f"basename is required for lazy viewset registration {viewset!r}")
            self._registry._raw.append((prefix, viewset, basename))
            if hasattr(self, "_urls"):
                del self._urls
            return
        super().register(prefix, viewset, basename)

    def register(
        self,
        prefix: str,
        viewset: Any,
        basename: str | None = None,
        *,
        lookup_value_regex: str | None = None,
    ) -> NestedRegistryItem:  # type: ignore[override]
        self.register_flat(prefix, viewset, basename)
        raw_prefix, raw_viewset, _raw_basename = self._registry._raw[-1]
        return NestedRegistryItem(
            router=self,
            parent_prefix=raw_prefix,
            parent_viewset=raw_viewset,
            parent_lookup_value_regex=lookup_value_regex,
        )

    def _build_urls_for_entry(self, prefix: str, viewset: Any, basename: str) -> list[URLPattern]:
        entry_urls: list[URLPattern] = []
        lookup = self.get_lookup_regex(viewset)
        routes = self.get_routes(viewset)

        for route in routes:
            mapping = self.get_method_map(viewset, route.mapping)
            if not mapping:
                continue

            regex = route.url.format(
                prefix=prefix,
                lookup=lookup,
                trailing_slash=self.trailing_slash,
            )

            if not prefix:
                if self._url_conf is path:
                    if regex[0] == "/":
                        regex = regex[1:]
                elif regex[:2] == "^/":
                    regex = "^" + regex[2:]

            initkwargs = route.initkwargs.copy()
            initkwargs.update(
                {
                    "basename": basename,
                    "detail": route.detail,
                }
            )

            view = viewset.as_view(mapping, **initkwargs)
            name = route.name.format(basename=basename)
            entry_urls.append(self._url_conf(regex, view, name=name))

        if self.include_format_suffixes:
            return format_suffix_patterns(entry_urls)
        return entry_urls

    def get_api_root_view(self, api_urls=None):
        api_root_dict = {}
        list_name = self.routes[0].name
        for prefix, _viewset, basename in self._registry._raw:
            api_root_dict[prefix] = list_name.format(basename=basename)
        return self.APIRootView.as_view(api_root_dict=api_root_dict)

    def get_urls(self):
        ret: list[URLPattern | URLResolver] = []
        self._lazy_resolvers = []

        child_segments_by_parent: dict[str, set[str]] = {}
        for prefix, _viewset, _basename in self._registry._raw:
            m = _NESTED_CHILD_PREFIX_RE.match(prefix)
            if m:
                child_segments_by_parent.setdefault(m.group(1), set()).add(m.group(2))

        for prefix, viewset, basename in self._registry._raw:
            if isinstance(viewset, str):
                resolver = LazyPrefixResolver(
                    self,
                    prefix,
                    viewset,
                    basename,
                    child_segments=frozenset(child_segments_by_parent.get(prefix, ())),
                )
                self._lazy_resolvers.append(resolver)
                ret.append(resolver)
            else:
                ret.extend(self._build_urls_for_entry(prefix, viewset, basename))

        if self.include_root_view:
            view = self.get_api_root_view(api_urls=ret)
            root_url = path("", view, name=self.root_view_name)
            if self.include_format_suffixes:
                ret.extend(format_suffix_patterns([root_url]))
            else:
                ret.append(root_url)

        return ret

    def check_no_eager_lazy_name_collisions(self) -> list[str]:
        """Return any route names defined by both an eager registration and a lazy registration.

        Because lazy reverse fallback only runs on NoReverseMatch, an eager route sharing a name
        with a lazy route would silently shadow the lazy route regardless of registration order.
        """
        eager_names: set[str] = set()
        lazy_names: set[str] = set()
        for item in self.urls:
            if isinstance(item, LazyPrefixResolver):
                for pat in item.materialize():
                    if pat.name:
                        lazy_names.add(pat.name)
            elif item.name:
                eager_names.add(item.name)
        return sorted(eager_names & lazy_names)

    def materialize_all(self) -> list[URLPattern]:
        """Import and expand every lazy registration on this router into flat URLPatterns."""
        flat: list[URLPattern] = []
        eager_names: set[str] = set()
        lazy_names: set[str] = set()
        child_segment_collisions: list[str] = []
        for item in self.urls:
            if isinstance(item, LazyPrefixResolver):
                patterns = item.materialize()
                for pat in patterns:
                    if pat.name:
                        lazy_names.add(pat.name)
                    if item._child_segments:
                        regex_s = pat.pattern.regex.pattern
                        for seg in item._child_segments:
                            if re.search(rf"^{item._prefix}/\([^)]+\)/{re.escape(seg)}(?:$|/|\?)", regex_s):
                                child_segment_collisions.append(f"{item._basename}:{seg}")
                flat.extend(patterns)
            else:
                if item.name:
                    eager_names.add(item.name)
                flat.append(item)
        collisions = sorted(eager_names & lazy_names)
        if collisions:
            raise ImproperlyConfigured(
                f"Eager and lazy DRF routes share duplicate route name(s): {', '.join(collisions)}"
            )
        if child_segment_collisions:
            raise ImproperlyConfigured(
                "Parent LazyPrefixResolver action collides with nested child segment(s): "
                + ", ".join(sorted(set(child_segment_collisions)))
            )
        return flat


class RouterRegistry:
    """Named handles onto the shared API routers.

    Passed to each product's ``register_routes(routers)`` so products register
    their endpoints from their own folder without importing core router globals.
    The shared parents (``projects``, ``organizations``) are
    nested routers feeding a single OpenAPI schema, so a product can't own them
    independently — it looks them up here by name and nests onto them.

    Core-owned parents are the one invariant
    ----------------------------------------
    Core registers all three parents (root + ``projects``/
    ``organizations``) before discovering and invoking product
    ``register_routes`` (see the auto-discovery loop in
    ``posthog/api/__init__.py``). Products only ever nest onto those parents and
    never onto each other, so discovery order does not affect the resolved route
    set. ``add()`` rejects callers from under ``products.`` to keep "parents stay
    core-owned" an enforced invariant rather than a convention — a product that
    tried to publish a parent would reintroduce ordering coupling.
    """

    def __init__(self) -> None:
        self._named: dict[str, NestedRegistryItem] = {}
        self._root: Optional[DefaultRouterPlusPlus] = None

    @staticmethod
    def _reject_product_caller(method: str) -> None:
        # frame 0 = here, 1 = the public method, 2 = its caller
        caller_module = sys._getframe(2).f_globals.get("__name__", "")
        if is_product_module(caller_module):
            raise RuntimeError(
                f"Parent routers are core-owned; {caller_module} must not call RouterRegistry.{method}(). "
                "Products nest onto existing parents via routers.projects/organizations/root."
            )

    def add(self, name: str, item: NestedRegistryItem) -> NestedRegistryItem:
        self._reject_product_caller("add")
        if name in self._named:
            raise ValueError(f"Router {name!r} is already registered")
        self._named[name] = item
        return item

    def get(self, name: str) -> NestedRegistryItem:
        try:
            return self._named[name]
        except KeyError:
            raise KeyError(f"Unknown parent router {name!r}. Known: {sorted(self._named)}") from None

    @property
    def projects(self) -> NestedRegistryItem:
        return self.get("projects")

    @property
    def organizations(self) -> NestedRegistryItem:
        return self.get("organizations")

    def set_root(self, router: "DefaultRouterPlusPlus") -> "DefaultRouterPlusPlus":
        self._root = router
        return router

    @property
    def root(self) -> "DefaultRouterPlusPlus":
        """The top-level (non-nested) router, for endpoints registered at /api/ root."""
        if self._root is None:
            raise KeyError("Root router not registered — call routers.set_root(router) first")
        return self._root


class _EagerResolvingRouterProxy:
    """Adapter for mock/test route collectors passed to ``register_routes(routers)``.

    When a test passes a custom collector instead of ``RouterRegistry``, resolves any
    lazy ``'module:Class'`` strings before forwarding ``register(...)`` so the collector
    receives real ViewSet classes without knowing about lazy routing.
    """

    def __init__(self, target: Any) -> None:
        self._target = target

    def register(self, *args: Any, **kwargs: Any) -> Any:
        if len(args) >= 2 and isinstance(args[1], str):
            args = (args[0], _import_lazy_target(args[1]), *args[2:])
        elif isinstance(kwargs.get("viewset"), str):
            kwargs = {**kwargs, "viewset": _import_lazy_target(kwargs["viewset"])}
        result = self._target.register(*args, **kwargs)
        if result is None or isinstance(result, (NestedRegistryItem, DefaultRouterPlusPlus)):
            return result
        return _EagerResolvingRouterProxy(result)

    def get(self, name: str) -> Any:
        res = self._target.get(name)
        if isinstance(res, (NestedRegistryItem, DefaultRouterPlusPlus)):
            return res
        if hasattr(res, "register"):
            return _EagerResolvingRouterProxy(res)
        return res

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._target, name)
        if isinstance(attr, (NestedRegistryItem, DefaultRouterPlusPlus)):
            return attr
        if hasattr(attr, "register"):
            return _EagerResolvingRouterProxy(attr)
        return attr


def lazy_routes(fn: Callable[["RouterRegistry"], None]) -> Callable[["RouterRegistry"], None]:
    """Keep ``RouterRegistry`` lazy while resolving string viewsets for mock/test collectors."""

    @functools.wraps(fn)
    def wrapper(routers: "RouterRegistry") -> None:
        if not isinstance(routers, RouterRegistry):
            routers = cast("RouterRegistry", _EagerResolvingRouterProxy(routers))
        fn(routers)

    return wrapper


# NOTE: Previously known as the StructuredViewSetMixin
# IMPORTANT: Almost all viewsets should inherit from this mixin. It should be the first thing it inherits from to ensure
# that typing works as expected
class TeamAndOrgViewSetMixin(_GenericViewSet):
    # Defer early IP checks so permissions can resolve token and organization overrides after authentication.
    _ip_restrictions_use_view_scope = True

    # This flag disables nested routing handling, reverting to the old request.user.team behavior
    # Allows for a smoother transition from the old flat API structure to the newer nested one
    param_derived_from_user_current_team: Optional[Literal["team_id", "project_id"]] = None

    # For a route with no project in its path, such as /api/messaging/send/email/: the view acts on the project of the
    # project secret API key that authenticated the request, and refuses every other credential. It sets
    # `param_derived_from_user_current_team`, because a project secret API key authenticates as a synthetic user
    # whose team is fixed to the key's project. A credential with a real user would follow the project that user last
    # opened, which is why nothing else may authenticate.
    team_from_project_secret_api_key: bool = False

    # Whether a project token in the request (`?token=`) may name the project when the path doesn't, as the LLM prompt
    # SDKs rely on. The request scope resolver ignores tokens on every other view.
    accepts_project_token: bool = False

    # Rewrite filter queries, so that for example foreign keys can be accessed
    # Example: {"team_id": "foo__team_id"} will make the viewset filtered by obj.foo.team_id instead of obj.team_id
    filter_rewrite_rules: dict[str, str] = {}

    authentication_classes = []
    permission_classes = []

    # NOTE: Could we type this? Would be pretty cool as a helper
    scope_object: Optional[APIScopeObjectOrNotSupported] = None
    required_scopes: Optional[list[str]] = None
    sharing_enabled_actions: list[str] = []

    # Types of the URL kwargs, for views without a queryset model, e.g. {"pk": UUID}, or
    # {"pk": PathParameter(type=UUID, description="...")} to describe the id in the API docs.
    # A nested parent lookup is declared by its bare name: "pipeline_id" types `parent_lookup_pipeline_id`.
    # initial() parses each kwarg and answers 404 for a malformed value, so a handler gets `pk: UUID`.
    # PostHogAutoSchema reads the same mapping to type the OpenAPI path parameters.
    path_parameters: dict[str, PathParameterType | PathParameter] = {}

    # Set to False on a view whose read_object() records have no access rules of their own, for
    # example when the scope object is not an access-control resource. AccessControlPermission then
    # skips the object check for those records. Otherwise it needs object_access_ref().
    records_have_object_access_rules: bool = True

    @classmethod
    def _check_path_parameters(cls) -> None:
        for name, declared in cls.path_parameters.items():
            if name.startswith(PARENT_LOOKUP_KWARG_PREFIX) or name in _PARENT_PATH_PARAMETERS:
                raise ImproperlyConfigured(
                    f"{cls.__name__}.path_parameters declares {name!r}. parents_query_dict resolves team_id, "
                    "project_id and organization_id. Declare any other parent lookup by its bare name, "
                    f"e.g. 'pipeline_id' for '{PARENT_LOOKUP_KWARG_PREFIX}pipeline_id'."
                )
            parameter_type = as_path_parameter(declared).type
            if parameter_type not in PATH_PARAMETER_TYPES:
                raise ImproperlyConfigured(
                    f"{cls.__name__}.path_parameters declares {name!r} as {parameter_type!r}. Use UUID, int or str."
                )

    def __init_subclass__(cls, **kwargs):
        """
        This class plays a crucial role in ensuring common permissions, authentication and filtering.
        As such, we use this clever little trick to ensure that the user of it doesn't accidentally override the important methods.
        """
        super().__init_subclass__(**kwargs)
        protected_methods = {
            "get_queryset": "Use safely_get_queryset instead",
            "get_object": "Use safely_get_object, or read_object for a view without a queryset, instead",
            "get_permissions": "Add additional 'permission_classes' via the class attribute instead. Or in exceptional use cases use dangerously_get_permissions instead",
            "get_authenticators": "Add additional 'authentication_classes' via the class attribute instead",
        }

        for method, message in protected_methods.items():
            if method in cls.__dict__:
                raise Exception(f"Method {method} is protected and should not be overridden. {message}")

        if cls.team_from_project_secret_api_key:
            cls.param_derived_from_user_current_team = "team_id"

        cls._check_path_parameters()

    def _parse_path_parameters(self) -> None:
        # Change self.kwargs in place, because APIView.dispatch passes this same dict to the handler.
        # A parsed parent lookup is not written back to parents_query_dict, which can keep the raw string.
        for name, declared in self.path_parameters.items():
            kwarg_name = name if name in self.kwargs else f"{PARENT_LOOKUP_KWARG_PREFIX}{name}"
            raw_value = self.kwargs.get(kwarg_name)
            parameter_type = as_path_parameter(declared).type
            if raw_value is None or isinstance(raw_value, parameter_type):
                continue
            try:
                self.kwargs[kwarg_name] = _parse_path_parameter(raw_value, parameter_type)
            except ValueError:
                # A malformed id names no object, so the answer is 404, the same as from a queryset view.
                raise NotFound()

    def dispatch(self, request, *args, **kwargs):
        """
        Outermost wrapper for the request lifecycle. The try/finally below
        ensures cleanup across the standard `initial`/`finalize_response`
        override surface — a subclass that customizes either of those without
        calling super() would otherwise leak the token.

        Note: a subclass that overrides `dispatch` itself without super() would
        also bypass this cleanup.

        ContextVars in sync Django are thread-local and the same worker thread
        is reused across requests, so a leaked token would let scope from one
        request bleed into the next.

        Setting the scope still happens in initial() (where authentication has
        completed and self.team is loaded by permission checks for free).
        """
        try:
            return super().dispatch(request, *args, **kwargs)
        finally:
            token = getattr(self, "_team_scope_token", None)
            if token is not None:
                reset_current_team_id(token)
                self._team_scope_token = None

    def initial(self, request, *args, **kwargs):
        """
        Set team scope context to the canonical team_id (parent if the URL
        team is a child environment, the URL team itself otherwise). This is
        the single source of truth for team scoping in DRF request flows —
        any code path that reads through TeamScopedManager (used by both
        main-DB models and ProductTeamModel-based product models) during
        this request filters by this id.

        Sourcing from the URL (not user.current_team_id) avoids the org-level
        bug from #50899: user.current_team_id is a UI preference that can
        drift from the team being acted on.

        Runs after super().initial() so authentication has completed and
        permission checks have already loaded self.team for free.

        If a subclass overrides initial() without calling super(), context is
        simply never set — scoped queries raise TeamScopeError, which is the
        correct fail-closed behavior. dispatch() above guarantees cleanup
        regardless.

        Path parameters are parsed after super().initial(), so an
        authentication or permission error wins over a 404 for a malformed id.
        """
        # Read per request rather than per class, because a view can clear it for a request that names its scope.
        if self.param_derived_from_user_current_team:
            note_flat_route(request)
        try:
            super().initial(request, *args, **kwargs)
        finally:
            # Recorded even when a permission check refuses the call, the case a caller following the user hits most.
            if is_flat_route(request) or CURRENT_ALIAS in self.kwargs.values():
                record_scope_resolution(request, token_team=self._get_team_from_request)
            elif self._is_team_view or self._is_project_view:
                record_token_on_project_path(
                    request, token_team=self._get_team_from_request, path_kwargs=self.parent_query_kwargs
                )
        # Only after the checks pass, because on a refused request reading the view's scope can reach User.team,
        # which picks and saves a project for a user who has none selected.
        self._record_request_scope_shadow(request)
        self._parse_path_parameters()
        self._team_scope_token = None
        if self._is_team_view or self._is_project_view:
            try:
                team_id = self.team_id
            except (KeyError, ValidationError, AuthenticationFailed):
                # Resolution failed — leave context unset; downstream code that
                # touches a scoped model will get TeamScopeError, which is the
                # correct fail-closed behavior.
                return
            # Tag the request (root) span as soon as the team is resolved, so the whole
            # trace is attributable to a team. DjangoInstrumentor's request span is the
            # current span here (no manual span has opened yet); a no-op when tracing is off.
            request_span = trace.get_current_span()
            if request_span.is_recording():
                request_span.set_attribute("team_id", team_id)
            # Bind the same team to the log context. `user_logging_context_middleware` binds a
            # team from `request.user`, but DRF authenticates inside the view, so `request.user`
            # is anonymous while that middleware runs and every API-key request logs with no team
            # at all. This is also the team being acted on, which the user's current team is not.
            structlog.contextvars.bind_contextvars(team_id=team_id)
            # Compute canonical team_id. self.team is a @cached_property
            # (line ~297) usually loaded by the permission checks above, so
            # this is free. Reading via __dict__ rather than attribute access
            # avoids triggering the lookup if it hasn't fired yet; if it
            # hasn't, fall back to the raw URL team_id (correct for root
            # teams, which are the common case). If self.team ever stops
            # being a @cached_property this still degrades safely.
            if "team" in self.__dict__:
                canonical_team_id = self.team.parent_team_id or team_id
                resolved_from_team_id: int | None = team_id
            else:
                canonical_team_id = team_id
                resolved_from_team_id = None
            self._team_scope_token = set_current_team_id(canonical_team_id, resolved_from_team_id=resolved_from_team_id)

    def _record_request_scope_shadow(self, request) -> None:
        current_scope_id: Callable[[], Any]
        if self._is_project_view:
            level, current_scope_id = ScopeLevel.PROJECT, lambda: self.project_id
        elif self._is_team_view:
            level, current_scope_id = ScopeLevel.TEAM, lambda: self.team_id
        elif "organization_id" in self.parent_query_kwargs:
            level, current_scope_id = ScopeLevel.ORGANIZATION, lambda: self.organization_id
        else:
            return
        record_request_scope_shadow(
            request,
            level=level,
            path_kwargs=self.parent_query_kwargs,
            token_team=self._get_team_from_request if self.accepts_project_token else None,
            current_scope_id=current_scope_id,
        )

    def dangerously_get_permissions(self):
        """
        WARNING: This should be used very carefully. It is only for endpoints with very specific permission needs.
        If you want to add to the defaults simply set `permission_classes` instead.
        """
        raise NotImplementedError()

    # We want to try and ensure that the base permission and authentication are always used
    # so we offer a way to add additional classes
    def get_permissions(self):
        try:
            dangerously_defined = self.dangerously_get_permissions()
        except NotImplementedError:
            pass
        else:
            # A workload token acts as an owner, who may pass a view's own checks, so its policy's scopes and
            # project are enforced whatever chain the view builds.
            workload_token_boundary = (
                [APIScopePermission()]
                if isinstance(self.request.successful_authenticator, WorkloadAccessTokenAuthentication)
                else []
            )

            # These are tenant boundaries, not authorization levels. Views that shape their own
            # permission chain cannot remove them.
            return [
                *dangerously_defined,
                *workload_token_boundary,
                VerifiedDomainEnforcementPermission(),
                TwoFactorEnforcementPermission(),
                MCPAccessPermission(),
                ActiveOrganizationPermission(),
                IPRestrictionsPermission(),
            ]

        if isinstance(self.request.successful_authenticator, InternalAPIAuthentication):
            return [IsAuthenticated()]

        if isinstance(
            self.request.successful_authenticator,
            SharingAccessTokenAuthentication | SharingPasswordProtectedAuthentication,
        ):
            return [SharingTokenPermission()]

        # NOTE: We define these here to make it hard _not_ to use them. If you want to override them, you have to
        # override the entire method.
        permission_classes: list = [
            IsAuthenticated,
            APIScopePermission,
            AccessControlPermission,
        ]

        if self._is_team_view or self._is_project_view:
            permission_classes.append(TeamMemberAccessPermission)
        else:
            permission_classes.append(OrganizationMemberPermissions)

        # After the membership permission, so non-members get the generic denial and the
        # organization row it resolved is reused. The MCP cap follows for the same reason:
        # its message must not disclose another organization's security settings.
        permission_classes.append(VerifiedDomainEnforcementPermission)
        permission_classes.append(TwoFactorEnforcementPermission)
        permission_classes.append(MCPAccessPermission)
        permission_classes.append(ActiveOrganizationPermission)
        permission_classes.append(IPRestrictionsPermission)

        permission_classes.extend(self.permission_classes)
        return [permission() for permission in permission_classes]

    def get_authenticators(self):
        if self.team_from_project_secret_api_key:
            return [ProjectSecretAPIKeyAuthentication()]

        # NOTE: Custom authentication_classes go first as these typically have extra initial checks
        authentication_classes: list = [
            *self.authentication_classes,
        ]

        if self.sharing_enabled_actions:
            authentication_classes.append(SharingPasswordProtectedAuthentication)
            authentication_classes.append(SharingAccessTokenAuthentication)

        authentication_classes.extend(
            [
                # IDJagAccessTokenAuthentication runs before JwtAuthentication because the latter
                # decodes with HS256+SECRET_KEY and treats algorithm mismatches as hard auth
                # failures (401) rather than "not my token". ID-JAG uses RS256, so it would be
                # rejected before its own authenticator could run. IDJagAccessTokenAuthentication
                # has a strict `typ == "at+jwt"` precheck and cleanly defers for other JWTs.
                IDJagAccessTokenAuthentication,
                # Same reason as ID-JAG: a workload access token is an RS256 JWT that JwtAuthentication would reject.
                WorkloadAccessTokenAuthentication,
                DelegatedPersonalAPIKeyAuthentication,
                DelegatedOAuthAccessTokenAuthentication,
                JwtAuthentication,
                OAuthAccessTokenAuthentication,
                PersonalAPIKeyAuthentication,
                SessionAuthentication,
            ]
        )

        return [auth() for auth in authentication_classes]

    def safely_get_queryset(self, queryset: QuerySet) -> QuerySet:
        """
        We don't want to ever allow overriding the get_queryset as the filtering is an important security aspect.
        Instead we provide this method to override and provide additional queryset filtering.
        """
        raise NotImplementedError()

    def dangerously_get_queryset(self) -> QuerySet:
        """
        WARNING: This should be used very carefully. It bypasses all common filtering logic such as team and org filtering.
        It is so named to make it clear that this should be checked whenever changes to access control logic changes.
        """
        raise NotImplementedError()

    def get_queryset(self) -> QuerySet:
        # Add a recursion guard
        if getattr(self, "_in_get_queryset", False):
            return super().get_queryset()

        try:
            self._in_get_queryset = True

            try:
                return self.dangerously_get_queryset()
            except NotImplementedError:
                pass

            queryset = super().get_queryset()
            # First of all make sure we do the custom filters before applying our own
            try:
                queryset = self.safely_get_queryset(queryset)
            except NotImplementedError:
                pass

            queryset = self._filter_queryset_by_parents_lookups(queryset)

            queryset = self._filter_queryset_by_access_level(queryset)

            return queryset
        finally:
            self._in_get_queryset = False

    def paginate_queryset(self, queryset: QuerySet | Sequence) -> Sequence | None:
        if self.paginator is not None and isinstance(queryset, QuerySet):
            queryset = stable_queryset_ordering(queryset)
        return super().paginate_queryset(queryset)

    def _filter_queryset_by_access_level(self, queryset: QuerySet) -> QuerySet:
        if self.action != "list":
            # NOTE: If we are getting an individual object then we don't filter it out here - this is handled by the permission logic
            # The reason being, that if we filter out here already, we can't load the object which is required for checking access controls for it
            return queryset
        return self._filter_collection_by_access_level(queryset)

    def _filter_collection_by_access_level(self, queryset: QuerySet) -> QuerySet:
        # A custom action that returns many objects, such as a ranking, calls this directly to filter like a list.
        # Service credentials (TST, PSAK) authenticate as synthetic users UserAccessControl
        # can't evaluate (a `created_by=<synthetic user>` filter would raise). They're gated
        # by API scope + project membership, and their scopes grant project-wide access —
        # mirroring the service-auth short-circuit in AccessControlPermission.
        if is_service_auth(self.request):
            return queryset

        # NOTE: Half implemented - for admins, they may want to include listing of results that are not accessible (like private resources)
        include_all_if_admin = self.request.GET.get("admin_include_all") == "true"

        # Projects, dashboards, feature flags: org admins have implicit access; list must match retrieve (see issue #44364).
        if self.scope_object in ("project", "dashboard", "feature_flag"):
            include_all_if_admin = True

        # "insights" are a special case where we want to use include_all_if_admin if listing with short_id because
        # individual insights are retrieved
        if self.scope_object == "insight" and self.request.GET.get("short_id") is not None:
            include_all_if_admin = True

        if self.scope_object == "early_access_feature" and self.request.GET.get("ids") is not None:
            include_all_if_admin = True

        access = self.user_access_control
        # A list outside a project reads organization-wide rules, and some models the SDK cannot filter
        # yet, so those lists stay on the current filter.
        if (
            access.team is None
            or not (self._is_team_view or self._is_project_view)
            or not can_filter_queryset(queryset.model)
        ):
            return access.filter_queryset_by_access_level(queryset, include_all_if_admin=include_all_if_admin)
        return filter_visible_project_objects(
            queryset, team_id=access.team.id, include_all_if_admin=include_all_if_admin
        )

    def dangerously_get_object(self) -> Any:
        """
        WARNING: This should be used very carefully. It bypasses common security access control checks.
        """
        raise NotImplementedError()

    def safely_get_object(self, queryset: QuerySet) -> Any:
        raise NotImplementedError()

    def read_object(self) -> Any:
        """
        Fetch the record in the URL, for a view that reads through a facade and has no queryset.
        The facade must filter by team. Return None when no record matches, which becomes a 404.
        get_object() runs the object permission checks on the record and returns it.
        """
        raise NotImplementedError()

    def object_access_ref(self, record: Any) -> ObjectAccessRef:
        """The access-control reference for a record that read_object() returned."""
        raise NotImplementedError(
            f"{type(self).__name__}.read_object() returned a {type(record).__name__}, which object access "
            "control cannot check. Define object_access_ref() to return its ObjectAccessRef, or set "
            "records_have_object_access_rules = False when no access rule can name one record."
        )

    def get_object(self):
        """
        We don't want to allow generic overriding of get_object as under the hood it does
        check_object_permissions which if not called is a security issue
        """

        try:
            return self.dangerously_get_object()
        except NotImplementedError:
            pass

        try:
            record = self.read_object()
        except NotImplementedError:
            pass
        else:
            if record is None:
                raise NotFound()
            self.check_object_permissions(self.request, record)
            return record

        queryset = self.filter_queryset(self.get_queryset())

        try:
            obj = self.safely_get_object(queryset)
            if not obj:
                raise NotFound()
        except NotImplementedError:
            return super().get_object()

        # Ensure we always check permissions
        self.check_object_permissions(self.request, obj)

        return obj

    @property
    def _is_team_view(self):
        return self.param_derived_from_user_current_team == "team_id" or "team_id" in self.parent_query_kwargs

    @property
    def _is_nested_project_view(self) -> bool:
        return "project_id" in self.parent_query_kwargs

    @property
    def _is_project_view(self):
        return self.param_derived_from_user_current_team == "project_id" or self._is_nested_project_view

    @cached_property
    def team_id(self) -> int:
        if self._is_project_view:
            team_id = self.project_id  # KLUDGE: This is just for the period of transition to project environments
        elif team_from_token := self._get_team_from_request():
            team_id = team_from_token.id
        elif self.param_derived_from_user_current_team == "team_id":
            user = cast(User, self.request.user)
            team = user.team
            assert team is not None
            team_id = team.id
        else:
            team_id = self.parents_query_dict["team_id"]
        tag_queries(team_id=team_id)
        return team_id

    @cached_property
    def team(self) -> Team:
        if team_from_token := self._get_team_from_request():
            team = team_from_token
        elif psak_team := self._get_team_from_project_secret_api_key():
            team = psak_team
        elif self._is_project_view:
            team = Team.objects.select_related("organization").get(
                id=self.project_id  # KLUDGE: This is just for the period of transition to project environments
            )
        elif self.param_derived_from_user_current_team == "team_id":
            user = cast(User, self.request.user)
            assert user.team is not None
            team = user.team
        else:
            try:
                team = Team.objects.select_related("organization").get(id=self.team_id)
            except (Team.DoesNotExist, ValueError):
                raise NotFound(
                    # TODO: "Environment" instead of "Project" when project environments are rolled out.
                    # Keep in sync with SCOPE_NOT_FOUND_DETAILS in frontend/src/lib/api-error.ts, which
                    # matches this exact text to stop dead-scope polling and to skip error reports.
                    detail="Project not found."
                )

        tag_queries(**get_team_query_tags(team))
        return team

    def _get_team_from_project_secret_api_key(self) -> Optional[Team]:
        # The authenticator already loaded the key's team and organization. Reuse that row only when it is the
        # team the route resolves to, so a key for another team still fails the permission check.
        if not (self._is_team_view or self._is_project_view):
            return None
        authenticator = getattr(self.request, "successful_authenticator", None)
        if not isinstance(authenticator, ProjectSecretAPIKeyAuthentication):
            return None
        psak = authenticator.project_secret_api_key
        return psak.team if psak.team_id == self.team_id else None

    @cached_property
    def project_id(self) -> int:
        if team_from_token := self._get_team_from_request():
            project_id = team_from_token.project_id

        elif self.param_derived_from_user_current_team == "project_id":
            user = cast(User, self.request.user)
            team = user.team
            assert team is not None
            project_id = team.project_id
        else:
            project_id = self.parents_query_dict["project_id"]

        tag_queries(team_id=project_id)
        return project_id

    @cached_property
    def project(self) -> Project:
        if self.param_derived_from_user_current_team == "project_id":
            user = cast(User, self.request.user)
            team = user.team
            assert team is not None
            assert team.project is not None
            return team.project
        try:
            # nosemgrep: idor-lookup-without-org (routing validates org access via permissions)
            return Project.objects.get(id=self.project_id)
        except (Project.DoesNotExist, ValueError):
            raise NotFound(detail="Project not found.")

    def _get_project_team_or_404(self) -> Team:
        try:
            team = self.team
        except Team.DoesNotExist:
            raise NotFound(detail="Project not found.")
        if team.project_id != self.project_id:
            raise NotFound(detail="Project not found.")
        return team

    @cached_property
    def organization_id(self) -> str:
        try:
            return self.parents_query_dict["organization_id"]
        except KeyError:
            user = cast(User, self.request.user)
            current_organization_id: Optional[UUID]
            if self._is_team_view:
                # TODO: self.team.project.organization_id when project environments are rolled out
                current_organization_id = self.team.organization_id
            elif self._is_nested_project_view:
                current_organization_id = self._get_project_team_or_404().organization_id
            elif self._is_project_view:
                current_organization_id = self.project.organization_id
            elif user:
                current_organization_id = user.current_organization_id

            if not current_organization_id:
                raise NotFound("You need to belong to an organization.")
            return str(current_organization_id)

    @cached_property
    def organization(self) -> Organization:
        if self._is_team_view:
            return self.team.organization
        if self._is_nested_project_view:
            return self._get_project_team_or_404().organization
        try:
            return Organization.objects.get(
                id=self.project.organization_id if self._is_project_view else self.organization_id
            )
        except (Organization.DoesNotExist, ValueError):
            raise NotFound(detail="Organization not found.")

    def _filter_queryset_by_parents_lookups(self, queryset):
        if hasattr(self, "_should_skip_parents_filter") and callable(self._should_skip_parents_filter):
            if self._should_skip_parents_filter():
                return queryset

        parents_query_dict = self.parents_query_dict.copy()

        for source, destination in self.filter_rewrite_rules.items():
            parents_query_dict[destination] = parents_query_dict[source]
            del parents_query_dict[source]

        if "project_id" in parents_query_dict:
            # KLUDGE: This rewrite can be removed once the relevant models get that field directly
            parents_query_dict["team__project_id"] = self.team.project_id
            del parents_query_dict["project_id"]

        if parents_query_dict:
            try:
                return queryset.filter(**parents_query_dict)
            except ValueError:
                raise NotFound()
        else:
            return queryset

    @cached_property
    def parent_query_kwargs(self) -> dict[str, Any]:
        parent_query_kwargs: dict[str, str] = {}
        for kwarg_name, kwarg_value in self.kwargs.items():
            if kwarg_name.startswith(PARENT_LOOKUP_KWARG_PREFIX):
                query_lookup = kwarg_name.replace(PARENT_LOOKUP_KWARG_PREFIX, "", 1)
                parent_query_kwargs[query_lookup] = kwarg_value
        return parent_query_kwargs

    @cached_property
    def parents_query_dict(self) -> dict[str, Any]:
        # used to override the last visited project if there's a token in the request
        team_from_request = self._get_team_from_request()

        if self.param_derived_from_user_current_team:
            if not self.request.user.is_authenticated:
                raise AuthenticationFailed()
            current_team = team_from_request or self.request.user.team
            if current_team is None:
                raise ValidationError("This endpoint requires the current project to be set on your account.")
            if self.param_derived_from_user_current_team == "project_id":
                return {"project_id": current_team.project_id}
            else:
                return {"team_id": current_team.id}

        result = {}
        # process URL parameters (here called kwargs), such as organization_id in /api/organizations/:organization_id/
        for query_lookup, query_value in self.parent_query_kwargs.items():
            if query_value == "@current":
                if not self.request.user.is_authenticated:
                    raise AuthenticationFailed()
                if query_lookup == "team_id":
                    current_team = self.request.user.team
                    if current_team is None:
                        raise NotFound(
                            # TODO: "Environment" instead of "Project" when project environments are rolled out.
                            # Keep in sync with SCOPE_NOT_FOUND_DETAILS in frontend/src/lib/api-error.ts.
                            "Project not found."
                        )
                    query_value = current_team.id
                elif query_lookup == "project_id":
                    current_team = self.request.user.team
                    if current_team is None:
                        raise NotFound("Project not found.")
                    query_value = current_team.project_id
                elif query_lookup == "organization_id":
                    current_organization = self.request.user.organization
                    if current_organization is None:
                        raise NotFound("Organization not found.")
                    query_value = current_organization.id
            elif query_lookup == "team_id":
                try:
                    query_value = team_from_request.id if team_from_request else int(query_value)
                except ValueError:
                    # TODO: "Environment" instead of "Project" when project environments are rolled out.
                    # Keep in sync with SCOPE_NOT_FOUND_DETAILS in frontend/src/lib/api-error.ts.
                    raise NotFound("Project not found.")
            elif query_lookup == "project_id":
                try:
                    query_value = team_from_request.project_id if team_from_request else int(query_value)
                except ValueError:
                    raise NotFound("Project not found.")
            elif query_lookup == "organization_id":
                try:
                    query_value = UUID(query_value)
                except ValueError:
                    raise NotFound("Organization not found.")

            result[query_lookup] = query_value

        return result

    def get_serializer_context(self) -> dict[str, Any]:
        serializer_context = super().get_serializer_context() if hasattr(super(), "get_serializer_context") else {}
        serializer_context.update(self.parents_query_dict)
        # The below are lambdas for lazy evaluation (i.e. we only query Postgres for team/org if actually needed)
        serializer_context["get_team"] = lambda: self.team
        serializer_context["get_project"] = lambda: self.project
        serializer_context["get_organization"] = lambda: self.organization
        if "project_id" in serializer_context:
            # KLUDGE: This alias can be removed once the relevant models get that field directly
            serializer_context["team_id"] = serializer_context["project_id"]
        return serializer_context

    @lru_cache(maxsize=1)  # noqa: B019 - short-lived per-request router
    def _get_team_from_request(self) -> Optional["Team"]:
        # Permission classes treat `view.team` as the target of the request, so a route that
        # identifies no team must not gain one from a request parameter.
        if not (self._is_team_view or self._is_project_view):
            return None

        team_found = None
        token = get_token(None, self.request)

        if token:
            team = Team.objects.get_team_from_token(token)
            if team:
                team_found = team
            else:
                raise AuthenticationFailed()

        return team_found

    @cached_property
    def user_permissions(self) -> "UserPermissions":
        permissions = UserPermissions(
            user=cast(User, self.request.user),
            team=self.team,
            organization_membership=self.user_access_control.organization_membership,
        )
        if self._is_team_view or self._is_project_view:
            # The SDK checks in this request read the same memberships, so they reuse this instance.
            authorization.reuse_current_rules(self.user_access_control, permissions)
        return permissions

    @property
    def access_control_team(self) -> Team:
        return self.team

    @cached_property
    def user_access_control(self) -> "UserAccessControl":
        team: Optional[Team] = None
        try:
            team = self.access_control_team
        except (Team.DoesNotExist, KeyError):
            pass

        access = UserAccessControl(user=cast(User, self.request.user), team=team, organization_id=self.organization_id)
        if self._is_team_view or self._is_project_view:
            # The SDK checks in this request read the same rules, so they reuse this instance.
            authorization.reuse_current_rules(access)
        return access
