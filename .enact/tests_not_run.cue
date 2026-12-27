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
		reason: "upstream's ci-mcp.yml: comp_mcp runs the unit tests only, the Hono, worker and integration tests are still to come"
		tests: [
			"services/mcp/**",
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
		reason: "developer tools: upstream's ci-python.yml and ci-scripts.yml, a suite of their own is still to come"
		tests: [
			"tools/hogli/**",
			"tools/hogli-commands/**",
			"packages/owners-yaml/**",
			"products/stamphog/**",
			"bin/test/**",
			"tools/deploy-requirements/**",
			"tools/test_playwright_spec_selection.py",
		]
	},
	{
		reason: "upstream's ci-hog.yml: a suite of their own is still to come"
		tests: [
			"common/hogvm/python/test/**",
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
		reason: "modules named like tests"
		tests: [
			"products/experiments/stats/bayesian/tests.py",
			"products/experiments/stats/frequentist/tests.py",
			"ee/hogai/utils/tests.py",
			"nodejs/src/cdp/services/hogflows/actions/ab_test.ts",
		]
	},
]
