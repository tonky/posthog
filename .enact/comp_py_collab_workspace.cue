package replay

import "enact.dev/schema"

pipeline: components: {
	"py_collab_workspace": {
		name:             "py_collab_workspace"
		title:            "PostHog Collab & Workspace products backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-temporal/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/messaging/backend/**",
			"products/canvas/backend/**",
			"products/pulse/backend/**",
			"products/streamlit_apps/backend/**",
			"products/today/backend/**",
			"products/reminders/backend/**",
			"products/notifications/backend/**",
			"products/field_notes/backend/**",
			"services/mcp/schema/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_collab_workspace.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"services/mcp/schema",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py", ".enact/env/py-temporal",
		]
		recorder:         "own"
		shards:           3
		resources:        {cpus: 2, memory_mb: 6144}
		record_resources: {cpus: 2, memory_mb: 6144}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			default_target: "products/messaging/backend"
			tests: [
				"products/messaging/backend/**/test_*.py",
				"products/messaging/backend/**/*_test.py",
				"products/canvas/backend/**/test_*.py",
				"products/canvas/backend/**/*_test.py",
				"products/pulse/backend/**/test_*.py",
				"products/pulse/backend/**/*_test.py",
				"products/streamlit_apps/backend/**/test_*.py",
				"products/streamlit_apps/backend/**/*_test.py",
				"products/today/backend/**/test_*.py",
				"products/today/backend/**/*_test.py",
				"products/reminders/backend/**/test_*.py",
				"products/reminders/backend/**/*_test.py",
				"products/notifications/backend/**/test_*.py",
				"products/notifications/backend/**/*_test.py",
				"products/field_notes/backend/**/test_*.py",
				"products/field_notes/backend/**/*_test.py",
			]
			exclude: [
				// Requires `npm ci` in products/canvas/packages/canvas_builder (Node build, not Python backend).
				"products/canvas/backend/tests/test_cloud_builder.py",
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "bash -c 'if [ \"$1\" = \"@\" ]; then exec bash showcase/scripts/run_sharded_pytest.sh products/messaging/backend products/canvas/backend products/pulse/backend products/streamlit_apps/backend products/today/backend products/reminders/backend products/notifications/backend products/field_notes/backend; else exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"; fi' _ @{targets_file}"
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
