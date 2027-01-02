package replay

import "strings"

// The suite's test files; the runner takes them as its default when the whole suite runs.
_pyToolsTests: [
	"tools/hogli/tests/test_*.py",
	"tools/hogli-commands/hogli_commands/tests/**/test_*.py",
	"tools/query-performance-ai/query_performance_ai/**/test_*.py",
	"packages/owners-yaml/tests/test_*.py",
	"products/stamphog/packages/pr-approval-agent/test_*.py",
	"common/hogvm/python/test/test_*.py",
	// The four files upstream names; tests_not_run.cue has the others.
	"bin/test/test_find_python_dependencies.py",
	"bin/test/test_semgrep_ratchet.py",
	"bin/test/test_granian_shared_socket.py",
	"bin/test/test_granian_preload.py",
]

// Tests of the repository's own Python tools, one pytest step each in upstream's
// ci-python.yml (code-quality) and ci-hoglang.yml. They need no service.
pipeline: components: {
	"py_tools": {
		name:             "py_tools"
		title:            "PostHog developer tools (pytest, service-free)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-tools/enve.cue"
		root:             "."
		depends_on: ["py-root", "base_src"]
		watch_paths: [
			"tools/hogli/**",
			"tools/hogli-commands/**",
			"tools/query-performance-ai/**",
			"packages/owners-yaml/**",
			"products/stamphog/packages/pr-approval-agent/**",
			"common/hogvm/python/**",
			"common/hogvm/__tests__/**",
			"bin/test/**",
			".stamphog/**",
			"devenv/**",
			// Literal watches outrank the ignores in scope.cue.
			"hogli.yaml",
			"tools/hogvm_compile.py",
			"bin/lint-complexity.limits.json",
			"bin/mprocs.yaml",
			"bin/mprocs-e2e.yaml",
			"products/conftest.py",
			// hogli's tests load its command list, which opens every script in bin/.
			"bin/check_uv_python_compatibility.py",
			"bin/find-affected-stories.test.mjs",
			"bin/find_python_dependencies.py",
			"bin/granian_metrics.py",
			"bin/granian_preload.py",
			"bin/granian_shared_socket.py",
			"bin/hobby-ci-setup-user.py",
			"bin/hobby-ci.py",
			"bin/inject_mcp_intents.py",
			"bin/lint_duplication.py",
			"bin/patch-schema-array-discriminators.py",
			"bin/patch-schema-property-filter-discriminator.py",
			"bin/sandbox_addons.py",
			"bin/sandbox_env.py",
			"bin/sandbox_mcp.py",
			"bin/sandbox_tools.py",
			"bin/semgrep_ratchet.py",
			"bin/split-schema-enums.py",
			"bin/validate-setup-tasks.mjs",
			// Files scope.cue ignores that these tests read: hogli's environment files, the
			// ignore files git consults, and the folders the test runner is asked about.
			".env.development",
			".env.services",
			".gitattributes",
			".github/owners.yaml",
			".gitignore",
			"cli/.gitignore",
			"cli/src/main.rs",
			"funnel-udf/.gitignore",
			"hog/.gitignore",
			"products/canvas/product.yaml",
			"products/conversations/.gitignore",
			"products/desktop/.gitignore",
			"products/persons/product.yaml",
			"products/posthog_ai/.gitignore",
			"products/review_hog/.gitignore",
			"products/tasks/docs/CHANNELS.md",
			"products/tasks/docs/INSTRUMENTATION.md",
			"services/stripe-app/.gitignore",
			"tools/change-prover/issuer.yml",
			"tools/hedgebox-dummy/.gitignore",
			"tools/traffic-sim/.gitignore",
			// Real folders hogli-commands' tests ask about, in trees scope.cue ignores.
			"cli/Cargo.toml",
			"cli/src/utils/throttler.rs",
			"funnel-udf/Cargo.toml",
			"funnel-udf/src/lib.rs",
			"hog/package.json",
			"hog/src/core/paths.test.ts",
			"hog/release/release.test.ts",
			".github/actions/semgrep-ci/action.yml",
			"products/desktop/AGENT_APPROVALS.md",
			"products/visual_review/AGENT_APPROVALS.md",
			"showcase/tools/tool_pytest.py",
			"showcase/tools/tool_exclusions.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_tools.cue",
		]
		// hogli-commands' tests look at real folders of every part of the repository: which
		// runner a path belongs to, and whether its checks' trigger files still exist.
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust", "nodejs", "frontend",
			"services", "packages", "tools", "bin", "docker", "livestream",
			"proto", "playwright", "devenv", ".stamphog", ".semgrep",
			"hogli.yaml", "owners.yaml",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"pytest.ini", "pytest_boot_gc.py",
			"showcase/scripts", "showcase/tools", "showcase/pytest_plugins", ".enact/env/py-tools",
		]
		recorder:   "own"
		shards:     1
		max_shards: 2
		resources: {cpus: 2.0, memory_mb: 4096}
		record_resources: {cpus: 2.0, memory_mb: 4096}
		target_scope: {
			full_component_paths: [
				"showcase/tools/tool_pytest.py",
				"showcase/tools/tool_exclusions.py",
				"showcase/scripts/run_sharded_pytest.py",
			]
			default_target: "tools/hogli/tests"
			tests: _pyToolsTests
			not_run: [{
				tests: ["tools/hogli-commands/hogli_commands/tests/test_preflight_checks.py::TestSemgrepDevex::test_the_scan_runs_the_semgrep_version_ci_pins"]
				reason: "Reads upstream .github/workflows/ci-security.yaml, which onboard replaces by Enact workflows (attested via tool_exclusions.py)."
			}]
			fallback: "none"
		}
		jobs: test: {
			pr_pass_reuse: true
			collection_identity: {
				command: "python3 showcase/tools/tool_exclusions.py"
				inputs: [
					"posthog/conftest.py",
					"posthog/cloud_utils.py",
					"pytest.ini",
					"showcase/scripts/collection_identity.py",
					"showcase/scripts/collection_identity_inputs.py",
					"showcase/pytest_plugins/pytest_attested_exclusions.py",
					"showcase/pytest_plugins/pytest_empty_operand_guard.py",
					"showcase/tools/tool_exclusions.py",
				]
			}
			tasks: [{
				command:          "env -u REQUESTS_CA_BUNDLE -u CURL_CA_BUNDLE DO_NOT_TRACK=1 TEST=1 SKIP_SERVICE_VERSION_REQUIREMENTS=1 python3 showcase/tools/tool_pytest.py --default-targets '\(strings.Join(_pyToolsTests, " "))' @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services: []
			}]
		}
	}
}
