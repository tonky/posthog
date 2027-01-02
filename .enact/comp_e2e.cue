package replay

import (
	"list"
	"enact.dev/schema"
)

let _e2eServices = [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
	{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
	{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
	{protocol: schema.#Protocol.Grpc, target: pipeline.services.temporal},
	{protocol: schema.#Protocol.Grpc, target: pipeline.services.etcd},
]

let _e2eBuildOnceKey = [
	"package.json",
	"pnpm-lock.yaml",
	"pnpm-workspace.yaml",
	"turbo.json",
	"tsconfig.json",
	"patches/**",
	"showcase/scripts/build_once.sh",
	"showcase/scripts/exclusive.sh",
]

let _e2eRustPaths = [
	"rust/Cargo.toml",
	"rust/Cargo.lock",
	"rust/capture/**",
	"rust/ingestion-consumer/**",
	"rust/ingestion-worker-proto/**",
	"rust/ingestion/worker-routing/**",
	"rust/personhog-changelog-relay/**",
	"rust/personhog-common/**",
	"rust/personhog-coordination/**",
	"rust/personhog-identity/**",
	"rust/personhog-leader/**",
	"rust/personhog-proto/**",
	"rust/personhog-replica/**",
	"rust/personhog-router/**",
	"rust/personhog-writer/**",
	"rust/common/**",
	"proto/**",
]

let _e2eNodePaths = [
	"nodejs/src/**",
	"nodejs/assets/**",
	"nodejs/package.json",
	"nodejs/tsconfig.json",
	"common/hogvm/typescript/src/**",
	"common/hogvm/typescript/{package.json,tsconfig.json,tsconfig.build.json,.parcelrc}",
	"common/replay-headless/src/**",
	"common/replay-headless/{package.json,tsconfig.json,build.mjs}",
	"common/replay-shared/src/**",
	"common/replay-shared/package.json",
]

let _e2eRustBins = "capture ingestion-consumer personhog-replica personhog-router personhog-leader personhog-identity personhog-identity:personhog-publisher personhog-writer personhog-changelog-relay"

pipeline: components: {
	"e2e_build": {
		name:             "e2e_build"
		title:            "PostHog E2E Node & Rust Service Binaries"
		kind:             "toolchain"
		technology:       ["typescript", "rust"]
		environment_file: ".enact/env/nodejs-rust/enve.cue"
		root:             "."
		cargo: workspace: "rust"
		depends_on:       ["js-root", "plugin_transpiler", "nodejs_addons"]
		workspace_scope: include: [
			"nodejs", "rust", "proto", "bin/turbo",
			"common/hogvm", "common/log-scrubbing", "common/plugin_transpiler",
			"common/replay-headless", "common/replay-shared",
			"package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "turbo.json",
			"patches", "showcase/scripts", ".enact/recorders/rust_footprint.py", ".enact/env/nodejs-rust",
		]
		watch_paths: list.Concat([
			_e2eRustPaths,
			_e2eNodePaths,
			[
				".enact/comp_e2e.cue",
				".enact/env/nodejs-rust/**",
				"common/plugin_transpiler/**",
				"showcase/scripts/build_e2e.sh",
				"showcase/scripts/build_hogvm.sh",
				"showcase/scripts/build_replay_headless.sh",
				"showcase/scripts/e2e_npm_native_cache.py",
				"showcase/scripts/pnpm_policy_receipt.py",
				"showcase/scripts/native_addon_cache.py",
				"showcase/scripts/live_stage_rust.sh",
				"showcase/scripts/rust_ci_env.sh",
				".enact/recorders/rust_footprint.py",
			],
		])
		jobs: build: {
			services:   false
			builds:     true
			worker:     "ax102"
			technology: ["typescript", "rust"]
			resources:  {cpus: 8, memory_mb: 8192}
			needs:      ["plugin_transpiler:build", "nodejs_addons:build"]
			outputs: {
				arch_independent: false
				paths: [
					"nodejs/dist",
					"nodejs/dist/.enact-build-key",
					"common/replay-headless/dist",
					".enact/state/live-bin/e2e",
				]
				key: list.Concat([
					_e2eRustPaths,
					_e2eNodePaths,
					_e2eBuildOnceKey,
					[
						".enact/env/nodejs-rust/enve.cue",
						".enact/env/nodejs-rust/enve.lock",
						"common/plugin_transpiler/**",
						"showcase/scripts/build_e2e.sh",
						"showcase/scripts/build_hogvm.sh",
						"showcase/scripts/build_replay_headless.sh",
						"showcase/scripts/e2e_npm_native_cache.py",
						"showcase/scripts/pnpm_policy_receipt.py",
						"showcase/scripts/native_addon_cache.py",
						"showcase/scripts/live_stage_rust.sh",
						"showcase/scripts/rust_ci_env.sh",
						".enact/recorders/rust_footprint.py",
					],
				])
			}
			tasks: [{
				name:    "Build E2E Node & Rust services"
				command: "bash -euo pipefail -c 'TURBO_ENV_MODE=loose RUSTFLAGS=\"${RUSTFLAGS:+$RUSTFLAGS }--cfg tokio_unstable --remap-path-prefix=$PWD=.\" showcase/scripts/build_e2e.sh' && bash -euo pipefail -c 'stage=.enact/state/live-bin/e2e; if [ -f \"$stage/.enact-rust-build-key\" ]; then for b in capture ingestion-consumer personhog-replica personhog-router personhog-leader personhog-identity personhog-publisher personhog-writer personhog-changelog-relay built-from.json; do [ -e \"$stage/$b\" ] || { rm -f \"$stage/.enact-rust-build-key\"; break; }; done; fi; showcase/scripts/build_once.sh e2e-rust-bins \"$stage/.enact-rust-build-key\" rust/Cargo.toml rust/Cargo.lock rust/capture rust/ingestion-consumer rust/ingestion-worker-proto rust/ingestion/worker-routing rust/personhog-changelog-relay rust/personhog-common rust/personhog-coordination rust/personhog-identity rust/personhog-leader rust/personhog-proto rust/personhog-replica rust/personhog-router rust/personhog-writer rust/common proto .enact/env/nodejs-rust/enve.cue .enact/env/nodejs-rust/enve.lock showcase/scripts/live_stage_rust.sh showcase/scripts/rust_ci_env.sh .enact/recorders/rust_footprint.py -- bash -euo pipefail -c \"source showcase/scripts/live_stage_rust.sh && live_stage_rust .enact/state/live-bin/e2e \(_e2eRustBins)\"'"
				timeout: "30m"
			}]
		}
	}

	"e2e": {
		name:             "e2e"
		title:            "PostHog Playwright End-to-End Suite"
		kind:             "verification"
		// Uses the shared indexed-pack Python venv (same cache path as the other Python suites);
		// scoped Node deps (`nodejs` + `playwright` + frontend shims) come from `e2e-pnpm-store`.
		technology:       "python"
		environment_file: ".enact/env/e2e/enve.cue"
		root:             "."
		depends_on:       ["py-root", "js-root", "base_src", "frontend", "plugin_transpiler", "e2e_build", "test_db"]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "bin",
			"tools/hogli-commands", "tools/hogli", "packages/owners-yaml", "packages/personhog-proto",
			"playwright", "frontend", "packages", "services/mcp", "tools/openapi-codegen",
			"nodejs", "rust", "proto", "docker", "infra",
			"manage.py", "conftest.py", "pyproject.toml", "uv.lock",
			"package.json", "pnpm-workspace.yaml", "pnpm-lock.yaml", "patches",
			"showcase", ".enact/env/e2e", ".enact/env/py", ".enact/e2e", ".enact/e2e-frontend-shims", ".enact/vitest",
		]
		tags: ["e2e", "playwright"]
		watch_paths: [
			// Enact's own E2E / build / environment files (always force full 37 specs).
			".enact/comp_e2e.cue",
			".enact/comp_frontend.cue",
			".enact/comp_plugin_transpiler.cue",
			".enact/comp_nodejs_addons.cue",
			".enact/comp_quill.cue",
			".enact/env/e2e/**",
			".enact/env/node/**",
			".enact/env/nodejs-rust/**",
			".enact/e2e/**",
			".enact/e2e-frontend-shims/**",
			"showcase/playwright.enact.config.ts",
			".enact/vitest/**",
			"showcase/scripts/build_once.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_e2e_tests.sh",
			"showcase/scripts/setup_e2e_runner.sh",
			"showcase/scripts/e2e_npm_native_cache.py",
			"showcase/scripts/pnpm_policy_receipt.py",
			"showcase/scripts/live_posthog.sh",
			"showcase/scripts/live_stage_rust.sh",
			"showcase/scripts/build_e2e.sh",
			"showcase/scripts/build_plugin_transpiler.sh",
			"showcase/scripts/strip_frontend_sourcemaps.mjs",
			"showcase/scripts/node_reads.mjs",
			"infra/clickhouse/**",
			// Upstream `.github/workflows/ci-e2e-playwright.yml` `changes.filters.shouldRun`
			// (explicitly omits `products/*/backend/**` except messaging, `rust/**`, `nodejs/**`,
			// `posthog/temporal/**`, `posthog/dags/**`, docs, and unit tests).
			"playwright/**",
			"products/*/frontend/**",
			"products/*/clickhouse/**",
			"products/*/backend/sql.py",
			"products/*/backend/models/sql.py",
			"products/*/backend/models/*_sql.py",
			"products/*/backend/sql/*.py",
			"products/*/backend/facade/clickhouse.py",
			"products/error_tracking/backend/embedding.py",
			"products/error_tracking/backend/indexed_embedding.py",
			"products/event_definitions/backend/models/property_definition.py",
			"products/ai_observability/backend/facade/limits.py",
			"products/messaging/backend/**",
			"ee/**",
			"posthog/**",
			"packages/personhog-proto/**",
			"packages/quill/**",
			"common/plugin_transpiler/**",
			"services/mcp/schema/**",
			"services/mcp/src/ui-apps/lib/**",
			"bin/*",
			"frontend/**",
			"docker-compose.dev.yml",
			"docker-compose.base.yml",
			"docker-compose.profiles.yml",
			"tools/playwright_spec_selection.py",
			"tools/playwright_area_map.json",
			"tools/test_playwright_spec_selection.py",
			"rust/persons_migrations/**",
		]
		jobs: {
			test: {
				pr_pass_reuse:    true
				shards:           4
				min_shards:       1
				max_shards:       12
				resources:        {cpus: 4, memory_mb: 12288}
				worker:           "github"
				alternative_shape: {
					worker:       "ax102"
					shards:       1
					resources:    {cpus: 8, memory_mb: 24576}
					duration_sec: 227
					startup_sec:  28
				}
				record_resources: resources
				needs:            ["frontend:build", "plugin_transpiler:build", "nodejs_addons:build", "e2e_build:build", "test_db:template"]
				tasks: [
					{
						name:    "Verify Restored E2E Outputs"
						command: "bash -euo pipefail -c 'if [ ! -f common/hogvm/typescript/dist/.enact-build-key ] && [ -f .enact/state/live-bin/e2e/hogvm-ts-dist/.enact-build-key ]; then mkdir -p common/hogvm/typescript/dist && cp -a .enact/state/live-bin/e2e/hogvm-ts-dist/. common/hogvm/typescript/dist/; fi; for out in frontend/dist frontend/dist/exporter.html frontend/dist/toolbar.js common/plugin_transpiler/dist nodejs/dist/index.js common/replay-headless/dist/player.html common/replay-headless/dist/protocol.js rust/replay-anonymizer-node/dist/index.js rust/replay-anonymizer-node/index.node rust/common/hogvm/node/index.node .enact/state/live-bin/e2e/capture .enact/state/live-bin/e2e/ingestion-consumer .enact/state/live-bin/e2e/personhog-replica .enact/state/live-bin/e2e/personhog-router .enact/state/live-bin/e2e/personhog-leader .enact/state/live-bin/e2e/personhog-identity .enact/state/live-bin/e2e/personhog-publisher .enact/state/live-bin/e2e/personhog-writer .enact/state/live-bin/e2e/personhog-changelog-relay; do test -e \"$out\" || { echo \"missing required E2E output: $out\" >&2; exit 1; }; done'"
						timeout: "2m"
					},
					{
						name:    "Setup E2E Node Dependencies"
						command: "bash -euo pipefail -c 'if [ -n \"${ENACT_FOOTPRINT_DIR:-}\" ] || [ \"${ENACT_E2E_OVERLAP_NODE:-1}\" != \"1\" ]; then exec showcase/scripts/setup_e2e_runner.sh; fi; echo \"setup_e2e_runner.sh: deferred for overlapped launch in run_e2e_tests.sh (Board 323)\" >&2'"
						timeout: "10m"
					},
					{
						name:    "Run Tests"
						command: "ENACT_RECORD=off showcase/scripts/run_e2e_tests.sh @{targets_file}"
						timeout: "60m"
					},
				]
				target_scope: {
					fallback: "none"
					tests:    ["playwright/e2e/**/*.spec.ts", "products/*/frontend/e2e/**/*.spec.ts"]
					not_run: [
						{
							tests: [
								"products/billing/frontend/e2e/billing-usage-api.spec.ts",
								"products/billing/frontend/e2e/organization-billing-api.spec.ts",
							]
							reason: "Opt-in manual billing-service E2E specs gated by RUN_BILLING_E2E (never set by upstream CI)."
						},
						{
							tests: ["playwright/e2e/sql-editor-typing-perf.spec.ts"]
							reason: "Manual SQL editor performance benchmark gated by RUN_PERF_BENCH (never set by upstream CI)."
						},
					]
					rules: [
						// The selector can't vouch for a change to itself.
						{
							match:  [".enact/e2e/**", ".enact/comp_e2e.cue"]
							action: "full_component"
						},
						// It always prints an explicit JSON answer (`{"targets": []}` for no specs);
						// blank, invalid, or missing-base responses fail closed and run every spec.
						{
							match:               ["**"]
							argv:                ["python3", ".enact/e2e/select_e2e_specs.py", "--base={diff_base}", "--", "{changed_files}"]
							authoritative_empty: true
							handles_deleted:     true
						},
					]
				}
			}
		}
		uses: _e2eServices
	}
}
