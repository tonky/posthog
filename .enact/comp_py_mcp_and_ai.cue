package replay

import "enact.dev/schema"

pipeline: components: {
	"py_mcp_and_ai": {
		name:             "py_mcp_and_ai"
		title:            "PostHog MCP & AI products backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-temporal/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/autoresearch/backend/**",
			"products/business_knowledge/backend/**",
			"products/mcp_store/backend/**",
			"products/mcp_analytics/backend/**",
			"products/skills/backend/**",
			"products/*/skills/**",
			"products/context_layer/backend/**",
			"products/ml_inference/backend/**",
			"products/aeo/backend/**",
			"products/webmcp/backend/**",
			"products/ai_training/backend/**",
			"products/ai_gateway/backend/**",
			"services/mcp/src/generated/served-skills.json",
			"products/aeo/evals/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_mcp_and_ai.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"services/mcp/src/generated/served-skills.json",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py", ".enact/env/py-temporal",
		]
		recorder:         "own"
		shards:           4
		resources:        {cpus: 2, memory_mb: 6144}
		record_resources: {cpus: 2, memory_mb: 6144}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			default_target: "products/autoresearch/backend"
			tests: [
				"products/autoresearch/backend/**/test_*.py",
				"products/autoresearch/backend/**/*_test.py",
				"products/business_knowledge/backend/**/test_*.py",
				"products/business_knowledge/backend/**/*_test.py",
				"products/mcp_store/backend/**/test_*.py",
				"products/mcp_store/backend/**/*_test.py",
				"products/mcp_analytics/backend/**/test_*.py",
				"products/mcp_analytics/backend/**/*_test.py",
				"products/mcp_analytics/evals/test/**/test_*.py",
				"products/skills/backend/**/test_*.py",
				"products/skills/backend/**/*_test.py",
				"products/context_layer/backend/**/test_*.py",
				"products/context_layer/backend/**/*_test.py",
				"products/ml_inference/backend/**/test_*.py",
				"products/ml_inference/backend/**/*_test.py",
				"products/aeo/backend/**/test_*.py",
				"products/aeo/backend/**/*_test.py",
				"products/webmcp/backend/**/test_*.py",
				"products/webmcp/backend/**/*_test.py",
				"products/ai_training/backend/**/test_*.py",
				"products/ai_training/backend/**/*_test.py",
				"products/ai_gateway/backend/**/test_*.py",
				"products/ai_gateway/backend/**/*_test.py",
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "bash -c 'if [ \"$1\" = \"@\" ]; then exec bash showcase/scripts/run_sharded_pytest.sh products/autoresearch/backend products/business_knowledge/backend products/mcp_store/backend products/mcp_analytics/backend products/mcp_analytics/evals/test products/skills/backend products/context_layer/backend products/ml_inference/backend products/aeo/backend products/webmcp/backend products/ai_training/backend products/ai_gateway/backend; else exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"; fi' _ @{targets_file}"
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
