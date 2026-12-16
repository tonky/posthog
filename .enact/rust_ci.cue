package replay

import (
	"list"
	"enact.dev/schema"
)

_rustWorkspaceEveryCrate: [
	"rust/Cargo.toml", "rust/Cargo.lock", "rust/.cargo/**", "rust/.sqlx/**",
	"rust/Dockerfile", "rust/Dockerfile.sqlx-migrate",
]
_rustEveryCrate:    list.Concat([_rustWorkspaceEveryCrate, ["manage.py", "posthog/settings/**"], _djangoMigrations])
_rustIgnoredBinaries: [
	"rust/usage-ingestion/tests/{e2e,load,counters}.rs",
	"rust/cohort-stream-processor/tests/{cascade_consumer,events_consumer,merge_consumer,merge_durability,ownership_fence,seed_consumer}.rs",
	"rust/feature-flags/tests/stall_recovery.rs",
]

_livePersonhogRust: [
	"rust/personhog-{common,coordination,proto,replica,router}/**",
	"rust/common/{alloc,assignment-coordination,database,k8s-awareness,keyed-stash,lifecycle,liveness,metrics}/**",
]
_liveCaptureRust: list.Concat([_livePersonhogRust, _rustWorkspaceEveryCrate, [
	"rust/capture/**",
	"rust/common/{compression,continuous_profiling,health,ingestion_warnings,kafka,limiters,redis,types}/**",
]])
_liveFlagsRust: list.Concat([_livePersonhogRust, _rustWorkspaceEveryCrate, [
	"rust/feature-flags/**",
	"rust/usage-ingestion-proto/**",
	"rust/common/{cache,compression,continuous_profiling,cookieless,geoip,hypercache,limiters,redis,s3,types}/**",
]])

_rustIntegrationSuite: {
	cargo: workspace: "rust"
	resources:        {cpus: number, memory_mb: int}
	recorder:         "own_linux"
	record_resources: resources
}

pipeline: components: {
	"live_flags_rust": {
		name:             "live_flags_rust"
		title:            "Live Rust flags & personhog binaries"
		description:      "Builds and stages the x86_64 feature-flags, personhog-replica, and personhog-router binaries shared by mcp_integration and flags_integration"
		technology:       "rust"
		environment_file: ".enact/env/rust/enve.cue"
		root:             "."
		cargo: workspace: "rust"
		arch:             "x86_64"
		arch_reason:      "Stages x86_64 Rust binaries (feature-flags, personhog-replica, personhog-router) consumed by both mcp_integration:test and flags_integration:test"
		depends_on:       ["root", "proto"]
		workspace_scope: {
			include_dependencies: false
			include: [
				"rust",
				"proto",
				"showcase/scripts/live_stage_rust.sh",
				"showcase/scripts/rust_ci_env.sh",
				".enact/recorders/rust_footprint.py",
			]
		}
		watch_paths: list.Concat([
			_liveFlagsRust,
			[
				".enact/env/rust/**",
				"proto/**",
				"showcase/scripts/live_stage_rust.sh",
				"showcase/scripts/rust_ci_env.sh",
				".enact/recorders/rust_footprint.py",
			],
		])
		jobs: build: {
			technology:       "rust"
			environment_file: ".enact/env/rust/enve.cue"
			services:         false
			builds:           true
			resources:        {cpus: 4, memory_mb: 4096}
			outputs: {
				paths: [".enact/state/live-bin/live_flags_rust"]
				key: list.Concat([
					_liveFlagsRust,
					[
						"enve.cue",
						"enve.lock",
						".enact/env/rust/enve.cue",
						".enact/env/rust/enve.lock",
						"proto/**",
						"showcase/scripts/live_stage_rust.sh",
						"showcase/scripts/rust_ci_env.sh",
						".enact/recorders/rust_footprint.py",
					],
				])
			}
			tasks: [{
				name:    "Build live Rust flags & personhog services"
				dir:     "."
				command: "bash -euo pipefail -c 'source showcase/scripts/live_stage_rust.sh && live_stage_rust .enact/state/live-bin/live_flags_rust feature-flags personhog-replica personhog-router'"
				timeout: "25m"
			}]
		}
	}
	"personhog_gate": _rustIntegrationSuite & {
		name:             "personhog_gate"
		title:            "PersonHog e2e gate"
		description:      "The personhog stack under the test harness's chaos scenarios"
		technology:       "rust"
		// Slim Rust integration-test env (same Rust/OpenSSL compiler closure + postgres, kafka, etcd; drops Node/Playwright/Go/Temporal/Azurite/DynamoDB/VictoriaMetrics/Maildev).
		environment_file: ".enact/env/rust-test/enve.cue"
		root:             "rust/personhog-test-harness"
		depends_on:      ["test_env", "proto"]
		workspace_scope: include: ["rust", "proto"]
		watch_paths: list.Concat([[
			".enact/env/rust-test/**",
			"rust/personhog-*/**",
			"rust/common/{alloc,assignment-coordination,database,health,ingestion_warnings,k8s-awareness,kafka,keyed-stash,lifecycle,liveness,metrics,sqlx-macros,types}/**",
			"showcase/scripts/run_personhog_gate.sh",
			"showcase/scripts/free_ports.sh",
		], _rustEveryCrate])
		// Measured 2.78c avg and 1.30 GiB task + 1.17 GiB svc peak on PR #235; 4c / 4096M unlocks l7.
		resources: {cpus: 4, memory_mb: 4096}
		jobs: test: {
			pr_pass_reuse: true
			tasks: [{
				command: "../../showcase/scripts/run_personhog_gate.sh {targets}"
				timeout: "40m"
			}]
		}
		target_scope: {
			tests: ["rust/personhog-test-harness/src/scenarios/gate.rs"]
			rules: [{match: ["rust/**"], engine: "reach"}]
		}
		uses: [
			{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
			{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
			{protocol: schema.#Protocol.Grpc, target: pipeline.services.etcd},
		]
	}
	"flags_integration": {
		name:             "flags_integration"
		title:            "Rust /flags integration tests"
		description:      "Django's flag API and the Rust flags service, evaluated side by side"
		technology:       "python"
		environment_file: ".enact/env/py/enve.cue"
		root:             "posthog/api/test/rust_integration"
		arch:             "x86_64"
		arch_reason:      "Consumes x86_64 prebuilt Rust binaries from live_flags_rust:build and warm x86_64 backend-templates"
		depends_on:       ["test_env", "proto", "geoip", "test_db", "live_flags_rust"]
		workspace_scope: include: list.Concat([_djangoRustTree, ["products", "rust", "proto", "docker", "infra"]])
		watch_paths: list.Concat([[
			"posthog/api/feature_flag.py",
			"posthog/api/cohort.py",
			"posthog/models/feature_flag/**",
			"posthog/models/cohort/**",
			"posthog/models/group_type_mapping.py",
			"products/ai_observability/shared/**",
			"showcase/scripts/run_flags_integration.sh",
			"showcase/scripts/live_posthog.py",
			"showcase/scripts/rust_ci_env.sh",
			".enact/recorders/rust_footprint.py",
		], _liveFlagsRust])
		resources:        {cpus: 2, memory_mb: 4096}
		recorder:         "own_linux"
		record_resources: resources
		jobs: test: {
			technology:    "python"
			pr_pass_reuse: true
			needs:         ["test_db:template", "live_flags_rust:build"]
			tasks: [{
				command: "../../../../showcase/scripts/run_flags_integration.sh {targets}"
				timeout: "45m"
			}]
			target_scope: {
				tests: ["posthog/api/test/rust_integration/test_*.py"]
				rules: [
					{match: _liveFlagsRust, engine: "reach"},
					{match: ["posthog/**/*.py", "products/**/*.py", "ee/**/*.py", "common/**/*.py"], engine: "python", granularity: "file"},
				]
			}
		}
		uses: _ingestionServices
	}
}
