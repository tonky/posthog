package replay

import (
	"list"
	"enact.dev/schema"
)

// jest.config.shared.js names frontend/jest.quarantine.ts and .github/scripts/jest-retries.cjs.
// nodejs/tests/scenarios/cloud/host-bootstrap.sh reads .flox/env/on-activate.sh for POSTHOG_HOSTS.
_nodejsCone: list.Concat([
	[
		"posthog", "ee", "bin/turbo", "tools/hogli-commands", "tools/hogli",
		"packages/owners-yaml", "packages/personhog-proto",
		"common/hogvm", "common/plugin_transpiler", "common/replay-headless", "common/replay-shared",
		"products/__init__.py", "products/db_routing.yaml",
		"products/ai_observability/shared", "products/experiments/stats", "products/data_warehouse/dags",
		"products/mcp_analytics/shared/ai_labs.json",
		"frontend/src/products.json", "products/canvas/packages/canvas_builder/manifest.json",
		"products/mobile/src/features/replay/web/phonePlayer.generated.replay",
		"nodejs", "rust", "proto", "frontend/public/services",
		"frontend/jest.quarantine.ts", ".github/scripts/jest-retries.cjs",
		".flox/env/on-activate.sh", "docker", "infra", "tools/deploy-requirements",
	],
	[for p in _productBackendDirs {"products/\(p)/backend"}],
])

_nodejsLogsServices: [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
	{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
]

_nodejsIngestionServices: list.Concat([_nodejsLogsServices, [
	{protocol: schema.#Protocol.Http, target: pipeline.services["seaweedfs-open"]},
]])

_nodejsReplayServices: list.Concat([_nodejsLogsServices, [
	{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
	{protocol: schema.#Protocol.Http, target: pipeline.services["seaweedfs-open"]},
	{protocol: schema.#Protocol.Http, target: pipeline.services.dynamodb},
]])

_nodejsCdpServices: list.Concat([_nodejsLogsServices, [
	{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
	{protocol: schema.#Protocol.Redis, target: pipeline.services["valkey-cluster"]},
	{protocol: schema.#Protocol.Http, target: pipeline.services.maildev},
]])

_nodejsServerServices: list.Concat([_nodejsCdpServices, [
	{protocol: schema.#Protocol.Http, target: pipeline.services["seaweedfs-open"]},
]])

_nodejsServices: list.Concat([_nodejsReplayServices, [
	{protocol: schema.#Protocol.Redis, target: pipeline.services["valkey-cluster"]},
	{protocol: schema.#Protocol.Http, target: pipeline.services.maildev},
]])

_nodejsOtherSuiteTests: [
	"nodejs/src/**/*.test.ts",
	"nodejs/tests/ingestion/**/*.test.ts",
	"nodejs/tests/logs/**/*.test.ts",
	"nodejs/tests/scenarios/**/*.test.ts",
	"nodejs/tests/session-replay/**/*.test.ts",
	"nodejs/tests/*.test.ts",
]

// Per-suite test globs used to declare sibling-suite `incidental_reads` so Jest's HasteMap
// crawl does not pull unrelated Node.js suites into reach attribution or `read_inputs` hashing.
_nodejsBaseCommonTests: ["nodejs/src/common/**/*.test.ts"]
_nodejsBaseMiscTests: [
	"nodejs/tests/{config,utils}.test.ts",
	"nodejs/tests/{helpers,utils}/**/*.test.ts",
]
_nodejsBaseTests: list.Concat([_nodejsBaseCommonTests, _nodejsBaseMiscTests])
_nodejsIngestionCoreTests: [
	"nodejs/src/ingestion/{framework,common}/**/*.test.ts",
	"nodejs/tests/ingestion/{framework,common}/**/*.test.ts",
]
_nodejsIngestionTests: [
	"nodejs/src/ingestion/*.test.ts",
	"nodejs/src/ingestion/{api,doctor}/**/*.test.ts",
	"nodejs/src/ingestion/pipelines/{ai,analytics,clientwarnings,errortracking,heatmaps,metrics}/**/*.test.ts",
	"nodejs/tests/ingestion/*.test.ts",
	"nodejs/tests/ingestion/pipelines/{clientwarnings,heatmaps}/**/*.test.ts",
	"nodejs/tests/service-e2e/personhog-shadow-parity.serial.test.ts",
]
_nodejsReplayTests: [
	"nodejs/src/session-replay/**/*.test.ts",
	"nodejs/src/ingestion/pipelines/sessionreplay/**/*.test.ts",
	"nodejs/tests/session-replay/**/*.test.ts",
	"nodejs/tests/ingestion/pipelines/sessionreplay/**/*.test.ts",
]
_nodejsCdpTests: [
	"nodejs/src/{cdp,ai-observability}/**/*.test.ts",
]
_nodejsLogsTests: [
	"nodejs/{src,tests}/logs/**/*.test.ts",
]
_nodejsServersTests: [
	"nodejs/src/servers/**/*.test.ts",
	"nodejs/src/messaging/**/*.test.ts",
	"nodejs/src/schema-check/**/*.test.ts",
	"nodejs/tests/*.serial.test.ts",
	"nodejs/tests/scenarios/**/*.test.ts",
]
_nodejsRustE2eTests: [
	"nodejs/tests/service-e2e/rust-ingestion-consumer.serial.test.ts",
]

_nodejsSuites: [
	"nodejs", "nodejs_base", "nodejs_ingestion_core", "nodejs_ingestion",
	"nodejs_replay", "nodejs_cdp", "nodejs_logs", "nodejs_servers",
]

pipeline: caches: {
	"nodejs-turbo-build": {
		name:             "Node.js Turbo build cache (@posthog/hogvm + @posthog/replay-headless)"
		paths:            [".turbo/cache"]
		version:          "1"
		scope:            "shared"
		host:             true
		arch_independent: true
		cache_pack:       true
		optional:         true
		refresh:          "rolling"
		key: [
			"package.json",
			"pnpm-lock.yaml",
			"turbo.json",
			"common/hogvm/typescript/src/**",
			"common/hogvm/typescript/package.json",
			"common/hogvm/typescript/tsconfig.json",
			"common/hogvm/typescript/tsconfig.build.json",
			"common/replay-headless/src/**",
			"common/replay-headless/package.json",
			"common/replay-headless/tsconfig.json",
			"common/replay-headless/build.mjs",
		]
		used_by: {
			components: list.Concat([_nodejsSuites, ["frontend"]])
			jobs:       [pipeline.#jobs.build, pipeline.#jobs.test, pipeline.#jobs.typecheck, pipeline.#jobs.rust_ingestion_e2e]
		}
	}
}

_nodejsArea: {
	technology: ["typescript", "python"]
	root:       "."
	shards:      int | *1
	recorder:         "own_linux"
	recorded_by:      ["enact-node"]
	resources:        {cpus: 3, memory_mb: int | *3072}
	record_resources: resources
	target_scope?: {
		default_target?: string
	}
	jobs: test: {
		needs:         ["test_db:template"]
		pr_pass_reuse: true
		tasks: [{
			command: [
				if target_scope != _|_ && target_scope.default_target != _|_ {
					"showcase/scripts/run_nodejs_tests.sh --default-target '\(target_scope.default_target)' @{targets_file}"
				},
				"showcase/scripts/run_nodejs_tests.sh @{targets_file}",
			][0]
			timeout: "90m"
		}]
	}
	uses: [..._] | *_nodejsServices
}

pipeline: components: {
	"nodejs_env": {
		name:            "nodejs_env"
		title:           "PostHog Node.js suites' environment"
		technology:      "shell"
		root:            "."
		depends_on:      ["js-root", "test_env", "test_db", "test_quarantine", "build_once", "nodejs_harness"]
		workspace_scope: include: _nodejsCone
		watch_paths: list.Concat([[
			".enact/env/nodejs/**",
			".enact/env/nodejs-rust/**",
			"common/replay-headless/**",
			"common/replay-shared/src/**",
			"common/replay-shared/package.json",
			"common/plugin_transpiler/**",
			"rust/replay-anonymizer/**",
			"rust/replay-anonymizer-node/**",
			"rust/common/hogvm/**",
			"common/hogvm/typescript/src/**",
			"common/hogvm/typescript/{package.json,tsconfig.json,tsconfig.build.json}",
			"rust/common/ingestion_warnings/*.json",
			"posthog/clickhouse/**",
			"posthog/plugins/**",
			"posthog/cdp/filter_globals.json",
			"infra/maildev/**",
		], _rustWorkspaceEveryCrate, _djangoMigrations])
	}
	"nodejs_base": _nodejsArea & {
		name:             "nodejs_base"
		title:            "PostHog Node.js shared core (common, helpers, configs)"
		environment_file: ".enact/env/nodejs/enve.cue"
		depends_on:       ["nodejs_env"]
		watch_paths: [
			"nodejs/*",
			"nodejs/{assets,bin,sql}/**",
			"nodejs/src/*.yaml",
			"nodejs/src/{capabilities,lifecycle,plugin-scaffold,types}.ts",
			"nodejs/src/common/**",
			"nodejs/src/ai-observability/config.ts",
			"nodejs/src/cdp/{config,types}.ts",
			"nodejs/src/cdp/outputs/producers.ts",
			"nodejs/src/cdp/schema/{cyclotron,hogflow,pushNotification}.ts",
			"nodejs/src/cdp/services/hogflows/transactional-email.ts",
			"nodejs/src/cdp/services/managers/{integration-manager.service,integration-source,postgres-integration-source}.ts",
			"nodejs/src/cdp/services/messaging/{attachment-store,in-flight-registry,message-estimate}.ts",
			"nodejs/src/cdp/utils/{encryption-utils,hog-error-classification,integration-reference,jwt-utils,rebuildable-inputs}.ts",
			"nodejs/src/ingestion/common/outputs/producers.ts",
			"nodejs/src/logs/{config,internal-logs,internal-logs-producer}.ts",
			"nodejs/src/logs/outputs/producers.ts",
			"nodejs/src/servers/base-server.ts",
			"nodejs/tests/{config,utils}.test.ts",
			"nodejs/tests/{assets,fixtures,utils}/**",
			"nodejs/tests/helpers/{clickhouse,compression,database-guard,database-guard.test,event-headers,expectations,fake-ses,hog-invocation-results,kafka-message,kafka,metrics,mock-ingestion-outputs,person,pin-date,pipeline-event,plugin-event,promises,quota-limits,raw-event,recording-ingestion-outputs,redis,service-process,snapshots,snapshots.test,sql,team,tls,truth}.ts",
			"nodejs/tests/helpers/mocks/{consumer.mock,date.mock,producer.mock,producer.spy,request.mock}.ts",
		]
		target_scope: {
			tests: [
				"nodejs/src/common/**/*.test.ts",
				"nodejs/tests/{config,utils}.test.ts",
				"nodejs/tests/{helpers,utils}/**/*.test.ts",
			]
			handoff: [
				{to: "nodejs_replay", tests: ["nodejs/src/common/kafka/consumer/consumer-v2.test.ts", "nodejs/src/common/utils/request-http2.test.ts"]},
				{to: "nodejs_servers", tests: ["nodejs/src/common/api/router.test.ts"]},
			]
			not_run: [
				{
					tests:  ["nodejs/src/common/personhog/personhog-postgres-parity.serial.test.ts"]
					reason: "ci-nodejs.yml's postgres-parity step (continue-on-error, on an isolated persons database) isn't modeled"
				},
				{
					tests:  ["nodejs/src/common/utils/geoip-live.test.ts"]
					reason: "master-only live-database canary for bin/download-mmdb (describe.skip unless GEOIP_LIVE_TEST=1); PR tests use pinned fixture in jest.setup.env.ts (049-sol, 050-opus)"
				},
			]
		}
	}
	"nodejs_ingestion_core": _nodejsArea & {
		name:             "nodejs_ingestion_core"
		title:            "PostHog Node.js ingestion framework & common steps"
		environment_file: ".enact/env/nodejs/enve.cue"
		depends_on:       ["nodejs_base"]
		watch_paths: [
			"nodejs/src/ingestion/{framework,common}/**",
			"nodejs/src/ingestion/config.ts",
			"nodejs/src/ingestion/pipelines/sessionreplay/{config,constants}.ts",
			"nodejs/src/ingestion/pipelines/sessionreplay/shared/constants.ts",
			"nodejs/src/ingestion/pipelines/sessionreplay/shared/outputs/producer-config.ts",
			"nodejs/src/ingestion/pipelines/errortracking/config.ts",
			"nodejs/src/ingestion/pipelines/metrics/config.ts",
			"nodejs/src/ingestion/pipelines/metrics/outputs/producers.ts",
			"nodejs/tests/ingestion/{framework,common}/**",
			"nodejs/tests/helpers/{ingestion-e2e,mock-pipeline,tophog}.ts",
		]
		target_scope: {
			tests: ["nodejs/src/ingestion/{framework,common}/**/*.test.ts", "nodejs/tests/ingestion/{framework,common}/**/*.test.ts"]
			handoff: [
				{to: "nodejs_ingestion", tests: ["nodejs/tests/ingestion/framework/batching-pipeline.integration.test.ts"]},
				{to: "nodejs_servers", tests: ["nodejs/src/ingestion/common/steps/event-processing/hog-transform-event-step.test.ts"]},
			]
		}
	}
	"nodejs_ingestion": _nodejsArea & {
		name:             "nodejs_ingestion"
		title:            "PostHog Node.js event ingestion pipelines"
		environment_file: ".enact/env/nodejs/enve.cue"
		depends_on:       ["nodejs_ingestion_core"]
		watch_paths: [
			"nodejs/src/ingestion/*.ts",
			"nodejs/src/ingestion/{__snapshots__,api,doctor}/**",
			"nodejs/src/ingestion/pipelines/{ai,analytics,clientwarnings,errortracking,heatmaps,metrics}/**",
			"nodejs/tests/ingestion/*.ts",
			"nodejs/tests/ingestion/pipelines/{clientwarnings,heatmaps}/**",
			"nodejs/tests/service-e2e/personhog-shadow-parity.serial.test.ts",
			"nodejs/src/logs/services/unknown-token-recorder.ts",
			"nodejs/tests/helpers/ingestion-outputs.ts",
			".github/workflows/update-ai-costs.yml",
		]
		// 5 ingestion services: postgres, redis, clickhouse, kafka, seaweedfs-open (drops unused seaweedfs, dynamodb, valkey-cluster, maildev).
		uses: _nodejsIngestionServices
		target_scope: {
			tests: [
				"nodejs/src/ingestion/*.test.ts",
				"nodejs/src/ingestion/{api,doctor}/**/*.test.ts",
				"nodejs/src/ingestion/pipelines/{ai,analytics,clientwarnings,errortracking,heatmaps,metrics}/**/*.test.ts",
				"nodejs/tests/ingestion/*.test.ts",
				"nodejs/tests/ingestion/pipelines/{clientwarnings,heatmaps}/**/*.test.ts",
				"nodejs/tests/service-e2e/personhog-shadow-parity.serial.test.ts",
			]
			handoff: [{
				to: "nodejs_servers"
				tests: [
					"nodejs/src/ingestion/ingestion-consumer.serial.test.ts",
					"nodejs/tests/ingestion/{flag-evaluations-e2e,ingestion-e2e,person-properties-metadata.e2e,person-updates-e2e}.test.ts",
				]
			}]
			not_run: [
				{tests: ["nodejs/tests/ingestion/postgres-parity.test.ts"], reason: "ci-nodejs.yml's postgres-parity step (continue-on-error, on an isolated persons database) isn't modeled"},
				{tests: ["nodejs/tests/service-e2e/personhog-shadow-parity.serial.test.ts"], reason: "no upstream workflow runs it (the lanes ignore service-e2e)"},
			]
		}
	}
	"nodejs_replay": _nodejsArea & {
		name:             "nodejs_replay"
		title:            "PostHog Node.js session replay"
		// Slim Node.js + Rust env (drops Playwright/GTK4/Mesa/FFmpeg/Azurite/Go/JDK17 from root enve.cue) while keeping cargo for cold native-addon misses.
		environment_file: ".enact/env/nodejs-rust/enve.cue"
		depends_on:       ["nodejs_ingestion_core"]
		watch_paths: [
			"nodejs/src/session-replay/**",
			"nodejs/src/ingestion/pipelines/sessionreplay/**",
			"nodejs/tests/session-replay/**",
			"nodejs/tests/ingestion/pipelines/sessionreplay/**",
			"nodejs/tests/helpers/ml-mirror-staged-batch.ts",
		]
		shards:    2
		// Measured 3.00 GiB nonreclaim peak (1.85 GB task peak) on PR #151; 7 replay services (drops CDP-only valkey-cluster & maildev) quantize to c3m8g even under the uncalibrated multi-service floor, unlocking l7.
		resources: {cpus: 3, memory_mb: 2048}
		uses:      _nodejsReplayServices
		jobs: test: tasks: [{env: NODE_OPTIONS: "--max-old-space-size=2048"}]
		target_scope: {
			tests: _nodejsReplayTests
			// Jest's HasteMap crawl reads unrelated Node.js test files; exclude sibling suites
			// (keeping nodejs_replay's own tests and nodejs_base handoffs under nodejs/src/common/).
			incidental_reads: list.Concat([
				_nodejsBaseMiscTests,
				_nodejsIngestionCoreTests,
				_nodejsIngestionTests,
				_nodejsCdpTests,
				_nodejsLogsTests,
				_nodejsServersTests,
				_nodejsRustE2eTests,
			])
			handoff: [{to: "nodejs_servers", tests: ["nodejs/src/ingestion/pipelines/sessionreplay/ai-research/image-fetch-v4/v4-lane.test.ts"]}]
			not_run: [{
				tests:  ["nodejs/src/ingestion/pipelines/sessionreplay/ml-mirror-image-scrub-sidecar/**"]
				reason: "a package of its own the plugin server's jest leaves out (modulePathIgnorePatterns), and no upstream workflow runs its jest"
			}]
		}
	}
	"nodejs_cdp": _nodejsArea & {
		name:             "nodejs_cdp"
		title:            "PostHog Node.js CDP & AI observability"
		// Slim Node.js + Rust env (drops Playwright/GTK4/Mesa/FFmpeg/Azurite/Go/JDK17 from root enve.cue) while keeping cargo for cold native-addon misses.
		environment_file: ".enact/env/nodejs-rust/enve.cue"
		depends_on: ["nodejs_base"]
		watch_paths: [
			"nodejs/src/{cdp,ai-observability}/**",
			"nodejs/src/logs/{attribute-value,ingestion-otel-metrics,log-body-parse,log-pii-scrub,log-record-avro,log-record-size}.ts",
			"nodejs/src/logs/metrics-rules/{compile-metric-rules,tally}.ts",
			"nodejs/src/logs/pipeline/log-processing-pipeline.ts",
			"nodejs/src/logs/sampling/{compile-rules,evaluate,filter-group-match,property-filter-match}.ts",
			"nodejs/src/logs/transformations/hog-log-exec.ts",
			"nodejs/tests/helpers/cdp.ts",
			"nodejs/tests/helpers/mocks/job-queue.mock.ts",
		]
		shards: 2
		// Measured 3.17 GiB nonreclaim peak (1897.4 MB task peak); 7 CDP services (drops replay-only seaweedfs-open & dynamodb) quantize to c3m8g even under the uncalibrated multi-service floor (3584 + 6*512 + 1024 = 7680M -> 8G), unlocking l7.
		resources: {cpus: 3, memory_mb: 2048}
		uses:      _nodejsCdpServices
		jobs: test: tasks: [{env: NODE_OPTIONS: "--max-old-space-size=2048"}]
		target_scope: {
			tests: _nodejsCdpTests
			// Jest's HasteMap crawl reads unrelated Node.js test files; exclude sibling suites.
			incidental_reads: list.Concat([
				_nodejsBaseTests,
				_nodejsIngestionCoreTests,
				_nodejsIngestionTests,
				_nodejsReplayTests,
				_nodejsLogsTests,
				_nodejsServersTests,
				_nodejsRustE2eTests,
			])
			handoff: [{to: "nodejs_servers", tests: [
				"nodejs/src/cdp/cdp-api.serial.test.ts",
				"nodejs/src/cdp/consumers/cdp-cyclotron-worker-email.consumer.serial.test.ts",
				"nodejs/src/cdp/hog-transformations/hog-transformer.service.test.ts",
				"nodejs/src/cdp/services/messaging/email.service.test.ts",
			]}]
			not_run: [
				{tests: ["nodejs/src/cdp/dev/**"], reason: "dev-only scripts and benchmarks, never CI tests (jest.config.shared.js)"},
				{
					tests: [
						"nodejs/src/cdp/intake/intake-batch.serial.test.ts",
						"nodejs/src/cdp/services/cyclotron-v2/cyclotron-v2.test.ts",
						"nodejs/src/cdp/services/invocation-results.service.test.ts",
						"nodejs/src/cdp/services/job-queue/job-queue-postgres-v2.serial.test.ts",
					]
					reason: "O1 pin: Cyclotron Postgres v2 / invocation-results failure at pin; revisit on next pin bump (usecases/posthog/LEARNINGS.md)"
				},
			]
		}
	}
	"nodejs_logs": _nodejsArea & {
		name:             "nodejs_logs"
		title:            "PostHog Node.js logs ingestion"
		environment_file: ".enact/env/nodejs/enve.cue"
		depends_on:       ["nodejs_cdp", "nodejs_ingestion_core"]
		watch_paths: ["nodejs/src/logs/**", "nodejs/tests/logs/**"]
		// Measured 3.56 GiB nonreclaim peak (1606.6 MB task peak) with all 9 services; logs tests only use postgres, redis, clickhouse, kafka (drops CDP/replay-only services -> c3m8g, unlocking l7).
		resources: {cpus: 3, memory_mb: 2048}
		uses:      _nodejsLogsServices
		jobs: test: tasks: [{env: NODE_OPTIONS: "--max-old-space-size=2048"}]
		target_scope: {
			tests: _nodejsLogsTests
			// Jest's HasteMap crawl reads unrelated Node.js test files; exclude sibling suites.
			incidental_reads: list.Concat([
				_nodejsBaseTests,
				_nodejsIngestionCoreTests,
				_nodejsIngestionTests,
				_nodejsReplayTests,
				_nodejsCdpTests,
				_nodejsServersTests,
				_nodejsRustE2eTests,
			])
			default_target: "nodejs/src/logs nodejs/tests/logs"
		}
	}
	"nodejs_servers": _nodejsArea & {
		name:             "nodejs_servers"
		title:            "PostHog Node.js servers & ingestion e2e"
		// Slim Node.js + Rust env (drops Playwright/GTK4/Mesa/FFmpeg/Azurite/Go/JDK17 from root enve.cue) while keeping cargo for cold native-addon misses.
		environment_file: ".enact/env/nodejs-rust/enve.cue"
		depends_on:       ["nodejs_cdp", "nodejs_logs", "nodejs_ingestion", "nodejs_replay"]
		watch_paths: [
			"nodejs/src/servers/**",
			"nodejs/src/{index,server}.ts",
			"nodejs/src/messaging/**",
			"nodejs/src/schema-check/**",
			"nodejs/tests/*.serial.test.ts",
			"nodejs/tests/scenarios/**",
			".flox/env/on-activate.sh",
		]
		// Measured 3.14 GiB nonreclaim peak on PR #162; 8 server services (drops replay-only dynamodb) quantize to c3m8g even under the uncalibrated multi-service floor (3584 + 7*512 + 1024 = 8192M -> 8G), unlocking l7.
		resources: {cpus: 3, memory_mb: 2048}
		uses:      _nodejsServerServices
		jobs: test: tasks: [{env: NODE_OPTIONS: "--max-old-space-size=2048"}]
		target_scope: {
			tests: _nodejsServersTests
			// Jest's HasteMap crawl reads unrelated Node.js test files; exclude sibling suites
			// without matching any test handed off to nodejs_servers.
			incidental_reads: list.Concat([
				_nodejsBaseMiscTests,
				[
					"nodejs/src/ingestion/framework/**/*.test.ts",
					"nodejs/tests/ingestion/{framework,common}/**/*.test.ts",
					"nodejs/src/ingestion/{api,doctor}/**/*.test.ts",
					"nodejs/src/ingestion/pipelines/{ai,analytics,clientwarnings,errortracking,heatmaps,metrics}/**/*.test.ts",
					"nodejs/tests/ingestion/pipelines/{clientwarnings,heatmaps}/**/*.test.ts",
					"nodejs/tests/service-e2e/personhog-shadow-parity.serial.test.ts",
					"nodejs/src/session-replay/**/*.test.ts",
					"nodejs/tests/session-replay/**/*.test.ts",
					"nodejs/tests/ingestion/pipelines/sessionreplay/**/*.test.ts",
					"nodejs/src/ai-observability/**/*.test.ts",
				],
				_nodejsLogsTests,
				_nodejsRustE2eTests,
				[
					".gitignore",
					"nodejs/.gitignore",
					"nodejs/src/ingestion/pipelines/sessionreplay/ml-mirror-image-scrub-sidecar/.gitignore",
				],
			])
			not_run: [{
				tests: [
					"nodejs/tests/scenarios/cloud/host-pooler.test.ts",
					"nodejs/tests/scenarios/cloud/host-prepare.test.ts",
					"nodejs/tests/scenarios/environment/environment.test.ts",
				]
				reason: "O1 pin: cloud/environment scenario harness assumes fixed Postgres/Docker setup; revisit on next pin bump (usecases/posthog/LEARNINGS.md)"
			}]
		}
	}
	"nodejs_lint": {
		name:             "nodejs_lint"
		title:            "PostHog Node.js format & lint"
		technology:       "typescript"
		environment_file: ".enact/env/js/enve.cue"
		root:             "nodejs"
		depends_on:       ["js-root"]
		workspace_scope: include: [
			"nodejs", "package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "patches",
			"frontend/jest.quarantine.ts", ".github/scripts/jest-retries.cjs",
			"products/messaging/backend/tests/fixtures",
			"posthog/security/crosslang/oob_domains.json",
			"products/ai_observability/shared/crosslang/ai_event_limits.json",
			"rust/common/cookieless/src/test_cases.json",
			"posthog/models/flag_evaluations/crosslang/flag_evaluations.json",
			".github/workflows/update-ai-costs.yml",
			"rust/common/ingestion_warnings/capture_envelope.fixture.json",
		]
		jobs: {
			fmt: {
				services: false
				tasks: [{command: "pnpm exec prettier --check --ignore-unknown --no-error-on-unmatched-pattern {relative_changed_files}", filter: include: ["nodejs/**"]}]
			}
			lint: {
				services: false
				// Measured 1019 MB peak, 4.0c sustained vs 1.0c default on PR #162.
				resources: {cpus: 4, memory_mb: 2048}
				tasks: [{command: "pnpm exec eslint {relative_changed_files} && pnpm exec oxlint -c .oxlintrc.nodejs.json --no-error-on-unmatched-pattern {relative_changed_files}", filter: include: ["nodejs/**/*.{ts,tsx,js,mjs,cjs}"]}]
			}
		}
	}
	"nodejs": {
		name:             "nodejs"
		title:            "PostHog Node.js Ingestion & Plugin Server"
		technology:       ["typescript", "python", "rust"]
		// Slim Node.js + Rust env: rust_ingestion_e2e compiles rust/ingestion-consumer with Node and _nodejsServices without pulling Playwright/GTK4/Mesa/Azurite.
		// Keep `root: "."` (all `nodejs/**` files are owned by `nodejs_lint`) so `nodejs/**/*.test.ts`
		// edits in `nodejs_*` suites do not directly trigger `nodejs:build` or `nodejs:rust_ingestion_e2e`.
		environment_file: ".enact/env/nodejs-rust/enve.cue"
		root:             "."
		cargo: workspace: "rust"
		depends_on:       ["nodejs_servers", "proto", "test_db"]
		workspace_scope: include: list.Concat([_nodejsCone, [".github/workflows/update-ai-costs.yml"]])
		watch_paths: list.Concat([_nodejsSrcNonTest, [
			"nodejs/tests/service-e2e/rust-ingestion-consumer.serial.test.ts",
			"rust/ingestion-consumer/**",
			"rust/ingestion-worker-proto/**",
			"rust/common/{alloc,continuous_profiling,k8s-awareness,kafka-consumer,lifecycle,liveness}/**",
			"showcase/scripts/rust_ci_env.sh",
		]])
		jobs: {
			rust_ingestion_e2e: {
				shards: 1
				target_scope: {
					tests: ["nodejs/tests/service-e2e/rust-ingestion-consumer.serial.test.ts"]
					// Jest's HasteMap crawl reads unrelated Node.js test files; ignore them so
					// test-only edits in other nodejs_* suites never trigger rust_ingestion_e2e.
					incidental_reads: _nodejsOtherSuiteTests
					rules: [
						{match: _nodejsOtherSuiteTests, action: "ignore"},
						{match: ["**"], engine: "reach"},
					]
				}
				resources:        {cpus: 4, memory_mb: 8192}
				recorder:         "own_linux"
				record_resources: resources
				needs:            ["test_db:template"]
				tasks: [{command: "showcase/scripts/run_nodejs_tests.sh --rust-ingestion-e2e {targets}", timeout: "45m"}]
			}
			build: {
				technology:        ["typescript", "rust"]
				services:          false
				cargo_target_cache: false
				resources:         {cpus: 4, memory_mb: 6144}
				tasks: [{
					name:    "Build Package"
					dir:     "."
					lock:    "nodejs-build"
					command: "showcase/scripts/build_hogvm.sh && showcase/scripts/exclusive.sh nodejs-build bash -c 'python3 showcase/scripts/native_addon_cache.py ensure && env -u SHARD_INDEX -u SHARD_COUNT bin/turbo --filter=@posthog/replay-headless build' && pnpm --filter=@posthog/nodejs build"
					timeout: "25m"
				}]
			}
		}
		uses:  _nodejsServices
	}
}
