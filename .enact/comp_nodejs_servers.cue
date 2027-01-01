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
		technology:       "typescript"
		toolchain: node: {
			package_manager: "pnpm"
			workspaces: ["nodejs"]
		}
		environment_file: ".enact/env/nodejs/enve.cue"
		root:             "nodejs"
		depends_on:       ["nodejs_cdp", "nodejs_logs", "nodejs_ingestion", "nodejs_replay", "test_db", "nodejs_addons"]
		watch_paths: [
			"nodejs/src/servers/**",
			"nodejs/src/messaging/**",
			"nodejs/src/schema-check/**",
			"nodejs/tests/*.serial.test.ts",
			"nodejs/tests/scenarios/**",
			"tools/deploy-requirements/**",
			"rust/behavioral_cohorts_migrations/**",
			"rust/cyclotron-node-migrations/**",
			".enact/comp_nodejs_servers.cue",
		]
		workspace_scope: include: [
			"nodejs", "posthog", "ee", "products/db_routing.yaml", "products/*/backend", "products/*/package.json", "rust", "proto",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli-commands", "tools/hogli", "tools/deploy-requirements",
			"common/hogvm", "common/plugin_transpiler", "common/replay-headless", "common/replay-shared",
			"frontend/src/products.json", "frontend/public/services", "frontend/jest.quarantine.ts",
			"products/mobile/src/features/replay/web/phonePlayer.generated.replay",
			".github/scripts/jest-retries.cjs",
			"docker", "infra", "showcase/scripts", "patches", "bin", ".enact/env/py",
			".enact/env/nodejs",
		]
		recorder:         "own_linux"
		recorded_by:      ["enact-node"]
		shards:           1
		resources:        {cpus: 3, memory_mb: 3072}
		record_resources: {cpus: 3, memory_mb: 3584}
		target_scope: {
			full_component_paths: _nodeAddonFullComponentPaths
			tests: [
				"nodejs/src/servers/**/*.test.ts",
				"nodejs/src/messaging/**/*.test.ts",
				"nodejs/src/schema-check/**/*.test.ts",
				"nodejs/tests/*.serial.test.ts",
				"nodejs/tests/scenarios/**/*.test.ts",
			]
			incidental_reads: ["rust/replay-anonymizer-node/package.json"]
			not_run: [
				{
					tests:  ["nodejs/tests/scenarios/**"]
					reason: "O1 pin: cloud/Docker/VictoriaMetrics/.flox scenario harnesses excluded"
				},
				{
					tests:  ["nodejs/tests/server.serial.test.ts"]
					reason: "O1 pin: Cyclotron Postgres v2 email-queue failure matching nodejs_cdp not_run"
				},
			]
			default_target: "nodejs/src/servers nodejs/src/messaging nodejs/src/schema-check"
		}
		jobs: test: {
			needs:         ["test_db:template", "nodejs_addons:build", "hogvm:build"]
			parallel_safe: true
			pr_pass_reuse: true
			tasks: [{
				command: "../showcase/scripts/run_nodejs_tests.sh --default-target 'nodejs/src/servers nodejs/src/messaging nodejs/src/schema-check' @{targets_file}"
				env: NODE_OPTIONS: "--max-old-space-size=2048"
				timeout: "45m"
			}]
		}
		uses: _nodejsServerServices
	}
}
