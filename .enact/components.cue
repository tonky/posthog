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
		"bin/*.py", "bin/*.mjs", "cli/**", "clickhouse-udfs/**", "common/**", "conftest.py",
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

	components: {
		root: {
			name:        "root"
			kind:        "toolchain"
			root:        "."
			watch_paths: ["enve.cue", "enve.lock", ".enact/ci.cue", ".enact/components.cue", "bin/**"]
			workspace_scope: include: ["bin"]
		}
		"ci-infra": {
			name:        "ci-infra"
			kind:        "toolchain"
			root:        "."
			watch_paths: [".enact/ci_binaries.cue", "cue.mod/**", ".github/workflows/**"]
			workspace_scope: include: ["bin"]
		}
		"js-root": {
			name:        "js-root"
			kind:        "toolchain"
			root:        "."
			depends_on:  ["root"]
			watch_paths: ["package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "turbo.json", "tsconfig.json", "patches/**"]
			workspace_scope: include: ["bin"]
		}
		oauth_proxy: {
			name:        "oauth_proxy"
			kind:        "service"
			root:        "services/oauth-proxy"
			depends_on:  ["js-root"]
			technology:  "typescript"
			watch_paths: ["services/oauth-proxy/**"]
			workspace_scope: include: ["services/oauth-proxy", "patches", "bin"]
			target_scope: tests: ["services/oauth-proxy/tests/**/*.test.ts"]
			resources: {cpus: 2, memory_mb: 2048}
			typecheck: "pnpm --filter=@posthog/auth-proxy typecheck"
			test:      #"bash -c 'exec pnpm exec vitest run "${@#services/oauth-proxy/}"' _ {targets}"#
		}
		agent_proxy: {
			name:        "agent_proxy"
			kind:        "service"
			root:        "services/agent-proxy"
			depends_on:  ["js-root"]
			technology:  "typescript"
			watch_paths: ["services/agent-proxy/**", "ee/hogai/sandbox/turn_event_contract.json"]
			workspace_scope: include: ["services/agent-proxy", "ee/hogai/sandbox", "patches", "bin"]
			target_scope: tests: ["services/agent-proxy/tests/**/*.test.ts"]
			resources: {cpus: 2, memory_mb: 2048}
			lint:      "pnpm --filter=@posthog/agent-proxy lint"
			typecheck: "pnpm --filter=@posthog/agent-proxy typecheck"
			build:     "pnpm --filter=@posthog/agent-proxy build"
			test:      #"bash -c 'exec pnpm exec vitest run "${@#services/agent-proxy/}"' _ {targets}"#
		}
	}
}
