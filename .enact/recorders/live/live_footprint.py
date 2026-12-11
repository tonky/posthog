"""live_footprint: enact footprints for the jobs that drive a live PostHog (run_e2e_tests.sh,
run_mcp_integration.sh), recorded per spec file. A spec's test passes through three processes'
code: the test runner's (Node.js), the served app's (Django's web server, its Celery worker),
and, for the e2e specs, the browser's (the frontend bundle Django serves). A footprint holds
all three; live_posthog.sh then adds what the Rust services the stack ran were built from
(rust_footprint.py --built-from), as their runs read none of their code.

Attribution is by restart, not by request: with $ENACT_FOOTPRINT_DIR set, the job starts the
app's Python processes afresh for each spec file, recording for it (enact_footprint.py's child
mode: a `sitecustomize` on PYTHONPATH, ENACT_FOOTPRINT_TARGET the spec), runs that spec alone,
then stops them (their records written at exit) and clears the app's Redis caches before the
next. One long-lived server serving every spec would hand each spec what an earlier one left:
a query cached in Redis (the query cache serves another spec's result without running the
code that computed it), a module-level cache, a lazily imported module. Setup (migrations,
demo data, keys) records for every spec (`shared`).

  live_footprint.py prepare <dir>
      the recording directory: boot/sitecustomize.py (enact_footprint's child boot), records/
      (the Python processes' records), node/<n>/ (node_reads.mjs's, spec n's)
  live_footprint.py write <dir> <spec>=<exit status>...
      the map, in $ENACT_FOOTPRINT_DIR: one target per spec (failed with its exit status when
      its run failed, partial when it passed but a process left no record), `shared` the
      setup's

The browser half: the app's reads of the built frontend (Django's templates in frontend/dist,
WhiteNoise's opens of staticfiles/) stand for the repository files they were made from: an
esbuild output for the inputs in it (<name>-esbuild-meta.json, written by the production
build), a file copied from frontend/public for that file. A spec whose app read a build output
this can't trace back is incomplete. A file WhiteNoise only stat'ed (its index of the static
root, made at start) or a listing of the static root says nothing of the spec.
"""

import filecmp
import gzip
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
_canonical_core = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(_REPO_ROOT))),
    "crates", "enact-runner", "recorders", "python", "enact_footprint.py",
)
_core_path = os.environ.get("ENACT_FOOTPRINT_CORE") or (_canonical_core if os.path.exists(_canonical_core) else None)
if _core_path:
    import importlib.util as _iu

    _spec = _iu.spec_from_file_location("enact_footprint", _core_path)
    core = _iu.module_from_spec(_spec)
    sys.modules["enact_footprint"] = core
    _spec.loader.exec_module(core)
else:
    sys.path.insert(0, os.path.join(_REPO_ROOT, "showcase", "pytest_plugins"))
    import enact_footprint as core  # noqa: E402

RECORDER = "live_footprint.py/3"
PLATFORM = "linux" if sys.platform.startswith("linux") else sys.platform
ROOT = os.getcwd()
# What the jobs run that no process here records reading: their own scripts, what their shell
# reads, and what uv reads before Python starts.
HARNESS = [
    "showcase/scripts/live_posthog.sh",
    "showcase/scripts/live_posthog.py",
    "showcase/scripts/test_databases.sh",
    "showcase/scripts/build_once.sh",
    "showcase/scripts/exclusive.sh",
    "bin/celery-queues.env",
    "bin/download-mmdb",
    "products/db_routing.yaml",
    "pyproject.toml",
    "uv.lock",
]
# Each job's own scripts, by the run script live_posthog.sh's caller is ($LIVE_JOB); an unknown
# one holds them all.
JOB_SCRIPTS = {
    "run_e2e_tests.sh": ["showcase/scripts/run_e2e_tests.sh", "showcase/scripts/build_e2e.sh"],
    "run_mcp_integration.sh": ["showcase/scripts/run_mcp_integration.sh"],
}
# What the frontend's production build reads besides its inputs (frontend/build.mjs, its
# esbuilder, the scripts `pnpm build` runs first) and the manifests build:products reads.
FRONTEND_HARNESS = [
    "package.json",
    "pnpm-lock.yaml",
    "pnpm-workspace.yaml",
    "tsconfig.json",
    "frontend/package.json",
    "frontend/tsconfig.json",
    "frontend/build.mjs",
    "frontend/build-products.mjs",
    "frontend/toolbar-config.mjs",
    "frontend/workers.config.mjs",
    "frontend/bin/copy-posthog-js",
    "frontend/src/queries/schema/schema-general.ts",
]
FRONTEND_HARNESS_DIRS = ["common/esbuilder"]
# frontend/dist files common/esbuilder copies from node_modules (copySnappyWASMFile).
INSTALLED_COPIES = {"snappy_bg.wasm"}
STYLESHEET_DIRS = ["frontend", "products", "common", "packages/quill", "ee/frontend"]
# products/desktop: a pnpm workspace of its own (pnpm-workspace.yaml), never in the bundle.
STYLESHEET_SKIPPED = ("products/desktop/",)
STATIC_ROOT = "staticfiles/"
DIST = "frontend/dist/"
SKIPPED = {"node_modules", "dist", ".turbo", ".cache", "__snapshots__", "__pycache__"}
_HASHED_STEM_RE = re.compile(r"^(.*)-[A-Z0-9]{8}$")
_TOOLBAR_CONFIG = "frontend/toolbar-config.mjs"
_TOOLBAR_CSS_SOURCEMAP_RE = re.compile(rb"sourceMappingURL=([^\s*]+\.css\.map)")


def prepare(directory: str) -> None:
    for sub in ("boot", "records", "node", "skips"):
        os.makedirs(os.path.join(directory, sub), exist_ok=True)
    with open(os.path.join(directory, "boot", "sitecustomize.py"), "w") as f:
        f.write(core.BOOT)


_VALID_SKIP_OUTCOMES = frozenset({"passed", "skipped", "failed"})

# Canonical snake_case wire strings matching `enact_reach::footprint::PartialReason::as_str`.
_CANONICAL_PARTIAL_REASONS = frozenset({
    "ebpf_unreadable_path",
    "ebpf_truncated_path",
    "ebpf_non_utf8_path",
    "ebpf_ringbuf_dropped",
    "ebpf_map_error",
    "ebpf_stats_unreadable",
    "nested_trace_rejected",
    "missing_kernel_provenance",
    "unmapped_build_output",
    "missing_child_record",
    "monitoring_tool_lost",
    "opaque_subprocess",
    "skipped_only",
    "skipped_elsewhere",
    "missing_skips_report",
    "missing_target_result",
    "collection_identity_conflict",
    "collection_identity_mismatch",
    "sip_boundary_crossed",
    "process_left_running",
    "process_force_killed",
    "early_service_exit",
    "tracer_worker_panicked",
    "unsupported_metadata_request",
    "recorder_reported_partial",
    "unspecified",
})


def _classify_partial_reason(note: str) -> str:
    """Map an opaque observation string from `fp.opaque | shared.opaque` to a canonical
    `PartialReason` wire string."""
    lower = note.strip().lower()
    if not lower:
        return "unspecified"
    if lower in _CANONICAL_PARTIAL_REASONS:
        return lower
    if lower == "all tests in spec were skipped":
        return "skipped_only"
    if "left no record of the tests it skipped" in lower:
        return "missing_skips_report"
    if "read a build output" in lower or ("which no output of" in lower and "maps" in lower):
        return "unmapped_build_output"
    if (
        "ended without its record" in lower
        or "no test runner process recorded" in lower
        or "no app process recorded" in lower
        or "no node.js process recorded" in lower
    ):
        return "missing_child_record"
    if "lacks kernel recorder provenance" in lower:
        return "missing_kernel_provenance"
    if "nested" in lower and "trace" in lower:
        return "nested_trace_rejected"
    if "sys.monitoring tool" in lower:
        return "monitoring_tool_lost"
    if "subprocess unrecorded" in lower:
        return "opaque_subprocess"
    return "recorder_reported_partial"


def partial_reasons(opaque_notes: list[str] | set[str]) -> list[str]:
    """Return sorted, deduplicated canonical `PartialReason` strings for `opaque_notes`."""
    return sorted({_classify_partial_reason(note) for note in opaque_notes})


def _skip_target_matches(target: str, spec: str) -> bool:
    norm_spec = os.path.normpath(spec).replace("\\", "/")
    norm_target = os.path.normpath(target).replace("\\", "/")
    if norm_target == norm_spec:
        return True
    if os.path.isabs(target):
        try:
            rel = os.path.relpath(os.path.realpath(target), os.path.realpath(ROOT)).replace("\\", "/")
            if rel == norm_spec:
                return True
        except ValueError:
            pass
        try:
            rel = os.path.relpath(target, ROOT).replace("\\", "/")
            if rel == norm_spec:
                return True
        except ValueError:
            pass
    return False


def skipped_tests(directory: str, n: int, spec: str) -> tuple[bool, bool] | None:
    """Skip summary `(any_skipped, all_skipped)` for the n-th spec's run from skips/<n>.jsonl;
    None: it left no valid record bound to `spec` (missing, empty, malformed, or wrong target)."""
    try:
        with open(os.path.join(directory, "skips", f"{n}.jsonl")) as f:
            text = f.read()
    except OSError:
        return None
    matched = False
    any_skipped = False
    all_skipped = True
    for raw in text.splitlines():
        if not raw.strip():
            continue
        try:
            line = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(line, dict):
            return None
        target = line.get("target")
        outcome = line.get("outcome")
        skipped_flag = line.get("skipped")
        if (
            not isinstance(target, str)
            or not target.strip()
            or not isinstance(outcome, str)
            or outcome not in _VALID_SKIP_OUTCOMES
            or not isinstance(skipped_flag, bool)
        ):
            return None
        if _skip_target_matches(target, spec):
            matched = True
            if skipped_flag or outcome == "skipped":
                any_skipped = True
            if outcome != "skipped":
                all_skipped = False
    return (any_skipped, all_skipped) if matched else None


def python_records(directory: str) -> dict[str, core.Footprint]:
    """The Python processes' records by target; one started without a record is opaque."""
    records = os.path.join(directory, "records")
    out: dict[str, core.Footprint] = {}
    for name in sorted(os.listdir(records)):
        if not name.endswith(".started"):
            continue
        stem = name[: -len(".started")]
        with open(os.path.join(records, name)) as f:
            token = f.read().partition("\n")[0]
        native = stem.partition("-")[2].startswith("x")
        fp = out.setdefault(token, core.Footprint())
        try:
            with open(os.path.join(records, core._record_of(stem))) as f:
                fp.update(core.Footprint.load(json.load(f)["footprint"], native=native))
        except (OSError, ValueError, KeyError):
            fp.opaque.add("a Python process of the app ended without its record")
    return out


def node_records(directory: str) -> core.Footprint:
    """node_reads.mjs's records in `directory`: a process' `.json` at exit, a worker thread's
    `.jsonl` log; a process or worker started without one is opaque, and so is a spec no Node.js
    process recorded (its test runner ran without the preload)."""
    fp = core.Footprint()
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        names = []
    if not any(name.endswith(".started") for name in names):
        fp.opaque.add("no test runner process recorded for it")
    for name in names:
        if not name.endswith(".started"):
            continue
        stem = os.path.join(directory, name[: -len(".started")])
        try:
            record = _node_record(stem)
        except (OSError, ValueError):
            with open(os.path.join(directory, name)) as f:
                argv = f.read()[:200]
            fp.opaque.add(f"a Node.js process ended without its record ({argv})")
            continue
        fp.reads.update(record.get("reads", ()))
        fp.present.update(record.get("present", ()))
        fp.probes.update(record.get("probes", ()))
        fp.dirs.update(record.get("dirs", ()))
    return fp


def _node_record(stem: str) -> dict[str, list[str]]:
    """A process' record (`<stem>.json`), else a worker's log (`<stem>.jsonl`, `[set, path]`
    lines; a torn last line is one the worker was writing as it ended: its call never ran)."""
    try:
        with open(stem + ".json") as f:
            return json.load(f)
    except FileNotFoundError:
        pass
    record: dict[str, list[str]] = {}
    with open(stem + ".jsonl") as f:
        lines = f.read().split("\n")
    for line in lines[:-1]:
        kind, path = json.loads(line)
        record.setdefault(kind, []).append(path)
    return record


def _walk(directory: str, keep) -> list[str]:
    found = []
    for base, dirs, files in os.walk(os.path.join(ROOT, directory)):
        dirs[:] = [d for d in dirs if d not in SKIPPED and not d.startswith(".")]
        rel = os.path.relpath(base, ROOT)
        found.extend(f"{rel}/{f}" for f in files if keep(f"{rel}/{f}"))
    return found


def _dist_rel(path: str) -> str:
    """Normalize a dist/static output path from a build manifest to a dist-relative filename."""
    norm = path.lstrip("/")
    for prefix in (DIST, "dist/", STATIC_ROOT, "static/"):
        if norm.startswith(prefix):
            return norm[len(prefix):]
    return norm


class Frontend:
    """The production build's outputs (frontend/dist) and what each was made from."""

    def __init__(self):
        self.outputs: dict[str, set[str]] = {}  # dist-relative name -> repository files
        self.stable_to_originals: dict[str, set[str]] = {}  # stable dist-relative name -> original output names
        self.manifest_outputs: set[str] = set()  # dist-relative outputs named in stable-chunks-manifest.json
        self.stable_manifest_loaded = False
        self._installed_static_dirs: list[str] | None = None
        self._cmp_cache: dict[tuple[str, str], bool] = {}
        self._sources_cache: dict[str, list[str] | None] = {}
        self._static_sources_cache: dict[str, list[str] | None] = {}
        self._hashed_outputs: dict[tuple[str, str], list[str]] = {}
        self.held: set[str] = set()
        self.loaded = False
        meta_dir = os.path.join(ROOT, "frontend", "dist", ".enact-esbuild-meta")
        metas = (
            [os.path.join(meta_dir, n) for n in sorted(os.listdir(meta_dir)) if n.endswith("-esbuild-meta.json")]
            if os.path.isdir(meta_dir)
            else []
        )
        if not metas:
            frontend = os.path.join(ROOT, "frontend")
            metas = (
                [
                    os.path.join(frontend, n)
                    for n in sorted(os.listdir(frontend))
                    if n.endswith("-esbuild-meta.json")
                ]
                if os.path.isdir(frontend)
                else []
            )
        dist_meta = os.path.join(ROOT, "frontend", "dist", "meta.json")
        if os.path.isfile(dist_meta):
            metas.append(dist_meta)
        if not metas:
            return
        self.loaded = True
        for meta in metas:
            with open(meta) as f:
                data = json.load(f)
            if isinstance(data, dict):
                self._add(data)
                self._add_stable_by_file(data.get("stableByFile"))
        self._load_stable_manifest()
        self.held = set().union(*self.outputs.values()) if self.outputs else set()
        for output in self.outputs:
            o_stem, o_ext = os.path.splitext(output)
            match = _HASHED_STEM_RE.fullmatch(o_stem)
            if match:
                self._hashed_outputs.setdefault((match.group(1), o_ext), []).append(output)
        manifest = os.path.join(ROOT, STATIC_ROOT, "staticfiles.json")
        self.unhashed: dict[str, str] = {}
        try:
            with open(manifest) as f:
                self.unhashed = {hashed: name for name, hashed in json.load(f).get("paths", {}).items()}
        except (OSError, ValueError):
            pass

    @staticmethod
    def _repo(path: str) -> str | None:
        """An esbuild path (from frontend/) as the repository's, None for installed packages."""
        namespace, colon, rest = path.partition(":")
        if colon and "/" not in namespace:
            # A plugin's namespace (`sass-plugin-0:/…/x.scss`): its file, if it names one.
            if not rest.startswith("/"):
                return None
            absolute = os.path.normpath(rest)
        else:
            absolute = os.path.normpath(os.path.join(ROOT, "frontend", path))
        rel = os.path.relpath(absolute, ROOT)
        if rel.startswith("..") or "node_modules" in rel.split(os.sep):
            return None
        return rel

    def _add_stable_by_file(self, mapping: object) -> None:
        """Invert a producer-emitted `stableByFile` map (original -> stable) into stable -> originals."""
        if not isinstance(mapping, dict):
            return
        for original, stable in mapping.items():
            if not isinstance(original, str) or not isinstance(stable, str):
                continue
            orig_name = _dist_rel(original)
            stable_name = _dist_rel(stable)
            if orig_name and stable_name:
                self.stable_to_originals.setdefault(stable_name, set()).add(orig_name)

    def _load_stable_manifest(self) -> None:
        """Load `stable-chunks-manifest.json` if present: explicit `stableByFile` (Level 2) and
        verified manifest output names (Level 1 producer-input fallback)."""
        manifest_path = os.path.join(ROOT, "frontend", "dist", "stable-chunks-manifest.json")
        try:
            with open(manifest_path) as f:
                manifest = json.load(f)
        except (OSError, ValueError):
            return
        if not isinstance(manifest, dict):
            return
        self.stable_manifest_loaded = True
        self._add_stable_by_file(manifest.get("stableByFile"))
        imports = manifest.get("imports")
        if isinstance(imports, dict):
            for target in imports.values():
                if isinstance(target, str):
                    rel = _dist_rel(target)
                    if rel:
                        self.manifest_outputs.add(rel)
        eager_css = manifest.get("eagerCss")
        if isinstance(eager_css, list):
            for item in eager_css:
                if isinstance(item, str):
                    rel = _dist_rel(item)
                    if rel:
                        self.manifest_outputs.add(rel)
        preload = manifest.get("preload")
        if isinstance(preload, dict):
            for key in ("js", "authenticatedJs"):
                items = preload.get(key)
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, str):
                            rel = _dist_rel(item)
                            if rel:
                                self.manifest_outputs.add(rel)

    def is_verified_dist_output(self, name: str) -> bool:
        """True when `frontend/dist/<name>` is a verified output of this build eligible for Level 1
        producer-input mapping (`producer_derived.rs`). Requires non-empty esbuild metadata, a valid
        `stable-chunks-manifest.json`, and the file present in `frontend/dist/`. Broken/dangling
        `stableByFile` aliases stay excluded so they fail closed."""
        if not (self.loaded and self.outputs and self.stable_manifest_loaded):
            return False
        if name in self.stable_to_originals:
            return False
        if name != "stable-chunks-manifest.json" and name not in self.manifest_outputs:
            return False
        return os.path.isfile(os.path.join(ROOT, DIST, name))

    def _is_installed_static(self, name: str) -> bool:
        if self._installed_static_dirs is None:
            dirs: list[str] = []
            venv_lib = os.path.join(ROOT, ".venv", "lib")
            if os.path.isdir(venv_lib):
                for pyver in sorted(os.listdir(venv_lib)):
                    site = os.path.join(venv_lib, pyver, "site-packages")
                    if not os.path.isdir(site):
                        continue
                    for pkg in sorted(os.listdir(site)):
                        pkg_static = os.path.join(site, pkg, "static")
                        if os.path.isdir(pkg_static):
                            dirs.append(pkg_static)
                    django_contrib = os.path.join(site, "django", "contrib")
                    if os.path.isdir(django_contrib):
                        for app in sorted(os.listdir(django_contrib)):
                            app_static = os.path.join(django_contrib, app, "static")
                            if os.path.isdir(app_static):
                                dirs.append(app_static)
            self._installed_static_dirs = dirs
        return any(os.path.isfile(os.path.join(d, name)) for d in self._installed_static_dirs)

    def _add(self, meta: dict) -> None:
        inputs = meta.get("inputs", {})
        holders: dict[str, set[str]] = {}
        for output, info in meta.get("outputs", {}).items():
            if not isinstance(info, dict):
                continue
            name = self._repo(output)
            if not name or not name.startswith(DIST):
                continue
            name = name[len(DIST):]
            files = self.outputs.setdefault(name, set())
            output_inputs = info.get("inputs", {})
            if isinstance(output_inputs, dict):
                for path in output_inputs:
                    holders.setdefault(path, set()).add(name)
                    rel = self._repo(path)
                    if rel:
                        files.add(rel)
        # An input no output holds (shaken out whole): the outputs of its nearest held
        # importers, where an added side effect would land.
        importers: dict[str, set[str]] = {}
        for path, info in inputs.items():
            for imported in info.get("imports", ()):
                if imported.get("path") in inputs:
                    importers.setdefault(imported["path"], set()).add(path)
        for path in inputs:
            rel = self._repo(path)
            if path in holders or not rel:
                continue
            seen, queue = {path}, [path]
            while queue:
                for importer in importers.get(queue.pop(), ()):
                    if importer in seen:
                        continue
                    seen.add(importer)
                    if importer in holders:
                        for name in holders[importer]:
                            self.outputs[name].add(rel)
                    else:
                        queue.append(importer)

    def _cmp(self, path_a: str, path_b: str) -> bool:
        key = (path_a, path_b)
        cached = self._cmp_cache.get(key)
        if cached is not None:
            return cached
        try:
            result = filecmp.cmp(path_a, path_b, shallow=False)
        except OSError:
            result = False
        self._cmp_cache[key] = result
        return result

    def sources(self, name: str) -> list[str] | None:
        """The repository files frontend/dist/<name> was made from; None: unknown."""
        if name in self._sources_cache:
            cached = self._sources_cache[name]
            return list(cached) if cached is not None else None
        result = self._sources_uncached(name)
        self._sources_cache[name] = result
        return list(result) if result is not None else None

    def _toolbar_css_sources(self) -> list[str] | None:
        """`dist/toolbar.css` is copied one directory up from `dist/toolbar/toolbar-app-*.css` by
        `finalizeToolbarBuild` in `frontend/toolbar-config.mjs` with a single `sourceMappingURL`
        prefix rewrite. Prove exact raw-byte equality modulo that rewrite, failing closed otherwise."""
        if not os.path.isfile(os.path.join(ROOT, _TOOLBAR_CONFIG)):
            return None
        candidates = list(self._hashed_outputs.get(("toolbar/toolbar-app", ".css"), ()))
        if "toolbar/toolbar-app.css" in self.outputs:
            candidates.append("toolbar/toolbar-app.css")
        if not candidates:
            return None
        dist = os.path.join(ROOT, DIST)
        try:
            with open(os.path.join(dist, "toolbar.css"), "rb") as f:
                actual = f.read()
        except OSError:
            return None
        for output in candidates:
            try:
                with open(os.path.join(dist, output), "rb") as f:
                    entry_bytes = f.read()
            except OSError:
                continue
            expected = _TOOLBAR_CSS_SOURCEMAP_RE.sub(rb"sourceMappingURL=toolbar/\1", entry_bytes, count=1)
            if actual == expected:
                return sorted(self.outputs[output] | {_TOOLBAR_CONFIG})
        return None

    def _toolbar_js_sources(self) -> list[str] | None:
        """`dist/toolbar.js` is built by `finalizeToolbarBuild` with `metafile: !isDev`
        (`toolbar-loader-esbuild-meta.json`) and bakes in `__POSTHOG_TOOLBAR_APP_ENTRY__`
        (`basename(entryJs)`). Require both the loader metafile and the matching
        `toolbar/toolbar-app-*.js` entry whose basename appears in `dist/toolbar.js`, and union
        their metafile inputs so edits to either the loader or the toolbar app reach `toolbar.js`."""
        loader_inputs = self.outputs.get("toolbar.js")
        if not loader_inputs or not os.path.isfile(os.path.join(ROOT, _TOOLBAR_CONFIG)):
            return None
        candidates = list(self._hashed_outputs.get(("toolbar/toolbar-app", ".js"), ()))
        if not candidates and "toolbar/toolbar-app.js" in self.outputs:
            candidates.append("toolbar/toolbar-app.js")
        if not candidates:
            return None
        try:
            with open(os.path.join(ROOT, DIST, "toolbar.js"), "rb") as f:
                toolbar_js_bytes = f.read()
        except OSError:
            return None
        matched: set[str] = set()
        found_entry = False
        for output in candidates:
            app_inputs = self.outputs.get(output)
            if not app_inputs:
                continue
            if os.path.basename(output).encode("utf-8") in toolbar_js_bytes:
                found_entry = True
                matched.update(app_inputs)
        if not found_entry:
            return None
        return sorted(loader_inputs | matched | {_TOOLBAR_CONFIG})

    def _sources_uncached(self, name: str) -> list[str] | None:
        if name == "toolbar.js":
            return self._toolbar_js_sources()
        if name in self.outputs:
            return sorted(self.outputs[name])
        if name in self.stable_to_originals:
            originals = self.stable_to_originals[name]
            if originals and all(orig in self.outputs and self.outputs[orig] for orig in originals):
                return sorted(set().union(*(self.outputs[orig] for orig in originals)))
            return None
        # A worker's fixed name (workers.config.mjs' outfileName) beside the hashed output the
        # metafile names: the same bytes, the same sources.
        stem, ext = os.path.splitext(name)
        hashed = self._hashed_outputs.get((stem, ext), ())
        dist = os.path.join(ROOT, DIST)
        for output in hashed:
            if self._cmp(os.path.join(dist, name), os.path.join(dist, output)):
                return sorted(self.outputs[output])
        if name == "toolbar.css":
            return self._toolbar_css_sources()
        if name.endswith(".html"):
            # The pages build.mjs writes from its templates (common/esbuilder's createHtmlPages).
            template = f"frontend/src/{name}"
            return [template] if os.path.isfile(os.path.join(ROOT, template)) else []
        public = f"frontend/public/{name}"
        if os.path.isfile(os.path.join(ROOT, public)):
            return [public]  # copied by build.mjs (copyPublicFolder)
        if os.path.isfile(os.path.join(ROOT, "frontend/node_modules/posthog-js/dist", name)):
            return ["frontend/bin/copy-posthog-js"]  # posthog-js' bundles (its version: the lockfile)
        if name in INSTALLED_COPIES:
            return []  # copied from an installed package by common/esbuilder (the lockfile's)
        if name == "preload-manifest.json" or (name.startswith("chunk-map-") and name.endswith(".js")):
            # Lists of the build's own outputs (build.mjs's preload manifest, common/esbuilder's
            # chunk map): what they make the page fetch is read, and mapped, in its own right.
            return []
        return None

    @staticmethod
    def _static_matches_dist(raw_name: str, dist_path: str) -> bool:
        """Content-prove that `staticfiles/<raw_name>` was collected from `dist_path`.
        Fails closed (False) if the actual read file is missing, unreadable, compressed with an
        unverifiable codec, or differs in bytes from `dist_path`."""
        raw_static_path = os.path.join(ROOT, STATIC_ROOT, raw_name)
        if not (os.path.isfile(raw_static_path) and os.path.isfile(dist_path)):
            return False
        try:
            if raw_name.endswith(".gz"):
                with gzip.open(raw_static_path, "rb") as gz, open(dist_path, "rb") as dist_f:
                    return gz.read() == dist_f.read()
            if raw_name.endswith(".br"):
                dist_br = dist_path + ".br"
                if os.path.isfile(dist_br) and filecmp.cmp(raw_static_path, dist_br, shallow=False):
                    return True
                try:
                    import brotli  # type: ignore[import-not-found]
                except ImportError:
                    return False
                try:
                    with open(raw_static_path, "rb") as br_f, open(dist_path, "rb") as dist_f:
                        return brotli.decompress(br_f.read()) == dist_f.read()
                except brotli.error:
                    return False
            return filecmp.cmp(raw_static_path, dist_path, shallow=False)
        except (OSError, EOFError, ValueError):
            return False

    def static_sources(self, name: str) -> list[str] | None:
        """staticfiles/<name>, collected from frontend/dist (STATICFILES_DIRS) or an app."""
        if name in self._static_sources_cache:
            cached = self._static_sources_cache[name]
            return list(cached) if cached is not None else None
        result = self._static_sources_uncached(name)
        self._static_sources_cache[name] = result
        return list(result) if result is not None else None

    def _static_sources_uncached(self, name: str) -> list[str] | None:
        if name == "staticfiles.json":
            return []  # the names' index: each file served counts by its own read
        raw_name = name
        for suffix in (".gz", ".br"):
            if name.endswith(suffix):
                name = name[: -len(suffix)]
        stripped = name
        name = self.unhashed.get(name, name)
        dist_path = os.path.join(ROOT, DIST, name)
        if (
            os.path.exists(dist_path)
            or name in self.outputs
            or name in self.stable_to_originals
        ):
            static_path = os.path.join(ROOT, STATIC_ROOT, stripped)
            if os.path.isfile(static_path) and os.path.isfile(dist_path):
                if not self._cmp(static_path, dist_path):
                    return None
            exact = self.sources(name)
            if exact is not None:
                return exact
            if self.is_verified_dist_output(name) and self._static_matches_dist(raw_name, dist_path):
                return [f"{DIST}{name}"]
            return None
        # An app's static files: the repository's own, or an installed package's.
        for app in ("posthog", "ee"):
            own = f"{app}/static/{name}"
            if os.path.isfile(os.path.join(ROOT, own)):
                return [own]
        products_dir = os.path.join(ROOT, "products")
        if os.path.isdir(products_dir):
            for product in sorted(os.listdir(products_dir)):
                own = f"products/{product}/static/{name}"
                if os.path.isfile(os.path.join(ROOT, own)):
                    return [own]
        if self._is_installed_static(name):
            return []
        return None

    def stylesheets(self) -> list[str]:
        """Stylesheets no output holds: Sass partials, which esbuild's inputs leave out."""
        found = []
        for directory in STYLESHEET_DIRS:
            found.extend(
                _walk(
                    directory,
                    lambda f: f.endswith((".scss", ".sass", ".css"))
                    and f not in self.held
                    and not f.startswith(STYLESHEET_SKIPPED),
                )
            )
        return found


def map_built(fp: core.Footprint, frontend: Frontend) -> None:
    """Replaces the build outputs `fp` holds with their sources (module docstring)."""

    def built(rel: str) -> str | None:
        if rel.startswith(STATIC_ROOT):
            return "static"
        if rel.startswith(DIST):
            return "dist"
        return None

    for name in ("present", "dirs", "probes"):
        setattr(fp, name, {rel for rel in getattr(fp, name) if not built(rel) and rel.rstrip("/") + "/" not in (STATIC_ROOT, DIST)})
    for rel in sorted(rel for rel in fp.reads if built(rel)):
        fp.reads.discard(rel)
        if not frontend.loaded:
            # No production build (the MCP job's page stubs): nothing of the frontend's.
            if rel.startswith(DIST) and rel.endswith(".html"):
                continue
            fp.opaque.add(f"read a build output without the build's record: {rel}")
            continue
        if built(rel) == "static":
            sources = frontend.static_sources(rel[len(STATIC_ROOT):])
        else:
            dist_name = rel[len(DIST):]
            sources = frontend.sources(dist_name)
            if sources is None and frontend.is_verified_dist_output(dist_name):
                sources = [f"{DIST}{dist_name}"]
        if sources is None:
            fp.opaque.add(f"read a build output it can't trace to its sources: {rel}")
        else:
            fp.reads.update(sources)


def _collapse_probes(
    fp: core.Footprint,
    *,
    kinds: dict[str, str | None] | None = None,
    parents: dict[str, str | None] | None = None,
) -> None:
    if kinds is None:
        kinds = {}
    if parents is None:
        parents = {}
    collapsed: set[str] = set()
    for probe in fp.probes:
        parent, sep, _ = probe.rpartition("/")
        if not sep:
            collapsed.add(probe)
            continue
        if parent not in parents:
            found = None
            parts = parent.split("/")
            for i in range(1, len(parts) + 1):
                prefix = "/".join(parts[:i])
                kind = kinds.get(prefix, False)
                if kind is False:
                    kind = kinds.setdefault(prefix, core._kind(core.root + prefix) or "missing")
                if kind in ("missing", "file"):
                    found = prefix
                    break
            parents[parent] = found
        collapsed.add(parents[parent] or probe)
    fp.probes = collapsed


_ARTIFACT_PREFIXES = (
    ".playwright-screenshots/",
    "playwright/test-results/",
    "playwright/playwright-report/",
)
_ARTIFACT_DIRS = frozenset({
    ".playwright-screenshots",
    "playwright/test-results",
    "playwright/playwright-report",
})


def _strip_artifacts(fp: core.Footprint) -> None:
    def keep(rel: str) -> bool:
        return rel not in _ARTIFACT_DIRS and not rel.startswith(_ARTIFACT_PREFIXES)

    for attr in ("reads", "present", "dirs", "probes", "loaded"):
        setattr(fp, attr, {rel for rel in getattr(fp, attr) if keep(rel)})
    fp.code = {rel: fns for rel, fns in fp.code.items() if keep(rel)}


def _hoist_common(fps: list[core.Footprint], shared: core.Footprint) -> None:
    """Hoist exact intersection across all target footprints into `shared` (lossless under `extend`)."""
    if len(fps) < 2:
        return
    common_dirs = set.intersection(*(fp.dirs for fp in fps))
    shared.dirs.update(common_dirs)

    whole_sets = [(fp.reads | fp.present) for fp in fps]
    common_whole = set.intersection(*whole_sets)
    shared.reads.update(common_whole)

    narrow_sets = [set(fp.code) - fp.reads - fp.present for fp in fps]
    for file in set.intersection(*narrow_sets):
        common_fns = set.intersection(*(fp.code[file] for fp in fps))
        shared.code.setdefault(file, set()).update(common_fns)

    own_files = [set(fp.code) | fp.reads | fp.present for fp in fps]
    effective_probes = [fp.probes - own for fp, own in zip(fps, own_files)]
    shared.probes.update(set.intersection(*effective_probes))

    shared_held = set(shared.code) | shared.reads | shared.present
    common_loaded = set.intersection(*(fp.loaded for fp in fps)) & shared_held
    shared.loaded.update(common_loaded)


def entry(fp: core.Footprint, shared: core.Footprint | None = None, *, prepared: bool = False) -> dict:
    if not prepared:
        fp.flush_codes()
        _strip_artifacts(fp)
        _collapse_probes(fp)
    shared_whole = (shared.reads | shared.present) if shared else set()
    shared_all_files = (set(shared.code) | shared_whole) if shared else set()
    own_whole = fp.reads | fp.present
    own_narrow = set(fp.code) - own_whole
    files = (own_whole - shared_whole) | (own_narrow - shared_all_files)
    functions = {}
    for file, called in sorted(fp.code.items()):
        if file in own_whole or file in shared_whole:
            continue
        rem = called - shared.code[file] if (shared and file in shared.code) else called
        if rem:
            functions[file] = sorted(rem)
    probes = fp.probes - (own_whole | own_narrow) - shared_all_files - (shared.probes if shared else set())
    dirs = fp.dirs - shared.dirs if shared else fp.dirs
    loaded = fp.loaded - shared.loaded if shared else fp.loaded
    result = {
        "files": sorted(files),
        "functions": functions,
        "probes": core._grouped(probes),
        "dirs": sorted(dirs),
        "loaded_through": 0,
        "loaded": sorted(loaded),
        "recorders": sorted(fp.recorders | {core.RECORDER, RECORDER}),
    }
    if shared is not None and fp.duration_sec > 0.0:
        result["duration_ms"] = max(1, round(fp.duration_sec * 1000))
    return result


def write(directory: str, results: list[str]) -> None:
    t_start = time.monotonic()
    out_dir = os.environ["ENACT_FOOTPRINT_DIR"]
    core.root = ROOT + os.sep
    t0 = time.monotonic()
    python = python_records(directory)
    t_python_records = time.monotonic() - t0
    t0 = time.monotonic()
    frontend = Frontend()
    t_frontend = time.monotonic() - t0
    t_asset_attribution = 0.0
    t_collapse_probes = 0.0
    probe_kinds: dict[str, str | None] = {}
    probe_parents: dict[str, str | None] = {}
    shared = python.pop(core.SHARED, core.Footprint())
    job = os.environ.get("LIVE_JOB", "")
    scripts = JOB_SCRIPTS.get(job, [s for listed in JOB_SCRIPTS.values() for s in listed])
    shared.reads.update(f for f in HARNESS + scripts if os.path.isfile(os.path.join(ROOT, f)))
    # The build's own inputs only where the app served its outputs (the e2e specs' browser):
    # a job whose app read none (the MCP tools' API calls) ran nothing the build made.
    served = any(
        rel.startswith((DIST, STATIC_ROOT))
        for fp in [shared, *python.values()]
        for rel in fp.reads
    )
    if frontend.loaded and served:
        shared.reads.update(f for f in FRONTEND_HARNESS if os.path.isfile(os.path.join(ROOT, f)))
        for directory_ in FRONTEND_HARNESS_DIRS:
            shared.reads.update(_walk(directory_, lambda f: True))
        products = os.path.join(ROOT, "products")
        shared.reads.update(
            f"products/{p}/manifest.tsx"
            for p in sorted(os.listdir(products))
            if os.path.isfile(os.path.join(products, p, "manifest.tsx"))
        )
        t0 = time.monotonic()
        shared.reads.update(frontend.stylesheets())
        t_asset_attribution += time.monotonic() - t0
    t0 = time.monotonic()
    map_built(shared, frontend)
    t_asset_attribution += time.monotonic() - t0
    shared.flush_codes()
    _strip_artifacts(shared)
    t0 = time.monotonic()
    _collapse_probes(shared, kinds=probe_kinds, parents=probe_parents)
    t_collapse_probes += time.monotonic() - t0
    wanted = None
    listed = os.environ.get("ENACT_FOOTPRINT_TARGETS")
    if listed:
        with open(listed) as f:
            wanted = {line.strip().split("::")[0] for line in f if line.strip()}
    prepared_specs: list[tuple[str, str, core.Footprint, bool]] = []
    for index, result in enumerate(results, 1):
        spec, _, status = result.rpartition("=")
        if wanted is not None and spec not in wanted:
            continue
        fp = python.pop(spec, core.Footprint())
        if not fp.code and not fp.reads:
            fp.opaque.add("no app process recorded for it")
        fp.update(node_records(os.path.join(directory, "node", str(index))))
        skip_summary = skipped_tests(directory, index, spec)
        skipped = False
        if (
            skip_summary is None
            and job in ("run_e2e_tests.sh", "run_mcp_integration.sh")
            and os.path.isdir(os.path.join(directory, "skips"))
        ):
            fp.opaque.add("its run left no record of the tests it skipped")
        elif skip_summary is not None:
            any_skipped, all_skipped = skip_summary
            skipped = any_skipped
            if all_skipped:
                fp.opaque.add("all tests in spec were skipped")
        t0 = time.monotonic()
        map_built(fp, frontend)
        t_asset_attribution += time.monotonic() - t0
        fp.reads.add(spec)
        fp.flush_codes()
        _strip_artifacts(fp)
        t0 = time.monotonic()
        _collapse_probes(fp, kinds=probe_kinds, parents=probe_parents)
        t_collapse_probes += time.monotonic() - t0
        prepared_specs.append((spec, status, fp, skipped))
    for token in python:
        print(f"live_footprint: records for {token!r}, no spec of this run", file=sys.stderr)
    if not prepared_specs:
        return
    _hoist_common([fp for _, _, fp, _ in prepared_specs], shared)
    targets, opaque = {}, {}
    for spec, status, fp, skipped in prepared_specs:
        target = entry(fp, shared, prepared=True)
        if skipped:
            target["skipped_on"] = [PLATFORM]
        why = sorted(fp.opaque | shared.opaque)
        if why:
            opaque[spec] = why
        if status != "0":
            target["outcome"] = {"incomplete": {"exit": int(status) if status.lstrip("-").isdigit() else 1}}
        elif why:
            target["outcome"] = "partial"
            target["partial_reasons"] = partial_reasons(why)
        targets[spec] = target
    os.makedirs(out_dir, exist_ok=True)
    shard = os.environ.get("ENACT_SHARD_INDEX", "1")
    out = os.path.join(out_dir, f"live-shard{shard}-{os.getpid()}.json")
    t0 = time.monotonic()
    with open(out, "w") as f:
        json.dump(
            {
                "version": 1,
                "recorder": RECORDER,
                "outcomes": True,
                "shared": entry(shared, prepared=True),
                "targets": targets,
            },
            f,
            separators=(",", ":"),
        )
    with open(out[: -len(".json")] + ".stats", "w") as f:
        json.dump({"targets": len(targets), "opaque": opaque, "frontend_build": frontend.loaded}, f, indent=1)
    t_json_write = time.monotonic() - t0
    print(
        f"live_footprint: {len(targets)} spec files "
        f"({sum('incomplete' in target.get('outcome', '') for target in targets.values())} failed, "
        f"{sum(target.get('outcome') == 'partial' for target in targets.values())} partial), "
        f"{os.path.getsize(out) >> 10} KB -> {out}",
        file=sys.stderr,
    )
    print(
        f"live_footprint: phases python_records={t_python_records:.2f}s "
        f"frontend_manifest={t_frontend:.2f}s asset_attribution={t_asset_attribution:.2f}s "
        f"collapse_probes={t_collapse_probes:.2f}s json_write={t_json_write:.2f}s "
        f"total={time.monotonic() - t_start:.2f}s",
        file=sys.stderr,
    )
    for spec, why in opaque.items():
        print(f"  {spec}: {'; '.join(why)[:300]}", file=sys.stderr)


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "prepare":
        prepare(argv[1])
        return 0
    if len(argv) >= 2 and argv[0] == "write":
        write(argv[1], argv[2:])
        return 0
    print(__doc__, file=sys.stderr)
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
