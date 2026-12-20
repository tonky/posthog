package replay

pipeline: components: {
	root: {
		name:        "root"
		kind:        "toolchain"
		root:        "."
		watch_paths: ["bin/**"]
		workspace_scope: include: ["bin", "enve"]
	}
	"ci-infra": {
		name:        "ci-infra"
		kind:        "toolchain"
		root:        "."
		watch_paths: ["enve/**", ".enact/root.cue", ".enact/ci.cue", ".enact/ci_binaries.cue", ".enact/scope.cue", "cue.mod/**", ".github/workflows/**"]
		workspace_scope: include: ["bin"]
	}
	"js-root": {
		name:             "js-root"
		kind:             "toolchain"
		root:             "."
		environment_file: ".enact/env/node/enve.cue"
		depends_on:  ["root"]
		watch_paths: ["package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "turbo.json", "tsconfig.json", "patches/**"]
		workspace_scope: include: ["bin"]
	}
	"py-root": {
		name:             "py-root"
		kind:             "toolchain"
		root:             "."
		environment_file: ".enact/env/py/enve.cue"
		depends_on:  ["root"]
		watch_paths: ["pyproject.toml", "uv.lock", "showcase/scripts/setup_python.sh", "tools/hogli/**", "tools/hogli-commands/**", "packages/owners-yaml/**", "packages/personhog-proto/**"]
		workspace_scope: include: ["bin", "showcase/scripts", "tools/hogli", "tools/hogli-commands", "packages/owners-yaml", "packages/personhog-proto"]
	}
}
