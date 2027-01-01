package replay

// Test files no suite here runs, and who does. `enact check --strict` flags any other.
pipeline: tests_not_run: [
	{
		reason: "the desktop app: upstream's desktop-ci.yml and its live agent runs, not part of this pipeline"
		tests: [
			"products/desktop/**",
			"packages/agent/packages/agent/e2e/**",
		]
	},
	{
		reason: "the mobile app and its replay player: upstream's mobile-ci.yml, not part of this pipeline"
		tests: [
			"products/mobile/**",
			"common/replay-headless/**",
		]
	},
	{
		reason: "upstream's ci-credentials-service.yml, not part of this pipeline"
		tests: [
			"services/credentials-service/tests/integration/**",
		]
	},
	{
		reason: "upstream's ci-deltalite-python.yml, which builds the wheel first: not part of this pipeline"
		tests: [
			"rust/deltalite/python/tests/**",
		]
	},
	{
		reason: "they test a running deployment and need its credentials"
		tests: [
			"common/ingestion/acceptance_tests/**",
		]
	},
	{
		reason: "upstream's ci-storybook.yml, not part of this pipeline"
		tests: [
			"products/visual_review/cli/**",
		]
	},
	{
		reason: "upstream's ci-hobby.yml, ci-scripts.yml and ci-e2e-playwright.yml, for deployment files and upstream's own spec selection: not part of this pipeline"
		tests: [
			"bin/test/test_render_hobby_compose.py",
			"tools/deploy-requirements/**",
			"tools/test_playwright_spec_selection.py",
		]
	},
	{
		reason: "no upstream workflow runs them either"
		tests: [
			"bin/test/test_check_uv_python_compatibility.py",
			"bin/test/test_lint_duplication.py",
			"bin/test/test_report_migration_outcome.py",
		]
	},
	{
		reason: "no Node suite lists it yet"
		tests: [
			"nodejs/src/capabilities.test.ts",
		]
	},
	{
		reason: "upstream runs it nowhere either: the billing product has no backend:test"
		tests: [
			"products/billing/skills/**",
		]
	},
	{
		reason: "example code the semgrep rules are tested on, not tests"
		tests: [
			".semgrep/rules/**",
		]
	},
	{
		reason: "stdlib unittest for CI wrapper .enact/session_replay/run_session_replay_pytest.py; no pipeline job runs it"
		tests: [
			".enact/session_replay/test_run_session_replay_pytest.py",
		]
	},
	{
		reason: "modules named like tests"
		tests: [
			"products/experiments/stats/bayesian/tests.py",
			"products/experiments/stats/frequentist/tests.py",
			"ee/hogai/utils/tests.py",
			"nodejs/src/cdp/services/hogflows/actions/ab_test.ts",
			"services/mcp/scripts/load-test.ts",
			"tools/hogli-commands/hogli_commands/test_runner.py",
		]
	},
]
