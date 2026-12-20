package replay

pipeline: components: replay_shared: {
	name:        "replay_shared"
	kind:        "library"
	root:        "common/replay-shared"
	depends_on:  ["js-root"]
	technology:       "typescript"
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: ["common/replay-shared/**", "frontend/jest.quarantine.ts", ".github/scripts/jest-retries.cjs", ".enact/comp_replay_shared.cue"]
	workspace_scope: include: ["common/replay-shared", "frontend", ".github/scripts", "patches", "bin"]
	recorder: "trace"
	target_scope: tests: ["common/replay-shared/src/**/*.test.ts"]
	record_resources: resources
	resources: {cpus: 2, memory_mb: 2048}
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: #"bash -c 'exec pnpm exec jest "${@#common/replay-shared/}"' _ {targets}"#}]
	}
}
