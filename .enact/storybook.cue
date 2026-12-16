package replay

import "list"

_storybookTestJob: {
	environment_file: ".enact/env/storybook/enve.cue"
	// Phase 2 slim runner: storybook:test / storybook:webkit --use-built only execute the
	// standalone `.enact/storybook-runner` (~678 pkgs, ~132 MB gzip) warmed by
	// `storybook-runner-deps`, skipping the 1.357 GB root `node_l1_cache` and 104-workspace install.
	technology: "shell"
	services:   false
	needs:      ["build", "quill:build"]
	// Measured 2.02c avg (2.25c max, CPU-pegged on 2c) and 4.68 GiB task peak across 8 shards on PR #235; 3c / 6144M speeds up all 8 shards.
	resources:        *{cpus: 3.0, memory_mb: 6144} | _
	_args:            string | *""
	tasks: [
		{name: "Run Tests", command: "showcase/scripts/run_storybook_tests.sh --use-built \(_args){shard_index} {shard_total} @{targets_file}", timeout: "45m"},
	]
}

pipeline: components: {
	"storybook_harness": _harness & {
		name:       "storybook_harness"
		title:      "Storybook runner and footprint instrumentation"
		technology: "typescript"
		depends_on: ["js-root", "build_once"]
		watch_paths: [
			".enact/env/storybook/**",
			".enact/storybook-runner/**",
			"common/storybook/.storybook-enact/**",
			"common/storybook/.storybook-enact-runner/**",
			"common/storybook/.storybook/enact-loads.ts",
			"common/storybook/.storybook/plugins/vite-enact-chunks-plugin.ts",
			"showcase/scripts/run_storybook_tests.sh",
			"showcase/scripts/setup_storybook_runner.sh",
			".enact/recorders/storybook/storybook_footprint.mjs",
			"showcase/scripts/storybook_footprint.mjs",
		]
	}
	_scope: {
		fallback: "all"
		tests: [
			"frontend/src/**/*.stories.{js,jsx,ts,tsx}",
			"products/**/frontend/**/*.stories.{js,jsx,ts,tsx}",
			"products/**/mcp/apps/**/*.stories.{js,jsx,ts,tsx}",
			"services/mcp/src/ui-apps/**/*.stories.{js,jsx,ts,tsx}",
			"packages/quill/packages/charts/src/**/*.stories.{js,jsx,ts,tsx}",
		]
		rules: [
			{
				match: [
					"frontend/**/*.{ts,tsx,js,jsx,mjs}", "products/**/*.{ts,tsx,js,jsx,mjs}",
					"ee/frontend/**/*.{ts,tsx,js,jsx}", "services/mcp/src/ui-apps/**/*.{ts,tsx}",
					"packages/quill/**/*.{ts,tsx}",
				]
				engine:      "typescript"
				granularity: "file"
			},
			{
				match:  ["frontend/snapshots.yml", "**/*.test.*", "**/*.spec.*", "common/hogvm/typescript/src/**/__tests__/**"]
				action: "ignore"
			},
		]
	}
	"storybook": {
		name:        "storybook"
		title:       "Storybook visual regression"
		description: "Every story rendered in chromium by @storybook/test-runner, its screenshots captured"
		technology:  "typescript"
		root:        "."
		depends_on:  ["frontend", "storybook_harness", "vitest_marker"]
		workspace_scope: {
			include: [
				"frontend", "products", "packages", "common", "ee/frontend",
				"services/mcp/src/ui-apps", "posthog/templates/replay_player_frame",
			]
			ignore: _productsFrontendBin
		}
		watch_paths: list.Concat([[
			"common/hogvm/typescript/{tsconfig.json,tsconfig.build.json}",
			"frontend/src/**/*.stories.{js,jsx,ts,tsx}",
			"products/**/frontend/**/*.stories.{js,jsx,ts,tsx}",
			"products/*/mcp/apps/**",
			"packages/quill/packages/charts/src/**/*.stories.{js,jsx,ts,tsx}",
			"ee/frontend/**",
			"services/mcp/src/ui-apps/**",
			"playwright.config.ts",
			"patches/jest-junit@16.0.0.patch",
		], _storybookConfig])
		jobs: {
			build: {
				name:             "Build"
				environment_file: ".enact/env/js/enve.cue"
				services:         false
				needs:     ["quill:build"]
				resources: {cpus: 4.0, memory_mb: 12288}
				outputs: {
					arch_independent: true
					consumer_scope: {
						env:                         "STORYBOOK_STORIES"
						consumers:                   ["storybook:test", "storybook:webkit"]
						max_targets:                 40
						max_percent:                 25
						fallback_if_target_contains: ["@storybook/addon-links"]
					}
					paths: [
						"common/storybook/dist",
						"common/hogvm/typescript/dist", "frontend/.cache/products.hash",
					]
					key: list.Concat([[
						"frontend/**",
						"common/storybook/**", "common/esbuilder/**", "common/tailwind/**",
						"common/replay-shared/**", "common/replay-headless/**",
						"common/plugin_transpiler/**", "common/hogvm/typescript/**",
						"packages/quill/**", "packages/llm-normalizer/**", "packages/agent/packages/agent-contracts/**", "ee/frontend/**",
						"services/mcp/src/ui-apps/**", "posthog/templates/replay_player_frame/**",
						"package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "turbo.json",
						"tsconfig.json", "patches/**",
						"showcase/scripts/{run_storybook_tests.sh,build_once.sh,build_quill.sh,build_hogvm.sh,build_products.sh,exclusive.sh}",
					], _productsFrontendInputs])
					exclude: [
						"**/*.test.*",
						"**/*.spec.*",
						"**/__snapshots__/**",
						"**/test_*.py",
						"**/*_test.py",
					]
				}
				tasks: [{name: "Build Storybook", command: "showcase/scripts/run_storybook_tests.sh --build", timeout: "30m"}]
			}
			test: _storybookTestJob & {
				name:          "Test"
				pr_pass_reuse: true
				shards:        8
				recorder:      "own"
				recorded_by:   ["storybook_footprint.mjs"]
				// 8-way Storybook peaked at 6.26 GiB nonreclaimable / 9-12 GiB total in A25 (699-sol, 706-sol, 707-sol);
				// preserve the proven 4c/12g class (10240 + 2048 reserve -> c4m12g) until a matched smaller-class canary.
				record_resources: {cpus: 4.0, memory_mb: 10240}
			}
			webkit: _storybookTestJob & {
				name:         "WebKit"
				events:       ["push", "workflow_dispatch", "merge_group", "schedule"]
				shards:       4
				resources:    {cpus: 2.0, memory_mb: 11264}
				_args:        "--browser webkit "
				target_scope: _scope & {footprints_from: "storybook:test"}
			}
		}
		target_scope: _scope
	}
}
