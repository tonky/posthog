package replay

import (
	"enact.dev/schema"
)

_nodejsLogsServices: [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
	{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
]

pipeline: components: {
	"nodejs_logs": {
		name:             "nodejs_logs"
		title:            "PostHog Node.js logs ingestion"
		kind:             "service"
		technology:       "typescript"
		toolchain: node: {
			package_manager: "pnpm"
			workspaces: ["nodejs"]
		}
		environment_file: ".enact/env/nodejs/enve.cue"
		root:             "nodejs"
		depends_on:       ["nodejs_base", "test_db"]
		watch_paths: [
			"nodejs/src/logs/**",
			"nodejs/tests/logs/**",
			".enact/comp_nodejs_logs.cue",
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
		shards:           1
		resources:        {cpus: 3, memory_mb: 2560}
		record_resources: {cpus: 3, memory_mb: 3072}
		target_scope: {
			full_component_paths: _nodeFullComponentPaths
			tests: [
				"nodejs/{src,tests}/logs/**/*.test.ts",
			]
			default_target: "nodejs/src/logs nodejs/tests/logs"
		}
		jobs: test: {
			needs:         ["test_db:template", "hogvm:build"]
			parallel_safe: true
			pr_pass_reuse: true
			tasks: [{
				command: "../showcase/scripts/run_nodejs_tests.sh --default-target 'nodejs/src/logs nodejs/tests/logs' @{targets_file}"
				env: NODE_OPTIONS: "--max-old-space-size=2048"
				timeout: "45m"
			}]
		}
		uses: _nodejsLogsServices
	}
}
