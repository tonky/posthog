package replay

import (
	"enact.dev/schema"
)

pipeline: components: {
	"base_api": {
		name:             "base_api"
		title:            "PostHog API (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-go/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"posthog/api/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_base_api.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"services/mcp/schema",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin", ".enact/env/py",
			".enact/env/py-go",
		]
		recorder:         "own"
		shards:           8
		// Its command needs a list of tests, which a suite run whole does not get.
		min_shards:       2
		max_shards:       10
		resources:        {cpus: 2.0, memory_mb: 5120}
		record_resources: {cpus: 2.0, memory_mb: 5120}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			tests: [
				"posthog/api/**/test_*.py",
				"posthog/api/**/*_test.py",
			]
			// base_temporal provides the Temporal service.
			exclude: ["posthog/api/test/test_team_deletion.py"]
			not_run: [
				{
					tests:  ["posthog/api/test/rust_integration/**"]
					reason: "Not run here. These tests require a compiled Rust feature-flags service."
				},
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "ENACT_PYTEST_XDIST_WORKERS=1 bash showcase/scripts/run_sharded_pytest.sh @{targets_file}"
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
