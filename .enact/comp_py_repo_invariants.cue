package replay

import "list"

_livePgGuardInputs: [
	".enact/e2e/live_migrate_cache.py",
	".enact/ci.cue",
	"posthog/**/apps.py", "ee/**/apps.py", "products/**/apps.py",
	"posthog/**/migrations/*.py", "ee/**/migrations/*.py", "products/**/migrations/*.py",
]

pipeline: components: {
	"py_repo_invariants": {
		name:             "py_repo_invariants"
		title:            "PostHog Repo Invariants (Django/pytest, service-free)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-uv/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src"]
		watch_paths: list.Concat([_livePgGuardInputs, [
			"posthog/test/repo_invariants/**",
			".agents/**",
			".claude/**",
			".semgrep/**",
			// Literal watches outrank `.github/scripts/**` and `hog/**` in scope.cue so
			// these files stay in the cone and trigger repo-invariant checks while leaving
			// unrelated CI helper scripts and `hog/` ignored.
			".github/scripts/check_touched_typing.py",
			".github/scripts/check-idor-model-coverage.py",
			".github/new-events-schema-targets.txt",
			".depot/workflows/ci-backend.yml",
			"products/dashboards_v2/.agents/**",
			"products/desktop/.claude/**",
			"AGENTS.md",
			"CLAUDE.md",
			".oxfmtrc.json",
			"owners.yaml",
			"hog/AGENTS.md",
			"hog/release/notices.generated.json",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			// Un-onboarded repo subtrees directly scanned by repo_invariants (oob_denylist, product.yaml, AGENTS.md, AST ratchets).
			"common/AGENTS.md",
			"common/fixtures/**",
			"common/hogql_parser/**",
			"common/ingestion/**",
			"products/*/product.yaml",
			"products/ai_observability/AGENTS.md",
			"products/*/skills/**",
			"products/alerts/AGENTS.md",
			"products/autoresearch/AGENTS.md",
			"products/board_specs/AGENTS.md",
			"products/business_knowledge/evals/**",
			"products/dashboards/AGENTS.md",
			"products/dashboards/evals/**",
			"products/dashboards/scripts/**",
			"products/dashboards_v2/AGENTS.md",
			"products/data_catalog/scripts/**",
			"products/desktop/AGENTS.md",
			"products/desktop/apps/**",
			"products/desktop/packages/**",
			"products/desktop/scripts/**",
			"products/desktop/tooling/**",
			"products/desktop/tools/**",
			"products/engineering_analytics/AGENTS.md",
			"products/engineering_analytics/fixtures/**",
			"products/feature_flags/evals/**",
			"products/knowledge_writer/AGENTS.md",
			"products/logs/evals/**",
			"products/mcp_analytics/evals/**",
			"products/metrics/agent/**",
			"products/mobile/**",
			"products/notebooks/evals/**",
			"products/product_analytics/AGENTS.md",
			"products/review_hog/AGENTS.md",
			"products/review_hog/eval/**",
			"products/slack_app/evals/**",
			"products/stamphog/AGENTS.md",
			"products/support/**",
			"products/tasks/management/**",
			"products/tasks/scripts/**",
			"products/today/AGENTS.md",
			"products/visual_review/cli/**",
			"products/warehouse_sources/AGENTS.md",
			"products/warehouse_sources_queue/AGENTS.md",
			"products/web_analytics/scripts/**",
			"pytest.ini",
			"rust/common/{assignment-coordination,cohort-team-access,database,geoip,grpc}/**",
			"rust/common/{k8s-awareness,kafka-consumer,posthog,profiler,serve_metrics,sqlx-macros,temporal}/**",
			"rust/usage-ingestion-proto/**",
			"rust/{.cargo,.config,.sqlx,ai-research,batch-import-worker,bin}/**",
			"rust/{capture-load-gen,cohort-core,cohort-event-shuffler,cohort-seeder,cohort-stream-processor}/**",
			"rust/{connector-gateway-router,cymbal,cymbal-proto,deltalite}/**",
			"rust/{embedding-worker,feature-flags,flags-consumer,flags_read_store_migrations,hogql}/**",
			"rust/{hypercache-server,ingestion,ingestion-control-plane}/**",
			"rust/{ingestion-framework-node-port,kafka-assigner,kafka-assigner-proto}/**",
			"rust/{kafka-deduplicator,logs-ingestion}/**",
			"rust/{personhog-stateright,personhog-test-harness}/**",
			"rust/{persons_migrations_hobby,pgapi,pgcollector}/**",
			"rust/{property-defs-rs,property-vals-rs,replay-anonymizer-node,usage-ingestion}/**",
			"tools/snob_backend_test_selection_shadow.py",
			".enact/comp_py_repo_invariants.cue",
			".enact/timings/py_repo_invariants.json",
		]])
		// Repo invariants scan Python/TS/Rust/docs across the repository on disk (not just
		// via `git ls-files`), so the cone includes every top-level tree any invariant reads.
		workspace_scope: include: [
			".enact/e2e", ".enact/ci.cue",
			"posthog", "ee", "products", "common", "rust", "nodejs", "frontend",
			"services", "packages", "tools", "bin", "docker", "infra", "livestream",
			"proto", "hog",
			".agents", ".claude", ".semgrep",
			".github/scripts/check_touched_typing.py",
			".github/scripts/check-idor-model-coverage.py",
			".github/new-events-schema-targets.txt",
			".depot/workflows/ci-backend.yml",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"pytest.ini", "pytest_boot_gc.py",
			"AGENTS.md", "CLAUDE.md", ".oxfmtrc.json", "owners.yaml",
			"showcase/scripts", "showcase/pytest_plugins", ".enact/env/py-uv",
			".enact/timings/py_repo_invariants.json",
		]
		recorder:         "own"
		// Keep unsharded until enact stops splitting not_run tests in expand_heavy_file_rows.
		shards:           1
		max_shards:       1
		resources:        {cpus: 2.0, memory_mb: 5120}
		record_resources: {cpus: 2.0, memory_mb: 5120}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files:    _pyPlaceholderFiles
			default_target:       "posthog/test/repo_invariants"
			// `git grep` in test_dataclass_secret_fields.py reads the attributes of every
			// folder it passes; they don't change which files it lists.
			incidental_reads: [
				".depot/actions/paths-filter/.gitattributes",
				".gitattributes",
				".github/actions/paths-filter/.gitattributes",
				".github/actions/shared-image-releases/.gitattributes",
			]
			tests: [
				"posthog/test/repo_invariants/test_*.py",
				"posthog/test/repo_invariants/*_test.py",
			]
			not_run: [{
				tests: ["posthog/test/repo_invariants/test_generated_files_are_registered.py::test_every_output_reaches_the_drift_check"]
				reason: "Reads upstream .github/workflows/ci-python.yml jobs.changes filter, replaced by Enact workflows on onboard (attested via pytest_attested_exclusions.py)."
			}, {
				tests: ["posthog/test/repo_invariants/test_startup_import_budget.py::test_no_new_heavy_imports_at_setup"]
				reason: "Compares each package's import time with a 100 ms limit, so the result depends on machine load: posthoganalytics took 89 ms on an idle machine and 115 ms beside another shard. test_django_setup_does_not_import_heavy_subsystems still checks the forbidden imports without timing (attested via pytest_attested_exclusions.py)."
			}]
			// `enact_footprint/state.py` drops dot-prefixed reads (`.agents`, `.claude`,
			// `.semgrep`, `.github/scripts`, `.github/new-events-schema-targets.txt`,
			// `.depot/workflows`, `.oxfmtrc.json`), so static rules route edits to those
			// paths directly to their invariant tests without waking narrow siblings.
			rules: [
				{
					match:   _livePgGuardInputs
					command: "printf '%s\\n' posthog/test/repo_invariants/test_live_pg_migrations.py"
				},
				{
					match:   [".agents/**", ".claude/**", "**/.agents/**", "**/.claude/**"]
					command: "printf '%s\\n' posthog/test/repo_invariants/test_agent_instruction_paths.py posthog/test/repo_invariants/test_agents_md_enforcement_tags.py"
				},
				{
					match:   [".semgrep/**"]
					command: "printf '%s\\n' posthog/test/repo_invariants/test_agents_md_enforcement_tags.py posthog/test/repo_invariants/test_egress_vendor_host_rule.py"
				},
				{
					match:   [".github/scripts/check_touched_typing.py", ".github/scripts/check-idor-model-coverage.py"]
					command: "printf '%s\\n' posthog/test/repo_invariants/test_agents_md_enforcement_tags.py"
				},
				{
					match:   [".depot/workflows/ci-backend.yml"]
					command: "printf '%s\\n' posthog/test/repo_invariants/test_signals_scout_tool_citations.py posthog/test/repo_invariants/test_events_json_prune_removal.py"
				},
				{
					match:   [".github/new-events-schema-targets.txt"]
					command: "printf '%s\\n' posthog/test/repo_invariants/test_events_json_prune_removal.py"
				},
				{
					match:   [".oxfmtrc.json"]
					command: "printf '%s\\n' posthog/test/repo_invariants/test_generated_files_are_registered.py"
				},
				{
					match:  ["**"]
					engine: "reach"
				},
			]
			fallback: "none"
		}
		jobs: test: {
			pr_pass_reuse: true
			tasks: [{
				command:          "bash -c 'if [ \"$1\" = \"@\" ]; then exec env -u REQUESTS_CA_BUNDLE -u CURL_CA_BUNDLE TEST=1 SKIP_SERVICE_VERSION_REQUIREMENTS=1 ENACT_PYTEST_XDIST_WORKERS=2 ENACT_PYTEST_TIMINGS_CACHE=.enact/timings/py_repo_invariants.json bash showcase/scripts/run_sharded_pytest.sh posthog/test/repo_invariants; else exec env -u REQUESTS_CA_BUNDLE -u CURL_CA_BUNDLE TEST=1 SKIP_SERVICE_VERSION_REQUIREMENTS=1 ENACT_PYTEST_XDIST_WORKERS=2 ENACT_PYTEST_TIMINGS_CACHE=.enact/timings/py_repo_invariants.json bash showcase/scripts/run_sharded_pytest.sh \"$1\"; fi' _ @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services:         []
			}]
		}
	}
}
