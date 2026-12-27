package replay

import (
	"enact.dev/schema"
)

pipeline: components: {
	"py_signals": {
		name:             "py_signals"
		title:            "PostHog Signals backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-temporal/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/signals/backend/**",
			"products/signals/skills/**",
			"packages/agent/packages/harness/src/extensions/local-tools/registry.ts",
			"packages/agent/packages/harness/src/extensions/task-system-prompt/task-summary.ts",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_signals.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"services/mcp/schema",
			"packages/agent/packages/harness/src/extensions/local-tools",
			"packages/agent/packages/harness/src/extensions/task-system-prompt",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py", ".enact/env/py-temporal",
		]
		recorder:         "own"
		shards:           6
		resources:        {cpus: 2, memory_mb: 4096}
		record_resources: {cpus: 2, memory_mb: 4096}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			incidental_reads: ["products/*/skills/**"]
			default_target: "products/signals/backend"
			tests: [
				"products/signals/backend/**/test_*.py",
				"products/signals/backend/**/*_test.py",
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "bash -c 'if [ \"$1\" = \"@\" ]; then exec bash showcase/scripts/run_sharded_pytest.sh products/signals/backend; else exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"; fi' _ @{targets_file}"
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
