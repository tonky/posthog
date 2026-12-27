package replay

import "enact.dev/schema"

pipeline: components: {
	"py_observability_alerts": {
		name:             "py_observability_alerts"
		title:            "PostHog Observability & Alerts products backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-temporal/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/tracing/backend/**",
			"products/tracing/skills/**",
			"products/alerts_platform/backend/**",
			"products/metrics/backend/**",
			"products/alerts/backend/**",
			"products/apm/backend/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_observability_alerts.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py", ".enact/env/py-temporal",
		]
		recorder:         "own"
		shards:           4
		resources:        {cpus: 2, memory_mb: 4096}
		record_resources: {cpus: 2, memory_mb: 4096}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			default_target: "products/alerts/backend"
			tests: [
				"products/tracing/backend/**/test_*.py",
				"products/tracing/backend/**/*_test.py",
				"products/alerts_platform/backend/**/test_*.py",
				"products/alerts_platform/backend/**/*_test.py",
				"products/metrics/backend/**/test_*.py",
				"products/metrics/backend/**/*_test.py",
				"products/alerts/backend/**/test_*.py",
				"products/alerts/backend/**/*_test.py",
				"products/apm/backend/**/test_*.py",
				"products/apm/backend/**/*_test.py",
			]
			exclude: [
				// 0-byte empty placeholder files upstream (collect 0 pytest items).
				"products/metrics/backend/tests/test_logic.py",
				"products/metrics/backend/tests/test_models.py",
				"products/metrics/backend/tests/test_presentation.py",
				"products/metrics/backend/tests/test_tasks.py",
				"products/tracing/backend/tests/test_presentation.py",
				"products/tracing/backend/tests/test_tasks.py",
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "bash -c 'if [ \"$1\" = \"@\" ]; then exec bash showcase/scripts/run_sharded_pytest.sh products/tracing/backend products/alerts_platform/backend products/metrics/backend products/alerts/backend products/apm/backend; else exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"; fi' _ @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services:         ["postgres", "redis", "clickhouse", "kafka", "seaweedfs", "temporal"]
			}]
		}
		uses: [
			{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
			{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
			{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
			{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
			{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
			{protocol: schema.#Protocol.Http, target: pipeline.services.temporal},
		]
	}
}
