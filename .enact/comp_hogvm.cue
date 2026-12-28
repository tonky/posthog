package replay

import "list"

let _hogvmBuildOnceKey = [
	"package.json",
	"pnpm-lock.yaml",
	"pnpm-workspace.yaml",
	"turbo.json",
	"tsconfig.json",
	"patches/**",
	"bin/turbo",
	"showcase/scripts/build_once.sh",
	"showcase/scripts/build_hogvm.sh",
]

pipeline: components: hogvm: {
	name:             "hogvm"
	kind:             "library"
	root:             "common/hogvm/typescript"
	depends_on:       ["js-root"]
	technology:       "typescript"
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: [
		"common/hogvm/*",
		"common/hogvm/typescript/**",
		"common/hogvm/stl/**",
		"common/hogvm/__tests__/**",
		"showcase/scripts/build_once.sh",
		"showcase/scripts/build_hogvm.sh",
		".enact/comp_hogvm.cue",
	]
	workspace_scope: include: ["common/hogvm", "showcase/scripts", "patches", "bin"]
	recorder: "trace"
	target_scope: tests: ["common/hogvm/typescript/src/__tests__/**/*.test.ts"]
	record_resources: resources
	resources: {cpus: 2, memory_mb: 2048}
	typecheck: "pnpm --filter=@posthog/hogvm typecheck"
	jobs: {
		build: {
			services:  false
			builds:    true
			worker:    "ax102"
			resources: {cpus: 2.0, memory_mb: 2048}
			outputs: {
				arch_independent: true
				paths: [
					"common/hogvm/typescript/dist",
					"common/hogvm/typescript/dist/.enact-build-key",
				]
				key: list.Concat([["common/hogvm/typescript/**"], _hogvmBuildOnceKey])
			}
			tasks: [{
				dir:     "."
				command: "rm -f common/hogvm/typescript/dist/.enact-build-key && showcase/scripts/build_hogvm.sh"
				timeout: "15m"
			}]
		}
		test: {
			pr_pass_reuse: true
			tasks: [{command: #"bash -c 'args=(); for t in "$@"; do args+=("${t#common/hogvm/typescript/}"); done; exec pnpm exec jest --runInBand --forceExit "${args[@]}"' _ {targets}"#}]
		}
	}
}
