package replay

pipeline: components: {
	// The recordings of .enact/env/py-node's services are renewed only when this suite runs
	// whole in a merged PR.
	"py_cdp": {
		name:             "py_cdp"
		title:            "PostHog CDP backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-node/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/cdp/backend/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_cdp.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py", ".enact/env/py-node",
		]
		recorder:         "own"
		// STPyV8 (used by products/cdp/backend/templates/reddit/test_template_reddit_pixel.py)
		// publishes no aarch64-linux wheel.
		arch:             "x86_64"
		arch_reason:      "STPyV8 (used by products/cdp/backend/templates/reddit/test_template_reddit_pixel.py) publishes no aarch64-linux wheel"
		shards:           2
		resources:        {cpus: 2, memory_mb: 4096}
		record_resources: {cpus: 2, memory_mb: 4096}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			default_target: "products/cdp/backend"
			tests: [
				"products/cdp/backend/**/test_*.py",
				"products/cdp/backend/**/*_test.py",
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "bash -c 'if [ \"$1\" = \"@\" ]; then exec env ENACT_PYTEST_UNSET_ENV=CDP_API_URL bash showcase/scripts/run_sharded_pytest.sh products/cdp/backend; else exec env ENACT_PYTEST_UNSET_ENV=CDP_API_URL bash showcase/scripts/run_sharded_pytest.sh \"$1\"; fi' _ @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services:         ["postgres", "redis", "clickhouse", "kafka", "seaweedfs"]
			}]
		}
		uses: _pyBackendServices
	}
}
