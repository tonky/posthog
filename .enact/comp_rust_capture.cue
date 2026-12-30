package replay

pipeline: components: {
	"rust_capture": {
		name:             "rust_capture"
		title:            "PostHog Rust capture-apm-metrics, capture-logs & common infra crates"
		kind:             "service"
		technology:       "rust"
		environment_file: ".enact/env/rust/enve.cue"
		root:             "."
		cargo: {
			workspace:    "rust"
			warm_command: "bash -c 'source showcase/scripts/rust_ci_env.sh && cd rust && cargo nextest run --no-run --locked --lib -p capture-apm-metrics -p capture-logs -p limiters -p common-s3 -p common-hypercache -p common-kafka -p common-redis'"
		}
		depends_on: ["root"]
		watch_paths: [
			"rust/Cargo.toml",
			"rust/Cargo.lock",
			"showcase/scripts/rust_ci_env.sh",
			"rust/capture-apm-metrics/**",
			"rust/capture-logs/**",
			"rust/capture/**",
			"rust/prometheus-rw-proto/**",
			"rust/common/{alloc,compression,continuous_profiling,health,hypercache,ingestion_warnings}/**",
			"rust/common/{kafka,lifecycle,limiters,liveness,metrics,redis,s3,types}/**",
			".enact/env/rust/**",
			".enact/comp_rust_capture.cue",
		]
		workspace_scope: {
			include_dependencies: false
			include: ["rust", "proto", "common/log-scrubbing", "common/hogvm", "showcase/scripts", ".enact/env/rust", "cue.mod", "enve"]
		}
		target_scope: not_run: [{
			tests: [
				"rust/common/k8s-awareness/tests/k3s_integration.rs",
				"rust/feature-flags/tests/stall_recovery/pgbouncer.rs",
				"rust/kafka-assigner/tests/k3s_integration.rs",
			]
			reason: "Upstream testcontainers integration tests require a Docker daemon; not compiled or run by this daemonless --lib Rust suite."
		}]
		jobs: test: {
			environment_file: ".enact/env/rust/enve.cue"
			technology:       "rust"
			services:         false
			pr_pass_reuse:    true
			resources:        {cpus: 4, memory_mb: 8192}
			tasks: [{
				command: "bash -c 'source showcase/scripts/rust_ci_env.sh && cd rust && cargo nextest run --locked --lib -p capture-apm-metrics -p capture-logs -p limiters -p common-s3 -p common-hypercache -p common-kafka -p common-redis'"
				timeout: "20m"
			}]
		}
	}
}
