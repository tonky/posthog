package replay

import (
	"enact.dev/schema"
)

_nodejsIngestionCoreServices: [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
	{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
]

pipeline: components: {
	"nodejs_ingestion_core": {
		name:             "nodejs_ingestion_core"
		title:            "PostHog Node.js ingestion framework & common steps"
		kind:             "service"
		technology:       "typescript"
		toolchain: node: {
			package_manager: "pnpm"
			workspaces: ["nodejs", "common/replay-headless", "common/replay-shared"]
		}
		environment_file: ".enact/env/nodejs/enve.cue"
		root:             "nodejs"
		depends_on:       ["nodejs_base", "test_db"]
		watch_paths: [
			"nodejs/src/ingestion/framework/**",
			"nodejs/src/ingestion/common/**",
			"nodejs/src/ingestion/config.ts",
			"nodejs/src/ingestion/pipelines/sessionreplay/{config,constants}.ts",
			"nodejs/src/ingestion/pipelines/sessionreplay/shared/constants.ts",
			"nodejs/src/ingestion/pipelines/sessionreplay/shared/outputs/producer-config.ts",
			"nodejs/src/ingestion/pipelines/errortracking/config.ts",
			"nodejs/src/ingestion/pipelines/metrics/config.ts",
			"nodejs/src/ingestion/pipelines/metrics/outputs/producers.ts",
			"nodejs/tests/ingestion/framework/**",
			"nodejs/tests/ingestion/common/**",
			".enact/comp_nodejs_ingestion_core.cue",
		]
		workspace_scope: include: [
			"nodejs", "posthog", "ee", "products/db_routing.yaml", "products/*/backend", "products/*/package.json", "rust", "proto",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli-commands", "tools/hogli",
			"common/hogvm", "common/plugin_transpiler", "common/replay-headless", "common/replay-shared",
			"frontend/src/products.json", "frontend/public/services", "frontend/jest.quarantine.ts",
			".github/scripts/jest-retries.cjs",
			"docker", "infra", "showcase/scripts", "patches", "bin", ".enact/env/py",
			".enact/env/nodejs",
		]
		recorder:         "own_linux"
		recorded_by:      ["enact-node"]
		shards:           2
		resources:        {cpus: 3, memory_mb: 2560}
		record_resources: {cpus: 3, memory_mb: 3072}
		target_scope: {
			full_component_paths: _nodeTemplatePaths
			tests: [
				"nodejs/src/ingestion/{framework,common}/**/*.test.ts",
				"nodejs/tests/ingestion/{framework,common}/**/*.test.ts",
			]
			not_run: [
				{tests: ["nodejs/tests/ingestion/framework/batching-pipeline.integration.test.ts"], reason: "Deferred to nodejs_ingestion (#18) per upstream lane handoff"},
				{tests: ["nodejs/src/ingestion/common/steps/event-processing/hog-transform-event-step.test.ts"], reason: "Deferred to nodejs_servers (#21) per upstream lane handoff"},
			]
			default_target: "nodejs/src/ingestion/framework nodejs/src/ingestion/common nodejs/tests/ingestion/framework nodejs/tests/ingestion/common"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command: "../showcase/scripts/run_nodejs_tests.sh --default-target 'nodejs/src/ingestion/framework nodejs/src/ingestion/common nodejs/tests/ingestion/framework nodejs/tests/ingestion/common' @{targets_file}"
				env: NODE_OPTIONS: "--max-old-space-size=2048"
				timeout: "45m"
			}]
		}
		uses: _nodejsIngestionCoreServices
	}
}
