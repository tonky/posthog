#!/usr/bin/env python3
"""Canonical, deterministic PostHog Django Boot-Surface Dumper (058-opus / 059-sol).

Runs `django.setup()` in PostHog's locked Python environment and dumps canonical
sorted JSON covering:
  1. urls: flattened `get_resolver()` (pattern, name, callback dotted path, namespace)
  2. openapi: schema-only `drf_spectacular` SchemaGenerator output (matching `hogli build:openapi-schema`)
  3. models_and_migrations: `apps.get_models()` (app_label, model_name, fields) + migration graph leaf nodes
  4. signals: discovered `django.dispatch.Signal` instances and their receiver dotted paths
  5. settings: sorted settings keys & canonicalized structural/scalar values (secrets/ephemeral paths redacted)
  6. warehouse_sources: `SourceRegistry.get_all_sources()` (source IDs, config, documented tables, canonical descriptions)
  7. temporal: `WORKFLOWS_DICT` and `ACTIVITIES_DICT` from `start_temporal_worker` (task queues, workflows, activities)

Timing and peak RSS are written to `--meta` (separate from `--out`) so `--out` is
100% deterministic across repeated runs on the same tree (`Base #1 == Base #2` byte-for-byte).
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import enum
import gc
import hashlib
import inspect
import json
import os
import re
import resource
import sys
import time
import types
from pathlib import Path
from typing import Any


REPO_ROOT = Path.cwd().resolve()
HEX_ADDR_RE = re.compile(r" at 0x[0-9a-fA-F]+>")
SECRET_KEY_NAME_RE = re.compile(
    r"(SECRET|PASSWORD|TOKEN|API_KEY|PRIVATE_KEY|PASSPHRASE|CREDENTIAL|SIGNING_KEY|ENCRYPTION_KEY|SALT)",
    re.IGNORECASE,
)
VOLATILE_SETTING_KEYS = {
    "BASE_DIR",
    "STATIC_ROOT",
    "MEDIA_ROOT",
    "STATICFILES_DIRS",
    "TEMPLATES",
    "DATABASES",
    "CACHES",
    "LOGGING",
    "CELERY_BROKER_URL",
    "REDIS_URL",
    "CLICKHOUSE_HOST",
    "CLICKHOUSE_DATABASE",
    "DATABASE_URL",
    "SITE_URL",
    "ALLOWED_HOSTS",
    "INSTANCE_TAG",
    "DEPLOYMENT",
    "POD_NAME",
    "HOSTNAME",
    "COMMIT_SHA",
    "VERSION",
    "SENTRY_DSN",
    "OBJECT_STORAGE_ENDPOINT",
    "OBJECT_STORAGE_ACCESS_KEY_ID",
    "OBJECT_STORAGE_SECRET_ACCESS_KEY",
    "KAFKA_HOSTS",
    "TEMPORAL_HOST",
    "TEMPORAL_PORT",
    "TEMPORAL_NAMESPACE",
    "GEOIP_PATH",
    "MAXMIND_DB_PATH",
}


def peak_rss_mib() -> float:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return round(rss / (1024 * 1024), 2)
    return round(rss / 1024, 2)


def dotted_path(obj: Any) -> str:
    if obj is None:
        return "None"
    if isinstance(obj, str):
        return obj
    # Unwrap partials, bound methods, DRF viewsets (cls/view_class)
    if hasattr(obj, "cls") and inspect.isclass(obj.cls):
        base = f"{obj.cls.__module__}.{obj.cls.__qualname__}"
        actions = getattr(obj, "actions", None)
        if isinstance(actions, dict) and actions:
            acts = ",".join(f"{k}:{v}" for k, v in sorted(actions.items()))
            return f"{base}[{acts}]"
        return base
    if hasattr(obj, "view_class") and inspect.isclass(obj.view_class):
        return f"{obj.view_class.__module__}.{obj.view_class.__qualname__}"
    if hasattr(obj, "__func__"):
        func = obj.__func__
        self_obj = getattr(obj, "__self__", None)
        if inspect.isclass(self_obj):
            return f"{self_obj.__module__}.{self_obj.__qualname__}.{func.__name__}"
        if self_obj is not None:
            cls = type(self_obj)
            return f"{cls.__module__}.{cls.__qualname__}.{func.__name__}"
        return f"{func.__module__}.{func.__qualname__}"
    mod = getattr(obj, "__module__", None)
    qual = getattr(obj, "__qualname__", None) or getattr(obj, "__name__", None)
    if mod and qual:
        return f"{mod}.{qual}"
    cls = type(obj)
    return f"{cls.__module__}.{cls.__qualname__}"


def sanitize_str(s: str) -> str:
    s = s.replace(str(REPO_ROOT), "<REPO_ROOT>")
    venv = os.environ.get("VIRTUAL_ENV")
    if venv:
        s = s.replace(venv, "<VENV>")
    s = HEX_ADDR_RE.sub(" at 0xADDR>", s)
    return s


def canonicalize(val: Any, depth: int = 0) -> Any:
    if depth > 12:
        return f"<max-depth:{type(val).__name__}>"
    if val is None or isinstance(val, (bool, int, float)):
        return val
    if isinstance(val, enum.Enum):
        return canonicalize(val.value, depth + 1)
    if isinstance(val, str):
        return sanitize_str(val)
    if isinstance(val, bytes):
        return f"<bytes:sha256:{hashlib.sha256(val).hexdigest()[:16]}:len={len(val)}>"
    if isinstance(val, Path):
        return sanitize_str(str(val))
    if isinstance(val, (datetime.datetime, datetime.date)):
        return val.isoformat()
    if isinstance(val, datetime.timedelta):
        return f"timedelta({val.total_seconds()}s)"
    if dataclasses.is_dataclass(val) and not isinstance(val, type):
        return {
            f.name: canonicalize(getattr(val, f.name), depth + 1)
            for f in sorted(dataclasses.fields(val), key=lambda x: x.name)
        }
    if hasattr(val, "model_dump") and callable(val.model_dump):
        try:
            return canonicalize(val.model_dump(mode="json"), depth + 1)
        except Exception:
            try:
                return canonicalize(val.model_dump(), depth + 1)
            except Exception:
                pass
    if isinstance(val, dict):
        out = {}
        for k in sorted(val.keys(), key=lambda x: str(x)):
            ks = sanitize_str(str(k))
            out[ks] = canonicalize(val[k], depth + 1)
        return out
    if isinstance(val, (list, tuple)):
        return [canonicalize(x, depth + 1) for x in val]
    if isinstance(val, (set, frozenset)):
        items = [canonicalize(x, depth + 1) for x in val]
        return sorted(items, key=lambda x: json.dumps(x, sort_keys=True, default=str))
    if isinstance(val, re.Pattern):
        return f"re.compile({val.pattern!r}, flags={val.flags})"
    if inspect.isclass(val) or inspect.isfunction(val) or inspect.ismethod(val) or isinstance(val, types.ModuleType):
        return f"<ref:{dotted_path(val)}>"
    # Fallback: stable repr without hex address
    return f"<{dotted_path(type(val))}:{sanitize_str(repr(val))[:200]}>"


def dump_urls() -> list[dict[str, Any]]:
    from django.urls import URLPattern, URLResolver, get_resolver

    entries: list[dict[str, Any]] = []

    def walk(resolver_or_patterns: Any, prefix: str = "", namespaces: tuple[str, ...] = ()) -> None:
        patterns = getattr(resolver_or_patterns, "url_patterns", resolver_or_patterns)
        for p in patterns:
            part = str(p.pattern)
            full_pattern = prefix + part
            if isinstance(p, URLResolver):
                ns = namespaces + ((p.namespace,) if p.namespace else ())
                walk(p, full_pattern, ns)
            elif isinstance(p, URLPattern):
                cb = p.callback
                entries.append(
                    {
                        "order": len(entries),
                        "pattern": full_pattern,
                        "name": p.name or "",
                        "namespace": ":".join(namespaces),
                        "callback": dotted_path(cb),
                    }
                )

    walk(get_resolver())
    entries.sort(key=lambda e: (e["pattern"], e["namespace"], e["name"], e["callback"]))
    return entries


def dump_openapi() -> dict[str, Any]:
    # Matches `hogli build:openapi-schema` schema-only path:
    # DEBUG=1 OPENAPI_INCLUDE_INTERNAL=1 OPENAPI_MOCK_INTERNAL_API_SECRET=1
    # python manage.py spectacular --format openapi-json
    from drf_spectacular.drainage import GENERATOR_STATS
    from drf_spectacular.generators import SchemaGenerator

    GENERATOR_STATS.reset()
    generator = SchemaGenerator()
    schema = generator.get_schema(request=None, public=True)
    # Canonicalize recursively so all dict keys & sets are deterministically ordered
    return canonicalize(schema)


def dump_models_and_migrations() -> dict[str, Any]:
    from django.apps import apps
    from django.db.migrations.loader import MigrationLoader

    models_out: list[dict[str, Any]] = []
    for model in apps.get_models(include_auto_created=True, include_swapped=True):
        meta = model._meta
        fields_out = []
        for f in sorted(meta.get_fields(), key=lambda x: x.name):
            f_entry: dict[str, Any] = {
                "name": f.name,
                "class": dotted_path(type(f)),
            }
            if hasattr(f, "null"):
                f_entry["null"] = bool(f.null)
            if hasattr(f, "blank"):
                f_entry["blank"] = bool(f.blank)
            if hasattr(f, "db_column") and f.db_column:
                f_entry["db_column"] = str(f.db_column)
            if hasattr(f, "related_model") and f.related_model is not None:
                rel = f.related_model
                f_entry["related_model"] = (
                    f"{rel._meta.app_label}.{rel._meta.model_name}" if hasattr(rel, "_meta") else str(rel)
                )
            choices = getattr(f, "choices", None)
            if choices:
                try:
                    f_entry["choices"] = [canonicalize(c) for c in choices]
                except Exception:
                    f_entry["choices"] = "<unserializable>"
            fields_out.append(f_entry)
        models_out.append(
            {
                "app_label": meta.app_label,
                "model_name": meta.model_name,
                "class": dotted_path(model),
                "db_table": meta.db_table,
                "abstract": bool(meta.abstract),
                "proxy": bool(meta.proxy),
                "managed": bool(meta.managed),
                "fields": fields_out,
                "indexes": sorted(
                    f"{idx.name}:{','.join(idx.fields)}" for idx in getattr(meta, "indexes", [])
                ),
                "constraints": sorted(str(c.name) for c in getattr(meta, "constraints", [])),
            }
        )
    models_out.sort(key=lambda m: (m["app_label"], m["model_name"], m["class"]))

    # Migration graph leaf nodes without touching a database
    loader = MigrationLoader(connection=None, load=False)
    loader.load_disk()
    loader.build_graph()
    leaf_nodes: dict[str, list[str]] = {}
    for app_label, mig_name in sorted(loader.graph.leaf_nodes()):
        leaf_nodes.setdefault(app_label, []).append(mig_name)
    for app_label in leaf_nodes:
        leaf_nodes[app_label].sort()

    # Also read max_migration.txt files across apps/products for linear-migrations tracking
    max_migrations: dict[str, str] = {}
    for p in sorted(REPO_ROOT.rglob("migrations/max_migration.txt")):
        rel = str(p.relative_to(REPO_ROOT))
        if ".venv" in rel or "node_modules" in rel:
            continue
        max_migrations[rel] = p.read_text(encoding="utf-8").strip()

    return {
        "models": models_out,
        "migration_leaf_nodes": leaf_nodes,
        "max_migration_files": max_migrations,
    }


def dump_signals() -> dict[str, list[dict[str, str]]]:
    import weakref
    from django.dispatch import Signal
    from django.utils.functional import LazyObject

    # Discover all Signal objects bound to module globals (skipping LazyObject proxies
    # such as django.contrib.gis.geos.libgeos.lgeos which trigger native lib loads on isinstance).
    named_signals: dict[str, Signal] = {}
    for mod_name, mod in sorted(list(sys.modules.items())):
        if mod is None or not (
            mod_name.startswith(("django.", "posthog.", "ee.", "products.", "rest_framework."))
        ):
            continue
        try:
            attrs = vars(mod)
        except Exception:
            continue
        for attr_name, obj in list(attrs.items()):
            if issubclass(type(obj), LazyObject):
                continue
            try:
                if issubclass(type(obj), Signal):
                    sig_id = f"{mod_name}.{attr_name}"
                    named_signals[sig_id] = obj
            except Exception:
                continue

    out: dict[str, list[dict[str, str]]] = {}
    for sig_id in sorted(named_signals.keys()):
        sig = named_signals[sig_id]
        receivers: list[dict[str, str]] = []
        for lookup_key, receiver_ref, *_rest in sig.receivers:
            recv = receiver_ref() if isinstance(receiver_ref, weakref.ReferenceType) else receiver_ref
            if recv is None:
                continue
            sender_id = ""
            if isinstance(lookup_key, tuple) and len(lookup_key) >= 2:
                # lookup_key is (dispatch_uid_or_id, sender_id) — avoid raw object id()!
                raw_uid = lookup_key[0]
                if isinstance(raw_uid, str):
                    sender_id = raw_uid
            receivers.append(
                {
                    "receiver": dotted_path(recv),
                    "uid": sender_id,
                }
            )
        # Deduplicate and sort
        receivers.sort(key=lambda r: (r["receiver"], r["uid"]))
        if receivers:
            out[sig_id] = receivers
    return out


def _redact_nested_secrets(val: Any) -> Any:
    if isinstance(val, dict):
        return {
            k: ("<REDACTED>" if SECRET_KEY_NAME_RE.search(str(k)) else _redact_nested_secrets(v))
            for k, v in val.items()
        }
    if isinstance(val, list):
        return [_redact_nested_secrets(x) for x in val]
    return val


def dump_settings() -> dict[str, Any]:
    from django.conf import settings

    out: dict[str, Any] = {}
    for key in sorted(dir(settings)):
        if not key.isupper() or key.startswith("_"):
            continue
        if key in VOLATILE_SETTING_KEYS or SECRET_KEY_NAME_RE.search(key):
            out[key] = "<REDACTED_OR_VOLATILE>"
            continue
        try:
            val = getattr(settings, key)
        except Exception as exc:
            out[key] = f"<error:{type(exc).__name__}>"
            continue
        out[key] = _redact_nested_secrets(canonicalize(val))
    return out


def dump_warehouse_sources() -> dict[str, Any]:
    registry_cls = None
    for mod_path in (
        "products.warehouse_sources.backend.temporal.data_imports.sources.common.registry",
        "posthog.temporal.data_imports.sources.common.registry",
    ):
        try:
            mod = __import__(mod_path, fromlist=["SourceRegistry"])
            registry_cls = getattr(mod, "SourceRegistry", None)
            if registry_cls is not None:
                break
        except Exception:
            continue
    if registry_cls is None:
        return {"_status": "SourceRegistry_not_found"}

    sources = registry_cls.get_all_sources()
    out: dict[str, Any] = {}
    for src_type, src in sorted(sources.items(), key=lambda kv: str(kv[0])):
        key = str(src_type.value if isinstance(src_type, enum.Enum) else src_type)
        entry: dict[str, Any] = {
            "source_type": key,
            "class": dotted_path(type(src)),
            "flags": {
                attr: getattr(src, attr, None)
                for attr in (
                    "lists_tables_without_credentials",
                    "supports_column_selection",
                    "supports_row_filters",
                    "detects_primary_keys",
                    "has_managed_hogql_schema",
                )
                if hasattr(src, attr)
            },
        }
        try:
            cfg = src.get_source_config
            if callable(cfg):
                cfg = cfg()
            entry["source_config"] = canonicalize(cfg)
        except Exception as exc:
            entry["source_config_error"] = f"{type(exc).__name__}: {exc}"

        if hasattr(src, "get_documented_tables"):
            try:
                tables = src.get_documented_tables()
                entry["documented_tables"] = sorted(
                    canonicalize(tables),
                    key=lambda t: t.get("name", "") if isinstance(t, dict) else str(t),
                )
            except Exception as exc:
                entry["documented_tables_error"] = f"{type(exc).__name__}: {exc}"

        if hasattr(src, "get_canonical_descriptions"):
            try:
                entry["canonical_descriptions"] = canonicalize(src.get_canonical_descriptions())
            except Exception as exc:
                entry["canonical_descriptions_error"] = f"{type(exc).__name__}: {exc}"

        out[key] = entry
    return out


def dump_temporal() -> dict[str, Any]:
    from posthog.management.commands import start_temporal_worker as stw

    queues: dict[str, Any] = {}
    wf_dict = getattr(stw, "WORKFLOWS_DICT", {})
    act_dict = getattr(stw, "ACTIVITIES_DICT", {})
    all_queues = sorted(set(wf_dict.keys()) | set(act_dict.keys()))
    for q in all_queues:
        wfs = []
        for wf in wf_dict.get(q, ()):
            defn = getattr(wf, "__temporal_workflow_definition", None)
            wf_name = getattr(defn, "name", None) or getattr(wf, "__name__", str(wf))
            wfs.append({"name": str(wf_name), "class": dotted_path(wf)})
        wfs.sort(key=lambda x: (x["name"], x["class"]))

        acts = []
        for act in act_dict.get(q, ()):
            defn = getattr(act, "__temporal_activity_definition", None)
            act_name = getattr(defn, "name", None) or getattr(act, "__name__", str(act))
            acts.append({"name": str(act_name), "callable": dotted_path(act)})
        acts.sort(key=lambda x: (x["name"], x["callable"]))

        queues[str(q)] = {"workflows": wfs, "activities": acts}
    return queues


def _canon_sha256(val: Any, length: int = 16) -> str:
    raw = json.dumps(val, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:length]


def compact_surface_hashes(surface: dict[str, Any]) -> dict[str, Any]:
    """Converts a canonical full boot surface into compact canonical `(surface, sorted_key -> sha256)`
    entry hashes (066-sol / 071-sol) while preserving product-ownership metadata for diffing."""
    out: dict[str, Any] = {}

    if "urls" in surface and isinstance(surface["urls"], list):
        entries = {}
        for u in surface["urls"]:
            k = f"{u['pattern']}|{u['namespace']}|{u['name']}"
            # Canonical key entry hash excludes dispatch `order` so key-level changes and
            # resolution-order changes are hashed and reported separately (074-sol §2).
            u_no_order = {uk: uv for uk, uv in u.items() if uk != "order"}
            entries[k] = {"callback": u["callback"], "sha256": _canon_sha256(u_no_order)}
        sorted_entries = dict(sorted(entries.items()))
        canonical_keys_digest = _canon_sha256(sorted_entries, 64)
        ordered_seq = [
            [u["pattern"], u["namespace"], u["name"], u["callback"]]
            for u in sorted(
                surface["urls"],
                key=lambda x: (x.get("order", 0), x["pattern"], x["namespace"], x["name"], x["callback"]),
            )
        ]
        ordered_resolution_digest = _canon_sha256(ordered_seq, 64)
        out["urls"] = {
            "digest": _canon_sha256(
                {"canonical_keys": canonical_keys_digest, "ordered_resolution": ordered_resolution_digest},
                64,
            ),
            "canonical_keys_digest": canonical_keys_digest,
            "ordered_resolution_digest": ordered_resolution_digest,
            "count": len(surface["urls"]),
            "entries": sorted_entries,
        }

    if "openapi" in surface and isinstance(surface["openapi"], dict):
        oa = surface["openapi"]
        oa_compact: dict[str, Any] = {"digest": _canon_sha256(oa, 64)}
        for tk in sorted(oa.keys()):
            if tk == "paths" and isinstance(oa[tk], dict):
                oa_compact["paths"] = {p: _canon_sha256(oa[tk][p]) for p in sorted(oa[tk].keys())}
            elif tk == "components" and isinstance(oa[tk], dict):
                comp = {}
                for ck in sorted(oa[tk].keys()):
                    cv = oa[tk][ck]
                    if isinstance(cv, dict):
                        comp[ck] = {n: _canon_sha256(cv[n]) for n in sorted(cv.keys())}
                    else:
                        comp[ck] = _canon_sha256(cv)
                oa_compact["components"] = comp
            else:
                oa_compact.setdefault("other", {})[tk] = _canon_sha256(oa[tk])
        out["openapi"] = oa_compact

    if "models_and_migrations" in surface and isinstance(surface["models_and_migrations"], dict):
        mm = surface["models_and_migrations"]
        out["models_and_migrations"] = {
            "digest": _canon_sha256(mm, 64),
            "models": {
                f"{m['app_label']}.{m['model_name']}": {
                    "class": m["class"],
                    "app_label": m["app_label"],
                    "sha256": _canon_sha256(m),
                }
                for m in mm.get("models", [])
            },
            "migration_leaf_nodes": {
                k: _canon_sha256(v) for k, v in sorted(mm.get("migration_leaf_nodes", {}).items())
            },
            "max_migration_files": {
                k: _canon_sha256(v) for k, v in sorted(mm.get("max_migration_files", {}).items())
            },
        }

    if "signals" in surface and isinstance(surface["signals"], dict):
        out["signals"] = {
            "digest": _canon_sha256(surface["signals"], 64),
            "entries": {
                sig_id: {
                    "receivers": [r["receiver"] for r in recvs],
                    "sha256": _canon_sha256(recvs),
                }
                for sig_id, recvs in sorted(surface["signals"].items())
            },
        }

    if "settings" in surface and isinstance(surface["settings"], dict):
        out["settings"] = {
            "digest": _canon_sha256(surface["settings"], 64),
            "entries": {k: _canon_sha256(v) for k, v in sorted(surface["settings"].items())},
        }

    if "warehouse_sources" in surface and isinstance(surface["warehouse_sources"], dict):
        ws_entries = {}
        for src_id, obj in sorted(surface["warehouse_sources"].items()):
            if isinstance(obj, dict):
                ws_entries[src_id] = {
                    "class": obj.get("class", ""),
                    "sha256": _canon_sha256(obj),
                    "fields": {fk: _canon_sha256(fv) for fk, fv in sorted(obj.items())},
                }
            else:
                ws_entries[src_id] = {"sha256": _canon_sha256(obj)}
        out["warehouse_sources"] = {
            "digest": _canon_sha256(surface["warehouse_sources"], 64),
            "entries": ws_entries,
        }

    if "temporal" in surface and isinstance(surface["temporal"], dict):
        t_entries = {}
        for q, qv in sorted(surface["temporal"].items()):
            t_entries[q] = {
                "sha256": _canon_sha256(qv),
                "workflows": {
                    f"{w['name']}|{w['class']}": w["class"] for w in qv.get("workflows", [])
                },
                "activities": {
                    f"{a['name']}|{a['callable']}": a["callable"] for a in qv.get("activities", [])
                },
            }
        out["temporal"] = {
            "digest": _canon_sha256(surface["temporal"], 64),
            "queues": t_entries,
        }

    return {
        "schema_version": 1,
        "format": "compact-entry-hashes-v1",
        "surfaces": out,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Dump canonical PostHog Django boot surface")
    parser.add_argument("--out", required=True, help="Path to write canonical boot-surface JSON")
    parser.add_argument("--meta", required=True, help="Path to write timing/RSS/hash metadata JSON")
    parser.add_argument("--skip-openapi", action="store_true", help="Skip OpenAPI schema generation")
    parser.add_argument(
        "--compact-hashes",
        action="store_true",
        help="Emit compact canonical (surface, sorted_key -> sha256) entry hashes instead of raw JSON",
    )
    args = parser.parse_args()

    # Ensure deterministic env matching PostHog OpenAPI schema generation
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "posthog.settings")
    os.environ.setdefault("DEBUG", "1")
    os.environ.setdefault("TEST", "1")
    os.environ.setdefault("OPENAPI_INCLUDE_INTERNAL", "1")
    os.environ.setdefault("OPENAPI_MOCK_INTERNAL_API_SECRET", "1")
    os.environ.setdefault("SECRET_KEY", "boot-surface-deterministic-secret-key")
    os.environ.setdefault("PYTHONHASHSEED", "0")

    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))

    timings: dict[str, float] = {}
    t_total_start = time.perf_counter()

    t0 = time.perf_counter()
    import django

    django.setup()
    timings["django_setup_s"] = round(time.perf_counter() - t0, 3)

    surface: dict[str, Any] = {}
    errors: dict[str, str] = {}

    steps = [
        ("urls", dump_urls),
        ("openapi", None if args.skip_openapi else dump_openapi),
        ("models_and_migrations", dump_models_and_migrations),
        ("signals", dump_signals),
        ("settings", dump_settings),
        ("warehouse_sources", dump_warehouse_sources),
        ("temporal", dump_temporal),
    ]

    for name, fn in steps:
        if fn is None:
            continue
        ts = time.perf_counter()
        try:
            surface[name] = fn()
        except Exception as exc:
            import traceback

            errors[name] = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"
            surface[name] = {"_error": f"{type(exc).__name__}: {exc}"}
        timings[f"{name}_s"] = round(time.perf_counter() - ts, 3)

    timings["total_s"] = round(time.perf_counter() - t_total_start, 3)

    out_obj = compact_surface_hashes(surface) if args.compact_hashes else surface
    if args.compact_hashes:
        payload_bytes = (json.dumps(out_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
    else:
        payload_bytes = (json.dumps(out_obj, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(payload_bytes)

    per_surface_sha256 = {
        k: hashlib.sha256(json.dumps(v, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
        for k, v in surface.items()
    }
    meta = {
        "format": "compact-entry-hashes-v1" if args.compact_hashes else "full-surface-v1",
        "sha256": hashlib.sha256(payload_bytes).hexdigest(),
        "bytes": len(payload_bytes),
        "per_surface_sha256": per_surface_sha256,
        "timings": timings,
        "peak_rss_mib": peak_rss_mib(),
        "errors": errors,
        "python": sys.version.split()[0],
    }
    meta_path = Path(args.meta)
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    print(
        f"OK sha256={meta['sha256'][:16]} bytes={meta['bytes']} "
        f"total={timings['total_s']}s setup={timings['django_setup_s']}s "
        f"rss={meta['peak_rss_mib']}MiB errors={len(errors)}"
    )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
