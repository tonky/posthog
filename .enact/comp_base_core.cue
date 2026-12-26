package replay

import (
	"enact.dev/schema"
)

pipeline: components: {
	"base_core": {
		name:             "base_core"
		title:            "PostHog Core (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-node/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"posthog/[!d]*/**",
			"posthog/d[!a]*/**",
			"posthog/*",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			"products/desktop/packages/shared/src/feature-flag-keys.json",
			".enact/comp_base_core.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"frontend/src/lib/scopes.tsx", "frontend/src/lib/components/SignupReferralSource.tsx",
			"frontend/src/lib/components/DomainConnect/templates",
			"services/mcp/schema", "services/credentials-service/tests/fixtures",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin", ".enact/env/py",
			".enact/env/py-node",
		]
		recorder:         "own"
		shards:           12
		// Its command needs a list of tests, which a suite run whole does not get.
		min_shards:       2
		max_shards:       16
		resources:        {cpus: 2.0, memory_mb: 5120}
		record_resources: {cpus: 2.0, memory_mb: 5120}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			tests: [
				"posthog/**/test_*.py",
				"posthog/**/*_test.py",
			]
			exclude: [
				"posthog/api/**",
				"posthog/hogql/**",
				"posthog/hogql_queries/**",
				"posthog/temporal/**",
				"posthog/models/**",
				"posthog/dags/**",
				// Non-test modules matching `test_*.py` / `*_test.py` (ClickHouse UDFs, migrations,
				// management commands, and test helpers): pytest collects 0 tests from them.
				"posthog/user_scripts/**",
				"posthog/clickhouse/log_entries_v2_test.py",
				"posthog/clickhouse/migrations/0097_session_replay_events_v2_test.py",
				"posthog/clickhouse/migrations/0110_log_entries_v2_test.py",
				"posthog/management/commands/plugin_server_load_test.py",
				"posthog/management/commands/test_ch_migrations_are_safe.py",
				"posthog/personhog_client/test_helpers.py",
				"posthog/test/test_journeys.py",
			]
			not_run: [
				{
					tests:  ["posthog/test/repo_invariants/**"]
					reason: "Deferred to repo_invariants (scans full repo tree: .github, .depot, frontend, livestream)"
				},
				{
					tests:  ["posthog/management/commands/test/test_rotate_temporal_schedule_encryption_key.py"]
					reason: "Deferred to base_temporal (requires Temporal service)"
				},
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "env -u REQUESTS_CA_BUNDLE -u CURL_CA_BUNDLE ENACT_PYTEST_XDIST_WORKERS=1 bash showcase/scripts/run_sharded_pytest.sh @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services:         ["postgres", "redis", "clickhouse", "seaweedfs", "kafka"]
			}]
		}
		uses: [
			{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
			{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
			{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
			{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
			{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
		]
	}
}
