package replay

import (
	"list"
	"strings"
	"enact.dev/schema"
)

// Typed Rust workspace caches (`impl/cache-schema.md`):
// - `registry` (`rust-workspace-cargo-registry`, arch_independent) keyed strictly on `rust/Cargo.lock`
//   so every `rust/` workspace consumer's sparse checkout cone contains the key file.
// - `git` (`rust-workspace-cargo-git`, arch_independent) auto-detects git deps from `rust/Cargo.lock`.
_rustCaches: schema.#RustCaches & {
	lockfiles:        ["rust/Cargo.lock"]
	environment_file: ".enact/env/rust/enve.cue"
	namespace:        "posthog"
	registry_id:      "rust-workspace-cargo-registry"
	git_id:           "rust-workspace-cargo-git"
	trust:            schema.#CacheTrust.Protected
	registry_seed: {
		worker:           "github"
		environment_file: ".enact/env/rust/enve.cue"
		command:          "bash -ec 'cargo fetch --manifest-path rust/Cargo.toml --locked && rm -rf \"${CARGO_HOME:-$HOME/.cargo}/registry/src\"'"
	}
	registry: version: "2"
	git:      version: "1"
}

// Typed `#BuildCachePack` (`rust/target` pack, mtime-preserved via `save-rust-mtimes` /
// `restore-rust-mtimes`) shared across `rust_lint_*` domains; progressively warmed domain-by-domain.
_rustClippyTarget: schema.#BuildCachePack & {
	kind:             schema.#CacheKind.Build
	id:               "rust-clippy-target"
	driver:           schema.#CacheDriver.Pack
	trust:            schema.#CacheTrust.Protected
	arch_independent: false
	version:          "1"
	path:             "rust/target"
	key: [
		"rust/Cargo.lock",
		"rust/Cargo.toml",
		"clippy.toml",
		".enact/env/rust/enve.lock",
		"showcase/scripts/warm_rust_clippy_target.sh",
	]
	symlinks: schema.#SymlinkPolicy.RelativeWithinRoot
	seed: {
		worker:           "github"
		environment_file: ".enact/env/rust/enve.cue"
		restore_caches:   ["rust-workspace-cargo-registry", "rust-workspace-cargo-git"]
		command:          "bash showcase/scripts/warm_rust_clippy_target.sh"
	}
}

// Typed `#BuildCachePack` (`rust/target` test-build pack, mtime-preserved via
// `save-rust-mtimes` / `restore-rust-mtimes`) consumed by `rust_services:test_build`.
_rustTestTarget: schema.#BuildCachePack & {
	kind:             schema.#CacheKind.Build
	id:               "rust-test-target"
	driver:           schema.#CacheDriver.Pack
	trust:            schema.#CacheTrust.Protected
	arch_independent: false
	version:          "1"
	path:             "rust/target"
	key: [
		"rust/Cargo.lock",
		"rust/Cargo.toml",
		".enact/env/rust/enve.lock",
		"showcase/scripts/warm_rust_test_target.sh",
	]
	symlinks: schema.#SymlinkPolicy.RelativeWithinRoot
	seed: {
		worker:           "github"
		environment_file: ".enact/env/rust/enve.cue"
		restore_caches:   ["rust-workspace-cargo-registry", "rust-workspace-cargo-git"]
		command:          "bash showcase/scripts/warm_rust_test_target.sh"
	}
}

_rustJobCaches: [
	{target: _rustCaches.registry},
	{target: _rustCaches.git},
]
_rustPackOnlyCaches: [
	{target: _rustCaches.registry},
	{target: _rustCaches.git},
]

_rustBuildWatchPaths: list.Concat([_rustNonDeltalitePy, [
	".enact/env/rust/**",
	"showcase/scripts/rust_ci_env.sh",
	"showcase/scripts/run_rust_lint.sh",
	"showcase/scripts/{run_rust_release_build.sh,rust_affected_crates.sh}",
	"clippy.toml",
	"products/mcp_analytics/shared/ai_labs.json",
	"nodejs/src/ingestion/pipelines/sessionreplay/ai-research/v4-keys/encryption-vector-v4.json",
]])

_rustBuildScopeInclude: [
	"rust", "proto", ".github/rust-images.yml", ".github/workflows/ci.yml",
	".github/workflows/enact-promote.yml",
	"frontend/src/lib/components/SignupReferralSource.tsx",
	"frontend/src/lib/constants.tsx",
	"nodejs/src/session-recording",
	"nodejs/src/ingestion/pipelines/sessionreplay/ai-research/v4-keys/encryption-vector-v4.json",
	"products/mcp_analytics/shared/ai_labs.json",
	"clippy.toml", "showcase/scripts",
]

_rustLintSharedWatchPaths: list.Concat([_rustWorkspaceEveryCrate, [
	".enact/env/rust/**",
	"showcase/scripts/rust_ci_env.sh",
	"showcase/scripts/run_rust_lint.sh",
	"showcase/scripts/rust_affected_crates.sh",
	"clippy.toml",
	"proto/**/*.proto",
	"products/mcp_analytics/shared/ai_labs.json",
	"nodejs/src/ingestion/pipelines/sessionreplay/ai-research/v4-keys/encryption-vector-v4.json",
]])

_rustLintDomain: {
	_domainTitle: string
	_domainDirs: [...string]
	_domainDepDirs: [...string] | *[]
	_domainPkgs: [...string]
	_extraCaches: [...schema.#CacheRef] | *[]
	title:            "PostHog Rust Lint (\(_domainTitle))"
	kind:             "library"
	domain:           "ingestion"
	technology:       "rust"
	root:             "."
	cargo: workspace: "rust"
	// Structural isolation: depends ONLY on `proto` (NEVER `test_db`/`test_env`/`geoip`/`py-root`),
	// and runs in parallel with other domains (cross-domain edges live in `watch_paths`, not `depends_on`).
	depends_on:      ["proto"]
	workspace_scope: {include_dependencies: false, include: _rustBuildScopeInclude}
	watch_paths: list.Concat([
		_rustLintSharedWatchPaths,
		[for d in _domainDirs {"rust/\(d)/**"}],
		[for d in _domainDepDirs {"rust/\(d)/**"}],
	])
	jobs: lint: {
		environment_file:   ".enact/env/rust/enve.cue"
		technology:         "rust"
		cargo_target_cache: false
		direct:             true
		services:           false
		pr_pass_reuse:      true
		worker:             "github"
		resources:          {cpus: 4.0, memory_mb: 8192}
		caches:             list.Concat([_rustJobCaches, [{target: _rustClippyTarget}], _extraCaches])
		target_scope: {
			select_in_job: true
			tests:         [for d in _domainDirs {"rust/\(d)/Cargo.toml"}]
			rules: list.Concat([
				[{match: ["clippy.toml", "showcase/scripts/run_rust_lint.sh"], action: "full_component"}],
				_rustCrateRules,
			])
		}
		tasks: [{
			dir:     "rust"
			command: "../showcase/scripts/run_rust_lint.sh --packages \(strings.Join(_domainPkgs, ",")) {targets}"
			timeout: "30m"
		}]
	}
}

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
			caches:           _rustJobCaches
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
			caches:        _rustPackOnlyCaches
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
			caches:        _rustPackOnlyCaches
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
	"rust_build": {
		name:             "rust_build"
		title:            "PostHog Rust Format, Shear & Release Build"
		kind:             "service"
		domain:           "ingestion"
		technology:       "rust"
		root:             "."
		cargo: workspace: "rust"
		// Structural isolation: depends ONLY on `proto` (NEVER `test_db`/`test_env`/`geoip`/`py-root`).
		depends_on:      ["proto"]
		workspace_scope: {include_dependencies: false, include: _rustBuildScopeInclude}
		watch_paths:     _rustBuildWatchPaths
		jobs: {
			fmt: {
				environment_file: ".enact/env/rust/enve.cue"
				technology:       "rust"
				direct:           true
				services:         false
				resources:        {cpus: 1.0, memory_mb: 1024}
				tasks: [{dir: "rust", command: "cargo fmt --check"}]
			}
			lint: {
				name:               "Cargo Shear"
				environment_file:   ".enact/env/rust/enve.cue"
				technology:         "rust"
				cargo_target_cache: false
				direct:             true
				services:           false
				pr_pass_reuse:      true
				worker:             "github"
				resources:          {cpus: 2.0, memory_mb: 2048}
				caches:             _rustPackOnlyCaches
				tasks: [{
					dir:     "rust"
					command: "bash -euo pipefail -c 'cd .. && source showcase/scripts/rust_ci_env.sh && cd rust && env \"${unset_args[@]}\" OPENSSL_NO_VENDOR=1 cargo shear'"
					timeout: "15m"
				}]
			}
			build: {
				environment_file:   ".enact/env/rust/enve.cue"
				technology:         "rust"
				cargo_target_cache: false
				pr_pass_reuse:      true
				worker:             "github"
				arch:               "x86_64"
				arch_reason:        "Compiles Rust release binaries on GitHub-hosted ubuntu-26.04 with R2 sccache (avoids self-hosted 40 Mbit/s uplink and ibp8 contention)"
				shards:             1
				services:           false
				resources:          {cpus: 4, memory_mb: 8192}
				caches:             _rustJobCaches
				tasks: [{dir: "rust", command: "../showcase/scripts/run_rust_release_build.sh {targets}", timeout: "110m"}]
				target_scope: {
					select_in_job: true
					tests:         _rustCrates
					rules:         list.Concat([[{match: ["clippy.toml"], action: "ignore"}], _rustCrateRules])
				}
			}
		}
	}
	"rust_lint_common": _rustLintDomain & {
		name:         "rust_lint_common"
		_domainTitle: "common/*"
		_domainDirs: [
			"common/alloc", "common/assignment-coordination", "common/cache",
			"common/cohort-team-access", "common/compression", "common/continuous_profiling",
			"common/cookieless", "common/database", "common/dns", "common/geoip",
			"common/grpc", "common/health", "common/hogvm", "common/hypercache",
			"common/ingestion-response", "common/ingestion_warnings", "common/k8s-awareness",
			"common/kafka", "common/kafka-consumer", "common/keyed-stash", "common/lifecycle",
			"common/limiters", "common/liveness", "common/metrics", "common/posthog",
			"common/profiler", "common/redis", "common/s3", "common/serve_metrics",
			"common/sqlx-macros", "common/symbol_data", "common/temporal", "common/types",
		]
		_domainPkgs: [
			"common-alloc", "assignment-coordination", "common-cache",
			"common-cohort-team-access", "common-compression", "common-continuous-profiling",
			"common-cookieless", "common-database", "common-dns", "common-geoip",
			"common-grpc", "health", "hogvm", "common-hypercache",
			"common-ingestion-response", "common-ingestion-warnings", "k8s-awareness",
			"common-kafka", "common-kafka-consumer", "keyed-stash", "lifecycle",
			"limiters", "common-liveness", "common-metrics", "common-posthog",
			"common-profiler", "common-redis", "common-s3", "serve-metrics",
			"common-sqlx-macros", "posthog-symbol-data", "common-temporal", "common-types",
		]
	}
	"rust_lint_personhog": _rustLintDomain & {
		name:           "rust_lint_personhog"
		_domainTitle:   "personhog"
		_domainDepDirs: ["common"]
		_domainDirs: [
			"personhog-changelog-relay", "personhog-common", "personhog-coordination",
			"personhog-identity", "personhog-leader", "personhog-parity-monitor",
			"personhog-proto", "personhog-replica", "personhog-router",
			"personhog-stateright", "personhog-test-harness", "personhog-writer",
		]
		_domainPkgs: [
			"personhog-changelog-relay", "personhog-common", "personhog-coordination",
			"personhog-identity", "personhog-leader", "personhog-parity-monitor",
			"personhog-proto", "personhog-replica", "personhog-router",
			"personhog-stateright", "personhog-test-harness", "personhog-writer",
		]
	}
	"rust_lint_ingestion": _rustLintDomain & {
		name:           "rust_lint_ingestion"
		_domainTitle:   "ingestion"
		_domainDepDirs: ["common", "personhog-*"]
		_domainDirs: [
			"ingestion-consumer", "ingestion-control-plane", "ingestion-framework",
			"ingestion-worker-proto", "kafka-assigner", "kafka-assigner-proto",
			"kafka-deduplicator", "logs-ingestion", "usage-ingestion", "usage-ingestion-proto",
		]
		_domainPkgs: [
			"ingestion-consumer", "ingestion-control-plane", "ingestion-framework",
			"ingestion-worker-proto", "kafka-assigner", "kafka-assigner-proto",
			"kafka-deduplicator", "logs-ingestion", "usage-ingestion", "usage-ingestion-proto",
		]
	}
	"rust_lint_capture": _rustLintDomain & {
		name:           "rust_lint_capture"
		_domainTitle:   "capture"
		_domainDepDirs: ["common"]
		_domainDirs: [
			"capture", "capture-apm-metrics", "capture-load-gen", "capture-logs",
			"prometheus-rw-proto",
		]
		_domainPkgs: [
			"capture", "capture-apm-metrics", "capture-load-gen", "capture-logs",
			"prometheus-rw-proto",
		]
	}
	"rust_lint_replay": _rustLintDomain & {
		name:           "rust_lint_replay"
		_domainTitle:   "replay"
		_domainDepDirs: ["common", "capture"]
		_domainDirs: [
			"replay-anonymizer", "replay-anonymizer-node", "ai-research/replay-core-v4",
			"ai-research/replay-core-v4-node", "ai-research/replay-parquet-sink-v4",
			"ai-research/replay-recorder-v4",
		]
		_domainPkgs: [
			"posthog-replay-anonymizer", "replay-anonymizer-node", "replay-core-v4",
			"replay-core-v4-node", "replay-parquet-sink-v4", "replay-recorder-v4",
		]
	}
	"rust_lint_cohorts": _rustLintDomain & {
		name:           "rust_lint_cohorts"
		_domainTitle:   "cohorts"
		_domainDepDirs: ["common"]
		_domainDirs: [
			"cohort-core", "cohort-event-shuffler", "cohort-seeder",
			"cohort-stream-processor", "hypercache-server",
		]
		_domainPkgs: [
			"cohort-core", "cohort-event-shuffler", "cohort-seeder",
			"cohort-stream-processor", "hypercache-server",
		]
	}
	"rust_lint_flags": _rustLintDomain & {
		name:           "rust_lint_flags"
		_domainTitle:   "flags & cymbal"
		_domainDepDirs: ["common", "personhog-*", "usage-ingestion-proto"]
		_domainDirs: [
			"feature-flags", "flags-consumer", "property-defs-rs", "property-vals-rs",
			"cymbal", "cymbal-proto",
		]
		_domainPkgs: [
			"feature-flags", "flags-consumer", "property-defs-rs", "property-vals-rs",
			"cymbal", "cymbal-proto",
		]
	}
	"rust_lint_misc": _rustLintDomain & {
		name:           "rust_lint_misc"
		_domainTitle:   "misc"
		_domainDepDirs: ["common"]
		_domainDirs: [
			"affected-services", "batch-import-worker", "deltalite/core", "deltalite/python",
			"embedding-worker", "hogql/parser", "pgapi", "pgcollector",
		]
		_domainPkgs: [
			"affected-services", "batch-import-worker", "deltalite-core", "deltalite-python",
			"embedding-worker", "hogql_parser_rs", "pgapi", "pgcollector",
		]
	}
}
