package replay

// Complete remaining 510 partial + agent in single-attempt 512 MiB pass (77c6e55662).

pipeline: components: quill: {
	name:        "quill"
	kind:        "library"
	root:        "packages/quill"
	depends_on:  ["js-root"]
	technology:       "typescript"
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: ["packages/quill/**", "frontend/public/geo/ne_10m_admin_1_states_provinces.json", "showcase/scripts/run_frontend_tests.sh", ".enact/comp_quill.cue"]
	workspace_scope: include: [
		"packages/quill",
		"frontend",
		"products/*/package.json",
		".github/scripts/jest-retries.cjs",
		"showcase/scripts",
		"patches",
		"bin",
	]
	recorder:    "own_linux"
	recorded_by: ["enact-node"]
	target_scope: {
		tests:            ["packages/quill/packages/*/src/**/*.test.ts", "packages/quill/packages/*/src/**/*.test.tsx"]
		incidental_reads: ["products/desktop/**", "products/mobile/**", "products/canvas/packages/canvas_builder/package.json", "frontend/src/**/*.test.ts", "frontend/src/**/*.test.tsx"]
	}
	record_resources: {cpus: 2, memory_mb: 4096}
	resources: {cpus: 2, memory_mb: 2560}
	build: "pnpm --filter @posthog/quill-workspace build"
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: #"bash -c 'mkdir -p ../../packages/llm-normalizer/src ../../common/esbuilder ../../common/storybook/.storybook; args=(); if [ "$#" -eq 0 ]; then while IFS= read -r f; do args+=("packages/quill/$f"); done < <(find packages -path "*/src/*" \( -name "*.test.ts" -o -name "*.test.tsx" \) | sort); else args=("$@"); fi; ENACT_JEST_BATCHED_MARKER=1 exec ../../showcase/scripts/run_frontend_tests.sh "${args[@]}"' _ {targets}"#}]
	}
}
