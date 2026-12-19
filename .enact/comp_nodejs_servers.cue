package replay

import (
	"enact.dev/schema"
)

_nodejsServerServices: [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
	{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
	{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
	{protocol: schema.#Protocol.Http, target: pipeline.services."seaweedfs-open"},
	{protocol: schema.#Protocol.Redis, target: pipeline.services."valkey-cluster"},
	{protocol: schema.#Protocol.Http, target: pipeline.services.maildev},
]

pipeline: components: {
	"nodejs_servers": {
		name:             "nodejs_servers"
		title:            "PostHog Node.js servers & ingestion e2e"
		kind:             "service"
		technology:       ["typescript", "python"]
		environment_file: ".enact/env/nodejs-rust/enve.cue"
		root:             "."
		depends_on:       ["nodejs_cdp", "nodejs_logs", "nodejs_ingestion", "nodejs_replay", "test_db"]
		watch_paths: [
			"nodejs/src/servers/**",
			"nodejs/src/messaging/**",
			"nodejs/src/schema-check/**",
			"nodejs/tests/*.serial.test.ts",
			"nodejs/tests/scenarios/**",
			".enact/comp_nodejs_servers.cue",
		]
		workspace_scope: include: [
			"nodejs", "posthog", "ee", "products", "rust", "proto",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli-commands", "tools/hogli",
			"common/hogvm", "common/plugin_transpiler", "common/replay-headless", "common/replay-shared",
			"frontend/src/products.json", "frontend/public/services", "frontend/jest.quarantine.ts",
			"products/mobile/src/features/replay/web/phonePlayer.generated.replay",
			".github/scripts/jest-retries.cjs",
			"docker", "infra", "showcase/scripts", "patches", "bin",
			".enact/env/nodejs-rust",
		]
		recorder:         "own_linux"
		recorded_by:      ["enact-node"]
		shards:           2
		resources:        {cpus: 3, memory_mb: 4608}
		record_resources: {cpus: 3, memory_mb: 4608}
		target_scope: {
			tests: [
				"nodejs/src/servers/**/*.test.ts",
				"nodejs/src/messaging/**/*.test.ts",
				"nodejs/src/schema-check/**/*.test.ts",
				"nodejs/tests/*.serial.test.ts",
				"nodejs/tests/scenarios/**/*.test.ts",
			]
			not_run: [{
				tests: [
					"nodejs/tests/scenarios/cloud/host-pooler.test.ts",
					"nodejs/tests/scenarios/cloud/host-prepare.test.ts",
					"nodejs/tests/scenarios/environment/environment.test.ts",
				]
				reason: "O1 pin: cloud/environment scenario harness assumes fixed Postgres/Docker setup (usecases/posthog/LEARNINGS.md)"
			}]
			default_target: "nodejs/src/servers nodejs/src/messaging nodejs/src/schema-check nodejs/tests/scenarios"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command: "showcase/scripts/run_nodejs_tests.sh --default-target 'nodejs/src/servers nodejs/src/messaging nodejs/src/schema-check nodejs/tests/scenarios' @{targets_file}"
				env: NODE_OPTIONS: "--max-old-space-size=2048"
				timeout: "45m"
			}]
		}
		uses: _nodejsServerServices
	}
}
