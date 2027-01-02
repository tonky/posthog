package replay

import "list"

let _replayHeadlessBuildOnceKey = [
	"package.json",
	"pnpm-lock.yaml",
	"pnpm-workspace.yaml",
	"turbo.json",
	"tsconfig.json",
	"patches/**",
	"showcase/scripts/build_once.sh",
	"showcase/scripts/build_replay_headless.sh",
]

pipeline: components: replay_headless: {
	name:             "replay_headless"
	title:            "PostHog Replay Headless Player Dist"
	kind:             "library"
	root:             "common/replay-headless"
	depends_on:       ["js-root"]
	technology:       "typescript"
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: [
		"common/replay-headless/**",
		"common/replay-shared/**",
		"showcase/scripts/build_once.sh",
		"showcase/scripts/build_replay_headless.sh",
		".enact/comp_replay_headless.cue",
		".enact/env/node/**",
	]
	workspace_scope: include: ["common/replay-headless", "common/replay-shared", "showcase/scripts", "patches", "bin"]
	jobs: build: {
		services:  false
		builds:    true
		worker:    "ax102"
		resources: {cpus: 2.0, memory_mb: 2048}
		outputs: {
			arch_independent: true
			paths: [
				"common/replay-headless/dist",
				"common/replay-headless/dist/.enact-build-key",
			]
			key: list.Concat([
				[
					"common/replay-headless/**",
					"common/replay-shared/**",
				],
				_replayHeadlessBuildOnceKey,
			])
		}
		tasks: [{
			dir:     "."
			command: "rm -f common/replay-headless/dist/.enact-build-key && showcase/scripts/build_replay_headless.sh"
			timeout: "15m"
		}]
	}
}
