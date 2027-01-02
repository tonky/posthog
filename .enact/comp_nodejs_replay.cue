package replay

import (
	"list"
	"enact.dev/schema"
)

_nodejsReplayServices: [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
	{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
	{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
	{protocol: schema.#Protocol.Http, target: pipeline.services."seaweedfs-open"},
	{protocol: schema.#Protocol.Http, target: pipeline.services.dynamodb},
]

pipeline: components: {
	"nodejs_replay": {
		name:             "nodejs_replay"
		title:            "PostHog Node.js session replay"
		kind:             "service"
		technology:       "typescript"
		toolchain: node: {
			package_manager: "pnpm"
			workspaces: ["nodejs", "common/replay-headless", "common/replay-shared"]
		}
		environment_file: ".enact/env/nodejs-dynamodb/enve.cue"
		root:             "nodejs"
		depends_on:       ["nodejs_ingestion_core", "test_db", "nodejs_addons", "replay_shared", "replay_headless"]
		watch_paths: [
			"nodejs/src/common/utils/request-http2.test.ts",
			"nodejs/src/session-replay/**",
			"nodejs/src/ingestion/pipelines/sessionreplay/**",
			"nodejs/tests/session-replay/**",
			"nodejs/tests/ingestion/pipelines/sessionreplay/**",
			"common/replay-headless/**",
			"showcase/scripts/build_replay_headless.sh",
			".enact/comp_nodejs_replay.cue",
			".enact/env/nodejs-dynamodb/**",
		]
		workspace_scope: include: [
			"nodejs", "posthog", "ee", "products/db_routing.yaml", "products/*/backend", "products/*/package.json", "rust", "proto",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli-commands", "tools/hogli",
			"common/hogvm", "common/plugin_transpiler", "common/replay-headless", "common/replay-shared",
			"frontend/src/products.json", "frontend/public/services", "frontend/jest.quarantine.ts",
			"products/mobile/src/features/replay/web/phonePlayer.generated.replay",
			".github/scripts/jest-retries.cjs",
			"docker", "infra", "showcase/scripts", "patches", "bin", ".enact/env/py",
			".enact/env/nodejs-dynamodb",
		]
		recorder:         "own_linux"
		recorded_by:      ["enact-node"]
		shards:           3
		resources:        {cpus: 3, memory_mb: 3072}
		record_resources: {cpus: 3, memory_mb: 3584}
		target_scope: {
			full_component_paths: list.Concat([_nodeAddonFullComponentPaths, [
				"showcase/scripts/build_replay_headless.sh",
			]])
			tests: [
				"nodejs/src/common/utils/request-http2.test.ts",
				"nodejs/src/session-replay/**/*.test.ts",
				"nodejs/src/ingestion/pipelines/sessionreplay/**/*.test.ts",
				"nodejs/tests/session-replay/**/*.test.ts",
				"nodejs/tests/ingestion/pipelines/sessionreplay/**/*.test.ts",
			]
			incidental_reads: ["rust/ai-research/replay-core-v4-node/package.json", "rust/replay-anonymizer-node/package.json"]
			not_run: [
				{tests: ["nodejs/src/ingestion/pipelines/sessionreplay/ml-mirror-image-scrub-sidecar/**"], reason: "Separate package excluded by modulePathIgnorePatterns in jest.config.shared.js"},
			]
			default_target: "nodejs/src/session-replay nodejs/src/ingestion/pipelines/sessionreplay nodejs/tests/session-replay nodejs/tests/ingestion/pipelines/sessionreplay nodejs/src/common/utils/request-http2.test.ts"
		}
		jobs: test: {
			needs:         ["test_db:template", "nodejs_addons:build", "hogvm:build", "replay_headless:build"]
			parallel_safe: true
			pr_pass_reuse: true
			tasks: [{
				command: "../showcase/scripts/run_nodejs_tests.sh --default-target 'nodejs/src/session-replay nodejs/src/ingestion/pipelines/sessionreplay nodejs/tests/session-replay nodejs/tests/ingestion/pipelines/sessionreplay nodejs/src/common/utils/request-http2.test.ts' @{targets_file}"
				env: {
					NODE_OPTIONS:                  "--max-old-space-size=2048"
					ENACT_REPLAY_HEADLESS_MANAGED: "1"
				}
				timeout: "45m"
			}]
		}
		uses: _nodejsReplayServices
	}
}
