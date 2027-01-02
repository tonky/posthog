package replay

pipeline: components: {
	root: {
		name:        "root"
		kind:        "toolchain"
		root:        "."
		watch_paths: ["bin/**", ".test_quarantine.json"]
		workspace_scope: include: ["bin", "enve"]
	}
	"ci-infra": {
		name:        "ci-infra"
		kind:        "toolchain"
		root:        "."
		watch_paths: [".enact/*.cue", "cue.mod/**", ".github/workflows/**", "showcase/scripts/collection_identity.py", "showcase/scripts/collection_identity_inputs.py"]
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
		watch_paths: ["pyproject.toml", "uv.lock", "pytest_boot_gc.py", "showcase/scripts/setup_python.sh", "tools/hogli/**", "tools/hogli-commands/**", "packages/owners-yaml/**", "packages/personhog-proto/**"]
		workspace_scope: include: ["bin", "showcase/scripts", "tools/hogli", "tools/hogli-commands", "packages/owners-yaml", "packages/personhog-proto"]
	}
	"go-root": {
		name:             "go-root"
		kind:             "toolchain"
		root:             "."
		environment_file: ".enact/env/go/enve.cue"
		depends_on:       ["root"]
		watch_paths:      [".enact/env/go/**"]
		workspace_scope: include: [".enact/env/go"]
	}
}
