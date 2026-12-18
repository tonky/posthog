package replay

pipeline: {
	// Include `bin` in every sparse cone (repo toolchain directory) and ignore unonboarded paths.
	workspace_scope: {
		include: ["bin"]
		ignore: [
		".agents/**", ".claude/**", ".coderabbit.yaml", ".codex/**", ".config/**",
		".cursor/**", ".cursorignore", ".cursorrules", ".dagster_home/**", ".depot/**",
		".dockerignore", ".easignore", ".editorconfig", ".emdash.json",
		".env.development", ".env.example", ".env.local.example", ".env.services", ".envrc",
		".flox/**", ".git-blame-ignore-revs", ".gitattributes",
		".github/.pinact.yaml", ".github/CODEOWNERS", ".github/ISSUE_TEMPLATE/**",
		".github/actionlint.yaml", ".github/actions/**", ".github/auto-assign-labels.json",
		".github/clickhouse-schema-cache/**", ".github/clickhouse-versions.json",
		".github/coverage-core.cfg", ".github/dependabot.yml",
		".github/dockerignore-drop-allowlist.txt", ".github/mypy-problem-matcher.json",
		".github/new-events-schema-targets.txt", ".github/openapi-problem-matcher.json",
		".github/owners.yaml", ".github/posthog-logo-*.svg", ".github/pr-deploy/**",
		".github/pull_request_template.md", ".github/renovate.json5",
		".github/required-status-checks.txt", ".github/rust-images.yml",
		".github/scripts/**", ".github/shared-image-releases.yaml",
		".github/ty-problem-matcher.json",
		".gitignore", ".greptile/**", ".husky/**", ".idea/**", ".interface-design/**",
		".kearc", ".mcp.json", ".nvmrc", ".oss-scanner/**", ".oxfmtrc.json",
		".oxlintrc.json", ".oxlintrc.react-doctor.json", ".posthog-code/**",
		".prettierignore", ".run/**", ".semgrep/**", ".stamphog/**",
		".stylelintignore", ".stylelintrc.js", ".superset/**", ".test_quarantine.json",
		".trunk/**", ".vscode/**", ".watchmanconfig", ".worktreeinclude", ".worktreelink",
		".zed/**",
		"AGENTS.md", "AI_POLICY.md", "CHANGELOG.md", "CLAUDE.md", "CONTRIBUTING.md",
		"Dockerfile*", "LICENSE", "README.md",
		"bin/*.py", "bin/*.mjs", "cli/**", "clickhouse-udfs/**",
		"common/AGENTS.md", "common/CLAUDE.md", "common/README.md", "common/__init__.py",
		"common/esbuilder/**", "common/fixtures/**", "common/hogql_parser/**", "common/hogvm/**",
		"common/ingestion/**", "common/log-scrubbing/**", "common/migration_utils/**",
		"common/plugin_transpiler/**", "common/replay-headless/**", "common/storybook/**",
		"common/tailwind/**", "conftest.py",
		"dagster_cloud.yaml", "depot.json", "devenv/**", "dist-workspace.toml",
		"docker/**", "docker-compose*.yml", "docs/**", "ee/**", "frontend/**",
		"funnel-udf/**", "hog/**", "hogli.yaml", "hoglint.*", "livestream/**",
		"manage.py", "nodejs/**", "orca.yaml", "otel-collector-config.dev.yaml",
		"owners.yaml", "packages/**", "playwright/**", "postcss.config.js",
		"posthog/**", "posthog.json", "products/**", "proto/**",
		"pyproject.toml", "pytest.ini", "pytest_boot_gc.py", "rust/**",
		"services/README.md", "services/credentials-service/**",
		"services/hogql-language-service/**", "services/integration-service/**",
		"services/llm-gateway/**", "services/mcp/**",
		"services/stripe-app/**", "services/stripe-mock/**",
		"share/**", "t3.json", "terraform/**", "tools/**",
		"tsconfig.dev.json", "tsconfig.kea-typegen.json", "uv.lock",
		]
	}
}
