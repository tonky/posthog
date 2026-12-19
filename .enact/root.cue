package replay

pipeline: components: {
	root: {
		name:        "root"
		kind:        "toolchain"
		root:        "."
		watch_paths: ["enve.cue", "enve.lock", "enve/**", ".enact/ci.cue", ".enact/root.cue", "bin/**"]
		workspace_scope: include: ["bin", "enve"]
	}
	"ci-infra": {
		name:        "ci-infra"
		kind:        "toolchain"
		root:        "."
		watch_paths: [".enact/ci_binaries.cue", ".enact/scope.cue", "cue.mod/**", ".github/workflows/**"]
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
	"py-root": {
		name:        "py-root"
		kind:        "toolchain"
		root:        "."
		depends_on:  ["root"]
		watch_paths: ["pyproject.toml", "uv.lock", "tools/hogli/**", "tools/hogli-commands/**", "packages/owners-yaml/**", "packages/personhog-proto/**"]
		workspace_scope: include: ["bin", "showcase/scripts", "tools/hogli", "tools/hogli-commands", "packages/owners-yaml", "packages/personhog-proto"]
	}
}
