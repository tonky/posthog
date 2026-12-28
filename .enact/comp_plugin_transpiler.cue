package replay

import "list"

let _pluginTranspilerBuildOnceKey = [
	"package.json",
	"pnpm-lock.yaml",
	"pnpm-workspace.yaml",
	"turbo.json",
	"tsconfig.json",
	"patches/**",
	"showcase/scripts/build_once.sh",
	"showcase/scripts/exclusive.sh",
]

pipeline: components: {
	"plugin_transpiler": {
		name:             "plugin_transpiler"
		title:            "PostHog Plugin Transpiler"
		description:      "Babel and Rollup transpiler bundling HogQL and CDP site-app code"
		kind:             "library"
		technology:       "typescript"
		environment_file: ".enact/env/node/enve.cue"
		root:             "common/plugin_transpiler"
		depends_on:       ["js-root"]
		workspace_scope: include: ["common/plugin_transpiler", "common/esbuilder", "showcase/scripts", "patches", "bin"]
		watch_paths: [
			".enact/comp_plugin_transpiler.cue",
			".enact/env/node/**",
			"common/plugin_transpiler/**",
			"common/esbuilder/**",
			"showcase/scripts/build_once.sh",
			"showcase/scripts/build_plugin_transpiler.sh",
		]
		jobs: build: {
			services: false
			builds:   true
			worker:   "ax102"
			outputs: {
				arch_independent: true
				paths: [
					"common/plugin_transpiler/dist",
					"common/plugin_transpiler/dist/.enact-build-key",
				]
				key: list.Concat([[
					"common/plugin_transpiler/**",
					"common/esbuilder/**",
					"bin/turbo",
					"showcase/scripts/build_plugin_transpiler.sh",
				], _pluginTranspilerBuildOnceKey])
			}
			tasks: [{
				dir:     "."
				command: "showcase/scripts/build_plugin_transpiler.sh"
				timeout: "15m"
			}]
		}
	}
}
