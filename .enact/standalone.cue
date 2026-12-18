package replay

import "list"

_golangciLint: "golangci-lint run --timeout=5m --allow-parallel-runners"

_recordGo:    {cpus: 2, memory_mb: 512}
_recordPy:    {cpus: 1.5, memory_mb: 1536}
_recordJs:    {cpus: 3, memory_mb: 1024}
_recordCargo: {cpus: 3, memory_mb: 3072}

_tsVitest: {
	root:             string
	technology:       "typescript"
	environment_file: ".enact/env/js/enve.cue"
	depends_on:       ["js-root"]
	resources:        {cpus: 2, memory_mb: 768}
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: "pnpm exec vitest run {relative_targets}"}]
	}
	recorder:         "trace"
	record_resources: {cpus: number, memory_mb: int} | *_recordJs
	target_scope: tests: [...string] | *["\(root)/tests/**/*.test.ts"]
}

_goModule: {
	root:             string
	technology:       "go"
	environment_file: ".enact/env/go/enve.cue"
	depends_on:       ["root"]
	watch_paths:      ["\(root)/**", "showcase/scripts/run_go_tests.sh", ".enact/env/go/**"]
	jobs: test: pr_pass_reuse: true
	recorder:         "trace"
	record_resources: {cpus: number, memory_mb: int} | *_recordGo
	target_scope: {
		tests: ["\(root)/**/*_test.go"]
		rules: [{match: ["\(root)/**"], engine: "reach"}]
	}
}

_rustCargoCrate: {
	technology:       "rust"
	environment_file: ".enact/env/rust/enve.cue"
	depends_on:       ["root"]
	resources:        {cpus: number, memory_mb: int} | *_recordCargo
	recorder:         string | *"own_linux"
	record_resources: {cpus: number, memory_mb: int} | *_recordCargo
}

// Non-test files under `packages/agent/**`: excludes `*.test.{ts,tsx}` so agent test-only
// edits do not trigger `desktop` (lint/typecheck/test). Every tracked file under
// `packages/agent/**` remains owned by `agent` (`root: "packages/agent"`).
// ScopePatterns rejects `!` negation, so express the complement with separator-safe character classes.
_agentNonTest: list.Concat([
	[
		"packages/agent/**/*[!sx/]",
		"packages/agent/**/*[!t/]s",
		"packages/agent/**/*[!s/]x",
		"packages/agent/**/*[!t/]sx",
		"packages/agent/**/*[!./]ts",
		"packages/agent/**/*[!./]tsx",
	],
	[for short in ["[!/]", "[!/][!/]", "[!/][!/][!/]", "[!/][!/][!/][!/]"] {"packages/agent/**/\(short).{ts,tsx}"}],
	[for suf in ["[!t/]", "[!s/]t", "[!e/]st", "[!t/]est", "[!./]test"] {"packages/agent/**/*\(suf).{ts,tsx}"}],
])

pipeline: components: {
	"github_scripts_harness": _harness & {
		name:        "github_scripts_harness"
		title:       "CI scripts runner"
		watch_paths: ["showcase/scripts/run_ci_scripts_tests.sh", "showcase/scripts/node_test_reporter.mjs"]
	}
	"github_scripts": {
		name:             "github_scripts"
		title:            "CI scripts"
		technology:       ["python", "javascript"]
		environment_file: ".enact/env/py-lite/enve.cue"
		root:             "."
		depends_on: ["py-root", "pytest_plugins", "github_scripts_harness"]
		workspace_scope: include: [
			".github/workflows", ".github/actions", ".depot/actions", "proto", "rust", "nodejs",
			"docs/onboarding/package.json", "frontend/@posthog/lemon-ui/package.json",
			"frontend/src/toolbar/extension/release/package.json", "hog/package.json",
			"hog/evals/fixtures/storefront/package.json",
			"packages/llm-normalizer/package.json", "packages/quill/package.json",
			"packages/quill/apps/storybook/package.json", "packages/quill/packages/blocks/package.json",
			"packages/quill/packages/charts/package.json", "packages/quill/packages/components/package.json",
			"packages/quill/packages/primitives/package.json", "packages/quill/packages/quill/package.json",
			"packages/quill/packages/tokens/package.json", "playwright/package.json",
			"services/agent-proxy/package.json", "services/credentials-service/package.json",
			"services/oauth-proxy/package.json", "services/stripe-app/package.json",
			"tools/dagster_test_selection.py", "tools/openapi-codegen/package.json",
			"tools/query-performance-ai/query_performance_ai/sandboxed_autoresearch_agent/pi_plugin/package.json",
			"tools/snob_backend_test_selection_shadow.py",
			"tools/test_selection_verdict.py", "tools/test_dagster_test_selection.py",
			"tools/test_snob_backend_test_selection_shadow.py", "tools/test_test_selection_verdict.py",
			"tools/testmon_high_fanout_files.txt", "tools/workflow-plan/package.json", "frontend/bin/ci-report",
			"frontend/src/queries/schema.json", ".semgrep/rules/security/idor-team-scoped-models.yaml",
			"rust/feature-flags/src/properties", "hoglint.toml", "tools/hoglint/presets",
		]
		watch_paths: [
			".github/scripts/**", ".github/clickhouse-schema-cache/**", "frontend/bin/ci-report/**",
			"tools/*.py", "tools/testmon_high_fanout_files.txt", "tools/hoglint/presets/**", "hoglint.toml", "proto/**",
			".github/workflows/ci-backend.yml", ".depot/workflows/ci-backend.yml",
			".github/new-events-schema-targets.txt",
			"hog/evals/fixtures/storefront/package.json",
		]
		jobs: test: {
			name:          "Test"
			test_suite:    true
			services:      false
			pr_pass_reuse: true
			resources:  {cpus: 2.0, memory_mb: 2560}
			tasks: [{
				name:    "Run Tests"
				command: "showcase/scripts/run_ci_scripts_tests.sh {targets}"
				timeout: "20m"
			}]
		}
		// Polyglot suite (Python + JS): require enact-trace across all targets (Python targets never run under Node).
		recorder:         "own_linux"
		record_resources: _recordPy
		target_scope: {
			incidental_reads: ["posthog/**", "products/**", "ee/**", "common/**", "services/stripe-mock/**", "tools/*/**"]
			tests: [
				".github/scripts/**/test_*.py",
				".github/scripts/**/*.test.{js,mjs}",
				"tools/test_snob_backend_test_selection_shadow.py",
				"tools/test_test_selection_verdict.py",
			]
			not_run: [
				{
					tests:  [".github/scripts/*/**/*"]
					reason: "ci-scripts.yml runs the top-level files only (`.github/scripts/test_*.py`, `*.test.js`, `*.test.mjs`); desktop-ci.yml runs none of desktop/'s tests"
				},
				{
					tests:  [".github/scripts/ordered-image-alias-alerts.test.js"]
					reason: "asserts upstream .github/workflows/container-images-cd.yml via yq, which the showcase overlay removes"
				},
			]
		}
	}
	"owners_yaml": {
		name: "owners_yaml", title: "owners.yaml resolver", technology: "python"
		root: "packages/owners-yaml", depends_on: ["py-root"]
		watch_paths: ["packages/owners-yaml/**", "owners.yaml", "{.agents,.github,docs,ee,frontend,nodejs,packages,posthog,products,rust,services}/**/owners.yaml"]
	}
	"desktop": {
		// A cold pnpm store fetches ~4,000 packages: about 13 min on the fork's runners, past
		// the 600 s default step limit, so the install never finished to warm the store.
		_install: {
			name:    "Install"
			dir:     "."
			timeout: "30m"
			once: {
				key:     "desktop-node-modules"
				inputs:  ["products/desktop/package.json", "products/desktop/pnpm-lock.yaml", "products/desktop/pnpm-workspace.yaml", "packages/agent/package.json", "packages/agent/pnpm-lock.yaml", "packages/agent/pnpm-workspace.yaml"]
				outputs: ["products/desktop/node_modules"]
			}
			command: "if [ -z \"${ENACT_HOST_CACHE:-}\" ]; then s=\"$PWD/.enact/state/desktop-pnpm-store\"; export pnpm_config_store_dir=\"$s\" PNPM_CONFIG_STORE_DIR=\"$s\" PNPM_STORE_DIR=\"$s\" npm_config_store_dir=\"$s\"; fi; showcase/scripts/build_once.sh desktop-node-modules products/desktop/node_modules/.enact-build-key products/desktop/package.json products/desktop/pnpm-lock.yaml products/desktop/pnpm-workspace.yaml packages/agent/package.json packages/agent/pnpm-lock.yaml packages/agent/pnpm-workspace.yaml -- bash -c 'SKIP_ELECTRON_REBUILD=1 pnpm --dir products/desktop install --frozen-lockfile && showcase/scripts/exclusive.sh agent-node-modules node products/desktop/scripts/build-agent-workspace.mjs'"
		}
		_installLint: {
			name:    "Install (no postinstall downloads)"
			dir:     "."
			timeout: "30m"
			command: "if [ -z \"${ENACT_HOST_CACHE:-}\" ]; then s=\"$PWD/.enact/state/desktop-pnpm-store\"; export pnpm_config_store_dir=\"$s\" PNPM_CONFIG_STORE_DIR=\"$s\" PNPM_STORE_DIR=\"$s\" npm_config_store_dir=\"$s\"; fi; SKIP_ELECTRON_REBUILD=1 pnpm --dir products/desktop install --frozen-lockfile --ignore-scripts && pnpm --dir packages/agent install --frozen-lockfile --ignore-scripts"
		}
		name:             "desktop"
		title:            "PostHog desktop app"
		technology:       "typescript"
		environment_file: ".enact/env/js/enve.cue"
		root:             "products/desktop"
		depends_on:      ["root", "build_once"]
		// Contract tests read backend files they mirror (model costs, task kinds, canvas SDK).
		workspace_scope: include: ["packages/agent", "products/tasks/backend/models.py", "products/canvas/packages/canvas_builder/manifest.json", "products/canvas/packages/canvas_builder/canvas-sdk.mjs", "products/canvas/backend/sandbox"]
		watch_paths:     list.Concat([[".enact/env/js/**", "products/desktop/**"], _agentNonTest])
		jobs: {
			lint: {
				name:      "Lint"
				resources: {cpus: 3.0, memory_mb: 3072}
				tasks: [
					_installLint,
					{name: "Lint", command: "pnpm exec biome ci . && pnpm --dir ../../packages/agent exec biome ci . && node scripts/check-host-boundaries.mjs"},
				]
			}
			// Upstream runs both on depot-ubuntu-24.04-4 (4 vCPU) with a 30 min limit. Measured
			// cold (turbo cache forced off, 18-core Mac): typecheck peaks 8.8 GB (turbo's ten tsc at
			// once), the tests 7.8 GB over 2,860 CPU-s, which on 2 cores ran past the 600 s default
			// step limit; under the 1 GB default the resource watcher killed typecheck at 3.5 GB.
			typecheck: {
				name:          "Typecheck"
				pr_pass_reuse: true
				resources:     {cpus: 3.0, memory_mb: 7168}
				tasks: [
					_installLint,
					{
						name:    "Typecheck"
						command: "pnpm build:agent && pnpm --dir ../../packages/agent exec turbo typecheck --concurrency=2 && pnpm exec turbo typecheck --concurrency=2"
						env: NODE_OPTIONS: "--max-old-space-size=4096"
						timeout: "30m"
					},
				]
			}
			test: {
				name:             "Test"
				pr_pass_reuse:    true
				shards:           1
				// Measured 4.25 GiB nonreclaim peak on PR #149; explicit record_resources avoids 2x RECORD_FACTOR (c6m13g).
				resources:        {cpus: 6.0, memory_mb: 6144}
				record_resources: {cpus: 6.0, memory_mb: 6144}
				tasks: [
					_install,
					{
						name:      "Run Tests"
						command:   "node scripts/rebuild-better-sqlite3-node.mjs && pnpm build:agent && pnpm --dir ../../packages/agent exec turbo test --concurrency=2 -- --maxWorkers=3 && pnpm exec turbo test --concurrency=2 -- --maxWorkers=3"
						unset_env: ["GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"]
						timeout:   "30m"
					},
				]
			}
		}
	}
	"cli": _rustCargoCrate & {
		name:              "cli"
		title:             "PostHog Developer CLI"
		description:       "PostHog Developer CLI in Rust"
		root:              "cli"
		// Static Cargo build-graph provenance (matches funnel_udf): cli/src/lib.rs unit tests
		// perform zero runtime repo reads, which otherwise fails eBPF empty-footprint checks
		// and prevents per-target pruning on cli/tests/*.rs edits.
		recorder:          "own"
		recorded_by:       ["rust_footprint.py"]
		watch_paths: [
			".enact/env/rust/**", ".enact/env/cli/**",
			"cli/**",
			"cli/CHANGELOG.md", "cli/.sampo/README.md", "cli/README.md", "cli/src/experimental/logs/README.md",
			"dist-workspace.toml", "clippy.toml", "showcase/scripts/run_cargo_tests.sh", "rust/cymbal/tests/static/native/**",
		]
		jobs: {
			fmt: {
				direct:    true
				services:  false
				// Measured 24.6 MB peak / 0.76c on PR #143 (48394466386).
				resources: {cpus: 1.0, memory_mb: 512}
				tasks: [{command: "cargo fmt --check"}]
			}
			lint: {
				direct:        true
				services:      false
				pr_pass_reuse: true
				// Measured 720 MB peak / 1,098 MiB nonreclaim / 1.80c on PR #143 (48394466386).
				resources:     {cpus: 2.0, memory_mb: 2048}
				tasks: [{command: "cargo clippy --all-targets --all-features -- -D warnings", timeout: "30m"}]
			}
			test: {
				environment_file: ".enact/env/cli/enve.cue"
				pr_pass_reuse:    true
				// Measured 2.27c avg CPU and 3.98/4.00 GiB nonreclaim peak (695k max-reclaims, 1 OOM) in c2m4g on PR #235; 3c/5120M (c3m6g) gives headroom while staying l7-eligible.
				resources:        {cpus: 3.0, memory_mb: 5120}
				tasks: [{command: "../showcase/scripts/run_cargo_tests.sh cli --all-features -- {targets}"}]
			}
		}
		shards:            1
		resource_forecast: {mode: "bounded", min: {cpus: 1, memory_mb: 1024}, max: {cpus: 4, memory_mb: 8192}}
		target_scope: tests: ["cli/src/lib.rs", "cli/tests/*.rs"]
	}
	"funnel_udf": _rustCargoCrate & {
		name:        "funnel_udf"
		title:       "PostHog ClickHouse Funnel UDF"
		description: "PostHog ClickHouse Funnel User Defined Function in Rust"
		root:        "funnel-udf"
		// Single-target Rust binary whose unit tests perform zero runtime repo reads (no sibling trace
		// to borrow enact-trace from); pin static Cargo build-graph provenance until per-invocation
		// healthy-empty tracer health lands in the post-rollout engine batch (662-sol, 663-opus, 664-sol).
		recorder:         "own"
		recorded_by:      ["rust_footprint.py"]
		// Measured 135.7 MB task peak (482 MiB nonreclaim, 1.09c avg) on PR #147 (48412515476).
		resources:        {cpus: 2.0, memory_mb: 1024}
		record_resources: {cpus: 2.0, memory_mb: 1024}
		watch_paths:      [".enact/env/rust/**", "funnel-udf/**", "showcase/scripts/run_cargo_tests.sh"]
		jobs: test: {
			pr_pass_reuse: true
			tasks: [{command: "../showcase/scripts/run_cargo_tests.sh funnel-udf -- {targets}"}]
		}
		target_scope: {
			tests: ["funnel-udf/src/main.rs"]
			rules: [{match: ["funnel-udf/**"], engine: "reach"}]
		}
	}
	"clickhouse_udfs": _goModule & {
		name:             "clickhouse_udfs"
		title:            "PostHog ClickHouse UDFs"
		description:      "PostHog ClickHouse User Defined Functions in Go"
		root:             "clickhouse-udfs"
		// Measured 123 MB task peak (496 MiB nonreclaim, 0.68c avg) on PR #145 (48400072161).
		resources:        {cpus: 1.0, memory_mb: 1024}
		record_resources: {cpus: 1.0, memory_mb: 1024}
		jobs: test: tasks: [{command: "../showcase/scripts/run_go_tests.sh --module util --bench {targets}"}]
	}
	"terraform": {
		name: "terraform", title: "PostHog Infrastructure as Code"
		description: "PostHog Terraform & Terragrunt Cloud Infrastructure"
		root: "terraform", depends_on: ["root"]
	}
	"deltalite": {
		name: "deltalite", title: "Deltalite Python parity tests", technology: "python"
		root: "rust/deltalite/python", depends_on: ["root", "build_once"]
		workspace_scope: {include_dependencies: false, include: ["rust"]}
		watch_paths:     [".enact/env/rust/**", "rust/deltalite/**", "showcase/scripts/rust_ci_env.sh"]
		recorder:        "trace"
		jobs: {
			build: {
				environment_file: ".enact/env/rust/enve.cue"
				services:         false
				builds:           true
				worker:           "ax102"
				// Skip unused root `setup.sh backend`: `.enact/env/rust/enve.cue` already provides
				// `tools.Python` and `tools.Uv`, and this job creates its own isolated maturin venv.
				technology:       "rust"
				resources:        {cpus: 8.0, memory_mb: 8192}
				caches:           _rustJobCaches
				outputs: {
					paths: ["rust/deltalite/python/dist"]
					key: [
						".enact/env/rust/enve.cue",
						".enact/env/rust/enve.lock",
						"pyproject.toml",
						"rust/Cargo.toml",
						"rust/Cargo.lock",
						"rust/deltalite/core/**",
						"rust/deltalite/python/Cargo.toml",
						"rust/deltalite/python/pyproject.toml",
						"rust/deltalite/python/build.rs",
						"rust/deltalite/python/src/**",
						"showcase/scripts/build_once.sh",
						"showcase/scripts/rust_ci_env.sh",
					]
				}
				tasks: [{
					name:    "Build wheel"
					dir:     "."
					timeout: "30m"
					command: "rm -f rust/deltalite/python/dist/.enact-build-key && showcase/scripts/build_once.sh deltalite-wheel rust/deltalite/python/dist/.enact-build-key pyproject.toml rust/Cargo.toml rust/Cargo.lock rust/deltalite/core rust/deltalite/python/Cargo.toml rust/deltalite/python/pyproject.toml rust/deltalite/python/build.rs rust/deltalite/python/src showcase/scripts/rust_ci_env.sh -- bash -c 'source showcase/scripts/rust_ci_env.sh && trap \"rust_sccache_stats\" EXIT && uv venv --clear .enact/state/deltalite-maturin-venv --python \"$(command -v python3)\" && VIRTUAL_ENV=$PWD/.enact/state/deltalite-maturin-venv uv pip install maturin==1.16.0 && rm -rf rust/deltalite/python/dist && CARGO_PROFILE_RELEASE_DEBUG=0 .enact/state/deltalite-maturin-venv/bin/python -m maturin build --release --manifest-path rust/deltalite/python/Cargo.toml --out rust/deltalite/python/dist'"
				}]
			}
			test: {
				name:             "Test"
				environment_file: ".enact/env/py-lite/enve.cue"
				// Skip unused root `setup.sh backend`: this job installs its own isolated
				// `rust/deltalite/python/.venv` with pytest + deltalake/pyarrow/duckdb + built wheel.
				technology:       "shell"
				needs:            ["build"]
				pr_pass_reuse:    true
				// Measured 453 MiB nonreclaim peak; 2048M quantizes to c2m3g.
				resources:        {cpus: 2.0, memory_mb: 2048}
				record_resources: resources
				tasks: [
					{
						name:    "Install wheel & test deps"
						dir:     "."
						timeout: "10m"
						command: "showcase/scripts/build_once.sh deltalite-test-venv rust/deltalite/python/.venv/.enact-build-key pyproject.toml rust/deltalite/python/dist -- bash -c 'uv venv --clear rust/deltalite/python/.venv --python \"$(command -v python3)\" && pin() { grep -oE \"\\\"${1}[^\\\"]*\\\"\" pyproject.toml | tr -d \"\\\"\" | head -1; } && VIRTUAL_ENV=$PWD/rust/deltalite/python/.venv uv pip install pytest \"$(pin \"deltalake\\[pyarrow\\]==\")\" \"$(pin \"pyarrow==\")\" \"$(pin \"duckdb~=\")\" rust/deltalite/python/dist/deltalite-*.whl'"
					},
					{name: "Run Tests", command: ".venv/bin/python -m pytest {relative_targets} -q"},
				]
			}
		}
		target_scope: {
			tests: ["rust/deltalite/python/tests/**/test_*.py"]
			rules: [
				{match: ["rust/deltalite/python/**/*.py"], engine: "python", granularity: "file"},
				{match: ["rust/deltalite/**"], engine: "reach"},
			]
		}
	}
	"stripe_mock": {
		name: "stripe_mock", title: "Stripe API mock", technology: "python"
		root: "services/stripe-mock", depends_on: ["root"]
	}
	"agent_proxy": _tsVitest & {
		name: "agent_proxy", title: "Agent proxy", root: "services/agent-proxy"
		record_resources: {cpus: 2, memory_mb: 1024}
		workspace_scope: include: ["ee/hogai/sandbox"]
		watch_paths:     ["services/agent-proxy/**", "ee/hogai/sandbox/turn_event_contract.json"]
		fmt:             "pnpm exec oxfmt --check 'src/**/*.ts' 'tests/**/*.ts' 'scripts/**/*.ts'"
		lint:            "pnpm exec oxlint --quiet"
		typecheck:       "pnpm typecheck"
	}
	"oauth_proxy": _tsVitest & {
		name: "oauth_proxy", title: "OAuth proxy", root: "services/oauth-proxy"
		typecheck: "pnpm typecheck"
	}
	"stripe_app": {
		name: "stripe_app", title: "Stripe app", technology: "typescript"
		root: "services/stripe-app", depends_on: ["js-root"]
	}
	"openapi_codegen": _tsVitest & {
		name: "openapi_codegen", title: "OpenAPI code generator", root: "tools/openapi-codegen"
		target_scope: tests: ["tools/openapi-codegen/tests/**/*.test.mjs"]
	}
	"phrocs": _goModule & {
		name: "phrocs", title: "phrocs process runner", root: "tools/phrocs"
		lint: _golangciLint
		jobs: test: tasks: [{command: "../../showcase/scripts/run_go_tests.sh {targets}"}]
	}
	"hobby_installer": _goModule & {
		name:  "hobby_installer", title: "Hobby installer", root: "bin/hobby-installer"
		lint:  _golangciLint
		jobs: {
			build: {
				services:      false
				pr_pass_reuse: true
				tasks: [{command: "go build -ldflags \"-s -w\" -o ../hobby-installer-development . && rm -f ../hobby-installer-development"}]
			}
			test: tasks: [{command: "../../showcase/scripts/run_go_tests.sh {targets}"}]
		}
	}
	"query_performance_ai": {
		name: "query_performance_ai", title: "Query performance AI", technology: "python"
		environment_file: ".enact/env/py-lite/enve.cue"
		root: "tools/query-performance-ai", depends_on: ["py-root"]
		jobs: test: {
			pr_pass_reuse: true
			tasks: [{
				dir:     "."
				command: "uv run --no-sync pytest {targets}"
			}]
		}
		recorder: "trace", record_resources: _recordPy
		target_scope: {
			tests:          ["tools/query-performance-ai/query_performance_ai/**/test_*.py"]
			default_target: "tools/query-performance-ai/query_performance_ai"
		}
	}
	"hedgebox_dummy": {
		name: "hedgebox_dummy", title: "Hedgebox demo app", technology: "typescript"
		root: "tools/hedgebox-dummy", depends_on: ["root"]
	}
	"hogbox_preview": {
		name: "hogbox_preview", title: "Hogbox preview environments", technology: "python"
		root: "tools/hogbox-preview", depends_on: ["py-root"]
	}
	"infra_scripts": {
		name: "infra_scripts", title: "Infrastructure scripts", technology: "python"
		root: "tools/infra-scripts", depends_on: ["py-root"]
	}
	"traffic_sim": {
		name: "traffic_sim", title: "Traffic simulator", technology: "python"
		root: "tools/traffic-sim", depends_on: ["root"]
	}
	"mobile": {
		name: "mobile", title: "PostHog Mobile", technology: "typescript"
		root: "products/mobile", depends_on: ["js-root"]
		workspace_scope: include: [
			"products/posthog_ai/frontend/generated",
			"products/error_tracking/frontend/generated",
			"products/signals/frontend/generated",
		]
	}
	"hog_cli": {
		name: "hog_cli", title: "Hog CLI package", technology: "typescript"
		root: "hog", depends_on: ["js-root"]
	}
	"credentials_service": {
		name: "credentials_service", title: "Credentials service", technology: "python"
		root: "services/credentials-service", depends_on: ["py-root"]
	}
	"tasks_egress_proxy": {
		name: "tasks_egress_proxy", title: "Tasks egress proxy", technology: "go"
		root: "products/tasks/services/egress-proxy", depends_on: ["root"]
	}
	"change_prover": {
		name: "change_prover", title: "Change prover", technology: "python"
		root: "tools/change-prover", depends_on: ["root"]
	}
	"deploy_requirements": {
		name: "deploy_requirements", title: "Deploy requirements", technology: "python"
		root: "tools/deploy-requirements", depends_on: ["py-root"]
		workspace_scope: include: ["rust/bin/write-deploy-requirements"]
	}
	"herdr_devbox_plugin": {
		name: "herdr_devbox_plugin", title: "Herdr devbox plugin", technology: "go"
		root: "tools/herdr-devbox-plugin", depends_on: ["root"]
	}
	"mcp_integration_harness": _harness & {
		name: "mcp_integration_harness", title: "MCP integration runner", technology: ["python", "typescript"]
		depends_on: ["live_harness"], watch_paths: ["showcase/scripts/run_mcp_integration.sh"]
	}
	"mcp_integration": {
		name:             "mcp_integration"
		title:            "MCP integration tests"
		description:      "The MCP server's tools driving a live PostHog API over HTTP"
		// Slim `python-venv-e2e-seed` (`setup.sh backend-e2e`) replaces the 1.17 GB `--dev` `python-venv-seed` pack.
		technology:       "typescript"
		environment_file: ".enact/env/py/enve.cue"
		root:             "services/mcp/tests"
		arch:             "x86_64"
		arch_reason:      "Shares warm x86_64 live-migrations/backend-templates caches and consumes x86_64 prebuilt Rust binaries from live_flags_rust:build"
		depends_on:       ["mcp", "base", "proto", "mcp_integration_harness", "live_flags_rust"]
		workspace_scope:  include: list.Concat([_djangoTree, ["services/mcp", "rust", "proto", "docker", "infra", "frontend/src/queries"]])
		watch_paths: list.Concat([[
			"frontend/src/queries/**",
			"rust/persons_migrations/**",
			".enact/recorders/rust_footprint.py",
		], _liveFlagsRust])
		jobs: {
			test: {
				pr_pass_reuse:    true
				recorder:         "own"
				recorded_by:      ["live_footprint.py"]
				resources:        {cpus: 2, memory_mb: 6144}
				record_resources: resources
				needs:            list.Concat([_mcpUiAppsNeeds, ["live_flags_rust:build", "test_db:template"]])
				tasks: [
					{name: "Setup E2E Python Venv", command: "bash -euo pipefail -c 'cd ../../.. && ENACT_PYTHON_VENV_SEED_DIR=.enact/state/python-venv-e2e-seed bash showcase/scripts/setup.sh backend-e2e'", timeout: "10m"},
					{name: "Build UI apps", command: "../../../showcase/scripts/build_mcp_ui_apps.sh"},
					{name: "Run Tests", command: "../../../showcase/scripts/run_mcp_integration.sh {relative_targets}", timeout: "60m"},
				]
				target_scope: {
					fallback: "all"
					tests:    ["services/mcp/tests/**/*.integration.test.ts"]
					not_run: [{
						tests:  ["services/mcp/tests/tools/featureFlags.integration.test.ts"]
						reason: "O1 pin: /test_evaluation/ returns 503 without live feature-flags Rust service in mcp_integration harness; revisit on next pin bump (usecases/posthog/LEARNINGS.md)"
					}]
					rules: [
						{match: ["posthog/dags/**", "products/*/dags/**", "frontend/snapshots.yml", "playwright/snapshots.yml"], action: "ignore"},
						{
							match: [
								"services/mcp/src/**/*.{ts,tsx,js,mjs}", "services/mcp/tests/**/*.ts",
								"products/*/mcp/**/*.{ts,tsx}", "frontend/src/**/*.{ts,tsx,js,jsx,mjs}",
								"products/*/frontend/**/*.{ts,tsx,js,jsx,mjs}",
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
						{match: ["products/*/mcp/**/*.{json,yaml,yml}", "services/mcp/schema/**", "services/mcp/tests/unit/__snapshots__/**"], engine: "reach"},
					]
				}
			}
		}
		uses: _liveServices
	}
}
