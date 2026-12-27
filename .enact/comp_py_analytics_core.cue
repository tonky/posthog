package replay

import "enact.dev/schema"

pipeline: components: {
	"py_analytics_core": {
		name:             "py_analytics_core"
		title:            "PostHog Analytics Core products backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-temporal/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/cohorts/backend/**",
			"products/dashboards/backend/**",
			"products/notebooks/backend/**",
			"products/notebooks/evals/**",
			"products/actions/backend/**",
			"products/annotations/backend/**",
			"products/analytics_platform/backend/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_analytics_core.cue",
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
		shards:           3
		resources:        {cpus: 2, memory_mb: 4096}
		record_resources: {cpus: 2, memory_mb: 4096}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			default_target: "products/dashboards/backend"
			tests: [
				"products/cohorts/backend/**/test_*.py",
				"products/cohorts/backend/**/*_test.py",
				"products/dashboards/backend/**/test_*.py",
				"products/dashboards/backend/**/*_test.py",
				"products/notebooks/backend/**/test_*.py",
				"products/notebooks/backend/**/*_test.py",
				"products/notebooks/evals/test/**/test_*.py",
				"products/actions/backend/**/test_*.py",
				"products/actions/backend/**/*_test.py",
				"products/annotations/backend/**/test_*.py",
				"products/annotations/backend/**/*_test.py",
				"products/analytics_platform/backend/**/test_*.py",
				"products/analytics_platform/backend/**/*_test.py",
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "bash -c 'if [ \"$1\" = \"@\" ]; then exec bash showcase/scripts/run_sharded_pytest.sh products/cohorts/backend products/dashboards/backend products/notebooks/backend products/notebooks/evals/test products/actions/backend products/annotations/backend products/analytics_platform/backend; else exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"; fi' _ @{targets_file}"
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
