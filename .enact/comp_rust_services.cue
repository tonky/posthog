package replay

pipeline: components: {
	"rust_services": {
		name:             "rust_services"
		title:            "PostHog Rust pure-unit service & utility crates"
		kind:             "service"
		technology:       "rust"
		environment_file: ".enact/env/rust/enve.cue"
		root:             "."
		cargo: {
			workspace:    "rust"
			warm_command: "bash -c 'source showcase/scripts/rust_ci_env.sh && cd rust && cargo nextest run --no-run --locked -p affected-services -p common-dns -p keyed-stash -p common-cache -p common-ingestion-response -p posthog-replay-anonymizer'"
		}
		depends_on: ["root"]
		watch_paths: [
			"rust/Cargo.toml",
			"rust/Cargo.lock",
			"showcase/scripts/rust_ci_env.sh",
			"rust/affected-services/**",
			"rust/common/{cache,dns,ingestion-response,keyed-stash,metrics,redis}/**",
			"rust/replay-anonymizer/**",
			".github/rust-images.yml",
			"posthog/security/crosslang/oob_domains.json",
			".enact/env/rust/**",
			".enact/comp_rust_services.cue",
		]
		workspace_scope: {
			include_dependencies: false
			include: ["rust", "proto", "common/log-scrubbing", "common/hogvm", ".github/rust-images.yml", "posthog/security/crosslang/oob_domains.json", "showcase/scripts", ".enact/env/rust", "cue.mod", "enve"]
		}
		jobs: test: {
			environment_file: ".enact/env/rust/enve.cue"
			technology:       "rust"
			services:         false
			pr_pass_reuse:    true
			resources:        {cpus: 4, memory_mb: 8192}
			tasks: [{
				command: "bash -c 'source showcase/scripts/rust_ci_env.sh && cd rust && cargo nextest run --locked -p affected-services -p common-dns -p keyed-stash -p common-cache -p common-ingestion-response -p posthog-replay-anonymizer'"
				timeout: "20m"
			}]
		}
	}
}
