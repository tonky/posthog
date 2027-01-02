package replay

import "enact.dev/schema"

pipeline: components: {
	"py_governance_security": {
		name:             "py_governance_security"
		title:            "PostHog Governance & Security products backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-temporal/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/access_control/backend/**",
			"products/approvals/backend/**",
			"products/security/backend/**",
			"products/legal_documents/backend/**",
			"products/stamphog/backend/**",
			"products/platform_features/backend/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_governance_security.cue",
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
		shards:           2
		resources:        {cpus: 2, memory_mb: 4096}
		record_resources: {cpus: 2, memory_mb: 4096}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			default_target: "products/access_control/backend"
			tests: [
				"products/access_control/backend/**/test_*.py",
				"products/access_control/backend/**/*_test.py",
				"products/approvals/backend/**/test_*.py",
				"products/approvals/backend/**/*_test.py",
				"products/security/backend/**/test_*.py",
				"products/security/backend/**/*_test.py",
				"products/legal_documents/backend/**/test_*.py",
				"products/legal_documents/backend/**/*_test.py",
				"products/stamphog/backend/**/test_*.py",
				"products/stamphog/backend/**/*_test.py",
				"products/platform_features/backend/**/test_*.py",
				"products/platform_features/backend/**/*_test.py",
			]
			exclude: [
				// 0-byte empty placeholder files upstream (collect 0 pytest items).
				"products/access_control/backend/tests/test_logic.py",
				"products/access_control/backend/tests/test_presentation.py",
				"products/access_control/backend/tests/test_tasks.py",
				"products/legal_documents/backend/tests/test_models.py",
				"products/legal_documents/backend/tests/test_presentation.py",
				"products/legal_documents/backend/tests/test_tasks.py",
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			reviewed_skips: [
				{
					file: "products/approvals/backend/tests/test_owner_operation_decision_table.py"
					reasons: ["a flag has no owner at creation; the create column is covered under standalone"]
				},
			]
			tasks: [{
				command:          "bash -c 'if [ \"$1\" = \"@\" ]; then exec bash showcase/scripts/run_sharded_pytest.sh products/access_control/backend products/approvals/backend products/security/backend products/legal_documents/backend products/stamphog/backend products/platform_features/backend; else exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"; fi' _ @{targets_file}"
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
