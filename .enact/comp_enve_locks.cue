package replay

pipeline: components: {
	"enve_locks": {
		name:             "enve_locks"
		title:            "Validate enve.lock freshness across .enact/env/*"
		kind:             "library"
		technology:       "shell"
		environment_file: ".enact/env/go/enve.cue"
		root:             "."
		depends_on:       ["root"]
		watch_paths: [
			"enve/**",
			".enact/env/*/enve.cue",
			".enact/env/*/enve.lock",
			".enact/comp_enve_locks.cue",
		]
		workspace_scope: {
			include_dependencies: false
			include: ["enve", ".enact/env", "cue.mod"]
		}
		jobs: test: {
			environment_file: ".enact/env/go/enve.cue"
			services:         false
			pr_pass_reuse:    true
			resources:        {cpus: 1, memory_mb: 1024}
			tasks: [{
				command: "bash -c 'set -euo pipefail; for d in .enact/env/*/; do test -f \"${d}enve.cue\" || continue; test -f \"${d}enve.lock\" || { echo \"missing ${d}enve.lock\" >&2; exit 1; }; enve lock --check -f \"${d}enve.cue\"; done'"
				timeout: "5m"
			}]
		}
	}
}
