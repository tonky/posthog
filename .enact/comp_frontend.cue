package replay

import "list"

// Complete last 129 frontend targets (fe-4 99 + fe-5 30) on ax102 512 MiB (77c6e55662).

let _frontendBuildProductsInputs = [
	"products/*/frontend/**",
	"products/*/*.{ts,tsx,js,jsx,json}",
	"products/games/**",
	"products/canvas/packages/**",
	"products/ai_observability/shared/**",
	"products/*/mcp/**",
]
let _frontendBuildOnceKey = [
	"package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "turbo.json", "tsconfig.json",
	"patches/**", "showcase/scripts/build_once.sh", "showcase/scripts/exclusive.sh", "showcase/scripts/build_quill.sh",
]
let _frontendBuildCmd = #"showcase/scripts/build_once.sh frontend-build frontend/dist/.enact-build-key frontend ':(glob)products/*/frontend/**' ':(glob)products/*/*.ts' ':(glob)products/*/*.tsx' ':(glob)products/*/*.js' ':(glob)products/*/*.jsx' ':(glob)products/*/*.json' products/games products/canvas/packages products/ai_observability/shared ':(glob)products/*/mcp/**' common packages ee/frontend services/mcp/src/ui-apps package.json pnpm-lock.yaml pnpm-workspace.yaml turbo.json tsconfig.json patches ':(exclude,glob)**/*.test.*' ':(exclude,glob)**/*.spec.*' ':(exclude,glob)**/__snapshots__/**' ':(exclude,glob)**/*.stories.*' -- bash -c 'showcase/scripts/build_quill.sh && showcase/scripts/build_hogvm.sh && showcase/scripts/build_products.sh && pnpm --filter=@posthog/frontend build && mkdir -p frontend/dist/.enact-esbuild-meta && cp -f frontend/*-esbuild-meta.json frontend/dist/.enact-esbuild-meta/ && node -e "const fs=require(\"fs\"),p=require(\"path\"),d=\"frontend/dist/.enact-esbuild-meta\",rs=[...new Set([process.cwd(),fs.realpathSync(process.cwd()),process.env.PWD].filter(Boolean))].sort((a,b)=>b.length-a.length);for(const f of fs.readdirSync(d)){if(!f.endsWith(\"-esbuild-meta.json\"))continue;const fp=p.join(d,f);let s=fs.readFileSync(fp,\"utf8\"),o=s;for(const r of rs){const a=s.split(r);if(a.length>1){for(let i=0;i<a.length-1;i++)a[i]=a[i].replace(/[A-Za-z0-9_.-]+:\$/,\"\");s=a.join(\"..\")}}if(s!==o)fs.writeFileSync(fp,s)}"'"#
let _frontendExtrasBuildCmd = #"showcase/scripts/build_once.sh frontend-extras-build .enact/state/frontend-dist-extras/.enact-extras-build-key frontend ':(glob)products/*/frontend/**' ':(glob)products/*/*.ts' ':(glob)products/*/*.tsx' ':(glob)products/*/*.js' ':(glob)products/*/*.jsx' ':(glob)products/*/*.json' products/games products/canvas/packages products/ai_observability/shared ':(glob)products/*/mcp/**' common packages ee/frontend services/mcp/src/ui-apps package.json pnpm-lock.yaml pnpm-workspace.yaml turbo.json tsconfig.json patches ':(exclude,glob)**/*.test.*' ':(exclude,glob)**/*.spec.*' ':(exclude,glob)**/__snapshots__/**' ':(exclude,glob)**/*.stories.*' -- bash -c 'rm -rf frontend/dist .enact/state/frontend-dist-extras && mkdir -p .enact/state && showcase/scripts/build_quill.sh && showcase/scripts/build_hogvm.sh && showcase/scripts/build_products.sh && pnpm --filter=@posthog/frontend build && mv frontend/dist .enact/state/frontend-dist-extras && mkdir -p .enact/state/frontend-dist-extras/.enact-esbuild-meta && cp -f frontend/*-esbuild-meta.json .enact/state/frontend-dist-extras/.enact-esbuild-meta/ && node -e "const fs=require(\"fs\"),p=require(\"path\"),d=\".enact/state/frontend-dist-extras/.enact-esbuild-meta\",rs=[...new Set([process.cwd(),fs.realpathSync(process.cwd()),process.env.PWD].filter(Boolean))].sort((a,b)=>b.length-a.length);for(const f of fs.readdirSync(d)){if(!f.endsWith(\"-esbuild-meta.json\"))continue;const fp=p.join(d,f);let s=fs.readFileSync(fp,\"utf8\"),o=s;for(const r of rs){const a=s.split(r);if(a.length>1){for(let i=0;i<a.length-1;i++)a[i]=a[i].replace(/[A-Za-z0-9_.-]+:\$/,\"\");s=a.join(\"..\")}}if(s!==o)fs.writeFileSync(fp,s)}"'"#
let _frontendBuildKey = list.Concat([[
	"frontend/**",
	"common/esbuilder/**", "common/tailwind/**", "common/replay-shared/**",
	"common/replay-headless/**", "common/plugin_transpiler/**",
	"common/hogvm/typescript/**",
	"packages/quill/**", "packages/llm-normalizer/**", "packages/agent/packages/agent-contracts/**",
	"ee/frontend/**", "services/mcp/src/ui-apps/**",
	"showcase/scripts/build_hogvm.sh", "showcase/scripts/build_products.sh",
], _frontendBuildProductsInputs, _frontendBuildOnceKey])
let _frontendBuildExclude = [
	"**/*.test.*",
	"**/*.spec.*",
	"**/__snapshots__/**",
	"**/*.stories.*",
	"**/test_*.py",
	"**/*_test.py",
]

pipeline: components: frontend: {
	name:        "frontend"
	kind:        "service"
	root:        "."
	depends_on:  ["js-root", "quill", "replay_shared", "hogvm"]
	technology:       "typescript"
	toolchain: node: {
		package_manager: "pnpm"
		workspaces: ["frontend", "common/storybook"]
	}
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: [
		"frontend/**",
		"products/*/frontend/**",
		"products/*/*.{ts,tsx,json}",
		"docs/onboarding/**",
		"common/esbuilder/**",
		"common/storybook/**",
		"common/tailwind/**",
		"packages/llm-normalizer/**",
		"products/*/mcp/**",
		".kearc",
		"posthog.json",
		"postcss.config.js",
		".github/scripts/jest-retries.cjs",
		"posthog/hogql_queries/utils/breakdowns.py",
		".agents/skills/modifying-taxonomic-filter/references/telemetry-contract.md",
		"playwright/playwright.quarantine.ts",
		"services/mcp/src/tools/generated/logs.ts",
		"services/mcp/schema/generated-tool-definitions.json",
		"bin/lint-complexity.mjs",
		"showcase/scripts/run_frontend_tests.sh",
		"showcase/scripts/build_products.sh",
		".enact/comp_frontend.cue",
	]
	workspace_scope: include: [
		"frontend",
		"ee/frontend",
		"products",
		"packages",
		"common",
		"docs/onboarding",
		".github/scripts/jest-retries.cjs",
		"posthog/hogql_queries/utils/breakdowns.py",
		".agents/skills/modifying-taxonomic-filter/references/telemetry-contract.md",
		"playwright/playwright.quarantine.ts",
		"playwright/utils",
		"services/mcp/src/tools/generated/logs.ts",
		"services/mcp/src/ui-apps",
		"services/mcp/tests",
		"services/mcp/schema/generated-tool-definitions.json",
		"patches",
		"showcase/scripts",
		"bin",
	]
	recorder:    "own_linux"
	recorded_by: ["enact-node"]
	target_scope: {
		tests: [
			"frontend/src/**/*.test.ts",
			"frontend/src/**/*.test.tsx",
			"frontend/src/**/*.spec.ts",
			"frontend/src/**/*.spec.tsx",
			"frontend/bin/**/*.test.ts",
			"frontend/bin/**/*.test.tsx",
			"frontend/plugins/**/*.test.ts",
			"frontend/plugins/**/*.test.tsx",
			"products/*/frontend/**/*.test.ts",
			"products/*/frontend/**/*.test.tsx",
			"products/*/*.test.ts",
			"products/*/*.test.tsx",
			"products/product_analytics/frontend/insights/insightScene/InsightPageHeader.spec.tsx",
			"packages/llm-normalizer/src/**/*.test.ts",
			"packages/llm-normalizer/src/**/*.test.tsx",
			"products/*/mcp/**/*.test.ts",
			"products/*/mcp/**/*.test.tsx",
			"common/esbuilder/**/*.test.ts",
			"common/esbuilder/**/*.test.tsx",
			"common/storybook/**/*.test.ts",
			"common/storybook/**/*.test.tsx",
		]
		incidental_reads: [
			".gitignore",
			"**/.gitignore",
			"products/desktop/**",
			"products/mobile/**",
			"products/visual_review/cli/**",
			"products/canvas/packages/canvas_builder/package.json",
			"playwright/package.json",
			"playwright/playwright.quarantine.reporter.ts",
		]
	}
	shards: 16
	record_resources: resources
	resources: {cpus: 3, memory_mb: 4608}
	jobs: {
		build: {
			environment_file: ".enact/env/node/enve.cue"
			services:         false
			builds:           true
			worker:           "github"
			resources:        {cpus: 4.0, memory_mb: 8192}
			outputs: {
				arch_independent: true
				paths:            ["frontend/dist"]
				key:              _frontendBuildKey
				exclude:          _frontendBuildExclude
			}
			needs: ["quill:build"]
			tasks: [{command: _frontendBuildCmd, timeout: "20m", env: {GOMEMLIMIT: "5GiB", POSTHOG_DISABLE_SOURCEMAPS: "1", POSTHOG_BUILD_BUNDLES: "app"}}]
		}
		build_extras: {
			environment_file: ".enact/env/node/enve.cue"
			services:         false
			builds:           true
			worker:           "github"
			resources:        {cpus: 4.0, memory_mb: 8192}
			outputs: {
				arch_independent: true
				paths:            [".enact/state/frontend-dist-extras"]
				key:              _frontendBuildKey
				exclude:          _frontendBuildExclude
			}
			needs: ["quill:build"]
			tasks: [{command: _frontendExtrasBuildCmd, timeout: "20m", env: {GOMEMLIMIT: "5GiB", POSTHOG_DISABLE_SOURCEMAPS: "1", POSTHOG_BUILD_BUNDLES: "extras"}}]
		}
		test: {
			pr_pass_reuse: true
			// Drop files that passed on an earlier push of the PR before sharding.
			pr_pass_reuse_files: true
			tasks: [{command: "bash -c 'showcase/scripts/exclusive.sh frontend-build-products pnpm --dir frontend build:products && ENACT_JEST_BATCHED_MARKER=1 exec showcase/scripts/run_frontend_tests.sh @{targets_file}'"}]
		}
	}
}
