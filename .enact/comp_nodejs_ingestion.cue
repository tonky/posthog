package replay

import (
	"enact.dev/schema"
)

_nodejsIngestionServices: [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
	{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
	{protocol: schema.#Protocol.Http, target: pipeline.services."seaweedfs-open"},
]

pipeline: components: {
	"nodejs_ingestion": {
		name:             "nodejs_ingestion"
		title:            "PostHog Node.js event ingestion pipelines"
		kind:             "service"
		technology:       "typescript"
		toolchain: node: {
			package_manager: "pnpm"
			workspaces: ["nodejs", "common/replay-headless", "common/replay-shared"]
		}
		environment_file: ".enact/env/nodejs/enve.cue"
		root:             "nodejs"
		depends_on:       ["nodejs_ingestion_core", "test_db"]
		watch_paths: [
			"nodejs/src/ingestion/ingestion-consumer.ts",
			"nodejs/src/ingestion/ingestion-consumer.serial.test.ts",
			"nodejs/src/ingestion/ingestion-consumer.test.ts",
			"nodejs/src/ingestion/ingestion-testing-consumer.ts",
			"nodejs/src/ingestion/__snapshots__/**",
			"nodejs/src/ingestion/api/**",
			"nodejs/src/ingestion/doctor/**",
			"nodejs/src/ingestion/pipelines/ai/**",
			"nodejs/src/ingestion/pipelines/analytics/**",
			"nodejs/src/ingestion/pipelines/clientwarnings/**",
			"nodejs/src/ingestion/pipelines/errortracking/**",
			"nodejs/src/ingestion/pipelines/heatmaps/**",
			"nodejs/src/ingestion/pipelines/metrics/**",
			"nodejs/tests/ingestion/*.ts",
			"nodejs/tests/ingestion/pipelines/clientwarnings/**",
			"nodejs/tests/ingestion/pipelines/heatmaps/**",
			".github/workflows/update-ai-costs.yml",
			".enact/comp_nodejs_ingestion.cue",
		]
		workspace_scope: include: [
			"nodejs", "posthog", "ee", "products/db_routing.yaml", "products/*/backend", "products/*/package.json", "rust", "proto",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli-commands", "tools/hogli",
			"common/hogvm", "common/plugin_transpiler", "common/replay-headless", "common/replay-shared",
			"frontend/src/products.json", "frontend/public/services", "frontend/jest.quarantine.ts",
			".github/scripts/jest-retries.cjs",
			".github/workflows/update-ai-costs.yml",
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
				"nodejs/src/ingestion/*.test.ts",
				"nodejs/src/ingestion/{api,doctor}/**/*.test.ts",
				"nodejs/src/ingestion/pipelines/{ai,analytics,clientwarnings,errortracking,heatmaps,metrics}/**/*.test.ts",
				"nodejs/tests/ingestion/*.test.ts",
				"nodejs/tests/ingestion/pipelines/{clientwarnings,heatmaps}/**/*.test.ts",
			]
			not_run: [
				{tests: ["nodejs/src/ingestion/ingestion-consumer.serial.test.ts"], reason: "Deferred to nodejs_servers (#21) per upstream lane handoff"},
				{tests: ["nodejs/tests/ingestion/flag-evaluations-e2e.test.ts"], reason: "Deferred to nodejs_servers (#21) per upstream lane handoff"},
				{tests: ["nodejs/tests/ingestion/ingestion-e2e.test.ts"], reason: "Deferred to nodejs_servers (#21) per upstream lane handoff"},
				{tests: ["nodejs/tests/ingestion/person-properties-metadata.e2e.test.ts"], reason: "Deferred to nodejs_servers (#21) per upstream lane handoff"},
				{tests: ["nodejs/tests/ingestion/person-updates-e2e.test.ts"], reason: "Deferred to nodejs_servers (#21) per upstream lane handoff"},
				{tests: ["nodejs/tests/ingestion/postgres-parity.test.ts"], reason: "Upstream continue-on-error isolated persons DB test not modeled"},
			]
			default_target: "nodejs/src/ingestion/api nodejs/src/ingestion/doctor nodejs/src/ingestion/pipelines/ai nodejs/src/ingestion/pipelines/analytics nodejs/src/ingestion/pipelines/clientwarnings nodejs/src/ingestion/pipelines/errortracking nodejs/src/ingestion/pipelines/heatmaps nodejs/src/ingestion/pipelines/metrics nodejs/tests/ingestion/pipelines/clientwarnings nodejs/tests/ingestion/pipelines/heatmaps"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command: "../showcase/scripts/run_nodejs_tests.sh --default-target 'nodejs/src/ingestion/api nodejs/src/ingestion/doctor nodejs/src/ingestion/pipelines/ai nodejs/src/ingestion/pipelines/analytics nodejs/src/ingestion/pipelines/clientwarnings nodejs/src/ingestion/pipelines/errortracking nodejs/src/ingestion/pipelines/heatmaps nodejs/src/ingestion/pipelines/metrics nodejs/tests/ingestion/pipelines/clientwarnings nodejs/tests/ingestion/pipelines/heatmaps' @{targets_file}"
				env: NODE_OPTIONS: "--max-old-space-size=2048"
				timeout: "45m"
			}]
		}
		uses: _nodejsIngestionServices
	}
}
