package replay

pipeline: components: {
	"base": {
		name:             "base"
		title:            "PostHog Core Django API & Analytics Backend"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py/enve.cue"
		root:             "."
		depends_on:       ["py-root", "test_db"]
		watch_paths: [
			"posthog/[!d]*/**",
			"posthog/d[!a]*/**",
			"posthog/*",
			"manage.py",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_base.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"frontend/src/scenes/settings/SettingsMap.tsx",
			"hog/release/notices.generated.json",
			"nodejs/src",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py",
		]
		recorder:         "own"
		shards:           16
		max_shards:       20
		resources:        {cpus: 3.0, memory_mb: 5120}
		record_resources: {cpus: 3.0, memory_mb: 5120}
		target_scope: {
			tests: [
				"posthog/**/test_*.py",
				"posthog/**/*_test.py",
			]
			exclude: [
				"posthog/user_scripts/**",
				"posthog/dags/**",
				"posthog/api/test/rust_integration/**",
				"posthog/test/repo_invariants/**",
			]
			not_run: [{
				tests: [
					"posthog/async_migrations/examples/**",
					"posthog/clickhouse/log_entries_v2_test.py",
					"posthog/clickhouse/migrations/**",
					"posthog/management/commands/**",
					"posthog/models/ai_events/test_util.py",
					"posthog/personhog_client/test_helpers.py",
					"posthog/session_recordings/queries/test/listing_recordings/test_utils.py",
					"posthog/temporal/common/test_utils.py",
					"posthog/temporal/ingestion_acceptance_test/test_cases_discovery.py",
					"posthog/test/test_journeys.py",
				]
				reason: "Non-test helpers, examples, migrations, and management commands matched by pytest file globs"
			}]
			arch_exclusions: [{
				arch:   "x86_64"
				tests:  ["posthog/cdp/templates/reddit/**"]
				reason: "STPyV8 has no linux aarch64 wheel; reddit pixel templates require x86_64"
			}]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "bash showcase/scripts/run_sharded_pytest.sh @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
			}]
		}
		uses: _pyBackendServices
	}
}
