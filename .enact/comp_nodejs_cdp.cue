package replay

import (
	"enact.dev/schema"
)

_nodejsCdpServices: [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
	{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
	{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
	{protocol: schema.#Protocol.Redis, target: pipeline.services."valkey-cluster"},
	{protocol: schema.#Protocol.Http, target: pipeline.services.maildev},
]

pipeline: components: {
	"nodejs_cdp": {
		name:             "nodejs_cdp"
		title:            "PostHog Node.js CDP & AI observability"
		kind:             "service"
		technology:       "typescript"
		// Frontend fixtures and product manifests stay in the checkout for Jest.
		toolchain: node: {
			package_manager: "pnpm"
			workspaces: ["nodejs", "common/plugin_transpiler", "common/replay-headless", "common/replay-shared"]
		}
		environment_file: ".enact/env/nodejs/enve.cue"
		root:             "nodejs"
		depends_on:       ["nodejs_base", "test_db", "nodejs_addons"]
		watch_paths: [
			"nodejs/src/cdp/**",
			"nodejs/src/ai-observability/**",
			".enact/comp_nodejs_cdp.cue",
		]
		workspace_scope: include: [
			"nodejs", "products/*/package.json", "proto",
			"common/hogvm", "common/plugin_transpiler", "common/replay-headless", "common/replay-shared",
			"frontend/src/products.json", "frontend/public/services", "frontend/jest.quarantine.ts",
			"products/mobile/src/features/replay/web/phonePlayer.generated.replay",
			".github/scripts/jest-retries.cjs",
			"showcase/scripts", "patches", "bin", ".enact/env/py",
			".enact/env/nodejs",
		]
		recorder:         "own_linux"
		recorded_by:      ["enact-node"]
		shards:           10
		resources:        {cpus: 3, memory_mb: 4096}
		record_resources: {cpus: 3, memory_mb: 4096}
		target_scope: {
			full_component_paths: _nodeTemplatePaths
			tests: [
				"nodejs/src/{cdp,ai-observability}/**/*.test.ts",
			]
			exclude: [
				"nodejs/src/cdp/services/poison-batch/batch-quarantine-e2e.serial.test.ts",
			]
			not_run: [
				{tests: ["nodejs/src/cdp/dev/**"], reason: "dev-only scripts and benchmarks, never CI tests (jest.config.shared.js)"},
				{
					tests: [
						"nodejs/src/cdp/cdp-api.serial.test.ts",
						"nodejs/src/cdp/consumers/cdp-cyclotron-worker-email.consumer.serial.test.ts",
						"nodejs/src/cdp/hog-transformations/hog-transformer.service.test.ts",
						"nodejs/src/cdp/services/messaging/email.service.test.ts",
					]
					reason: "Deferred to nodejs_servers (#21) per upstream lane handoff"
				},
				{
					tests: [
						"nodejs/src/cdp/intake/intake-batch.serial.test.ts",
						"nodejs/src/cdp/services/cyclotron-v2/cyclotron-v2.test.ts",
						"nodejs/src/cdp/services/invocation-results.service.test.ts",
						"nodejs/src/cdp/services/job-queue/job-queue-postgres-v2.serial.test.ts",
					]
					reason: "O1 pin: Cyclotron Postgres v2 / invocation-results failure at pin (usecases/posthog/LEARNINGS.md)"
				},
			]
			default_target: "nodejs/src/cdp nodejs/src/ai-observability"
		}
		jobs: test: {
			needs:         ["test_db:template", "nodejs_addons:build"]
			pr_pass_reuse: true
			tasks: [{
				command: "../showcase/scripts/run_nodejs_tests.sh --default-target 'nodejs/src/cdp nodejs/src/ai-observability' @{targets_file}"
				env: NODE_OPTIONS: "--max-old-space-size=2048"
				timeout: "45m"
			}]
		}
		uses: _nodejsCdpServices
	}

	"nodejs_cdp_quarantine_core": {
		name:             "nodejs_cdp_quarantine_core"
		title:            "PostHog Node.js CDP batch quarantine (core)"
		kind:             "service"
		technology:       "typescript"
		toolchain: node: {
			package_manager: "pnpm"
			workspaces: ["nodejs", "common/plugin_transpiler", "common/replay-headless", "common/replay-shared"]
		}
		environment_file: ".enact/env/nodejs/enve.cue"
		root:             "nodejs"
		depends_on:       ["nodejs_base", "test_db", "nodejs_addons"]
		watch_paths: [
			"nodejs/src/cdp/services/poison-batch/batch-quarantine-e2e.serial.test.ts",
			".enact/comp_nodejs_cdp.cue",
		]
		workspace_scope: include: [
			"nodejs", "posthog", "ee", "products/db_routing.yaml", "products/*/backend", "products/*/package.json", "rust", "proto",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli-commands", "tools/hogli",
			"common/hogvm", "common/plugin_transpiler", "common/replay-headless", "common/replay-shared",
			"frontend/src/products.json", "frontend/public/services", "frontend/jest.quarantine.ts",
			"products/mobile/src/features/replay/web/phonePlayer.generated.replay",
			".github/scripts/jest-retries.cjs",
			"docker", "infra", "showcase/scripts", "patches", "bin",
			".enact/env/nodejs",
		]
		recorder:         "own_linux"
		recorded_by:      ["enact-node"]
		shards:           1
		resources:        {cpus: 3, memory_mb: 3072}
		record_resources: {cpus: 3, memory_mb: 3584}
		target_scope: {
			full_component_paths: _nodeTemplatePaths
			tests: ["nodejs/src/cdp/services/poison-batch/batch-quarantine-e2e.serial.test.ts"]
			exclude_test_names: "through the hog and dead letter workers"
			default_target:     "nodejs/src/cdp/services/poison-batch/batch-quarantine-e2e.serial.test.ts"
		}
		jobs: test: {
			needs:         ["test_db:template", "nodejs_addons:build"]
			pr_pass_reuse: true
			tasks: [{
				command: "../showcase/scripts/run_nodejs_tests.sh --default-target 'nodejs/src/cdp/services/poison-batch/batch-quarantine-e2e.serial.test.ts' @{targets_file}"
				env: {
					NODE_OPTIONS:                "--max-old-space-size=2048"
					ENACT_JEST_TEST_NAME_PATTERN: "^(?!.*through the hog and dead letter workers)"
				}
				timeout: "45m"
			}]
		}
		uses: _nodejsCdpServices
	}

	"nodejs_cdp_quarantine_hog": {
		name:             "nodejs_cdp_quarantine_hog"
		title:            "PostHog Node.js CDP batch quarantine (hog & DLQ)"
		kind:             "service"
		technology:       "typescript"
		toolchain: node: {
			package_manager: "pnpm"
			workspaces: ["nodejs", "common/plugin_transpiler", "common/replay-headless", "common/replay-shared"]
		}
		environment_file: ".enact/env/nodejs/enve.cue"
		root:             "nodejs"
		depends_on:       ["nodejs_base", "test_db", "nodejs_addons"]
		watch_paths: [
			"nodejs/src/cdp/services/poison-batch/batch-quarantine-e2e.serial.test.ts",
			".enact/comp_nodejs_cdp.cue",
		]
		workspace_scope: include: [
			"nodejs", "posthog", "ee", "products/db_routing.yaml", "products/*/backend", "products/*/package.json", "rust", "proto",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli-commands", "tools/hogli",
			"common/hogvm", "common/plugin_transpiler", "common/replay-headless", "common/replay-shared",
			"frontend/src/products.json", "frontend/public/services", "frontend/jest.quarantine.ts",
			"products/mobile/src/features/replay/web/phonePlayer.generated.replay",
			".github/scripts/jest-retries.cjs",
			"docker", "infra", "showcase/scripts", "patches", "bin",
			".enact/env/nodejs",
		]
		recorder:         "own_linux"
		recorded_by:      ["enact-node"]
		shards:           1
		resources:        {cpus: 3, memory_mb: 3072}
		record_resources: {cpus: 3, memory_mb: 3584}
		target_scope: {
			full_component_paths: _nodeTemplatePaths
			tests:          ["nodejs/src/cdp/services/poison-batch/batch-quarantine-e2e.serial.test.ts"]
			test_names:     "through the hog and dead letter workers"
			default_target: "nodejs/src/cdp/services/poison-batch/batch-quarantine-e2e.serial.test.ts"
		}
		jobs: test: {
			needs:         ["test_db:template", "nodejs_addons:build"]
			pr_pass_reuse: true
			tasks: [{
				command: "../showcase/scripts/run_nodejs_tests.sh --default-target 'nodejs/src/cdp/services/poison-batch/batch-quarantine-e2e.serial.test.ts' @{targets_file}"
				env: {
					NODE_OPTIONS:                "--max-old-space-size=2048"
					ENACT_JEST_TEST_NAME_PATTERN: "through the hog and dead letter workers"
				}
				timeout: "45m"
			}]
		}
		uses: _nodejsCdpServices
	}
}
