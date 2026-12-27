package replay

import "enact.dev/schema"

pipeline: components: {
	"py_platform_products": {
		name:             "py_platform_products"
		title:            "PostHog platform products backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-temporal/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/account_audits/backend/**",
			"products/agent_transcripts/backend/**",
			"products/authorization/backend/**",
			"products/board_specs/backend/**",
			"products/commands/backend/**",
			"products/cross_project_dashboards/backend/**",
			"products/event_definitions/backend/**",
			"products/groups/backend/**",
			"products/highlights/backend/**",
			"products/knowledge_writer/backend/**",
			"products/knowledge_writer/merge_check/**",
			"products/release/backend/**",
			"products/subscriptions/backend/**",
			"products/ui_customization/backend/**",
			"products/uptime_monitoring/backend/**",
			"products/warehouse_suggestions/backend/**",
			"services/mcp/schema/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_platform_products.cue",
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
		shards:           2
		// Its command needs a list of tests, which a suite run whole does not get.
		min_shards:       2
		max_shards:       4
		resources:        {cpus: 2, memory_mb: 4096}
		record_resources: {cpus: 2, memory_mb: 4096}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			tests: [
				"products/account_audits/backend/**/test_*.py",
				"products/account_audits/backend/**/*_test.py",
				"products/agent_transcripts/backend/**/test_*.py",
				"products/agent_transcripts/backend/**/*_test.py",
				"products/authorization/backend/**/test_*.py",
				"products/authorization/backend/**/*_test.py",
				"products/board_specs/backend/**/test_*.py",
				"products/board_specs/backend/**/*_test.py",
				"products/commands/backend/**/test_*.py",
				"products/commands/backend/**/*_test.py",
				"products/cross_project_dashboards/backend/**/test_*.py",
				"products/cross_project_dashboards/backend/**/*_test.py",
				"products/event_definitions/backend/**/test_*.py",
				"products/event_definitions/backend/**/*_test.py",
				"products/groups/backend/**/test_*.py",
				"products/groups/backend/**/*_test.py",
				"products/highlights/backend/**/test_*.py",
				"products/highlights/backend/**/*_test.py",
				"products/knowledge_writer/backend/**/test_*.py",
				"products/knowledge_writer/backend/**/*_test.py",
				"products/knowledge_writer/merge_check/tests/**/test_*.py",
				"products/release/backend/**/test_*.py",
				"products/release/backend/**/*_test.py",
				"products/subscriptions/backend/**/test_*.py",
				"products/subscriptions/backend/**/*_test.py",
				"products/ui_customization/backend/**/test_*.py",
				"products/ui_customization/backend/**/*_test.py",
				"products/uptime_monitoring/backend/**/test_*.py",
				"products/uptime_monitoring/backend/**/*_test.py",
				"products/warehouse_suggestions/backend/**/test_*.py",
				"products/warehouse_suggestions/backend/**/*_test.py",
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "bash -c 'export PYTHONPATH=\"$PWD/showcase/scripts:${PYTHONPATH:-}\"; exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"' _ @{targets_file}"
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
