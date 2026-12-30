package replay

pipeline: components: {
	"rust_common": {
		name:             "rust_common"
		title:            "PostHog Rust common pure-unit crates"
		kind:             "library"
		technology:       "rust"
		environment_file: ".enact/env/rust/enve.cue"
		root:             "."
		cargo: {
			workspace:    "rust"
			warm_command: "bash -c 'source showcase/scripts/rust_ci_env.sh && cd rust && cargo nextest run --no-run --locked -p common-alloc -p common-compression -p common-cookieless -p health -p hogvm -p common-ingestion-warnings -p lifecycle -p common-liveness -p common-log-redaction -p common-metrics -p posthog-symbol-data -p common-types'"
		}
		depends_on:       ["root"]
		watch_paths: [
			"rust/Cargo.toml",
			"rust/Cargo.lock",
			"showcase/scripts/rust_ci_env.sh",
			"rust/common/{alloc,compression,cookieless,health,hogvm,ingestion_warnings,kafka,lifecycle,liveness,log-redaction,metrics,redis,symbol_data,types}/**",
			"common/log-scrubbing/cases.json",
			"common/log-scrubbing/credentials.txt",
			".enact/env/rust/**",
			".enact/comp_rust_common.cue",
		]
		workspace_scope: {
			include_dependencies: false
			include: ["rust", "proto", "common/log-scrubbing", "common/hogvm", "showcase/scripts", ".enact/env/rust", "enve.cue", "enve.lock", "cue.mod", "enve"]
		}
		target_scope: not_run: [{
			tests: [
				"rust/common/k8s-awareness/tests/k3s_integration.rs",
				"rust/feature-flags/tests/stall_recovery/pgbouncer.rs",
				"rust/kafka-assigner/tests/k3s_integration.rs",
			]
			reason: "Upstream testcontainers integration tests require a Docker daemon; not compiled or run by this daemonless pure-unit Rust suite."
		}]
		jobs: test: {
			environment_file:   ".enact/env/rust/enve.cue"
			technology:         "rust"
			services:           false
			pr_pass_reuse:      true
			resources:          {cpus: 4, memory_mb: 8192}
			tasks: [{
				command: "bash -c 'source showcase/scripts/rust_ci_env.sh && cd rust && cargo nextest run --locked -p common-alloc -p common-compression -p common-cookieless -p health -p hogvm -p common-ingestion-warnings -p lifecycle -p common-liveness -p common-log-redaction -p common-metrics -p posthog-symbol-data -p common-types'"
				timeout: "20m"
			}]
		}
	}
}
