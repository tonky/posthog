package replay

import (
	"list"
	"enact.dev/schema"
)

// Root-anchored globs: `docs/**` matches top-level docs/ only; `**/` matches at any depth.

_backendServices: [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres, title: "Reads & writes app metadata"},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis, title: "Caches sessions & flags"},
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka, title: "Event streaming broker"},
	{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse, title: "Analytics DBMS"},
	{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs, title: "Object storage for staging & recordings"},
	{protocol: schema.#Protocol.Grpc, target: pipeline.services.temporal, title: "Workflow engine for async tasks"},
	{protocol: schema.#Protocol.Http, target: pipeline.services.azurite, title: "Azure blob storage for batch exports"},
]
_ingestionServices: [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
	{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
]
_liveServices: [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
	{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
	{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
	{protocol: schema.#Protocol.Grpc, target: pipeline.services.temporal},
]

_djangoMigrations: [
	"posthog/migrations/**", "ee/migrations/**",
	"posthog/management/commands/setup_test_environment.py",
]

// Non-test files under `nodejs/src/**`: excludes `*.test.ts` and `*.snap` so Node.js unit
// test edits do not trigger `nodejs:build`, `nodejs:rust_ingestion_e2e`, `e2e_build`, or
// `plugin_transpiler:build`. ScopePatterns rejects `!` negation, so express the complement
// with separator-safe character classes (matching `_agentNonTest` in `standalone.cue`).
_nodejsSrcNonTest: list.Concat([
	[
		"nodejs/src/**/*[!sp/]",
		"nodejs/src/**/*[!t/]s",
		"nodejs/src/**/*[!./]ts",
		"nodejs/src/**/*[!a/]p",
		"nodejs/src/**/*[!n/]ap",
		"nodejs/src/**/*[!s/]nap",
		"nodejs/src/**/*[!./]snap",
	],
	[for short in ["[!/]", "[!/][!/]", "[!/][!/][!/]", "[!/][!/][!/][!/]"] {"nodejs/src/**/\(short).ts"}],
	[for suf in ["[!t/]", "[!s/]t", "[!e/]st", "[!t/]est", "[!./]test"] {"nodejs/src/**/*\(suf).ts"}],
])

_liveIngestionNodeCommon: [
	"nodejs/assets/**", "nodejs/package.json", "nodejs/tsconfig.json",
	"common/hogvm/typescript/src/**",
	"common/hogvm/typescript/{package.json,tsconfig.json,tsconfig.build.json,.parcelrc}",
	"common/replay-headless/src/**", "common/replay-headless/{package.json,tsconfig.json,build.mjs}",
	"common/replay-shared/src/**", "common/replay-shared/package.json",
	"rust/common/hogvm/**", "rust/replay-anonymizer/**", "rust/replay-anonymizer-node/**",
	"rust/ai-research/replay-core-v4/**", "rust/ai-research/replay-core-v4-node/**",
]
_liveIngestionNode:    list.Concat([_nodejsSrcNonTest, _liveIngestionNodeCommon])
_liveIngestionNodeKey: list.Concat([["nodejs/src/**"], _liveIngestionNodeCommon])
_liveIngestionNodeTests: [
	"nodejs/src/**/*.test.ts", "nodejs/src/**/__snapshots__/**", "nodejs/src/**/__tests__/**",
	"common/hogvm/typescript/src/**/*.test.ts", "common/hogvm/typescript/src/**/__snapshots__/**", "common/hogvm/typescript/src/**/__tests__/**",
	"common/replay-headless/src/**/*.test.ts", "common/replay-headless/src/**/__snapshots__/**", "common/replay-headless/src/**/__tests__/**",
	"common/replay-shared/src/**/*.test.ts", "common/replay-shared/src/**/__snapshots__/**", "common/replay-shared/src/**/__tests__/**",
	"nodejs/src/**/_tests/**",
	"nodejs/src/ingestion/pipelines/sessionreplay/ml-mirror-image-scrub-sidecar/**",
]

_baseData: [
	"frontend/src/products.json", "products/canvas/packages/canvas_builder/manifest.json",
	"products/notebooks/notebook-widget-catalog.json", "products/ai_observability/shared/**",
	"products/dashboards/backend/api/dashboard_template_schema.json",
	"products/demo/backend/logic/dashboard_template_seeds/**",
	"products/growth/backend/enrichment/*.hog", "products/signals/skills/*/references/*.json",
	"services/mcp/schema/tool-definitions-all.json", "common/plugin_transpiler/src/**",
	"common/plugin_transpiler/{package.json,build.mjs,tsconfig.json}",
	"services/credentials-service/tests/fixtures/content-digest-vectors.json",
]

_python_core_paths: [
	"packages/owners-yaml/owners_yaml/**/*.py",
	"tools/hogli-commands/hogli_commands/**/*.py",
	"tools/hogli/src/**/*.py",
]

_py_cone: list.Concat([_djangoTree, [
	".depot/workflows", ".github/new-events-schema-targets.txt", ".github/workflows/ci-python.yml",
	".semgrep/rules/devex", ".stamphog", "docker/clickhouse/user_defined_function.xml",
	"frontend/src/lib/components/SignupReferralSource.tsx",
	"frontend/src/lib/constants.tsx", "frontend/src/queries/schema.json",
	"frontend/src/taxonomy/core-filter-definitions-by-group.json", "livestream/bot",
	"nodejs/src/ingestion/pipelines/ai/costs/providers/llm-costs.json",
	"rust/capture-logs/src/metrics_avro_schema.rs",
	"rust/feature-flags/src/properties", "rust/feature-flags/tests/fixtures",
	"services/mcp/schema", "services/mcp/src/templates",
	"pyrefly.toml", "showcase/scripts/pyrefly_scope.py", "showcase/scripts/run_pyrefly.sh",
	"services/stripe-mock/tests/conftest.py",
]])

_python_monolith_include: list.Concat([_djangoTree, [
	".dagster_home", ".depot/workflows", ".github/new-events-schema-targets.txt",
	".github/scripts", ".github/workflows/ci-python.yml",
	".semgrep/rules/devex", ".semgrep/rules/security", ".stamphog", "AGENTS.md", "docker",
	"docker-compose.base.yml", "docker-compose.dev.yml", "docker-compose.profiles.yml",
	"frontend/public/admin-console", "frontend/public/message-preferences.css",
	"frontend/src/lib/agentScopes.generated.ts",
	"frontend/src/lib/oauthScopes.generated.ts",
	"frontend/src/lib/scopeDocs.generated.ts",
	"frontend/src/lib/components/AgentObjectTags/objectKinds.generated.ts",
	"frontend/src/lib/components/DomainConnect/templates",
	"frontend/src/products.json", "frontend/src/queries/schema.json",
	"frontend/src/queries/schema/latest-versions.json",
	"frontend/src/taxonomy/core-filter-definitions-by-group.json",
	"infra", "livestream/bot",
	"nodejs/src/ingestion/pipelines/ai/costs/providers/llm-costs.json",
	"nodejs/src/logs/parity/fixtures/modules/internal_verify.json",
	"tools/change-prover/issuer.yml",
	"tools/snob_backend_test_selection_shadow.py",
	"packages/agent/packages/agent-contracts/src/model-catalog.generated.ts",
	"packages/agent/packages/agent-contracts/src/objectTagKinds.generated.ts",
	"packages/agent/packages/agent/src/utils/gateway-routing-cases.json",
	"rust/capture-logs/src/metrics_avro_schema.rs",
	"rust/common/ingestion_warnings/warning_types.generated.json",
	"rust/feature-flags/src/properties", "rust/feature-flags/tests/fixtures",
	"rust/persons_migrations",
	"services/mcp/schema", "services/mcp/scripts/build-cli-agent-scopes.ts",
	"services/mcp/scripts/generate-ui-apps.ts",
	"services/mcp/src/lib/oauth-scopes.generated.ts",
	"services/mcp/src/lib/trace-property-allowlist.generated.ts",
	"pyrefly.toml", "showcase/scripts/pyrefly_scope.py", "showcase/scripts/run_pyrefly.sh",
	"services/mcp/src/resources/ui-apps.generated.ts", "services/mcp/src/templates",
	"services/credentials-service/tests/fixtures/content-digest-vectors.json",
	"services/stripe-mock/tests/conftest.py",
]])

_storybookConfig: [
	"common/storybook/*",
	"common/storybook/.storybook/{README.md,app-context.ts,main.ts,preview.tsx,test-runner.ts}",
	"common/storybook/.storybook/{decorators,public}/**",
	"common/storybook/.storybook/plugins/vite-{frontend-resolve,module-graph,sql-raw}-plugin.ts",
	"common/storybook/.storybook/plugins/vite-module-graph-plugin.test.ts",
]

_tsgoCache: ".enact/state/tsgo"

_rustCrates: ["rust/*/**/Cargo.toml"]
// All files under `rust/**` except `rust/deltalite/python/**/*.py` (which belong to the
// `deltalite` Python parity component). ScopePatterns rejects `!` negation, so express the
// complement with separator-safe character classes (matching `_nodejsSrcNonTest` and `_agentNonTest`).
_rustNonDeltalitePy: [
	"rust/*",
	"rust/[!d]*/**",
	"rust/d[!e]*/**",
	"rust/de[!l]*/**",
	"rust/del[!t]*/**",
	"rust/delt[!a]*/**",
	"rust/delta[!l]*/**",
	"rust/deltal[!i]*/**",
	"rust/deltali[!t]*/**",
	"rust/deltalit[!e]*/**",
	"rust/deltalite/*",
	"rust/deltalite/[!p]*/**",
	"rust/deltalite/p[!y]*/**",
	"rust/deltalite/py[!t]*/**",
	"rust/deltalite/pyt[!h]*/**",
	"rust/deltalite/pyth[!o]*/**",
	"rust/deltalite/pytho[!n]*/**",
	"rust/deltalite/python/**/*[!y/]",
	"rust/deltalite/python/**/*[!p/]y",
	"rust/deltalite/python/**/*[!./]py",
	"rust/deltalite/python/**/y",
	"rust/deltalite/python/**/py",
]
_rustCrateRules: [
	{
		match: [
			"showcase/scripts/build_rust_test_archives.sh", "showcase/scripts/merge_rust_footprints.py",
			"showcase/scripts/run_rust_tests.sh", ".enact/recorders/rust_footprint.py",
			"showcase/scripts/rust_nextest.toml", "showcase/scripts/tests/**",
		]
		action: "ignore"
	},
	{
		match: list.Concat([[
			"rust/**", "proto/**", "posthog/api/feature_flag.py",
			"posthog/models/feature_flag/flags_cache.py", "posthog/models/feature_flag/feature_flag.py",
		], _rustEveryCrate])
		command: "showcase/scripts/rust_affected_crates.sh --base-ref={diff_base} {changed_files}"
	},
]

_productsFrontendBin: ["products/*/frontend/bin/**"]
_djangoTree: ["posthog", "ee", "products", "common", "bin", "tools/hogli-commands", "tools/hogli", "packages/owners-yaml", "packages/personhog-proto"]
_productBackendDirs: [
	"access_control", "account_audits", "actions", "aeo", "agent_transcripts", "ai_gateway",
	"ai_observability", "ai_training", "alerts", "alerts_platform", "analytics_platform",
	"annotations", "apm", "approvals", "authorization", "autoresearch", "batch_exports",
	"billing_alerts", "business_knowledge", "canvas", "cdp", "cohorts", "commands",
	"context_layer", "conversations", "cross_project_dashboards", "customer_analytics",
	"dashboards", "data_catalog", "data_modeling", "data_quality", "data_tools", "data_warehouse",
	"demo", "early_access_features", "endpoints", "engineering_analytics", "error_tracking",
	"event_definitions", "experiments", "exports", "feature_flags", "field_notes", "groups",
	"growth", "knowledge_writer", "legal_documents", "links", "live_debugger", "llm_analytics",
	"logs", "managed_migrations", "managed_warehouse", "marketing_analytics", "mcp_analytics",
	"mcp_registry", "mcp_store", "messaging", "metrics", "ml_inference", "notebooks",
	"notifications", "platform_features", "posthog_ai", "product_analytics", "product_tours",
	"pulse", "release", "reminders", "replay", "replay_vision", "revenue_analytics", "review_hog",
	"security", "signals", "skills", "slack_app", "stamphog", "streamlit_apps", "subscriptions",
	"surveys", "tasks", "today", "tracing", "ui_customization", "uptime_monitoring",
	"user_interviews", "visual_review", "warehouse_sources", "warehouse_sources_queue",
	"warehouse_suggestions", "web_analytics", "webmcp", "wizard", "workflows",
]
_djangoRustTree: list.Concat([
	[
		"posthog", "ee", "common", "bin", "tools/hogli-commands", "tools/hogli",
		"packages/owners-yaml", "packages/personhog-proto",
		"products/__init__.py", "products/db_routing.yaml",
		"products/ai_observability/shared", "products/experiments/stats", "products/data_warehouse/dags",
		"products/mcp_analytics/shared/ai_labs.json",
		"frontend/src/products.json", "products/canvas/packages/canvas_builder/manifest.json",
	],
	[for p in _productBackendDirs {"products/\(p)/backend"}],
])
_productsFrontendInputs: [
	"products/*/frontend/**",
	"products/*/*.{ts,tsx,js,jsx,json}",
	"products/games/**",
	"products/canvas/packages/**",
	"products/ai_observability/shared/**",
	"products/*/mcp/**",
]
_jestFrontendIgnore: "--modulePathIgnorePatterns='/products/([^/]+/(backend|dags|eval|evals|eval_harness|mcp|skills|opensearch|scout|stats|fixtures|management|observability|plan|adr|agent|scripts)|desktop|visual_review/cli)(/|$)' --modulePathIgnorePatterns='/([.]turbo|__pycache__)(/|$)' --watchPathIgnorePatterns='/products/([^/]+/(backend|dags|eval|evals|eval_harness|mcp|skills|opensearch|scout|stats|fixtures|management|observability|plan|adr|agent|scripts)|desktop|visual_review/cli)(/|$)' --watchPathIgnorePatterns='/([.]turbo|__pycache__)(/|$)'"
_mcpPrebuild: "pnpm exec tsx scripts/copy-instructions.ts"
_frontendBuild: #"showcase/scripts/build_once.sh frontend-build frontend/dist/.enact-build-key frontend ':(glob)products/*/frontend/**' ':(glob)products/*/*.ts' ':(glob)products/*/*.tsx' ':(glob)products/*/*.js' ':(glob)products/*/*.jsx' ':(glob)products/*/*.json' products/games products/canvas/packages products/ai_observability/shared ':(glob)products/*/mcp/**' common packages ee/frontend services/mcp/src/ui-apps package.json pnpm-lock.yaml pnpm-workspace.yaml turbo.json tsconfig.json patches ':(exclude,glob)**/*.test.*' ':(exclude,glob)**/*.spec.*' ':(exclude,glob)**/__snapshots__/**' ':(exclude,glob)**/*.stories.*' -- bash -c 'showcase/scripts/build_quill.sh && showcase/scripts/build_hogvm.sh && showcase/scripts/build_products.sh && pnpm --filter=@posthog/frontend build && mkdir -p frontend/dist/.enact-esbuild-meta && cp -f frontend/*-esbuild-meta.json frontend/dist/.enact-esbuild-meta/ && node -e "const fs=require(\"fs\"),p=require(\"path\"),d=\"frontend/dist/.enact-esbuild-meta\",rs=[...new Set([process.cwd(),fs.realpathSync(process.cwd()),process.env.PWD].filter(Boolean))].sort((a,b)=>b.length-a.length);for(const f of fs.readdirSync(d)){if(!f.endsWith(\"-esbuild-meta.json\"))continue;const fp=p.join(d,f);let s=fs.readFileSync(fp,\"utf8\"),o=s;for(const r of rs){const a=s.split(r);if(a.length>1){for(let i=0;i<a.length-1;i++)a[i]=a[i].replace(/[A-Za-z0-9_.-]+:\$/,\"\");s=a.join(\"..\")}}if(s!==o)fs.writeFileSync(fp,s)}"'"#
_frontendExtrasBuild: #"showcase/scripts/build_once.sh frontend-extras-build .enact/state/frontend-dist-extras/.enact-extras-build-key frontend ':(glob)products/*/frontend/**' ':(glob)products/*/*.ts' ':(glob)products/*/*.tsx' ':(glob)products/*/*.js' ':(glob)products/*/*.jsx' ':(glob)products/*/*.json' products/games products/canvas/packages products/ai_observability/shared ':(glob)products/*/mcp/**' common packages ee/frontend services/mcp/src/ui-apps package.json pnpm-lock.yaml pnpm-workspace.yaml turbo.json tsconfig.json patches ':(exclude,glob)**/*.test.*' ':(exclude,glob)**/*.spec.*' ':(exclude,glob)**/__snapshots__/**' ':(exclude,glob)**/*.stories.*' -- bash -c 'rm -rf frontend/dist .enact/state/frontend-dist-extras && mkdir -p .enact/state && showcase/scripts/build_quill.sh && showcase/scripts/build_hogvm.sh && showcase/scripts/build_products.sh && pnpm --filter=@posthog/frontend build && mv frontend/dist .enact/state/frontend-dist-extras && mkdir -p .enact/state/frontend-dist-extras/.enact-esbuild-meta && cp -f frontend/*-esbuild-meta.json .enact/state/frontend-dist-extras/.enact-esbuild-meta/ && node -e "const fs=require(\"fs\"),p=require(\"path\"),d=\".enact/state/frontend-dist-extras/.enact-esbuild-meta\",rs=[...new Set([process.cwd(),fs.realpathSync(process.cwd()),process.env.PWD].filter(Boolean))].sort((a,b)=>b.length-a.length);for(const f of fs.readdirSync(d)){if(!f.endsWith(\"-esbuild-meta.json\"))continue;const fp=p.join(d,f);let s=fs.readFileSync(fp,\"utf8\"),o=s;for(const r of rs){const a=s.split(r);if(a.length>1){for(let i=0;i<a.length-1;i++)a[i]=a[i].replace(/[A-Za-z0-9_.-]+:\$/,\"\");s=a.join(\"..\")}}if(s!==o)fs.writeFileSync(fp,s)}"'"#

_buildOnceKey: [
	"package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "turbo.json", "tsconfig.json",
	"patches/**", "showcase/scripts/build_once.sh", "showcase/scripts/exclusive.sh", "showcase/scripts/build_quill.sh",
]

_mcpUiAppsNeeds: ["mcp:ui_apps", "quill:build"]
_mcpUiAppsFiles: [
	"services/mcp/src/ui-apps/**", "services/mcp/src/resources/ui-apps.generated.ts",
	"services/mcp/vite.ui-apps.config.ts", "services/mcp/scripts/build-ui-apps.ts",
	"services/mcp/scripts/generate-ui-apps.ts", "services/mcp/scripts/post-ui-apps-size-section.mjs",
	"services/mcp/scripts/yaml-config-schema.ts", "products/*/mcp/**",
	"services/mcp/definitions/*.yaml", "common/mosaic/**", "packages/quill/**",
	"products/product_analytics/frontend/insights/**", "products/*/frontend/generated/**",
	"showcase/scripts/check_mcp_ui_apps.sh", "showcase/scripts/build_mcp_ui_apps.sh",
]

_pytestFiles:  ["test_*.py", "*_test.py"]
// Non-pytest Python filenames under `products/**`: excludes `_pytestFiles` (`test_*.py`, `*_test.py`)
// so product/vendor test-only edits do not directly affect `base` and its dependents.
// ScopePatterns rejects `!` negation, so express the complement with separator-safe character classes
// (every negated class explicitly excludes `/` so `globset` never matches across path segments).
_productsNonTestPy: list.Concat([
	[for short in ["[!/]", "[!/][!/]", "[!/][!/][!/]", "[!/][!/][!/][!/]", "test[!_/]", "test[!_/]t", "test[!_/]st", "test[!_/]est", "test[!_/]test", "[!_/]test", "t[!e/]est", "te[!s/]st", "tes[!t/]t", "t_est", "te_st", "tes_t"] {"products/**/\(short).py"}],
	[for pre in ["[!t/]", "t[!e/]", "te[!s/]", "tes[!t/]", "test[!_/]"] for suf in ["[!t/]", "[!s/]t", "[!e/]st", "[!t/]est", "[!_/]test"] {"products/**/\(pre)*\(suf).py"}],
])
_pytestErrors: [2, 3, 4]
// Only Postgres is unconditionally required by test_databases.sh's per-worker setup;
// ClickHouse and Kafka are gated on ENVE_SERVICE_{CLICKHOUSE,KAFKA}_PORT so shards whose
// selected tests don't touch them skip booting Kafka (522 MB JVM) and ClickHouse (800 MB).
_pytestSetupServices: ["postgres"]

_harness: {
	root:       "."
	depends_on: [...string] | *["root"]
}

_pytestRunTask: {
	command:          string | *"bash showcase/scripts/run_sharded_pytest.sh @{targets_file}"
	timeout:          "110m"
	error_exit_codes: _pytestErrors
	services:         [...string] | *_pytestSetupServices
}

_djangoSuite: {
	kind:             "service"
	domain:           "analytics"
	technology:       "python"
	environment_file: string | *".enact/env/py/enve.cue"
	root:             "."
	_pyExclude: [...string] | *[]
	jobs: {
		fmt: {
			environment_file: ".enact/env/py-lite/enve.cue"
			direct:           true
			services:         false
			resources:        {cpus: 1.0, memory_mb: 1024}
			tasks: [{
				command: "uv run --no-sync ruff format --check {changed_files}"
				filter:  {include: ["**/*.py"], exclude: _pyExclude}
			}]
		}
		lint: {
			environment_file: ".enact/env/py-lite/enve.cue"
			direct:           true
			services:         false
			resources:        {cpus: 1.0, memory_mb: 1024}
			tasks: [{
				command: "uv run --no-sync ruff check {changed_files}"
				filter:  {include: ["**/*.py"], exclude: _pyExclude}
			}]
		}
	}
	recorder: "own"
	target_scope: fallback: "none"
}

_mcpVitestJob: {
	recorder:    "own_linux"
	recorded_by: ["enact-node"]
	needs:       _mcpUiAppsNeeds
	resources:   *{cpus: 2.0, memory_mb: 3072} | _
}

_rustTestScopeRules: [
	{match: ["rust/**"], engine: "reach"},
	{match: ["showcase/scripts/{run_rust_release_build.sh,rust_affected_crates.sh}"], action: "ignore"},
]

pipeline: schema.#Pipeline & {
	name:        "posthog-platform"
	description: "PostHog Analytics Platform: Accelerated CI/CD Pipeline (enact + enve)"
	env: {
		// Piece 1 boot-shadow recording for Python jobs (authority stays "off" until v11 footprints are promoted).
		ENACT_FOOTPRINT_BOOT_SHADOW:          "1"
		ENACT_FOOTPRINT_REGISTRATION_MODULES: "posthog.api.rest_router"
	}
	workspace_scope: {
		include: [
			"enve.cue", "enve.lock", "enve/tools", ".enact", "cue.mod", "showcase", "patches",
			"tools/hogli", "packages/owners-yaml", "packages/personhog-proto",
			"package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "turbo.json",
			"tsconfig.json", "tsconfig.dev.json", "tsconfig.kea-typegen.json",
			".oxfmtrc.json", ".oxlintrc.json", ".prettierignore", ".stylelintrc.js",
			".stylelintignore", ".nvmrc", ".kearc", "postcss.config.js",
			"pyproject.toml", "uv.lock", "conftest.py", "pytest.ini", "pytest_boot_gc.py",
			".test_quarantine.json", "manage.py", "hogli.yaml", "posthog.json",
			"owners.yaml", "depot.json", "dist-workspace.toml", "dagster_cloud.yaml",
		]
		ignore: [
			"docs/**/*.md", "docs/**/*.mdx", "*.md", "**/CHANGELOG.md", "**/README.md", "products/*/eval/experiments/**",
			"**/LICENSE", "**/.env.*", "**/.gitignore", "**/.dockerignore",
			"compose.yaml", "**/docker-compose*.yml", "otel-collector-config.dev.yaml",
			".agents/**", "**/.claude/**", ".codex/**", ".cursor/**", ".cursorignore", ".cursorrules",
			".posthog-code/**", ".mcp.json", ".coderabbit.yaml", "**/.greptile/**",
			".interface-design/**", ".config/**", "**/.editorconfig", ".envrc", ".easignore",
			".flox/**", ".git-blame-ignore-revs", ".github/ISSUE_TEMPLATE/**", ".github/upstream-workflows/**", ".husky/**",
			".idea/**", ".run/**", ".trunk/**", "**/.vscode/**", ".watchmanconfig",
			".worktreeinclude", ".worktreelink", ".zed/**",
			".emdash.json", ".superset/**", "orca.yaml", "t3.json",
		]
	}
	triggers: {
		pull_request: {branches: ["master", "main", "perf/ci-modernization", "perf/ci-showcase"], paths: []}
		push:         {branches: ["master", "main", "perf/ci-modernization", "perf/ci-showcase"], paths: ["**/*"]}
		schedule:     []
	}
	components: {
		"root": {
			name:        "root"
			title:       "Environment & pipeline"
			root:        "."
			watch_paths: ["enve.cue", "enve.lock", "enve/tools/**", ".enact/{analysis,ci,components,nodejs,repo_checks,rust_ci,standalone,storybook}.cue", ".github/CODEOWNERS", "showcase/scripts/exclusive.sh"]
		}
		// Temporary user-authorized component-optimization phase isolation (093-agy, 094-opus, 095-codex):
		// binary pins, schema pins, and generated workflows do not invalidate `root` until
		// AX102 + semantic binary diff land. `ci.cue` and component CUE files remain on `root` via brace glob.
		"ci-infra": {
			name:  "ci-infra"
			title: "CI binary pins and generated workflows"
			root:  "."
			watch_paths: [
				".enact/ci_binaries.cue",
				"cue.mod/**",
				".github/workflows/ci.yml",
				".github/workflows/ci-matrix.yml",
				".github/workflows/enact-warm.yml",
				".github/workflows/enact-promote.yml",
				".github/workflows/enact-pr-cleanup.yml",
			]
		}
		"build_once": _harness & {
			name: "build_once", title: "Build-once helper", technology: ["python", "typescript"]
			watch_paths: ["showcase/scripts/build_once.sh"]
		}
		"vitest_marker": _harness & {
			name: "vitest_marker", title: "vitest runner and recorder marker"
			watch_paths: [".enact/vitest/**"]
		}
		"js-root": _harness & {
			name: "js-root", title: "pnpm workspace root", technology: "typescript"
			environment_file: ".enact/env/js/enve.cue"
			watch_paths: [
				".enact/env/js/**",
				"package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "turbo.json",
				"tsconfig.json", "tsconfig.*.json", ".oxfmtrc.json", ".oxlintrc.json",
				".prettierignore", ".stylelintrc.js", ".stylelintignore", ".nvmrc", "patches/**",
			]
		}
		"test_quarantine": _harness & {
			name: "test_quarantine", title: "Test quarantine", technology: ["python", "typescript"]
			watch_paths: [".test_quarantine.json", "frontend/jest.quarantine.ts", ".github/scripts/jest-retries.cjs"]
		}
		"jest_quarantine": {
			name:             "jest_quarantine"
			title:            "Jest Quarantine Runtime Adapter Tests"
			description:      "Isolated runner for jest.quarantine.test.ts (spawns nested jest --no-cache)"
			kind:             "verification"
			domain:           "web"
			technology:       "typescript"
			environment_file: ".enact/env/js/enve.cue"
			root:             "."
			depends_on:       ["js-root", "test_quarantine"]
			workspace_scope: {
				include: ["frontend", "products", "packages", "common", "docs/onboarding", "playwright", "services/mcp", ".github/scripts/jest-retries.cjs", "posthog/hogql_queries/utils/breakdowns.py", ".agents/skills/modifying-taxonomic-filter/references/telemetry-contract.md"]
				ignore:  _productsFrontendBin
			}
			watch_paths: [
				"frontend/jest.quarantine.ts",
				"frontend/jest.config.ts",
				"frontend/src/test/jest.quarantine.test.ts",
				"frontend/src/test/jest.quarantine.runtime.fixture.ts",
			]
			resources: {cpus: 2.0, memory_mb: 2048}
			target_scope: tests: ["frontend/src/test/jest.quarantine.test.ts"]
			jobs: test: {
				environment_file: ".enact/env/js/enve.cue"
				direct:           true
				services:         false
				pr_pass_reuse:    true
				resources:        {cpus: 2.0, memory_mb: 2048}
				tasks: [{command: "CI=true pnpm --filter=@posthog/frontend exec jest src/test/jest.quarantine.test.ts --runInBand", timeout: "5m"}]
			}
		}
		"py-root": _harness & {
			name: "py-root", title: "uv project root", technology: "python", depends_on: ["root", "test_quarantine"]
			environment_file: ".enact/env/py-lite/enve.cue"
			workspace_scope: include: _py_cone
			watch_paths: [".enact/env/py/**", ".enact/env/py-lite/**", "pyproject.toml", "uv.lock", "conftest.py", "pytest.ini", "pytest_boot_gc.py", "showcase/scripts/setup.sh", "showcase/scripts/backend_runtime.py"]
		}
		"pyrefly_harness": _harness & {
			name: "pyrefly_harness", title: "Pyrefly typecheck config & runner", technology: "python"
			watch_paths: ["pyrefly.toml", "showcase/scripts/pyrefly_scope.py", "showcase/scripts/run_pyrefly.sh"]
		}
		"pytest_plugins": _harness & {
			name: "pytest_plugins", title: "pytest plugins", technology: "python"
			depends_on: ["py-root"], watch_paths: ["showcase/pytest_plugins/**"]
		}
		"pytest_runner": _harness & {
			name: "pytest_runner", title: "pytest runner", technology: "python"
			depends_on: ["py-root", "pytest_plugins", "test_env", "geoip"]
			watch_paths: ["showcase/scripts/run_sharded_pytest.sh", "showcase/scripts/run_sharded_pytest.py", "showcase/scripts/product_pytest.py"]
		}
		"test_env": _harness & {
			name: "test_env", title: "Shared test databases & services"
			description: "Service configuration and the helpers forking and seeding test databases"
			technology: "python", workspace_scope: include: ["infra", "docker"]
			watch_paths: [
				"infra/clickhouse/config.xml", "infra/clickhouse/start.sh",
				"infra/clickhouse/users.d/**", "infra/clickhouse/build_host_udfs.sh",
				"docker/**", "showcase/scripts/snapshot_root.sh", "showcase/scripts/test_databases.sh", "showcase/scripts/template_lock.sh", "showcase/scripts/build_test_db_template.sh", "rust/persons_migrations/**",
				"showcase/scripts/template_inputs.py", "showcase/scripts/template_publications.py",
				"showcase/scripts/create_test_kafka_topics.py", "showcase/scripts/seaweedfs_setup.sh", "showcase/.gitignore",
			]
		}
		"test_db": {
			let _testDbKey = [
				"enve.cue",
				"enve.lock",
				".enact/env/py/enve.cue",
				".enact/env/py/enve.lock",
				"uv.lock",
				"products/db_routing.yaml",
				"posthog/product_db_config.py",
				"posthog/product_db_router.py",
				"showcase/scripts/test_databases.sh",
				"showcase/scripts/template_inputs.py",
				"showcase/scripts/snapshot_root.sh",
				"showcase/scripts/template_lock.sh",
				"showcase/scripts/build_test_db_template.sh",
				"rust/persons_migrations/**",
				"posthog/**/migrations/**",
				"ee/**/migrations/**",
				"products/**/migrations/**",
				"posthog/management/commands/setup_test_environment.py",
			]
			name:             "test_db"
			title:            "Shared test database template"
			description:      "Builds and publishes the migrated Django & persons Postgres template once per schema key"
			technology:       "python"
			environment_file: ".enact/env/py/enve.cue"
			root:             "."
			// Explicit watch_paths matching outputs.key so `root: "."` does not hash the entire
			// repository and invalidate every dependent task key on unrelated edits (502-opus).
			watch_paths:      _testDbKey
			depends_on:       ["py-root", "test_env"]
			workspace_scope:  {include_dependencies: false, include: _python_monolith_include}
			jobs: template: {
				name:      "Template"
				builds:    true
				resources: {cpus: 2.0, memory_mb: 4096}
				outputs: {
					arch_independent: true
					paths: [".enact/state/pg-templates/v3"]
					key:   _testDbKey
				}
				tasks: [{name: "Build test DB template", command: "showcase/scripts/build_test_db_template.sh", timeout: "45m"}]
			}
			uses: [
				{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres, title: "Builds migrated Django & persons template databases"},
				{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse, title: "Pytest session setup touches ClickHouse"},
				{protocol: schema.#Protocol.Redis, target: pipeline.services.redis, title: "Pytest session setup touches Redis"},
			]
		}
		"geoip": _harness & {
			name: "geoip", title: "GeoIP database installer"
			watch_paths: ["bin/download-mmdb"]
		}
		"frontend_harness": _harness & {
			name: "frontend_harness", title: "Frontend Jest runner", technology: "typescript"
			watch_paths: ["showcase/scripts/run_frontend_tests.sh", "showcase/scripts/jest_clean_attempt_reporter.cjs"]
		}
		"nodejs_harness": _harness & {
			name: "nodejs_harness", title: "Node.js Jest runner", technology: "typescript"
			watch_paths: ["showcase/scripts/run_nodejs_tests.sh", "showcase/scripts/jest_clean_attempt_reporter.cjs"]
		}
		"plugin_transpiler": {
			name:             "plugin_transpiler"
			title:            "PostHog Plugin Transpiler"
			description:      "Babel and Rollup transpiler bundling HogQL and CDP site-app code"
			kind:             "library"
			domain:           "analytics"
			technology:       "typescript"
			environment_file: ".enact/env/js/enve.cue"
			root:             "common/plugin_transpiler"
			depends_on:      ["root", "build_once"]
			workspace_scope: include: ["common/esbuilder", "bin"]
			watch_paths:     [".enact/env/js/**", "common/plugin_transpiler/**", "showcase/scripts/build_plugin_transpiler.sh"]
			jobs: build: {
				services: false
				builds:   true
				outputs: {
					arch_independent: true
					paths: [
						"common/plugin_transpiler/dist",
						"common/plugin_transpiler/dist/.enact-build-key",
					]
					key: list.Concat([[
						"common/plugin_transpiler/**",
						"common/esbuilder/**",
						"bin/turbo",
						"showcase/scripts/build_plugin_transpiler.sh",
					], _buildOnceKey])
				}
				tasks: [{
					dir:     "."
					command: "rm -f common/plugin_transpiler/dist/.enact-build-key && showcase/scripts/build_plugin_transpiler.sh"
					timeout: "15m"
				}]
			}
		}
		"helper_tests": {
			name:             "helper_tests"
			title:            "Overlay helpers' tests"
			description:      "The unittest suite of the overlay's scripts: shard provisioning, runners, templates"
			technology:       "python"
			// Deliberate root: contract tests exercise the full runner toolset.
			environment_file: "enve.cue"
			root:             "."
			depends_on:      ["test_env", "py-root", "pytest_plugins", "pytest_runner", "build_once", "plugin_transpiler", "frontend_harness", "nodejs_harness", "live_harness", "e2e_harness", "github_scripts_harness"]
			workspace_scope: include: [".github/workflows/ci.yml"]
			watch_paths: [
				"showcase/scripts/tests/**",
				"showcase/scripts/run_parallel_unittest.py",
				"showcase/scripts/boot_surface_dump.py", "showcase/scripts/diff_boot_surface.py",
				"showcase/scripts/boot_surface_shadow.sh", ".github/workflows/boot-surface-shadow.yml",
				".enact/recorders/rust_footprint.py", "showcase/scripts/run_rust_release_build.sh", "showcase/scripts/run_kea_typegen.py",
				"showcase/scripts/no_drift.sh", "showcase/scripts/verify_selected_pytest_ids.py", "showcase/scripts/collection_identity.py", "posthog/user_scripts/**",
				"packages/personhog-proto/pyproject.toml", "packages/owners-yaml/pyproject.toml", "tools/hogli/pyproject.toml",
			]
			jobs: test: {
				name:             "Test"
				test_suite:       true
				services:         false
				pr_pass_reuse:    true
				// Measured 1.25c avg / 0.51 GiB peak in c2m3g; 2c matches run_parallel_unittest.py cgroup cpu.max cap cleanly.
				resources:        {cpus: 2.0, memory_mb: 1536}
				tasks: [{command: ".venv/bin/python showcase/scripts/run_parallel_unittest.py {targets}"}]
			}
			recorder:         "trace"
			record_resources: _recordPy
			target_scope: {
				incidental_reads: ["nodejs/**"]
				tests:            ["showcase/scripts/tests/test_*.py"]
				default_target:   "discover -s showcase/scripts/tests -t showcase/scripts/tests"
			}
		}
		"base": _djangoSuite & {
			name:        "base"
			title:       "PostHog Core Django API & Analytics Backend"
			description: "Django ASGI server, models, HogQL, REST endpoints and ClickHouse queries"
			depends_on:  ["py-root", "pytest_plugins", "pytest_runner", "test_env", "test_db", "build_once", "plugin_transpiler"]
			tags:        ["backend", "django", "api"]
			// ee/hogai/test/test_llm.py reads the settings scene's ids (SETTINGS_MAP_PATH).
			// posthog/test/repo_invariants/test_oob_denylist_coverage.py scans nodejs/src and rust;
			// test_agents_md_enforcement_tags.py scans AGENTS.md and .agents/*.md (literal paths bypass workspace_scope.ignore).
			_agentGuides: [
				".agents/agent-automation.md",
				".agents/architecture.md",
				".agents/ci.md",
				".agents/code-style.md",
				".agents/feature-usage-tracking.md",
				".agents/security.md",
			]
			workspace_scope: {include_dependencies: false, include: list.Concat([_python_monolith_include, _agentGuides, ["frontend/src/scenes/settings/SettingsMap.tsx", "hog/release/notices.generated.json", "nodejs/src", "rust"]])}
			watch_paths: list.Concat([[
				"posthog/[!d]*/**", "posthog/d[!a]*/**", "posthog/*", "ee/**", "manage.py", "common/__init__.py",
				"common/hogql_parser/**", "common/migration_utils/**",
				"common/fixtures/**", "common/ingestion/**",
				"packages/personhog-proto/**", "products/db_routing.yaml",
				"common/hogvm/__init__.py", "common/hogvm/python/*", "common/hogvm/python/[!t]*/**", "common/hogvm/python/t[!e]*/**",
				"packages/owners-yaml/owners_yaml/**",
				"tools/hogli-commands/hogli_commands/{__init__,change_detection,projections}.py",
				"tools/hogli-commands/hogli_commands/{quarantine,product}/**",
				"tools/hogli/src/hogli/{__init__,manifest}.py",
				".semgrep/**",
				"AGENTS.md",
				"showcase/scripts/fetch_test_durations.sh",
				"showcase/scripts/repo_invariants.sh",
				"posthog/ingress/customerio/README.md",
				"posthog/ingress/github/README.md",
				"posthog/ingress/linear/README.md",
				"posthog/ingress/mailgun/README.md",
				"posthog/ingress/pandadoc/README.md",
				"posthog/ingress/slack/README.md",
				"posthog/ingress/sns/README.md",
				"posthog/ingress/teams/README.md",
				"posthog/ingress/vercel/README.md",
			], _productsNonTestPy, _agentGuides, _baseData])
			_pyExclude: ["products/**"]
			max_shards: 12
			shards:     12
			jobs: {
				audit: {
					name:             "Audit"
					environment_file: ".enact/env/py-lite/enve.cue"
					direct:           false
					services:         false
					pr_pass_reuse:    true
					shards:           1
					recorder:         "trace"
					// Pin to uncontended GitHub-hosted ubuntu-26.04 VM so test_startup_import_budget.py's
					// solo django.setup() timing check never trips under self-hosted packing (peaked at 9.37 GiB in Attempt 5).
					worker:           "github"
					resources:        {cpus: 4.0, memory_mb: 10240}
					record_resources: resources
					tasks: [{command: "PYTEST_NUM_WORKERS=$ENACT_SHARD_WORKERS ./showcase/scripts/repo_invariants.sh @{targets_file}"}]
					target_scope: {
						fallback:       "all"
						default_target: "posthog/test/repo_invariants"
						rules: [
							{match: ["**"], engine: "reach", granularity: "file"},
						]
						tests: [for f in _pytestFiles {"posthog/test/repo_invariants/**/\(f)"}]
					}
				}
				migrate: {
					name:             "Migrate"
					environment_file: ".enact/env/py-lite/enve.cue"
					services:         false
					resources:        {cpus: 1.0, memory_mb: 2048}
					tasks: [{
						name:    "Check Migrations"
						command: "uv run --no-sync python manage.py makemigrations --check --dry-run"
						filter: include: [
							"**/models/**", "**/models.py", "**/migrations/**", "**/apps.py",
							"posthog/settings/**", "posthog/constants.py", "posthog/schema_enums.py",
							"products/db_routing.yaml", "manage.py",
						]
					}]
				}
				test: {
					name:          "Test"
					pr_pass_reuse: true
					// 4.0c prevents ClickHouse/SeaweedFS/Temporal health-check starvation under eBPF tracing on mac1
					// (c3m9g failed seaweedfs/temporal health checks on PR #235); 12 shards cuts critical path ~27.5m -> ~18m.
					resources:        {cpus: 4.0, memory_mb: 6144}
					record_resources: resources
					needs:            ["plugin_transpiler:build", "test_db:template"]
					tasks: [
						{name: "Build plugin transpiler", command: "showcase/scripts/build_plugin_transpiler.sh", timeout: "15m", services: []},
						_pytestRunTask & {name: "Run Tests"},
					]
				}
			}
			scoping: {
				domain_roots:    ["posthog", "ee", "products"]
				service_markers: ["django_db", "BaseTest", "APITestCase", "ClickhouseTestMixin", "NonDeterministicDatabaseTestMixin", "posthog.test"]
			}
			target_scope: {
				not_run: [
					{
						tests: [
							"posthog/async_migrations/examples/**",
							"posthog/clickhouse/log_entries_v2_test.py",
							"posthog/clickhouse/migrations/**",
							"posthog/management/commands/**",
							"posthog/models/ai_events/test_util.py",
							"posthog/personhog_client/test_helpers.py",
							"posthog/session_recordings/queries/test/listing_recordings/test_utils.py",
							"posthog/temporal/common/test_utils.py",
							"posthog/temporal/ingestion_acceptance_test/test_cases_discovery.py",
							"posthog/test/test_journeys.py",
						]
						reason: "Non-test helpers, examples, migrations, and management commands matched by _pytestFiles (115-agy)"
					},
				]
				rules: [
					{
						match: list.Concat([
							["posthog/dags/**", "products/*/dags/**", "posthog/test/repo_invariants/**", "products/**/tests/**"],
							[for f in _pytestFiles {"products/**/\(f)"}],
						])
						action: "ignore"
					},
					{
						match: list.Concat([[
							"posthog/**/*.{py,ambr}", "ee/**/*.{py,ambr}", "common/**/*.py",
							"packages/personhog-proto/**/*.py", "products/**/*.py",
						], _python_core_paths])
						engine:      "python"
						granularity: "file"
					},
					{match: _baseData, engine: "reach"},
					{match: [".semgrep/**"], action: "ignore"},
				]
				tests: [for root in ["posthog", "ee"] for f in _pytestFiles {"\(root)/**/\(f)"}]
				exclude: [
					"posthog/user_scripts/**",
					"posthog/dags/**",
					"posthog/api/test/rust_integration/**",
					"posthog/test/repo_invariants/**",
				]
				arch_exclusions: [{
					arch:   "x86_64"
					tests:  ["posthog/cdp/templates/reddit/**"]
					reason: "STPyV8 has no linux aarch64 wheel (usecases/posthog/LEARNINGS.md, platform row): the reddit pixel templates need x86_64"
				}]
			}
			// Azurite is only exercised by products/batch_exports; skip starting it across base:test shards.
			uses: _liveServices
		}
		"products": _djangoSuite & {
			name:            "products"
			title:           "PostHog Product Backends"
			description:     "Each product's Django app, Dagster assets and evaluation harnesses"
			depends_on:      ["base", "py-root", "pyrefly_harness", "test_env", "test_db"]
			// messaging's test_message_preference_styles reads the compiled stylesheet (STYLESHEET).
			workspace_scope: {include_dependencies: false, include: list.Concat([_python_monolith_include, ["frontend/public/message-preferences.css", "services/stripe-app", "frontend/public/services", "packages/agent/packages/harness", "packages/agent/packages/agent/src/server/launch/run-policy-cases.json"]])}
			tags:            ["backend", "django", "products"]
			watch_paths: [
				"products/*.py", "products/ruff.toml", "products/*/*.py", "products/*/backend/**",
				"products/*/{dags,eval,evals,eval_harness,stats,fixtures,management,opensearch,observability,plan,adr,shared,scout,agent}/**",
				"products/{data_catalog,posthog_ai,support,tasks,web_analytics}/scripts/**",
				"products/stamphog/packages/**", "products/knowledge_writer/merge_check/**",
				"packages/agent/agent-shadow/**",
				"packages/agent/packages/agent/src/server/launch/run-policy-cases.json",
				".stamphog/**", "dagster_cloud.yaml", ".dagster_home/**",
			]
			jobs: {
				typecheck: {
					environment_file: ".enact/env/py-lite/enve.cue"
					direct:           true
					services:         false
					// Keep out of PR pass reuse while ENACT_PYREFLY_MODE=advisory so advisory `would_fail`
					// (exit 0) is never published to or consumed from the authoritative pass cache (499-sol).
					pr_pass_reuse:    false
					// Measured 290 MiB nonreclaim peak on PR #133 (48353882589); 2048 MB gives >7x headroom.
					resources:        {cpus: 2.0, memory_mb: 2048}
					tasks: [{
						command: "bash showcase/scripts/run_pyrefly.sh"
						filter: {
							include: [
								"**/*.py", "**/*.pyi",
								"pyproject.toml", "uv.lock", "conftest.py", "pyrefly.toml",
								".enact/env/py-lite/enve.cue", ".enact/env/py-lite/enve.lock",
								"showcase/scripts/pyrefly_scope.py", "showcase/scripts/run_pyrefly.sh",
							]
							scope:    "repo"
							on_empty: "skip"
						}
						timeout: "30m"
					}]
				}
				test: {
					pr_pass_reuse: true
					needs:         ["test_db:template"]
					collection_identity: {
						command: "python3 showcase/scripts/collection_identity.py"
						inputs: ["posthog/conftest.py", "posthog/cloud_utils.py", "showcase/scripts/collection_identity.py"]
					}
					tasks: [_pytestRunTask & {
						command: "showcase/scripts/build_once.sh canvas-builder-deps products/canvas/packages/canvas_builder/node_modules/.enact-build-key products/canvas/packages/canvas_builder/package.json products/canvas/packages/canvas_builder/package-lock.json -- npm ci --ignore-scripts --omit=dev --no-audit --no-fund --prefix products/canvas/packages/canvas_builder && bash showcase/scripts/run_sharded_pytest.sh @{targets_file}"
					}]
				}
			}
			max_shards:   16
			shards:       16
			shard_groups: {by: "products/*/", overhead_s: 1}
			// Keep cpus: 2.0 so task + services stay <= 4c (enables GitHub-hosted ubuntu-26.04 burst and 2x self-hosted
			// concurrency; 3.0c quantized to c6m10g and starved all 16 shards for 37m on PR #235).
			resources:        {cpus: 2.0, memory_mb: 7168}
			record_resources: resources
			scoping: {
				domain_roots:    ["posthog", "ee", "products"]
				service_markers: ["django_db", "BaseTest", "APITestCase", "ClickhouseTestMixin", "NonDeterministicDatabaseTestMixin", "posthog.test"]
			}
			target_scope: {
				rules: [
					{
						match: list.Concat([
							["posthog/dags/**", "products/*/dags/**", "products/warehouse_sources/sources/**/tests/**"],
							[for f in _pytestFiles {"products/warehouse_sources/sources/**/\(f)"}],
							// Restrict to test/ and tests/ subdirs so live migrations and management commands
							// (e.g. posthog/clickhouse/migrations/0097_session_replay_events_v2_test.py) are never ignored.
							[for root in ["posthog", "ee"] for td in ["test", "tests"] for f in _pytestFiles {"\(root)/\(td)/**/\(f)"}],
							[for root in ["posthog", "ee"] for td in ["test", "tests"] for f in _pytestFiles {"\(root)/**/\(td)/**/\(f)"}],
						])
						action: "ignore"
					},
					{
						match: list.Concat([[
							"products/*.py", "products/*/*.py", "products/*/backend/**/*.{py,ambr}",
							"products/*/{dags,eval,evals,eval_harness,stats,management,opensearch,observability,shared,scout,agent,scripts,packages}/**/*.py",
							"posthog/**/*.py", "ee/**/*.py", "common/**/*.py",
						], _python_core_paths])
						engine:      "python"
						granularity: "file"
					},
					{
						match:  list.Concat([_baseData, ["packages/agent/agent-shadow/**"]])
						engine: "reach"
					},
					{
						// Cold-safe explicit mapping for agent run-policy contract fixture (416-sol).
						match:   ["packages/agent/packages/agent/src/server/launch/run-policy-cases.json"]
						command: "printf '%s\\n' products/tasks/backend/tests/test_agent_run_policy.py"
					},
					{
						// Cold-safe explicit mapping for review_hog runtime prompts: emits reviewer & prompt-guard
						// test targets without scanning physical disk so virtual CorpusSourceTree planning selects them.
						match:   ["products/review_hog/backend/reviewer/prompts/**"]
						command: "printf '%s\\n' products/review_hog/backend/reviewer/tests/test_constants.py products/review_hog/backend/reviewer/tests/test_direct_llm.py products/review_hog/backend/reviewer/tests/test_executor.py products/review_hog/backend/reviewer/tests/test_github_client.py products/review_hog/backend/reviewer/tests/test_github_meta.py products/review_hog/backend/reviewer/tests/test_github_threads.py products/review_hog/backend/reviewer/tests/test_issue_cleaner.py products/review_hog/backend/reviewer/tests/test_issue_combination.py products/review_hog/backend/reviewer/tests/test_issue_deduplicator.py products/review_hog/backend/reviewer/tests/test_outcome_comment_signal.py products/review_hog/backend/reviewer/tests/test_outcome_github_fetch.py products/review_hog/backend/reviewer/tests/test_outcome_line_proximity.py products/review_hog/backend/reviewer/tests/test_prepare_validation_markdown.py products/review_hog/backend/reviewer/tests/test_publish_review.py products/review_hog/backend/reviewer/tests/test_redaction.py products/review_hog/backend/reviewer/tests/test_select_perspectives.py products/review_hog/backend/reviewer/tests/test_split_pr_into_chunks.py products/review_hog/backend/reviewer/tests/test_thread_resolution.py products/review_hog/backend/tests/test_prompt_injection_guards.py"
					},
				]
				tests: [for f in _pytestFiles {"products/*/backend/**/\(f)"}]
				incidental_reads: [".gitignore", "packages/agent/agent-shadow/README.md"]
				arch_exclusions: [{
					arch:   "x86_64"
					tests:  ["products/cdp/backend/templates/reddit/**"]
					reason: "STPyV8 has no linux aarch64 wheel (targets/posthog/LEARNINGS.md, platform row): the reddit pixel templates moved from posthog/cdp to products/cdp/backend and need x86_64"
				}]
				not_run: [
					{
						tests: [
							"products/access_control/backend/tests/test_logic.py",
							"products/access_control/backend/tests/test_presentation.py",
							"products/access_control/backend/tests/test_tasks.py",
							"products/experiments/backend/temporal/recalculation/test_helpers.py",
							"products/legal_documents/backend/tests/test_models.py",
							"products/legal_documents/backend/tests/test_presentation.py",
							"products/legal_documents/backend/tests/test_tasks.py",
							"products/metrics/backend/tests/test_logic.py",
							"products/metrics/backend/tests/test_models.py",
							"products/metrics/backend/tests/test_presentation.py",
							"products/metrics/backend/tests/test_tasks.py",
							"products/tracing/backend/tests/test_presentation.py",
							"products/tracing/backend/tests/test_tasks.py",
							"products/warehouse_sources/backend/temporal/data_imports/pipelines/test_mocks.py",
						]
						reason: "Empty 0-byte scaffold files and non-test helpers matched by _pytestFiles (115-agy)"
					},
					{
						tests: [
							"products/tasks/backend/tests/test_agentsh_docker.py",
							"products/warehouse_sources/backend/temporal/data_imports/tests/e2e/test_end_to_end.py",
							"products/warehouse_sources/backend/temporal/data_imports/tests/e2e/test_mysql_source.py",
						]
						reason: "requires Docker daemon (DockerSandbox / docker-py / Testcontainers); enact CI is daemonless and zero-Docker"
					},
					{
						tests: [
							"products/signals/backend/test/test_source_filter_preview.py",
							"products/warehouse_sources/backend/temporal/data_imports/tests/e2e/github/test_github_integration.py",
							"products/warehouse_sources/backend/temporal/data_imports/tests/e2e/stripe/test_stripe_source.py",
						]
						reason: "O1 pin: harness env/endpoint mismatch at pin; revisit in next P1 batch (usecases/posthog/LEARNINGS.md)"
					},
					{
						tests: [
							"products/batch_exports/backend/tests/destination_tests/test_bigquery_destination_tests.py",
							"products/batch_exports/backend/tests/destination_tests/test_databricks_destination_tests.py",
							"products/batch_exports/backend/tests/destination_tests/test_snowflake_destination_tests.py",
							"products/batch_exports/backend/tests/temporal/destinations/azure_blob/test_workflow_with_azure_account.py",
							"products/batch_exports/backend/tests/temporal/destinations/bigquery/test_activity.py",
							"products/batch_exports/backend/tests/temporal/destinations/bigquery/test_workflow.py",
							"products/batch_exports/backend/tests/temporal/destinations/databricks/test_workflow.py",
							"products/batch_exports/backend/tests/temporal/destinations/file_download/test_file_download_activity.py",
							"products/batch_exports/backend/tests/temporal/destinations/redshift/test_copy_activity.py",
							"products/batch_exports/backend/tests/temporal/destinations/s3/test_activity_with_gcs_bucket.py",
							"products/batch_exports/backend/tests/temporal/destinations/s3/test_activity_with_role_assumption.py",
							"products/batch_exports/backend/tests/temporal/destinations/s3/test_workflow_with_gcs_bucket.py",
							"products/batch_exports/backend/tests/temporal/destinations/s3/test_workflow_with_s3_bucket.py",
							"products/batch_exports/backend/tests/temporal/destinations/snowflake/test_activity_e2e.py",
							"products/batch_exports/backend/tests/temporal/destinations/snowflake/test_client.py",
							"products/batch_exports/backend/tests/temporal/destinations/snowflake/test_workflow_e2e.py",
						]
						reason: "deselected at pytest collection time by conftest.py (`pytest.mark.requires_vendor_credentials`)"
					},
				]
			}
			uses: _backendServices
		}
		"warehouse_sources": _djangoSuite & {
			name:             "warehouse_sources"
			title:            "Warehouse source vendors"
			description:      "Service-free warehouse source vendor plugins under products/warehouse_sources/sources/ (matches upstream ci-python.yml warehouse-sources)"
			environment_file: ".enact/env/py-lite/enve.cue"
			depends_on:       ["base", "products", "py-root"]
			workspace_scope: {include_dependencies: false, include: _python_monolith_include}
			tags:            ["backend", "python", "warehouse_sources"]
			watch_paths:     ["products/warehouse_sources/sources/**"]
			max_shards:      8
			shards:          4
			shard_groups:    {by: "products/warehouse_sources/sources/*/", overhead_s: 1}
			// Measured total cgroup peak 2.90 GiB (1.20 GiB nonreclaim); 3072M + 1024M reserve quantizes to 4 GiB (c2m4g).
			resources:       {cpus: 2.0, memory_mb: 3072}
			record_resources: resources
			scoping: {
				domain_roots: ["posthog", "ee", "products"]
			}
			target_scope: {
				rules: [
					{
						match: list.Concat([[
							"products/warehouse_sources/sources/**/*.{py,ambr,json,yaml,yml}",
							"products/warehouse_sources/backend/**/*.{py,ambr}",
							"posthog/**/*.py", "ee/**/*.py", "common/**/*.py",
						], _python_core_paths])
						engine:      "python"
						granularity: "file"
					},
					{
						match:  _baseData
						engine: "reach"
					},
				]
				tests: [for f in _pytestFiles {"products/warehouse_sources/sources/**/\(f)"}]
			}
			jobs: test: {
				pr_pass_reuse: true
				tasks: [{
					command:          "bash showcase/scripts/run_sharded_pytest.sh @{targets_file}"
					timeout:          "30m"
					error_exit_codes: _pytestErrors
					services:         []
				}]
			}
		}
		"dagster": _djangoSuite & {
			name:            "dagster"
			title:           "Dagster jobs"
			description:     "Dagster assets and jobs of core and the products"
			depends_on:      ["base", "products", "py-root", "pyrefly_harness", "test_env"]
			workspace_scope: {include_dependencies: false, include: _python_monolith_include}
			watch_paths:     ["posthog/dags/**", "products/*/dags/**", "dagster_cloud.yaml", ".dagster_home/**"]
			jobs: {
				typecheck: {
					environment_file: ".enact/env/py-lite/enve.cue"
					direct:           true
					services:         false
					pr_pass_reuse:    false
					// Consistent with products:typecheck (measured 290 MiB peak on PR #133).
					resources:        {cpus: 2.0, memory_mb: 2048}
					tasks: [{
						command: "bash showcase/scripts/run_pyrefly.sh --scope dagster {changed_files}"
						filter:  include: ["posthog/dags/**/*.py", "posthog/dags/**/*.pyi"]
						timeout: "15m"
					}]
				}
				test: {
					needs:         ["test_db:template"]
					pr_pass_reuse: true
					tasks:         [_pytestRunTask & {services: ["postgres", "clickhouse"]}]
				}
			}
			shards:    3
			// Measured 5.58 GiB task + 1.40 GiB svc peak across 3 shards on PR #235; 5120M prevents OOM flakes while staying l7-eligible.
			resources: {cpus: 2.0, memory_mb: 5120}
			scoping: {
				domain_roots:    ["posthog", "products"]
				service_markers: ["django_db", "BaseTest", "ClickhouseTestMixin", "posthog.test"]
			}
			target_scope: {
				rules: [
					{
						match: [
							"posthog/**/*.{py,ambr}", "ee/**/*.py", "common/**/*.py",
							"packages/personhog-proto/**/*.py", "products/**/*.{py,ambr}",
						]
						engine: "python"
					},
					{match: _python_core_paths, engine: "python", granularity: "file"},
					{match: _baseData, engine: "reach"},
				]
				tests: [for root in ["posthog/dags", "products/*/dags"] for f in _pytestFiles {"\(root)/**/\(f)"}]
				not_run: [{
					tests:  ["products/signals/dags/inbox_ranking/tests/test_multihead_network.py"]
					reason: "skipped at pytest collection time via `pytest.importorskip(\"torch\")` / `onnxruntime` (optional ML deps not installed in CI)"
				}]
			}
			record_resources: resources
			uses: [
				{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres, title: "Reads & writes app metadata"},
				{protocol: schema.#Protocol.Redis, target: pipeline.services.redis, title: "Caches sessions & flags"},
				{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse, title: "Analytics DBMS"},
				{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs, title: "Object storage for staging & recordings"},
			]
		}
		"product_structure": {
			name:                  "product_structure"
			title:                 "Product structure and isolation"
			technology:            "python"
			environment_file:      ".enact/env/py-lite/enve.cue"
			root:                  "."
			boot_surface_observer: true
			depends_on: ["py-root"]
			// Matches hoglint.toml [discovery].first_party plus policy/ledger files so isolated-level
			// and TEMPORAL wiring checks see the complete Python tree without sparse-cone gaps.
			workspace_scope: {
				include_dependencies: false
				include: list.Concat([_py_cone, [
					"tools", "services", "packages",
					"hoglint.toml", "hoglint.exceptions.toml", "hoglint.ledger",
				]])
			}
			watch_paths: [
				"products/**/*.py", "posthog/**/*.py", "ee/**/*.py", "common/**/*.py",
				"products/*/product.yaml", "products/isolation_baseline.txt",
				"products/model_crossing_uses_baseline.txt",
				"hoglint.toml", "hoglint.exceptions.toml", "hoglint.ledger", "tools/hoglint/**",
			]
			jobs: lint: {
				direct:        true
				services:      false
				pr_pass_reuse: true
				// Measured 2.6 GiB peak with 2,334 memory.events.max hits & 0.97c peg at 1c/3072M;
				// 2c/4096M (c2m5g) removes throttling while staying l7-eligible.
				resources: {cpus: 2.0, memory_mb: 4096}
				// Run hoglint against a disposable hardlinked view without overlay-owned showcase/ so
				// the checkout is never mutated in place (even on SIGKILL/OOM) and hoglint.toml's
				// ledger-pinned policy hash stays untouched. Persist hoglint's pack memo under
				// ${ENACT_HOST_CACHE:-/tmp/.cache}/repo/hoglint via XDG_CACHE_HOME and redirect
				// verbose stdout to ${RUNNER_TEMP:-/tmp}/hoglint.txt (matching upstream ci-python.yml).
				tasks: [{command: "tmp=$(mktemp -d \"$(dirname \"$PWD\")/.hoglint-XXXXXX\" 2>/dev/null || mktemp -d) && trap 'rm -rf \"$tmp\"' EXIT && ln -s \"$PWD/.git\" \"$tmp/.git\" && for e in \"$PWD\"/* \"$PWD\"/.[!.]*; do [ -e \"$e\" ] || continue; b=$(basename \"$e\"); case \"$b\" in showcase|.git|.venv|node_modules|.enact|.turbo|.playwright-screenshots|rust) continue ;; esac; cp -al \"$e\" \"$tmp/$b\" 2>/dev/null || cp -a \"$e\" \"$tmp/$b\"; done && hoglint_xdg=\"${ENACT_HOST_CACHE:-/tmp/.cache}\" && hoglint_xdg=\"${hoglint_xdg%/}/repo\" && mkdir -p \"$hoglint_xdg/hoglint\" && out=\"${RUNNER_TEMP:-/tmp}/hoglint.txt\" && status=0 && { uv run --no-sync -- env XDG_CACHE_HOME=\"$hoglint_xdg\" hoglint --repo \"$tmp\" check --all > \"$out\" || status=$?; } && echo \"hoglint check --all finished (exit $status, $(wc -l < \"$out\" | tr -d ' ') lines -> $out)\" && if [ \"$status\" -ne 0 ]; then tail -n 80 \"$out\"; else tail -n 15 \"$out\"; fi && exit \"$status\""}]
			}
		}
		"openapi_types": {
			name:             "openapi_types"
			title:            "Generated OpenAPI types"
			technology:       ["python", "typescript"]
			environment_file: ".enact/env/py/enve.cue"
			root:             "tools/openapi-codegen"
			depends_on:      ["base", "products", "js-root"]
			workspace_scope: {include_dependencies: false, include: list.Concat([_py_cone, ["package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "patches", "tools/openapi-codegen", "frontend/package.json", "frontend/bin", "frontend/src/generated", "frontend/src/lib/api-orval-mutator.ts", "frontend/src/lib/agentScopes.generated.ts", "services/mcp/package.json", "services/mcp/definitions", "services/mcp/scripts", "services/mcp/src", "packages/quill/package.json", "packages/llm-normalizer/package.json"]])}
			watch_paths: [
				"frontend/src/generated/**", "frontend/src/lib/agentScopes.generated.ts",
				"products/*/frontend/generated/**", "services/mcp/src/generated/**",
				"services/mcp/src/api/generated.ts", "tools/openapi-codegen/**",
				"services/mcp/scripts/**", "frontend/bin/generate-openapi-types.mjs",
				"products/dashboards/frontend/bin/generate-widget-config-zod.mjs",
				"frontend/src/lib/api-orval-mutator.ts", "services/mcp/definitions/**/*.yaml",
				"products/*/mcp/**/*.yaml", "services/mcp/schema/tool-definitions.json",
				"services/mcp/schema/tool-definitions-v2.json", "services/mcp/src/tools/generated/**",
				"services/mcp/schema/generated-tool-definitions.json",
				"services/mcp/schema/tool-definitions-all.json",
				"services/mcp/src/templates/sections/**",
				"services/mcp/schema/exec-command-reference.md",
				"bin/build-desktop-api-client.sh",
				"products/desktop/packages/api-client/endpoint-allowlist.json",
				"products/desktop/packages/api-client/scripts/update-openapi-client.ts",
				"products/desktop/packages/api-client/src/generated.ts",
				"showcase/scripts/no_drift.sh",
			]
			jobs: schema_check: {
				name: "Schema Check"
				tasks: [
					{
						// `bin/build-desktop-api-client.sh` runs `pnpm exec typed-openapi` inside
						// `products/desktop/packages/api-client`, which is excluded from root
						// `pnpm-workspace.yaml` and has its own lockfile. With `GITHUB_ACTIONS=true`
						// it exits 1 when the nested workspace is not installed.
						name:    "Install desktop API client generator"
						dir:     "."
						timeout: "10m"
						once: {
							key:     "desktop-api-client-node-modules"
							inputs:  ["products/desktop/package.json", "products/desktop/pnpm-lock.yaml", "products/desktop/pnpm-workspace.yaml", "products/desktop/packages/api-client/package.json"]
							outputs: ["products/desktop/node_modules", "products/desktop/packages/api-client/node_modules"]
						}
						command: "if ! (cd products/desktop/packages/api-client && pnpm exec typed-openapi --version >/dev/null 2>&1); then showcase/scripts/exclusive.sh desktop-api-client pnpm --dir products/desktop --filter @posthog/api-client... install --frozen-lockfile --ignore-scripts --prefer-offline; fi"
					},
					{
						name:    "Check OpenAPI schema and generated types"
						dir:     "."
						command: "showcase/scripts/exclusive.sh geoip bin/download-mmdb && ./bin/hogli build:openapi && pnpm --filter=@posthog/mcp run scaffold-yaml -- --sync-all"
						expect_no_drift: [
							"frontend/src/generated/**",
							"frontend/src/lib/agentScopes.generated.ts",
							"products/*/frontend/generated/**",
							"products/desktop/packages/api-client/src/generated.ts",
							"services/mcp/src/generated/**",
							"services/mcp/src/api/generated.ts",
							"services/mcp/src/tools/generated/**",
							"services/mcp/schema/tool-definitions.json",
							"services/mcp/schema/tool-definitions-v2.json",
							"services/mcp/schema/generated-tool-definitions.json",
							"services/mcp/schema/tool-definitions-all.json",
							"services/mcp/schema/exec-command-reference.md",
							"products/*/mcp/tools.yaml",
							"services/mcp/definitions/**/*.yaml",
						]
					},
				]
			}
			resources: {cpus: 1.0, memory_mb: 2400}
		}
		"frontend": {
			name:        "frontend"
			title:       "PostHog Frontend Web Application"
			description: "React, Vite, Kea state logics, scenes, and visual regression tests"
			kind:        "app"
			domain:      "web"
			uses:        [{protocol: schema.#Protocol.Http, target: "base", title: "Queries Django REST & HogQL endpoints"}]
			technology:  "typescript"
			root:        "."
			depends_on:  ["js-root", "quill", "test_quarantine", "frontend_harness"]
			tags:        ["frontend", "vite", "react", "kea"]
			workspace_scope: {
				// jest.config's setupFilesAfterEnv names .github/scripts/jest-retries.cjs;
				// TaxonomicFilter/telemetryContract.test.ts reads telemetry-contract.md (literal path bypasses workspace_scope.ignore).
				include: ["frontend", "products", "packages", "common", "docs/onboarding", "playwright", "services/mcp", ".github/scripts/jest-retries.cjs", "posthog/hogql_queries/utils/breakdowns.py", ".agents/skills/modifying-taxonomic-filter/references/telemetry-contract.md"]
				ignore:  _productsFrontendBin
			}
			watch_paths: list.Concat([[
				"frontend/**", "products/*/frontend/**", "products/*/*.{ts,tsx,json}",
				"products/games/**", "products/canvas/packages/**", "products/visual_review/cli/**",
				"docs/onboarding/**", "common/esbuilder/**", "common/tailwind/**",
				"common/replay-shared/**", "common/hogvm/typescript/src/**",
				"common/hogvm/typescript/package.json", "packages/llm-normalizer/src/**",
				"packages/llm-normalizer/package.json", "products/ai_observability/shared/**",
				".kearc", "posthog.json", "postcss.config.js",
				"showcase/scripts/build_products.sh", "showcase/scripts/run_kea_typegen.py", "bin/validate-setup-tasks.mjs",
				".agents/skills/modifying-taxonomic-filter/references/telemetry-contract.md",
			], _storybookConfig])
			resources: {cpus: 2.0, memory_mb: 5120}
			scoping: domain_roots: ["frontend/src", "products", "common", "packages"]
			jobs: {
				fmt: {
					environment_file: ".enact/env/js/enve.cue"
					direct:           true
					services:         false
					resources:        {cpus: 1.0, memory_mb: 1024}
					tasks: [{command: "pnpm exec oxfmt --check --no-error-on-unmatched-pattern {changed_files}"}]
				}
				lint: {
					environment_file: ".enact/env/js/enve.cue"
					direct:           true
					services:         false
					resources:        {cpus: 1.0, memory_mb: 1024}
					tasks: [{command: "pnpm exec oxlint --no-error-on-unmatched-pattern {changed_files} --quiet"}]
				}
				build: {
					environment_file: ".enact/env/js/enve.cue"
					services:         false
					builds:           true
					// Pin frontend:build artifact upload to GitHub-hosted runner (avoid home uplink on ibp8).
					worker:    "github"
					// Split PostHog App bundle (POSTHOG_BUILD_BUNDLES=app) with sourcemaps off; peak RAM drops from 8.3 GiB -> ~4-5 GiB.
					resources: {cpus: 4.0, memory_mb: 8192}
					outputs: {
						arch_independent: true
						paths: ["frontend/dist"]
						key: list.Concat([[
							"frontend/**",
							"common/esbuilder/**", "common/tailwind/**", "common/replay-shared/**",
							"common/replay-headless/**", "common/plugin_transpiler/**",
							"common/hogvm/typescript/**",
							"packages/quill/**", "packages/llm-normalizer/**", "packages/agent/packages/agent-contracts/**",
							"ee/frontend/**", "services/mcp/src/ui-apps/**",
							"showcase/scripts/build_hogvm.sh", "showcase/scripts/build_products.sh",
						], _productsFrontendInputs, _buildOnceKey])
						exclude: [
							"**/*.test.*",
							"**/*.spec.*",
							"**/__snapshots__/**",
							"**/*.stories.*",
							"**/test_*.py",
							"**/*_test.py",
						]
					}
					needs: ["quill:build"]
					tasks: [{command: _frontendBuild, timeout: "20m", env: {GOMEMLIMIT: "5GiB", POSTHOG_DISABLE_SOURCEMAPS: "1", POSTHOG_BUILD_BUNDLES: "app"}}]
				}
				build_extras: {
					environment_file: ".enact/env/js/enve.cue"
					services:         false
					builds:           true
					worker:           "github"
					resources:        {cpus: 4.0, memory_mb: 8192}
					outputs: {
						arch_independent: true
						paths: [".enact/state/frontend-dist-extras"]
						key: list.Concat([[
							"frontend/**",
							"common/esbuilder/**", "common/tailwind/**", "common/replay-shared/**",
							"common/replay-headless/**", "common/plugin_transpiler/**",
							"common/hogvm/typescript/**",
							"packages/quill/**", "packages/llm-normalizer/**", "packages/agent/packages/agent-contracts/**",
							"ee/frontend/**", "services/mcp/src/ui-apps/**",
							"showcase/scripts/build_hogvm.sh", "showcase/scripts/build_products.sh",
						], _productsFrontendInputs, _buildOnceKey])
						exclude: [
							"**/*.test.*",
							"**/*.spec.*",
							"**/__snapshots__/**",
							"**/*.stories.*",
							"**/test_*.py",
							"**/*_test.py",
						]
					}
					needs: ["quill:build"]
					tasks: [{command: _frontendExtrasBuild, timeout: "20m", env: {GOMEMLIMIT: "5GiB", POSTHOG_DISABLE_SOURCEMAPS: "1", POSTHOG_BUILD_BUNDLES: "extras"}}]
				}
				typecheck: {
					environment_file: ".enact/env/js/enve.cue"
					direct:           true
					pr_pass_reuse:    true
					// `run_kea_typegen.py` hits exact manifest fast-path (~0.84s / 45 MiB) on test-only PRs;
					// cold `tsgo` peaked at 9.86 GB / 10.05 GiB nonreclaim and OOM-killed in c4m10g -> 12288 MB (c4m14g).
					resources: {cpus: 4.0, memory_mb: 12288}
					needs:     ["quill:build"]
					tasks: [
						{
							name:            "Build products"
							command:         "showcase/scripts/build_quill.sh && showcase/scripts/build_hogvm.sh && showcase/scripts/build_products.sh && git diff --exit-code -- frontend/src/products.tsx frontend/src/products.json"
							expect_no_drift: ["frontend/src/products.tsx", "frontend/src/products.json"]
						},
						{
							name:    "Kea typegen"
							command: "showcase/scripts/run_kea_typegen.py"
							env: {
								NODE_OPTIONS: "--max-old-space-size=8192"
								GOMEMLIMIT:   "8GiB"
							}
						},
						{
							name:    "tsgo"
							command: "pnpm --filter=@posthog/frontend exec node ./node_modules/typescript-native/bin/tsc --noEmit false --emitDeclarationOnly --outDir ../\(_tsgoCache)/out --rootDir .. --tsBuildInfoFile ../\(_tsgoCache)/frontend.tsbuildinfo --checkers 1"
							env: GOMEMLIMIT: "7GiB"
							timeout: "20m"
						},
						{
							name:            "Schema drift"
							command:         "pnpm --filter=@posthog/frontend schema:build:json && git diff --exit-code -- frontend/src/queries/schema.json frontend/src/queries/validators.js && pnpm --filter=@posthog/frontend mobile-replay:schema:build:json && git diff --exit-code -- frontend/src/scenes/session-recordings/mobile-replay/schema/web/rr-web-schema.json frontend/src/scenes/session-recordings/mobile-replay/schema/mobile/rr-mobile-schema.json"
							env: NODE_OPTIONS: "--max-old-space-size=8192"
							expect_no_drift: ["frontend/src/queries/schema.json", "frontend/src/queries/validators.js", "frontend/src/scenes/session-recordings/mobile-replay/schema/web/rr-web-schema.json", "frontend/src/scenes/session-recordings/mobile-replay/schema/mobile/rr-mobile-schema.json"]
							filter: {
								include: [
									"**/*.{ts,tsx,js,jsx,mjs,cjs,mts,cts}", "**/tsconfig*.json", "**/package.json",
									"frontend/src/queries/schema.json", "frontend/src/scenes/session-recordings/mobile-replay/schema/**",
								]
								exclude: ["**/*.test.*", "**/*.spec.*", "**/*.stories.*", "**/__snapshots__/**"]
							}
						},
						{
							name:    "App URL manifest"
							command: "pnpm --filter=@posthog/frontend build:app-urls:check"
							filter: include: [
								"frontend/bin/build-app-url-manifest.mjs", "frontend/src/scenes/urls.ts",
								"products/*/manifest.tsx", "services/mcp/src/tools/links/app-url-manifest.json",
							]
						},
						{
							name:    "Setup tasks"
							command: "node bin/validate-setup-tasks.mjs"
							filter: include: [
								"bin/validate-setup-tasks.mjs", "frontend/src/generated/core/api.schemas.ts",
								"frontend/src/lib/components/ProductSetup/productSetupRegistry.ts",
							]
						},
					]
				}
				test: {
					environment_file: ".enact/env/js/enve.cue"
					name:             "Test"
					pr_pass_reuse:    true
					shards:           12
					max_shards:       12
					// Measured 4.5–4.6 GiB peak RSS across 3 Jest workers on full-suite shards (OOM-killed on c3m5g in PR #22); 5120 + 2048 reserve quantizes to c3m7g.
					resources:        {cpus: 3, memory_mb: 5120}
					record_resources: resources
					recorder:         "own_linux"
					recorded_by:      ["enact-node"]
					needs:            ["quill:build"]
					tasks: [
						{name: "Build products", command: "showcase/scripts/build_products.sh"},
						{name: "Warm jest", command: "CI=true pnpm --filter=@posthog/frontend exec jest \(_jestFrontendIgnore) --listTests >/dev/null"},
						// ENACT_TEST_VERBOSE: each test's line (`✓`/`✕`), which enact reads into per-test outcomes.
						{name: "Run Tests", command: "showcase/scripts/run_frontend_tests.sh @{targets_file}", timeout: "48m"},
					]
				}
			}
			target_scope: {
				fallback:         "none"
				// jest.quarantine.test.ts scans products/desktop/**; exclude desktop from frontend reach.
				incidental_reads: ["**/package.json", "products/desktop/**"]
				rules: [
					{
						match: [
							"frontend/**/*.{ts,tsx,js,jsx,mjs,cjs,mts,cts,snap}",
							"products/*/frontend/**/*.{ts,tsx,js,jsx,mjs,cjs,mts,cts,snap}",
							"products/*/*.{ts,tsx}", "products/games/**/*.{ts,tsx}",
							"docs/onboarding/**/*.{ts,tsx}",
							"common/{esbuilder,hogql_parser,hogvm,plugin_transpiler,replay-headless,replay-shared,tailwind}/**/*.{ts,tsx,js,jsx,mjs,cjs}",
							"common/storybook/*.{ts,tsx,js,jsx,mjs,cjs}",
							"common/storybook/.storybook/{app-context.ts,main.ts,preview.tsx,test-runner.ts}",
							"common/storybook/.storybook/{decorators,public}/**/*.{ts,tsx,js,jsx,mjs,cjs}",
							"common/storybook/.storybook/plugins/vite-{frontend-resolve,module-graph,sql-raw}-plugin.ts",
							"packages/llm-normalizer/src/**/*.ts",
						]
						engine:      "typescript"
						granularity: "file"
					},
					{
						match:  ["packages/llm-normalizer/src/**/*.yaml", "products/ai_observability/shared/**", "common/hogvm/typescript/**"]
						engine: "reach"
					},
					{
						match:  ["frontend/**/*.{css,less,scss,svg,png}", "products/*/frontend/**/*.{css,less,scss,svg,png}", "frontend/snapshots.yml", "products/desktop/**", "frontend/src/test/jest.quarantine.test.ts", "frontend/src/test/jest.quarantine.runtime.fixture.ts"]
						action: "ignore"
					},
				]
				tests:   ["frontend/**/*.test.{ts,tsx,js,jsx}", "products/*/frontend/**/*.test.{ts,tsx,js,jsx}"]
				// Run in dedicated `jest_quarantine` component so its nested `jest --no-cache` HasteMap crawl
				// (319k eBPF events, 27s, reuse_eligible=false) does not fire on every frontend test PR.
				exclude: ["frontend/src/test/jest.quarantine.test.ts"]
				not_run: [
					{
						tests:  ["products/ai_observability/frontend/evaluations/evaluationBackfillsLogic.test.ts::evaluationBackfillsLogic anchors a relative preset on the project timezone"]
						reason: "upstream test subtracts 7 days from startOf('day') across the US fall-back DST transition without re-anchoring the pre-transition offset"
					},
				]
			}
		}
		"quill": {
			name:             "quill"
			title:            "PostHog Quill UI & Design System"
			description:      "Reusable UI primitives, buttons, badges, and chart components"
			kind:             "library"
			domain:           "web"
			technology:       "typescript"
			environment_file: ".enact/env/js/enve.cue"
			root:             "packages/quill"
			depends_on:  ["js-root", "build_once"]
			tags:        ["design-system", "frontend", "tokens"]
			watch_paths: ["packages/quill/**", "showcase/scripts/build_quill.sh"]
			jobs: build: {
				services:  false
				builds:    true
				// Measured 3,571 MiB / 1.9c peak in 574-sol (vs 1,024 MiB / 1.0c default).
				resources: {cpus: 2.0, memory_mb: 4096}
				outputs: {
					arch_independent: true
					paths: [
						"packages/quill/packages/quill/dist", "packages/quill/packages/tokens/dist",
						"packages/quill/packages/primitives/dist", "packages/quill/packages/components/dist",
						"packages/quill/packages/charts/dist", "packages/quill/packages/blocks/dist",
						"packages/quill/packages/quill/dist/.enact-build-key",
					]
					key:   list.Concat([["packages/quill/**"], _buildOnceKey])
				}
				tasks: [{command: "rm -f packages/quill/dist/.enact-build-key && ../../showcase/scripts/build_quill.sh"}]
			}
			lint: {
				dir:     "."
				command: "pnpm exec oxlint --no-error-on-unmatched-pattern {changed_files} --quiet"
			}
		}
		"agent": {
			name:             "agent"
			title:            "PostHog Agent Runtime & SDKs"
			description:      "PostHog agent runtime and the packages it bundles"
			kind:             "library"
			domain:           "ai"
			technology:       "typescript"
			environment_file: ".enact/env/js/enve.cue"
			root:             "packages/agent"
			depends_on:       ["root", "build_once", "vitest_marker"]
			jobs: {
				build: {
					// Standalone nested pnpm workspace (`packages/agent/pnpm-workspace.yaml`);
					// `technology: "shell"` skips the 1.357 GB root `node_l1_cache` and root `pnpm install`.
					technology:    "shell"
					services:      false
					builds:        true
					pr_pass_reuse: true
					resources:     {cpus: 2.0, memory_mb: 2560}
					tasks: [{
						lock:    "agent-node-modules"
						command: "../../showcase/scripts/agent_build.sh --full"
						filter: {
							include: ["packages/agent/**"]
							// Only @posthog/agent's tsconfig.build.json excludes *.test.ts/*.spec.ts;
							// @posthog/git, @posthog/harness, etc. compile tests under src/** via tsc (061-codex).
							exclude: ["packages/agent/packages/agent/**/*.test.ts", "packages/agent/packages/agent/**/*.spec.ts"]
						}
					}]
				}
				test: {
					name:             "Test"
					technology:       "shell"
					services:         false
					pr_pass_reuse:    true
					shards:           1
					// Measured 2.46c avg (CPU-pegged on 2c) and 1.25 GiB peak on PR #235; 3c / 2048M speeds up agent:test cleanly.
					resources:        {cpus: 3.0, memory_mb: 2048}
					record_resources: {cpus: 3.0, memory_mb: 2048}
					recorder:         "own_linux"
					recorded_by:      ["enact-node"]
					tasks: [
						{
							name: "Build"
							dir:  "."
							lock: "agent-node-modules"
							once: {
								key:     "agent-node-modules"
								inputs:  ["packages/agent/package.json", "packages/agent/pnpm-lock.yaml", "packages/agent/pnpm-workspace.yaml", "packages/agent/packages/*/package.json"]
								outputs: ["packages/agent/node_modules"]
							}
							command: "showcase/scripts/agent_build.sh --deps"
						},
						{
							name:      "Run Tests"
							command:   "../../showcase/scripts/agent_vitest.sh {relative_targets}"
							unset_env: ["GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"]
						},
					]
				}
			}
			watch_paths:  ["showcase/scripts/agent_build.sh", "showcase/scripts/agent_vitest.sh"]
			target_scope: tests: ["packages/agent/packages/*/src/**/*.test.ts"]
		}
		// Passive cone-ownership boundary for `rust/`: claims `rust/` in sparse-cone audits so
		// non-Rust components (`products`, `dagster`, etc.) do not audit `rust/*/Cargo.toml`
		// (`POLYGLOT_CONE_INTEGRITY_VIOLATION`), while having no jobs and no dependents so
		// `rust/deltalite/python/**/*.py` edits select ONLY `deltalite` (0 `rust_services:*` jobs).
		"rust_workspace": {
			name:       "rust_workspace"
			title:      "Rust workspace root (cone ownership boundary)"
			root:       "rust"
			depends_on: ["root"]
			workspace_scope: include: [
				"nodejs/src/logs",
				"nodejs/src/common/redis/redis-v2.ts",
				"nodejs/src/ingestion/pipelines/sessionreplay/ml-mirror/keys/encryption-vector.json",
				"nodejs/src/ingestion/pipelines/sessionreplay/ai-research/v4-keys/encryption-vector-v4.json",
			]
		}
		"rust_services": {
			name:            "rust_services"
			title:           "PostHog Rust Microservices (Capture & Feature Flags)"
			kind:            "service"
			domain:          "ingestion"
			technology:      ["rust", "python"]
			// Use `root: "."` with `_rustNonDeltalitePy` in `watch_paths` (and `dir: "rust"` on tasks)
			// so Python-only edits under `rust/deltalite/python/**/*.py` do not trigger `rust_services:*`.
			root:            "."
			cargo: workspace: "rust"
			depends_on:      ["test_env", "proto", "geoip", "test_db"]
			// affected-services' integration tests parse the image list (load_test_fixtures).
			workspace_scope: {include_dependencies: false, include: list.Concat([_python_monolith_include, ["rust", "proto", ".github/rust-images.yml", ".github/workflows/ci.yml", ".github/workflows/enact-promote.yml", "frontend/src/lib/components/SignupReferralSource.tsx", "frontend/src/lib/constants.tsx", "nodejs", "package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "patches", "showcase/scripts"]])}
			watch_paths: list.Concat([_rustNonDeltalitePy, [
				".enact/env/rust/**",
				".enact/env/rust-test/**",
				"posthog/api/feature_flag.py",
				"posthog/models/feature_flag/flags_cache.py", "posthog/models/feature_flag/feature_flag.py",
				"showcase/scripts/build_rust_test_archives.sh", "showcase/scripts/merge_rust_footprints.py",
				"showcase/scripts/run_rust_tests.sh", ".enact/recorders/rust_footprint.py", "showcase/scripts/rust_footprint.py",
				"showcase/scripts/rust_ci_env.sh", "showcase/scripts/rust_nextest.toml",
				"showcase/scripts/{run_rust_release_build.sh,rust_affected_crates.sh}", "clippy.toml",
				"products/mcp_analytics/shared/ai_labs.json",
				"nodejs/src/ingestion/pipelines/sessionreplay/ai-research/v4-keys/encryption-vector-v4.json",
			], _djangoMigrations])
			jobs: {
				fmt: {
					environment_file: ".enact/env/rust/enve.cue"
					technology:       "rust"
					direct:           true
					services:         false
					resources:        {cpus: 1.0, memory_mb: 1024}
					tasks: [{dir: "rust", command: "cargo fmt --check"}]
				}
				test_build: {
					name:               "Test Build"
					environment_file:   ".enact/env/rust/enve.cue"
					technology:         "rust"
					cargo_target_cache: false
					builds:             true
					services:         false
					worker:           "github"
					arch:             "x86_64"
					arch_reason:      "Compiles native Linux-x86_64 cargo-nextest test archives on GitHub-hosted ubuntu-26.04 with R2 sccache for x86_64 rust_services test consumers (avoids 40 Mbit/s home-uplink archive upload bottleneck)"
					resources:        {cpus: 4, memory_mb: 11264}
					outputs: {
						// Arch-bound (arch_independent defaults to false): compiles native Rust
						// test binaries into per-package cargo-nextest archives keyed by
						// `${{ runner.os }}-${{ runner.arch }}` (Linux-X64 on standard/ibp8).
						// Both `rust_services:test` and `rust_services:test_ignored` are pinned
						// to `arch: "x86_64"` (without a worker pin) so an x86_64 archive is
						// never handed to aarch64 while shards burst onto hosted ubuntu-26.04.
						// Narrow PRs affecting <=40 targets (<=35%) build only the affected
						// crates under a disjoint `-subset-<16hex>` key; recording runs,
						// Cargo.lock/root changes, and broad PRs fail closed to full workspace.
						consumer_scope: {
							env:         "RUST_TEST_TARGETS"
							consumers:   ["rust_services:test", "rust_services:test_ignored"]
							max_targets: 40
							max_percent: 35
						}
						paths: [".enact/state/rust-test-archives"]
						key: [
							"enve.cue",
							"enve.lock",
							".enact/env/rust/enve.cue",
							".enact/env/rust/enve.lock",
							"rust/**",
							"proto/**",
							"packages/personhog-proto/**",
							"nodejs/src/session-recording/**",
							"nodejs/src/ingestion/pipelines/sessionreplay/ai-research/v4-keys/encryption-vector-v4.json",
							"showcase/scripts/build_rust_test_archives.sh",
							"showcase/scripts/merge_rust_footprints.py",
							"showcase/scripts/run_rust_tests.sh",
							"showcase/scripts/rust_ci_env.sh",
							"showcase/scripts/rust_nextest.toml",
						]
						exclude: ["rust/deltalite/python/**/*.py"]
					}
					tasks: [{
						dir:     "."
						name:    "Build Rust test archives"
						command: "showcase/scripts/build_rust_test_archives.sh"
						timeout: "45m"
					}]
				}
				lint: {
					environment_file:   ".enact/env/rust/enve.cue"
					technology:         "rust"
					cargo_target_cache: false
					direct:             true
					services:           false
					pr_pass_reuse:      true
					worker:           "github"
					resources:        {cpus: 2.0, memory_mb: 4096}
					target_scope: {
						select_in_job: true
						tests:         _rustCrates
						rules:         list.Concat([[{match: ["clippy.toml"], action: "full_component"}], _rustCrateRules])
					}
					tasks: [{
						dir:     "rust"
						command: "set -- {targets}; p=--workspace; case \" $* \" in *Cargo.toml*|'  ') ;; *) p=$(printf -- '-p %s ' \"$@\") ;; esac; bash -c 'cd .. && source showcase/scripts/rust_ci_env.sh && trap \"rust_sccache_stats\" EXIT && cd rust && env \"${unset_args[@]}\" OPENSSL_NO_VENDOR=1 cargo clippy --all-targets --all-features $1 -- -D warnings && env \"${unset_args[@]}\" OPENSSL_NO_VENDOR=1 cargo shear' _ \"$p\""
						timeout: "45m"
					}]
				}
				test: {
					// Slim Rust integration-test env (same Rust/OpenSSL compiler closure as rust/enve.cue + Rust test services; drops Node/Playwright/Go/Temporal/Azurite/DynamoDB/VictoriaMetrics/Maildev).
					// technology: "rust" skips Python venv seed restore & uv sync (~2 min/shard); non-ignored Rust tests use stdlib python3 only.
					environment_file:   ".enact/env/rust-test/enve.cue"
					technology:         "rust"
					cargo_target_cache: false
					needs:              ["test_db:template", "rust_services:test_build"]
					pr_pass_reuse:    true
					worker:           "github"
					arch:             "x86_64"
					arch_reason:      "Consumes native Linux-x86_64 cargo-nextest test archives produced by rust_services:test_build on GitHub-hosted ubuntu-26.04 in parallel without self-hosted ibp8 queueing"
					shards:           4
					max_shards:       4
					recorder:         "own_linux"
					// Prebuilt nextest archives from `test_build` eliminate Cargo/ld RAM; 6144M + ~3584M services fits x86_64 hosted/self-hosted runners.
					resources:        {cpus: 4, memory_mb: 6144}
					record_resources: resources
					tasks: [{dir: "rust", command: "../showcase/scripts/run_rust_tests.sh {targets}", timeout: "110m"}]
					target_scope: {
						fallback: "none"
						rules:    _rustTestScopeRules
						tests:    [for dir in ["rust/*", "rust/{common,deltalite,hogql}/*"] for f in ["src/lib.rs", "src/main.rs", "src/bin/*.rs", "tests/*.rs"] {"\(dir)/\(f)"}]
						exclude:  _rustIgnoredBinaries
						not_run: [
							{
								tests:  ["rust/common/k8s-awareness/tests/k3s_integration.rs", "rust/kafka-assigner/tests/k3s_integration.rs", "rust/personhog-coordination/tests/k3s_integration.rs"]
								reason: "needs a container runtime (k3s in Docker via testcontainers); services here run rootless under enve, without one"
							},
							{
								tests:  ["rust/feature-flags/src/bin/flags_cache_builder.rs", "rust/feature-flags/src/bin/warm-flags-cache.rs"]
								reason: "built only with its required feature, which ci-rust.yml's test job doesn't enable: cargo builds no test binary of it"
							},
							{
								tests: [
									"rust/affected-services/src/main.rs",
									"rust/batch-import-worker/src/main.rs",
									"rust/capture-apm-metrics/src/main.rs",
									"rust/capture-logs/src/main.rs",
									"rust/capture/src/main.rs",
									"rust/cohort-event-shuffler/src/main.rs",
									"rust/cohort-seeder/src/main.rs",
									"rust/cohort-stream-processor/src/main.rs",
									"rust/common/alloc/src/lib.rs",
									"rust/common/continuous_profiling/src/lib.rs",
									"rust/common/hogvm/src/bin/debug_rule.rs",
									"rust/common/hogvm/src/bin/run.rs",
									"rust/common/hogvm/src/bin/stl_dump.rs",
									"rust/common/lifecycle/src/lib.rs",
									"rust/common/liveness/src/lib.rs",
									"rust/common/profiler/src/lib.rs",
									"rust/common/serve_metrics/src/lib.rs",
									"rust/common/symbol_data/src/lib.rs",
									"rust/cymbal-proto/src/lib.rs",
									"rust/cymbal/src/bin/hermes.rs",
									"rust/cymbal/src/main.rs",
									"rust/cymbal/tests/utils.rs",
									"rust/deltalite/python/src/lib.rs",
									"rust/embedding-worker/src/main.rs",
									"rust/feature-flags/src/main.rs",
									"rust/flags-consumer/src/main.rs",
									"rust/hypercache-server/src/main.rs",
									"rust/ingestion-consumer/src/main.rs",
									"rust/ingestion-control-plane/src/main.rs",
									"rust/ingestion-worker-proto/src/lib.rs",
									"rust/kafka-assigner-proto/src/lib.rs",
									"rust/kafka-assigner/src/main.rs",
									"rust/kafka-deduplicator/src/main.rs",
									"rust/logs-ingestion/src/bin/logs-ingestion-bench.rs",
									"rust/logs-ingestion/src/bin/logs-ingestion.rs",
									"rust/personhog-changelog-relay/src/main.rs",
									"rust/personhog-identity/src/bin/publisher.rs",
									"rust/personhog-identity/src/main.rs",
									"rust/personhog-leader/src/main.rs",
									"rust/personhog-parity-monitor/src/main.rs",
									"rust/personhog-proto/src/lib.rs",
									"rust/personhog-replica/src/main.rs",
									"rust/personhog-stateright/src/lib.rs",
									"rust/personhog-stateright/src/main.rs",
									"rust/personhog-writer/src/main.rs",
									"rust/prometheus-rw-proto/src/lib.rs",
									"rust/property-defs-rs/src/main.rs",
									"rust/property-vals-rs/src/main.rs",
									"rust/usage-ingestion-proto/src/lib.rs",
									"rust/usage-ingestion/src/main.rs",
								]
								reason: "compiles with 0 #[test] functions under cargo-nextest; excluded so receipt binding and pr_pass_reuse exact-cover succeed"
							},
						]
					}
				}
				test_ignored: {
					// Slim Rust integration-test env (same Rust/OpenSSL compiler closure as rust/enve.cue + Rust test services; drops Node/Playwright/Go/Temporal/Azurite/DynamoDB/VictoriaMetrics/Maildev).
					environment_file:   ".enact/env/rust-test/enve.cue"
					cargo_target_cache: false
					needs:              ["test_db:template", "rust_services:test_build"]
					pr_pass_reuse:      true
					worker:           "github"
					arch:             "x86_64"
					arch_reason:      "Consumes native Linux-x86_64 cargo-nextest test archives produced by rust_services:test_build on GitHub-hosted ubuntu-26.04 without self-hosted ibp8 queueing"
					recorder:         "own_linux"
					// Measured 1.27c avg and 0.58 GiB task + 1.58 GiB svc peak on PR #235; right-sized to 2c / 3072M.
					resources:        {cpus: 2, memory_mb: 3072}
					record_resources: resources
					tasks: [{dir: "rust", command: "../showcase/scripts/run_rust_tests.sh --ignored {targets}", timeout: "75m"}]
					target_scope: {
						fallback: "none"
						rules:    _rustTestScopeRules
						tests:    list.Concat([["rust/cymbal/src/modes/processing/stages/rate_limiting/limiter.rs"], _rustIgnoredBinaries])
					}
				}
				build: {
					environment_file:   ".enact/env/rust/enve.cue"
					technology:         "rust"
					cargo_target_cache: false
					pr_pass_reuse:      true
					worker:             "github"
					arch:             "x86_64"
					arch_reason:      "Compiles Rust release binaries on GitHub-hosted ubuntu-26.04 with R2 sccache (avoids self-hosted 40 Mbit/s uplink and ibp8 contention)"
					shards:           1
					services:         false
					resources:        {cpus: 4, memory_mb: 8192}
					tasks: [{dir: "rust", command: "../showcase/scripts/run_rust_release_build.sh {targets}", timeout: "110m"}]
					target_scope: {
						select_in_job: true
						tests:         _rustCrates
						rules:         list.Concat([[{match: ["clippy.toml"], action: "ignore"}], _rustCrateRules])
					}
				}
			}
			uses: list.Concat([_ingestionServices, [
				{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
				{protocol: schema.#Protocol.Http, target: pipeline.services["seaweedfs-open"]},
				{protocol: schema.#Protocol.Grpc, target: pipeline.services.etcd},
				{protocol: schema.#Protocol.Redis, target: pipeline.services["valkey-cluster"]},
			]])
		}
		"hogvm": {
			name:             "hogvm"
			title:            "PostHog Hog VM & Bytecode Compiler"
			kind:             "library"
			domain:           "analytics"
			technology:       ["typescript", "python"]
			environment_file: ".enact/env/py/enve.cue"
			root:             "common/hogvm"
			depends_on:       ["py-root", "js-root", "build_once"]
			workspace_scope:  include: ["common/hogvm", "posthog", "bin"]
			watch_paths:      ["common/hogvm/**", "posthog/hogql/**", "bin/hog", "bin/hoge", "showcase/scripts/build_hogvm.sh"]
			recorder:         "trace"
			target_scope:     tests: ["common/hogvm/python/**/test_*.py"]
			jobs: {
				test: {
					technology:       "python"
					pr_pass_reuse:    true
					resources:        {cpus: 2.0, memory_mb: 1024}
					record_resources: {cpus: 2.0, memory_mb: 1024}
					tasks: [{command: "uv run --no-sync pytest {relative_targets}"}]
				}
				test_typescript: {
				name:             "Test (TypeScript)"
				technology:       "typescript"
				// hogvm is polyglot (typescript+python): RoleLockValidator::job checks component install_technology
				// (python+node), so keep test_typescript on py (has node+pnpm+python+uv) until RoleLockValidator uses job tech.
				environment_file: ".enact/env/py/enve.cue"
				pr_pass_reuse:    true
				recorder:         "trace"
				record_resources: _recordJs
				recorded_by:      ["enact-node"]
				tasks: [
					{name: "Warm jest", command: "pnpm --dir typescript test --listTests --modulePathIgnorePatterns='<rootDir>/[.]turbo(/|$)' >/dev/null"},
					{name: "Run Tests", command: "pnpm --dir typescript test ${ENACT_TEST_VERBOSE:+--verbose} {relative_targets} --modulePathIgnorePatterns='<rootDir>/[.]turbo(/|$)'"},
				]
				target_scope: {
					tests: ["common/hogvm/typescript/src/**/*.test.ts"]
				}
				}
			}
		}
		"livestream": _goModule & {
			name:             "livestream"
			title:            "PostHog Livestream & Realtime Event Gateway"
			kind:             "service"
			domain:           "ingestion"
			root:             "livestream"
			workspace_scope:  include: ["livestream", "products/web_analytics"]
			record_resources: {cpus: 2.0, memory_mb: 1024}
			jobs: {
				lint: {
					resources: {cpus: 4.0, memory_mb: 1024}
					tasks: [{command: _golangciLint}]
				}
				test: {
					resources: {cpus: 2.0, memory_mb: 1024}
					tasks: [{command: "../showcase/scripts/run_go_tests.sh --all . {targets}"}]
				}
			}
			target_scope: not_run: [{
				tests:  ["livestream/*/**/*_test.go"]
				reason: "ci-livestream.yml runs the root package's tests only (`go test -v`): events' TestSessionStats_CleanupEmptyCounters fails on every run (TTL eviction timing)"
			}]
		}
		"proto": {
			name:             "proto"
			title:            "PostHog Protocol Buffers & Schema Definitions"
			kind:             "library"
			domain:           "ingestion"
			technology:       ["protobuf", "typescript"]
			// Deliberate root: needs buf + uv + pnpm for proto lint, breaking check, and codegen drift.
			environment_file: "enve.cue"
			root:             "proto"
			depends_on:      ["root"]
			workspace_scope: include: ["bin", "nodejs", "packages/personhog-proto", "pyproject.toml", "uv.lock", "package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "patches", "showcase/scripts"]
			watch_paths:     ["proto/**", "packages/personhog-proto/**", "bin/generate_personhog_proto.sh"]
			jobs: lint: {
				name:      "Lint"
				direct:    true
				services:  false
				resources: {cpus: 2.0, memory_mb: 3072}
				tasks: [{
					name:            "Run Linter"
					timeout:         "20m"
					command:         "buf lint proto/ && buf breaking proto/ --against '../.git#ref=HEAD,subdir=proto' && ../showcase/scripts/exclusive.sh proto-venv env UV_PROJECT_ENVIRONMENT=.enact/state/proto-venv uv sync --frozen --no-install-project --only-group proto-codegen && PATH=\"$(realpath ../.enact/state/proto-venv)/bin:$PATH\" bash ../bin/generate_personhog_proto.sh && git add -N ../packages/personhog-proto/ && git diff --exit-code -- ../packages/personhog-proto/ && if [ ! -x ../nodejs/node_modules/.bin/protoc-gen-es ]; then ../showcase/scripts/exclusive.sh pnpm-install pnpm --dir .. install --frozen-lockfile --filter=@posthog/nodejs...; fi && pnpm --dir ../nodejs run generate:personhog-proto && pnpm --dir ../nodejs run generate:ingestion-worker-proto && git add -N ../nodejs/src/common/generated/personhog/ ../nodejs/src/common/generated/ingestion-worker/ && git diff --exit-code -- ../nodejs/src/common/generated/personhog/ ../nodejs/src/common/generated/ingestion-worker/"
					expect_no_drift: ["packages/personhog-proto/**", "nodejs/src/common/generated/personhog/**", "nodejs/src/common/generated/ingestion-worker/**"]
				}]
			}
		}
		"workflows": {
			name:             "workflows"
			title:            "GitHub Actions Workflows & Actionlint"
			technology:       "yaml"
			// Deliberate root: actionlint and shellcheck binaries are locked in root enve.cue.
			environment_file: "enve.cue"
			root:             "."
			depends_on: ["root"]
			watch_paths: [
				".github/*", ".github/{actions,workflows,pr-deploy}/**",
				".github/scripts/flatten-parallel-steps-for-actionlint.awk",
				".depot/**", "depot.json", "tools/workflow-plan/**", "showcase/scripts/actionlint.sh",
			]
			workspace_scope: include: [".depot", "tools/workflow-plan"]
			lint:            "./showcase/scripts/actionlint.sh"
		}
		"mcp": {
			name:             "mcp"
			title:            "PostHog MCP AI Server & Toolchain"
			kind:             "service"
			domain:           "ai"
			uses:             [{protocol: schema.#Protocol.Http, target: "base", title: "Executes MCP tool calls against PostHog API"}]
			technology:       "typescript"
			environment_file: ".enact/env/js/enve.cue"
			root:             "services/mcp"
			depends_on: ["js-root", "quill", "vitest_marker"]
			workspace_scope: include: [
				".config", "cli/lib", "common/mosaic", "services/mcp", "packages/llm-normalizer",
				"products", "frontend/src/mocks", "frontend/src/taxonomy", "frontend/bin",
				"frontend/src/lib/agentScopes.generated.ts", "frontend/src/scenes/settings/types.ts",
			]
			watch_paths: [
				"services/mcp/**", "services/mcp/README.md", "products/*/mcp/**", "packages/llm-normalizer/**",
				"packages/quill/**", "common/mosaic/**", ".config/.markdownlint-cli2.jsonc",
				"products/ai_observability/backend/prompts/parser_recipe_examples.yaml",
				"products/*/skills/**",
				"products/{actions,ai_observability,cohorts,error_tracking,experiments,feature_flags,product_analytics,replay,replay_vision,surveys,tasks,tracing,visual_review,workflows}/apps/**",
				"products/notebooks/*.{ts,tsx,json}", "products/notebooks/frontend/**",
				"products/product_analytics/frontend/insights/**",
				"products/*/frontend/generated/**", "frontend/src/mocks/fixtures/**",
				"frontend/src/queries/schema.json",
				"showcase/scripts/check_mcp_ui_apps.sh", "showcase/scripts/build_mcp_ui_apps.sh",
			]
			// Explicit jobs.fmt / jobs.lint below replace shorthand defaults so declared resources
			// match measured peak (600 MB / 4.9c for fmt; 566 MB / 2.2c for lint) without >2x warnings.
			_mcpScopeRules: [
				{
					match: [
						"services/mcp/**/*.{ts,tsx,js,jsx,mjs,cjs,mts,cts}",
						"products/*/mcp/**/*.{ts,tsx,js,jsx,mjs,cjs}",
						"packages/llm-normalizer/src/**/*.ts",
						"packages/quill/**/*.{ts,tsx,js,jsx,mjs,cjs}",
						"common/mosaic/**/*.{ts,tsx,js,jsx,mjs,cjs}",
						"products/notebooks/*.{ts,tsx}", "products/notebooks/frontend/**/*.{ts,tsx,js,jsx}",
						"products/product_analytics/frontend/insights/**/*.{ts,tsx,js,jsx}",
						"products/*/frontend/generated/**/*.{ts,tsx,js,jsx}",
						"frontend/src/mocks/fixtures/**/*.{ts,tsx,js,jsx}",
					]
					engine:      "typescript"
					granularity: "file"
				},
				{
					match: [
						"services/mcp/**/*.{json,yaml,yml,md,mdx,css,scss,html}",
						"products/*/mcp/**/*.{json,yaml,yml,md,mdx}",
						"packages/llm-normalizer/**/*.{json,yaml,yml}",
						"packages/quill/**/*.{json,css,scss}",
						"common/mosaic/**/*.{json,css,scss}",
						"products/ai_observability/backend/prompts/parser_recipe_examples.yaml",
						"products/*/skills/**",
						"products/notebooks/*.json", "products/notebooks/frontend/**/*.json",
						"frontend/src/mocks/fixtures/**/*.json",
						"frontend/src/queries/schema.json",
						"showcase/scripts/build_mcp_ui_apps.sh",
					]
					engine: "reach"
				},
				{
					match:  [".config/.markdownlint-cli2.jsonc", "showcase/scripts/check_mcp_ui_apps.sh", "**/*.stories.{ts,tsx,js,jsx}"]
					action: "ignore"
				},
			]
			target_scope: {
				fallback: "none"
				rules:    _mcpScopeRules
				tests:    ["services/mcp/tests/**/*.test.ts"]
				exclude:  ["services/mcp/tests/**/*.integration.test.ts", "services/mcp/tests/hono/**"]
				not_run: [{
					tests:  ["services/mcp/tests/live/**"]
					reason: "test:live checks the live context-mill manifest over the network (ci-mcp-live-canary.yml, scheduled)"
				}, {
					tests:  ["services/mcp/tests/tools/featureFlags.integration.test.ts"]
					reason: "O1 pin: /test_evaluation/ returns 503 without live feature-flags Rust service in mcp_integration harness; revisit on next pin bump (usecases/posthog/LEARNINGS.md)"
				}]
			}
			jobs: {
				fmt: {
					name:      "Format"
					direct:    true
					services:  false
					resources: {cpus: 3.0, memory_mb: 1024}
					tasks: [{command: "pnpm exec oxfmt --check \"./**/*.{md,mdx}\" \"./**/*.{yaml,yml}\""}]
				}
				lint: {
					name:      "Lint"
					direct:    true
					services:  false
					resources: {cpus: 2.0, memory_mb: 1024}
					tasks: [{command: "pnpm exec oxlint --quiet . && pnpm exec markdownlint-cli2 --config ../../.config/.markdownlint-cli2.jsonc \"./**/*.{md,mdx}\""}]
				}
				test: {
					recorder:         "own_linux"
					needs:            _mcpUiAppsNeeds
					name:             "Test"
					pr_pass_reuse:    true
					shards:           1
					// Measured 5.42c avg (CPU-pegged on 2c) and 6.57 GiB peak on PR #235; 4c / 7168M (c4m8g) stays l7-eligible.
					resources:        {cpus: 4.0, memory_mb: 7168}
					record_resources: {cpus: 4.0, memory_mb: 7168}
					tasks: [
						{name: "Build", command: _mcpPrebuild},
						{name: "Run Tests", command: "../../.enact/vitest/vitest.sh run --testTimeout=30000 {relative_targets}"},
					]
				}
				test_hono: _mcpVitestJob & {
					name:             "Test (Hono)"
					pr_pass_reuse:    true
					// Measured 2.17c avg and 4.84 GiB peak on PR #235; 3c / 5120M (c3m6g) gives headroom.
					resources:        {cpus: 3.0, memory_mb: 5120}
					record_resources: {cpus: 3.0, memory_mb: 5120}
					tasks: [
						{name: "Build", command: _mcpPrebuild},
						{name: "Run Tests", command: "../../.enact/vitest/vitest.sh run --config vitest.hono.config.mts {relative_targets}"},
					]
					target_scope: {
						fallback: "none"
						rules:    _mcpScopeRules
						tests:    ["services/mcp/tests/hono/**/*.test.ts"]
					}
				}
				typecheck: {
					environment_file: ".enact/env/js/enve.cue"
					pr_pass_reuse:    true
					resources: {cpus: 2.0, memory_mb: 3072}
					needs:     _mcpUiAppsNeeds
					tasks: [{command: "pnpm exec tsx scripts/copy-instructions.ts && pnpm typecheck"}]
				}
				ui_apps: {
					services:  false
					needs:     ["quill:build"]
					// Measured 3,351 MB peak on PR #140 (48388723635); 5120 MB (+1024 reserve -> 6G slot) unlocks l7.
					resources: {cpus: 2.0, memory_mb: 5120}
					outputs: {
						arch_independent: true
						paths: ["services/mcp/public/ui-apps"]
						key: list.Concat([[
							"services/mcp/**", "packages/quill/**",
							"common/mosaic/**", "showcase/scripts/build_mcp_ui_apps.sh",
						], _productsFrontendInputs, _buildOnceKey])
						exclude: [
							"services/mcp/tests/**",
							"**/*.test.*",
							"**/*.spec.*",
							"**/__snapshots__/**",
							"**/*.md",
							"**/*.mdx",
						]
					}
					tasks: [{command: "../../showcase/scripts/build_mcp_ui_apps.sh"}]
				}
				schema_check: {
					services:  false
					// Measured 477 MB peak / 2.3c sustained on PR #146 (48407140892); declare 3.0c to avoid >2x warning.
					resources: {cpus: 3.0, memory_mb: 1024}
					tasks: [
						{name: "Check MCP schema is up to date", command: "pnpm exec tsx scripts/generate-tool-schema.ts && pnpm exec oxfmt schema/tool-inputs.json && git diff --exit-code schema/tool-inputs.json", expect_no_drift: ["services/mcp/schema/tool-inputs.json"]},
						{name: "Check generated UI apps are up to date", command: "pnpm run generate:ui-apps && git diff --exit-code -- src/ui-apps/apps/generated/ src/resources/ui-apps.generated.ts", expect_no_drift: ["services/mcp/src/ui-apps/apps/generated/**", "services/mcp/src/resources/ui-apps.generated.ts"]},
						{name: "Lint tool names", command: "pnpm lint-tool-names"},
						{name: "Build API CLI release bundle", command: "trap 'rm -f ../../cli/lib/posthog-api-cli.mjs; rmdir ../../cli/lib ../../cli 2>/dev/null || true' EXIT && pnpm run build:cli:release && test -s ../../cli/lib/posthog-api-cli.mjs"},
					]
				}
				build: {
					services:      false
					pr_pass_reuse: true
					needs:         _mcpUiAppsNeeds
					resources:     {cpus: 1.0, memory_mb: 2048}
					tasks: [{command: "../../showcase/scripts/check_mcp_ui_apps.sh", filter: include: _mcpUiAppsFiles}]
				}
			}
		}
		"live_harness": _harness & {
			name:            "live_harness"
			title:           "Live PostHog stack"
			technology:      ["python", "typescript"]
			depends_on:      ["test_env", "geoip"]
			workspace_scope: include: [
				"products/db_routing.yaml",
				"infra/clickhouse/config.xml",
				"posthog/product_db_config.py",
				"posthog/product_db_router.py",
				"posthog/logging",
				"posthog/settings/base_variables.py",
			]
			watch_paths: [
				"showcase/scripts/live_stage_rust.sh",
				"showcase/scripts/live_posthog.sh", "showcase/scripts/live_posthog.py", "showcase/scripts/live_footprint.py",
				"showcase/scripts/live_migrate_cache.py",
				".enact/recorders/live/live_footprint.py", "showcase/scripts/node_reads.mjs",
				"showcase/scripts/rust_ci_env.sh", "bin/celery-queues.env",
			]
		}
		"e2e_harness": _harness & {
			name:        "e2e_harness"
			title:       "Playwright E2E runner"
			technology:  ["python", "typescript"]
			depends_on:  ["live_harness", "build_once"]
			watch_paths: [
				".enact/env/e2e/**", ".enact/e2e-frontend-shims/**",
				"showcase/scripts/run_e2e_tests.sh", "showcase/scripts/build_e2e.sh",
				"showcase/scripts/setup_e2e_runner.sh", "showcase/playwright.enact.config.ts",
			]
		}
		"e2e_build": {
			name:             "e2e_build"
			title:            "PostHog E2E Native & Rust Service Binaries"
			technology:       ["typescript", "rust"]
			// Slim Node.js + Rust env (drops Playwright/Chromium/GTK4/Mesa/FFmpeg/Go/Temporal/Azurite/etcd/pgbouncer from root enve.cue).
			environment_file: ".enact/env/nodejs-rust/enve.cue"
			root:             "."
			cargo: workspace: "rust"
			depends_on:       ["js-root", "proto", "plugin_transpiler", "build_once"]
			workspace_scope: include: [
				"nodejs", "rust", "proto", "bin/turbo",
				"common/hogvm", "common/plugin_transpiler", "common/replay-headless", "common/replay-shared",
				"frontend/jest.quarantine.ts", ".github/scripts/jest-retries.cjs",
				"products/mobile/src/features/replay/web/phonePlayer.generated.replay",
				"package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "turbo.json", "tsconfig.json", "patches", "showcase/scripts",
			]
			watch_paths: list.Concat([
				_liveCaptureRust, _liveIngestionNode,
				[
					".enact/env/nodejs-rust/**",
					"proto/**", "common/plugin_transpiler/**",
					"showcase/scripts/build_e2e.sh", "showcase/scripts/build_hogvm.sh", "showcase/scripts/native_addon_cache.py",
					"showcase/scripts/live_stage_rust.sh", "showcase/scripts/rust_ci_env.sh",
					".enact/recorders/rust_footprint.py",
				],
			])
			jobs: build: {
				services:   false
				builds:     true
				technology: ["typescript", "rust"]
				// Measured memory.events.max=28,721 on l7-c4m5g (PR #170); 5120 + 1024 reserve -> c4m6g.
				resources:  {cpus: 4, memory_mb: 5120}
				needs:      ["plugin_transpiler:build"]
				outputs: {
					paths: [
						"nodejs/dist", "nodejs/dist/.enact-build-key",
						"common/replay-headless/dist",
						"rust/replay-anonymizer-node/dist", "rust/replay-anonymizer-node/index.node",
						"rust/common/hogvm/node/index.node",
						".enact/state/live-bin/e2e",
					]
					key: list.Concat([
						_liveCaptureRust, _liveIngestionNodeKey, _buildOnceKey,
						[
							".enact/env/nodejs-rust/enve.cue", ".enact/env/nodejs-rust/enve.lock",
							"proto/**", "common/plugin_transpiler/**",
							"showcase/scripts/build_e2e.sh", "showcase/scripts/build_hogvm.sh", "showcase/scripts/native_addon_cache.py",
							"showcase/scripts/live_stage_rust.sh", "showcase/scripts/rust_ci_env.sh",
							".enact/recorders/rust_footprint.py",
						],
					])
				}
				tasks: [{
					name:    "Build E2E native & Rust services"
					command: "rm -f nodejs/dist/.enact-build-key && bash -euo pipefail -c 'TURBO_ENV_MODE=loose RUSTFLAGS=\"${RUSTFLAGS:+$RUSTFLAGS }--cfg tokio_unstable --remap-path-prefix=$PWD=.\" showcase/scripts/build_e2e.sh' && bash -euo pipefail -c 'source showcase/scripts/live_stage_rust.sh && live_stage_rust .enact/state/live-bin/e2e capture personhog-replica personhog-router'"
					timeout: "30m"
				}]
			}
		}
		"e2e": {
			name:             "e2e"
			title:            "PostHog Playwright End-to-End Suite"
			kind:             "verification"
			domain:           "verification"
			// Scoped E2E pnpm install (`e2e-pnpm-store` via `setup_e2e_runner.sh`) replaces the
			// 3.14 GB full 137-workspace `node-cache/v4` pack and unfiltered `pnpm install`.
			technology:       "python"
			environment_file: ".enact/env/e2e/enve.cue"
			root:             "."
			depends_on:       ["base", "products", "frontend", "proto", "e2e_harness", "vitest_marker", "plugin_transpiler", "e2e_build", "test_db"]
			workspace_scope: include: list.Concat([_djangoTree, [
				"playwright", "frontend", "packages", "services/mcp/src/ui-apps", "tools/openapi-codegen",
				"nodejs", "rust", "proto", "docker", "infra",
				"package.json", "pnpm-workspace.yaml", "pnpm-lock.yaml", "patches",
			]])
			tags: ["e2e", "playwright"]
			watch_paths: list.Concat([[
				"playwright/**", "products/*/frontend/e2e/**",
				"tools/playwright_spec_selection.py", "tools/playwright_area_map.json",
				"tools/test_playwright_spec_selection.py", "rust/persons_migrations/**",
				".enact/recorders/rust_footprint.py",
			], _liveCaptureRust, _liveIngestionNode])
			jobs: {
				test: {
					recorder:         "own"
					recorded_by:      ["live_footprint.py"]
					pr_pass_reuse:    true
					shards:           8
					min_shards:       4
					max_shards:       12
					resources:        {cpus: 4, memory_mb: 10240}
					worker:           "github"
					record_resources: resources
					needs:            ["frontend:build", "frontend:build_extras", "plugin_transpiler:build", "e2e_build:build", "test_db:template"]
					tasks: [
						{
							name:    "Verify Restored E2E Outputs"
							command: "bash -euo pipefail -c 'if [ ! -f common/hogvm/typescript/dist/.enact-build-key ] && [ -f .enact/state/live-bin/e2e/hogvm-ts-dist/.enact-build-key ]; then mkdir -p common/hogvm/typescript/dist && cp -a .enact/state/live-bin/e2e/hogvm-ts-dist/. common/hogvm/typescript/dist/; fi; if [ -d .enact/state/frontend-dist-extras ]; then cp -af .enact/state/frontend-dist-extras/. frontend/dist/; fi; for out in frontend/dist frontend/dist/exporter.html frontend/dist/toolbar.js common/plugin_transpiler/dist nodejs/dist/index.js common/replay-headless/dist/player.html common/replay-headless/dist/protocol.js rust/replay-anonymizer-node/dist/index.js rust/replay-anonymizer-node/index.node rust/common/hogvm/node/index.node .enact/state/live-bin/e2e/capture; do test -e \"$out\" || { echo \"missing required E2E output: $out\" >&2; exit 1; }; done'"
							timeout: "2m"
						},
						{name: "Setup E2E Node Dependencies", command: "showcase/scripts/setup_e2e_runner.sh", timeout: "10m"},
						{name: "Run Tests", command: "showcase/scripts/run_e2e_tests.sh @{targets_file}", timeout: "60m"},
					]
					target_scope: {
						fallback: "all"
						tests:    ["playwright/e2e/**/*.spec.ts", "products/*/frontend/e2e/**/*.spec.ts"]
						not_run: [{
							tests: [
								"playwright/e2e/ingestion-capture.spec.ts",
								"playwright/e2e/persons/persons.spec.ts",
								"products/ai_observability/frontend/e2e/multimodal-trace.spec.ts",
								"products/messaging/frontend/e2e/message-preferences.spec.ts",
							]
							reason: "O1 pin: live-stack E2E assertion drift at pin; revisit on next pin bump (usecases/posthog/LEARNINGS.md)"
						}]
						rules: [
							{
								match: list.Concat([
									[
										"posthog/dags/**", "products/*/dags/**", "frontend/snapshots.yml", "playwright/snapshots.yml",
										"frontend/src/**/*.{test,spec,stories}.{ts,tsx,js,jsx,mjs}",
										"frontend/src/**/__snapshots__/**",
										"products/**/*.{test,stories}.{ts,tsx,js,jsx,mjs}",
										"products/**/*.spec.{tsx,js,jsx,mjs}",
										"products/**/__snapshots__/**",
										"ee/frontend/**/*.{test,spec,stories}.{ts,tsx,js,jsx,mjs}",
										"ee/frontend/**/__snapshots__/**",
									],
									// Restrict to test/ and tests/ subdirs so live migrations and management commands
									// (e.g. posthog/clickhouse/migrations/0097_session_replay_events_v2_test.py) are never ignored.
									[for root in ["posthog", "ee", "products"] for td in ["test", "tests"] for f in _pytestFiles {"\(root)/\(td)/**/\(f)"}],
									[for root in ["posthog", "ee", "products"] for td in ["test", "tests"] for f in _pytestFiles {"\(root)/**/\(td)/**/\(f)"}],
								])
								action: "ignore"
							},
							{
								match: [
									"playwright/**/*.ts", "products/*/frontend/e2e/**/*.ts",
									"frontend/src/**/*.{ts,tsx,js,jsx,mjs}",
									"products/*/frontend/**/*.{ts,tsx,js,jsx}",
									"ee/frontend/**/*.{ts,tsx,js,jsx}",
								]
								engine:      "typescript"
								granularity: "file"
							},
							{
								match:       ["posthog/**/*.py", "ee/**/*.py", "common/**/*.py", "products/**/*.py"]
								engine:      "python"
								granularity: "file"
							},
							{match: _python_core_paths, engine: "python", granularity: "file"},
							{match: _baseData, engine: "reach"},
							{match: _liveIngestionNodeTests, action: "ignore"},
						]
					}
				}
			}
			uses: _liveServices
		}
		"tooling": {
			name:             "tooling"
			title:            "PostHog Developer Tooling & Hogli Framework"
			technology:       "python"
			environment_file: ".enact/env/py-lite/enve.cue"
			root:             "tools/hogli-commands"
			depends_on:      ["py-root", "geoip"]
			// The repository files hogli's tests read or probe (their reach footprints): ci-preflight's
			// API ratchet, triggers and workspace lockfiles; test_runner's detection of each
			// ecosystem's tests (a directory it walks whole is listed whole).
			workspace_scope: include: [
				"devenv", ".github/actions", ".github/scripts/migration-deletion-allowlist.txt", "frontend/package.json", "frontend/bin", "services/mcp/tsconfig.json",
				"frontend/src/generated/core/api.ts", "frontend/src/lib/api.ts", "frontend/src/lib/api-ratchet-baseline.txt", "frontend/src/lib/constants.tsx",
				"frontend/src/lib/components/AgentObjectTags/objectKinds.generated.ts", "frontend/src/queries/schema/latest-versions.json", "frontend/src/scenes/sceneTypes.ts",
				"frontend/src/scenes/dashboard/DashboardHeader.test.tsx",
				"packages/agent/package.json", "packages/agent/biome.jsonc", "packages/agent/pnpm-workspace.yaml", "packages/agent/pnpm-lock.yaml",
				"packages/agent/packages/agent/package.json", "packages/agent/packages/agent/src/utils/gateway.test.ts",
				"packages/agent/packages/agent-contracts/src/model-catalog.generated.ts", "packages/agent/packages/agent-contracts/src/objectTagKinds.generated.ts",
				"services/credentials-service/src/catalogue.ts", "services/stripe-mock",
				"services/mcp/src/lib/oauth-scopes.generated.ts", "services/mcp/src/lib/trace-property-allowlist.generated.ts", "services/mcp/tests/hono",
				"tools/hedgebox-dummy/package.json", "tools/hedgebox-dummy/pnpm-workspace.yaml",
				"cli/Cargo.toml", "cli/src/main.rs", "cli/src/utils/throttler.rs", "funnel-udf/Cargo.toml", "funnel-udf/src/lib.rs",
				"rust/capture/Cargo.toml", "rust/capture/src", "rust/capture/tests/events.rs",
				"livestream/events/filter_test.go", "tools/phrocs/go.mod", "tools/phrocs/internal/tui/app_test.go",
				"nodejs/package.json", "nodejs/tests/cdp/cdp-api.test.ts", "playwright/e2e", "hog/release/notices.generated.json",
			]
			watch_paths: [
				"tools/hogli-commands/**", "tools/hogli/**", "hogli.yaml", "devenv/**",
				"bin/[!cde]*", "bin/e[!n]*", "bin/en[!av]*", "bin/c[!e]*", "bin/d[!o]*", "bin/do[!w]*",
				"bin/download-[!m]*", "bin/{helpers,sandbox-shims,test}/**",
			]
			jobs: test: {
				pr_pass_reuse: true
				resources:     {cpus: 1.0, memory_mb: 1024}
				tasks: [{
					dir:          "."
					isolate_home: true
					command:      "mkdir -p \"$HOME/.hogli/bin\" \"$HOME/.local/bin\" && printf '#!/bin/sh\\necho 0.18.1\\n' >\"$HOME/.hogli/bin/mutagen\" && printf '#!/bin/sh\\nexit 0\\n' >\"$HOME/.local/bin/ssh\" && chmod +x \"$HOME/.hogli/bin/mutagen\" \"$HOME/.local/bin/ssh\" && PATH=\"$PATH:$HOME/.local/bin\" uv run --no-sync pytest -p no:django --confcutdir=tools/hogli-commands -o 'addopts=' -o 'DJANGO_SETTINGS_MODULE=' -v {targets}"
				}]
			}
			recorder:         "trace"
			record_resources: {cpus: 1.0, memory_mb: 1024}
			target_scope: {
				incidental_reads: [
					".env.development", ".env.services",
					"livestream/**/*.go", "packages/agent/**/*.{ts,tsx}", "frontend/**/*.{ts,tsx}",
					"nodejs/**/*.{ts,tsx}", "rust/**/*.rs", "cli/**/*.rs", "funnel-udf/**/*.rs",
					"services/**/*.{ts,tsx,py}", "playwright/**/*.ts", "products/**/*.py",
					"posthog/**/*.py", "ee/**/*.py",
				]
				tests:          ["tools/hogli-commands/hogli_commands/tests/**/test_*.py"]
				default_target: "tools/hogli-commands/hogli_commands/tests"
			}
		}
	}
}

pipeline: caches: {
	"frontend-tsgo": {
		name:             "frontend tsgo declaration-emit cache"
		host:             true
		arch_independent: true
		cache_pack:       true
		refresh:          "rolling"
		key:              ["tsconfig.json", "package.json", "pnpm-lock.yaml"]
		paths:            [_tsgoCache]
		// Keep optional until post-merge `seed_caches=true` populates a fresh entry after PR #82 merges.
		seed:    {required: false}
		used_by: {components: ["frontend"], jobs: [pipeline.#jobs.typecheck]}
	}
	"frontend-kea-typegen": {
		name:             "frontend kea-typegen cache"
		host:             true
		arch_independent: true
		cache_pack:       true
		refresh:          "rolling"
		key:              ["tsconfig.json", "tsconfig.kea-typegen.json", ".kearc", "package.json", "pnpm-lock.yaml", "showcase/scripts/run_kea_typegen.py"]
		paths:            [".typegen"]
		seed:             {required: false}
		used_by:          {components: ["frontend"], jobs: [pipeline.#jobs.typecheck]}
	}
	pyrefly_baseline: {
		name:             "Pyrefly content-keyed baseline"
		arch_independent: true
		scope:            "shared"
		cache_pack:       true
		// Content-hashed Python globs so non-Python merges skip warm-cache-pyrefly_baseline (~4s)
		// instead of rebuilding for 3m 30s on every github.sha bump. Exact-content equivalence is
		// additionally verified by pyrefly_scope.py against git diff.
		key:   ["**/*.py", "**/*.pyi", "pyrefly.toml", "pyproject.toml", "uv.lock"]
		paths: [".enact/state/pyrefly-baseline"]
		seed: {
			worker:           "github"
			environment_file: ".enact/env/py-lite/enve.cue"
			install:          ["python"]
			command:          "bash showcase/scripts/run_pyrefly.sh --seed"
		}
		used_by: {components: ["products", "dagster"], jobs: [pipeline.#jobs.typecheck]}
	}
}
