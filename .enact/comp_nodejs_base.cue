package replay

import (
	"list"
	"enact.dev/schema"
)

_nodejsBaseServices: [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
	{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
	{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
	{protocol: schema.#Protocol.Http, target: pipeline.services["seaweedfs-open"]},
	{protocol: schema.#Protocol.Http, target: pipeline.services.dynamodb},
	{protocol: schema.#Protocol.Redis, target: pipeline.services["valkey-cluster"]},
	{protocol: schema.#Protocol.Http, target: pipeline.services.maildev},
]

// What posthog/clickhouse/schema.py builds the ClickHouse tables from; the test-DB template
// exports them as clickhouse-schema.sql. test_test_db_key_coverage.py follows its imports and
// the data files they read, and fails on one missing here.
_clickhouseSchemaPaths: [
	"posthog/clickhouse/**",
	"ee/clickhouse/**",
	"posthog/heatmaps/sql.py",
	"posthog/models/**/sql.py",
	"posthog/models/**/sql_v2.py",
	"posthog/models/ai/pg_embeddings.py",
	"posthog/models/channel_type/**",
	"posthog/models/event/new_events_schema.py",
	"posthog/models/exchange_rate/**",
	"posthog/models/flag_evaluations/**",
	"posthog/models/raw_sessions/**",
	"posthog/models/usage_ingestion/billing_usage_records.py",
	"posthog/models/web_preaggregated/team_selection.py",
	"posthog/exchange_rate_constants.py",
	"posthog/raw_sessions_v3_ad_ids.py",
	"posthog/hogql/escape_sql.py",
	"posthog/kafka_client/topics.py",
	"posthog/run_mode.py",
	"posthog/settings/data_stores.py",
	"posthog/settings/kafka.py",
	"products/*/backend/sql.py",
	"products/*/backend/models/sql.py",
	"products/*/backend/models/*_sql.py",
	"products/*/backend/sql/**",
	"products/*/backend/facade/clickhouse.py",
	"products/error_tracking/backend/embedding.py",
	"products/error_tracking/backend/indexed_embedding.py",
	"products/ai_observability/backend/facade/limits.py",
]

// The databases a Node shard starts from. run_nodejs_tests.sh loads them before Jest starts,
// so no test's footprint shows the read: a change here runs the Node suites whole, as
// upstream's ci-nodejs.yml does.
_nodeTemplatePaths: list.Concat([_clickhouseSchemaPaths, [
	"rust/persons_migrations/**",
	"posthog/**/migrations/**",
	"ee/**/migrations/**",
	"products/**/migrations/**",
]])

// Start script and helpers run_nodejs_tests.sh sources or executes before/around
// recording (enact trace run starts inside run_nodejs_tests.sh, so recorded footprints
// never contain them).
_nodeRunnerPaths: [
	"showcase/scripts/run_nodejs_tests.sh",
	"showcase/scripts/create_test_kafka_topics.mjs",
	"showcase/scripts/snapshot_root.sh",
	"showcase/scripts/test_databases.sh",
	"showcase/scripts/template_lock.sh",
	"showcase/scripts/exclusive.sh",
	"showcase/scripts/build_once.sh",
	"showcase/scripts/build_hogvm.sh",
	"showcase/scripts/jest_clean_attempt_reporter.cjs",
]

_nodeFullComponentPaths: list.Concat([_nodeTemplatePaths, _nodeRunnerPaths])

_nodeAddonFullComponentPaths: list.Concat([_nodeFullComponentPaths, [
	"showcase/scripts/native_addon_cache.py",
]])

pipeline: components: {
	"test_db": {
		let _testDbKey = list.Concat([_nodeTemplatePaths, [
			".enact/env/py/enve.cue",
			".enact/env/py/enve.lock",
			"uv.lock",
			"products/db_routing.yaml",
			"posthog/product_db_config.py",
			"posthog/product_db_router.py",
			"showcase/scripts/setup.sh",
			"showcase/scripts/test_databases.sh",
			"showcase/scripts/template_inputs.py",
			"showcase/scripts/template_publications.py",
			"showcase/scripts/snapshot_root.sh",
			"showcase/scripts/template_lock.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/build_test_db_template.sh",
			"showcase/scripts/restore_prior_test_db_template.py",
			"showcase/scripts/backend_runtime.py",
			"showcase/scripts/create_test_kafka_topics.py",
			"showcase/scripts/seaweedfs_setup.sh",
			"common/migration_utils/**",
			"posthog/management/commands/migrate.py",
			"posthog/management/commands/ensure_migration_defaults.py",
			"posthog/management/commands/setup_test_environment.py",
			"posthog/management/migration_autodetector.py",
			"posthog/management/migration_profiling/**",
			"posthog/migration_helpers/**",
			"posthog/admin/console/**",
			"products/*/backend/console.py",
			"posthog/models/oauth.py",
			"posthog/models/data_color_theme.py",
			"posthog/models/utils.py",
			"products/demo/backend/facade/dashboard_templates.py",
			"products/demo/backend/logic/dashboard_template_seeds/**",
			"products/dashboards/backend/facade/api.py",
			"products/dashboards/backend/facade/contracts.py",
			"products/dashboards/backend/facade/enums.py",
			"products/dashboards/backend/logic/template*.py",
			"products/dashboards/backend/models/dashboard_templates.py",
			"products/growth/backend/models.py",
			"docker/kafka/topics.txt",
		]])
		name:             "test_db"
		title:            "Shared test database template"
		description:      "Builds and publishes the migrated Django & persons Postgres template once per schema key"
		technology:       "python"
		environment_file: ".enact/env/py/enve.cue"
		root:             "."
		watch_paths:      list.Concat([_testDbKey, ["manage.py", "conftest.py", "docker/**", "common/__init__.py", "common/log-scrubbing/**", "common/migration_utils/**"]])
		depends_on:       ["py-root"]
		workspace_scope: {
			include: [
				"posthog", "ee", "products", "common", "rust/persons_migrations",
				"frontend/src/products.json",
				"packages/owners-yaml", "packages/personhog-proto", "tools/hogli-commands", "tools/hogli",
				"showcase/scripts", "infra", "docker", "bin",
				"manage.py", "conftest.py", "pyproject.toml", "uv.lock",
				".enact/env/py",
			]
		}
		jobs: template: {
			name:      "Template"
			builds:    true
			worker:    "ax102"
			resources: {cpus: 4.0, memory_mb: 6144}
			outputs: {
				arch_independent:   true
				local_smoke_unread: true
				paths: [".enact/state/pg-templates/v3"]
				key:   _testDbKey
			}
			tasks: [{name: "Build test DB template", command: "showcase/scripts/build_test_db_template.sh", timeout: "45m"}]
		}
		uses: [
			{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres, title: "Builds migrated Django & persons template databases"},
			{protocol: schema.#Protocol.Redis, target: pipeline.services.redis, title: "Pytest session setup touches Redis"},
			{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse, title: "Exports posthog_test ClickHouse DDL schema for Node.js shards"},
		]
	}

	"nodejs_base": {
		name:             "nodejs_base"
		title:            "PostHog Node.js shared core (common, helpers, configs)"
		kind:             "service"
		technology:       "typescript"
		environment_file: ".enact/env/nodejs-dynamodb/enve.cue"
		root:             "nodejs"
		depends_on:       ["js-root", "test_db", "hogvm"]
		watch_paths: [
			"nodejs/*",
			"nodejs/{assets,bin,sql}/**",
			"nodejs/src/*.yaml",
			"nodejs/src/{capabilities,lifecycle,plugin-scaffold,types}.ts",
			"nodejs/src/common/**",
			"nodejs/tests/{config,utils}.test.ts",
			"nodejs/tests/{assets,fixtures,helpers,utils}/**",
			"infra/maildev/**",
			"showcase/scripts/create_test_kafka_topics.mjs",
			"showcase/scripts/jest_clean_attempt_reporter.cjs",
			"showcase/scripts/run_nodejs_tests.sh",
			"showcase/scripts/build_hogvm.sh",
			"showcase/scripts/exclusive.sh",
			"showcase/scripts/native_addon_cache.py",
			"common/plugin_transpiler/**",
			"proto/**",
			".enact/comp_nodejs_base.cue",
			".enact/env/nodejs-dynamodb/**",
			".enact/env/nodejs/**",
		]
		workspace_scope: include: [
			"nodejs", "posthog", "ee", "products/db_routing.yaml", "products/*/backend", "products/*/package.json", "rust", "proto",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli-commands", "tools/hogli",
			"common/hogvm", "common/plugin_transpiler", "common/replay-headless", "common/replay-shared",
			"frontend/src/products.json", "frontend/public/services", "frontend/jest.quarantine.ts",
			".github/scripts/jest-retries.cjs",
			"docker", "infra", "showcase/scripts", "patches", "bin",
			".enact/env/nodejs-dynamodb",
		]
		recorder:         "own_linux"
		recorded_by:      ["enact-node"]
		shards:           4
		resources:        {cpus: 3, memory_mb: 2560}
		record_resources: {cpus: 3, memory_mb: 3072}
		target_scope: {
			full_component_paths: _nodeFullComponentPaths
			tests: [
				"nodejs/src/common/**/*.test.ts",
				"nodejs/tests/{config,utils}.test.ts",
				"nodejs/tests/{helpers,utils}/**/*.test.ts",
			]
			// request-http2 uses the replay native addon and runs in nodejs_replay.
			exclude: ["nodejs/src/common/utils/request-http2.test.ts"]
			not_run: [
				{
					tests:  ["nodejs/src/common/personhog/personhog-postgres-parity.serial.test.ts"]
					reason: "ci-nodejs.yml's postgres-parity step (continue-on-error, on an isolated persons database) isn't modeled"
				},
				{
					tests:  ["nodejs/src/common/utils/geoip-live.test.ts"]
					reason: "master-only live-database canary for bin/download-mmdb (describe.skip unless GEOIP_LIVE_TEST=1)"
				},
			]
		}
		jobs: test: {
			needs:         ["test_db:template", "hogvm:build"]
			parallel_safe: true
			pr_pass_reuse: true
			tasks: [{
				command: "../showcase/scripts/run_nodejs_tests.sh @{targets_file}"
				timeout: "45m"
			}]
		}
		uses: _nodejsBaseServices
	}
}
