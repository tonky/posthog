package replay

import "list"

// Complete remaining 510 partial + agent in single-attempt 512 MiB pass (77c6e55662).

let _quillBuildOnceKey = [
	"package.json",
	"pnpm-lock.yaml",
	"pnpm-workspace.yaml",
	"turbo.json",
	"tsconfig.json",
	"patches/**",
	"showcase/scripts/build_once.sh",
	"showcase/scripts/exclusive.sh",
	"showcase/scripts/build_quill.sh",
]

pipeline: components: quill: {
	name:        "quill"
	kind:        "library"
	root:        "packages/quill"
	depends_on:  ["js-root"]
	technology:       "typescript"
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: ["packages/quill/**", "frontend/public/geo/ne_10m_admin_1_states_provinces.json", "showcase/scripts/run_frontend_tests.sh", "showcase/scripts/jest_clean_attempt_reporter.cjs", "showcase/scripts/build_once.sh", "showcase/scripts/build_quill.sh", ".enact/comp_quill.cue"]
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
		full_component_paths: [
			"showcase/scripts/run_frontend_tests.sh",
			"showcase/scripts/jest_clean_attempt_reporter.cjs",
		]
		tests:            ["packages/quill/packages/*/src/**/*.test.ts", "packages/quill/packages/*/src/**/*.test.tsx"]
		incidental_reads: ["products/desktop/**", "products/mobile/**", "products/canvas/packages/canvas_builder/package.json", "frontend/src/**/*.test.ts", "frontend/src/**/*.test.tsx"]
	}
	record_resources: {cpus: 2, memory_mb: 4096}
	resources: {cpus: 2, memory_mb: 2560}
	jobs: {
		build: {
			services:  false
			builds:    true
			worker:    "ax102"
			resources: {cpus: 2.0, memory_mb: 4096}
			outputs: {
				arch_independent: true
				paths: [
					"packages/quill/packages/quill/dist",
					"packages/quill/packages/tokens/dist",
					"packages/quill/packages/primitives/dist",
					"packages/quill/packages/components/dist",
					"packages/quill/packages/charts/dist",
					"packages/quill/packages/blocks/dist",
					"packages/quill/packages/quill/dist/.enact-build-key",
				]
				key: list.Concat([["packages/quill/**"], _quillBuildOnceKey])
			}
			tasks: [{command: "rm -f packages/quill/dist/.enact-build-key && ../../showcase/scripts/build_quill.sh", timeout: "15m"}]
		}
		test: {
			pr_pass_reuse: true
			tasks: [{command: #"bash -c 'mkdir -p ../../packages/llm-normalizer/src ../../common/esbuilder ../../common/storybook/.storybook; args=(); if [ "$#" -eq 0 ]; then while IFS= read -r f; do args+=("packages/quill/$f"); done < <(find packages -path "*/src/*" \( -name "*.test.ts" -o -name "*.test.tsx" \) | sort); else args=("$@"); fi; ENACT_JEST_BATCHED_MARKER=1 exec ../../showcase/scripts/run_frontend_tests.sh "${args[@]}"' _ {targets}"#}]
		}
	}
}
