package replay

import (
	"enact.dev/schema"
)

pipeline: components: {
	// The recordings of .enact/env/py-temporal's services are renewed only when py_exports,
	// py_growth, py_posthog_ai and py_wizard all run whole in one merged PR.
	"py_posthog_ai": {
		name:             "py_posthog_ai"
		title:            "PostHog AI backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-temporal/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/posthog_ai/backend/**",
			"products/*/skills/**",
			// test_schema_columns.py checks the field names this document teaches.
			"services/mcp/src/templates/sections/schema-discovery.md",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_posthog_ai.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"services/mcp/schema",
			"services/mcp/src/templates/sections",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py", ".enact/env/py-temporal",
		]
		recorder:         "own"
		shards:           1
		resources:        {cpus: 2, memory_mb: 4096}
		record_resources: {cpus: 2, memory_mb: 4096}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			default_target: "products/posthog_ai/backend"
			tests: [
				"products/posthog_ai/backend/**/test_*.py",
				"products/posthog_ai/backend/**/*_test.py",
				"products/posthog_ai/scripts/**/test_*.py",
				"products/posthog_ai/eval_harness/test/**/test_*.py",
			]
			// The eval harness fingerprints the checkout with `git diff`, which reads these
			// symlinks; no test asserts what they point to.
			incidental_reads: [
				"common/CLAUDE.md",
				"products/ai_observability/CLAUDE.md",
				"products/alerts/CLAUDE.md",
				"products/autoresearch/CLAUDE.md",
				"products/board_specs/CLAUDE.md",
				"products/dashboards/CLAUDE.md",
				"products/dashboards_v2/CLAUDE.md",
				"products/desktop/CLAUDE.md",
				"products/engineering_analytics/CLAUDE.md",
				"products/knowledge_writer/CLAUDE.md",
				"products/product_analytics/CLAUDE.md",
				"products/review_hog/CLAUDE.md",
				"products/stamphog/CLAUDE.md",
				"products/today/CLAUDE.md",
				"products/warehouse_sources/CLAUDE.md",
				"products/warehouse_sources_queue/CLAUDE.md",
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "bash -c 'if [ \"$1\" = \"@\" ]; then exec bash showcase/scripts/run_sharded_pytest.sh products/posthog_ai/backend products/posthog_ai/scripts products/posthog_ai/eval_harness/test; else exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"; fi' _ @{targets_file}"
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
