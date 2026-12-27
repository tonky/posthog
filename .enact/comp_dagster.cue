package replay

import (
	"enact.dev/schema"
)

pipeline: components: {
	"dagster": {
		name:             "dagster"
		title:            "Dagster jobs (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"posthog/dags/**",
			"products/*/dags/**",
			"dagster_cloud.yaml",
			".dagster_home/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_dagster.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"dagster_cloud.yaml", ".dagster_home",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py",
		]
		recorder:         "own"
		shards:           3
		// Its command needs a list of tests, which a suite run whole does not get.
		min_shards:       2
		max_shards:       6
		resources:        {cpus: 3.0, memory_mb: 6144}
		record_resources: {cpus: 3.0, memory_mb: 6144}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			tests: [
				"posthog/dags/**/test_*.py",
				"posthog/dags/**/*_test.py",
				"products/*/dags/**/test_*.py",
				"products/*/dags/**/*_test.py",
			]
			not_run: [{
				tests:  ["products/signals/dags/inbox_ranking/tests/test_multihead_network.py"]
				reason: "skipped at pytest collection time via pytest.importorskip(\"torch\") / onnxruntime"
			}]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "ENACT_PYTEST_XDIST_WORKERS=2 bash showcase/scripts/run_sharded_pytest.sh @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services:         ["postgres", "redis", "clickhouse", "seaweedfs"]
			}]
		}
		uses: [
			{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
			{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
			{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
			{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
		]
	}
}
