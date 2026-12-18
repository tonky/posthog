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
		"showcase/scripts/rust_ci_env.sh",
		"showcase/scripts/warm_rust_clippy_target.sh",
	]
	symlinks: schema.#SymlinkPolicy.RelativeWithinRoot
	seed: {
		worker:           "ax102"
		environment_file: ".enact/env/rust/enve.cue"
		restore_caches:   ["rust-workspace-cargo-registry", "rust-workspace-cargo-git"]
		command:          "bash showcase/scripts/warm_rust_clippy_target.sh"
	}
}

// Per-domain `#BuildCachePack` template (`rust-test-target-<domain>`, mtime-preserved via
// `save-rust-mtimes` / `restore-rust-mtimes`) — Option B: 1x dep compilation per domain on ax102.
_rustTestTargetPack: schema.#BuildCachePack & {
	_domain:          string
	_pkgs:            [...string]
	kind:             schema.#CacheKind.Build
	id:               "rust-test-target-\(_domain)"
	driver:           schema.#CacheDriver.Pack
	trust:            schema.#CacheTrust.Protected
	arch_independent: false
	version:          "1"
	path:             "rust/target"
	key: [
		"rust/Cargo.lock",
		"rust/Cargo.toml",
		".enact/env/rust/enve.lock",
		"showcase/scripts/rust_ci_env.sh",
		"showcase/scripts/warm_rust_test_target.sh",
	]
	symlinks: schema.#SymlinkPolicy.RelativeWithinRoot
	seed: {
		worker:           "ax102"
		environment_file: ".enact/env/rust/enve.cue"
		restore_caches:   ["rust-workspace-cargo-registry", "rust-workspace-cargo-git"]
		command:          "env ENACT_RUST_TEST_TARGET_SCOPE=rust-test-target-\(_domain) bash showcase/scripts/warm_rust_test_target.sh \(strings.Join(_pkgs, " "))"
	}
}

_rustTestTargetFlags: _rustTestTargetPack & {
	_domain: "flags"
	_pkgs:   list.Concat([pipeline.components.rust_lint_flags._domainPkgs, ["feature-flags", "cymbal", "cymbal-proto", "property-defs-rs"]])
}
_rustTestTargetCommon: _rustTestTargetPack & {
	_domain: "common"
	_pkgs:   pipeline.components.rust_lint_common._domainPkgs
}
_rustTestTargetPersonhog: _rustTestTargetPack & {
	_domain: "personhog"
	_pkgs: [for p in pipeline.components.rust_lint_personhog._domainPkgs if p != "personhog-router" && p != "personhog-common" {p}]
}
_rustTestTargetIngestion: _rustTestTargetPack & {
	_domain: "ingestion"
	_pkgs:   pipeline.components.rust_lint_ingestion._domainPkgs
}
_rustTestTargetCapture: _rustTestTargetPack & {
	_domain: "capture"
	_pkgs: [for p in pipeline.components.rust_lint_capture._domainPkgs if p != "capture" {p}]
}
_rustTestTargetReplay: _rustTestTargetPack & {
	_domain: "replay"
	_pkgs:   list.Concat([pipeline.components.rust_lint_replay._domainPkgs, ["replay-core-v4"]])
}
_rustTestTargetCohorts: _rustTestTargetPack & {
	_domain: "cohorts"
	_pkgs:   list.Concat([[for p in pipeline.components.rust_lint_cohorts._domainPkgs if p != "cohort-seeder" {p}], ["cohort-stream-processor"]])
}
_rustTestTargetMisc: _rustTestTargetPack & {
	_domain: "misc"
	_pkgs:   pipeline.components.rust_lint_misc._domainPkgs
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
	_extraScopeInclude: [...string] | *[]
	title:            "PostHog Rust Lint (\(_domainTitle))"
	kind:             "library"
	domain:           "ingestion"
	technology:       "rust"
	root:             "."
	cargo: workspace: "rust"
	// Structural isolation: depends ONLY on `proto` (NEVER `test_db`/`test_env`/`geoip`/`py-root`),
	// and runs in parallel with other domains (cross-domain edges live in `watch_paths`, not `depends_on`).
	depends_on:      ["proto"]
	workspace_scope: {include_dependencies: false, include: list.Concat([_rustBuildScopeInclude, _extraScopeInclude])}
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
		worker:             "ax102"
		arch:               "x86_64"
		arch_reason:        "Reuses warm linux-x86_64 rust-clippy-target cache pack"
		resources:          {cpus: 4.0, memory_mb: 10240}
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

_rustTestSharedWatchPaths: list.Concat([_rustWorkspaceEveryCrate, [
	".enact/env/rust/**",
	".enact/env/rust-test/**",
	".enact/env/rust-test-pg-redis/**",
	"showcase/scripts/build_rust_test_archives.sh",
	"showcase/scripts/merge_rust_footprints.py",
	"showcase/scripts/run_rust_tests.sh",
	".enact/recorders/rust_footprint.py",
	"showcase/scripts/rust_footprint.py",
	"showcase/scripts/rust_ci_env.sh",
	"showcase/scripts/rust_nextest.toml",
	"proto/**/*.proto",
	"products/mcp_analytics/shared/ai_labs.json",
	"nodejs/src/ingestion/pipelines/sessionreplay/ai-research/v4-keys/encryption-vector-v4.json",
]])

_rustPgOnlyServices: [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
]

_rustKafkaRedisServices: [
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
]

_rustKafkaSeaweedServices: [
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
	{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
]

_rustPgRedisServices: [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
]

_rustPgRedisKafkaServices: [
	{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
	{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
	{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
]

_rustTestServices: list.Concat([_ingestionServices, [
	{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
	{protocol: schema.#Protocol.Http, target: pipeline.services["seaweedfs-open"]},
	{protocol: schema.#Protocol.Grpc, target: pipeline.services.etcd},
	{protocol: schema.#Protocol.Redis, target: pipeline.services["valkey-cluster"]},
]])

_rustTestScopeInclude: list.Concat([_python_monolith_include, [
	"rust", "proto", ".github/rust-images.yml", ".github/workflows/ci.yml",
	".github/workflows/enact-promote.yml",
	"frontend/src/lib/components/SignupReferralSource.tsx",
	"frontend/src/lib/constants.tsx",
	"nodejs", "package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "patches", "showcase/scripts",
]])

_rustTestDomain: {
	_domainTitle:    string
	_domainDirs:     [...string]
	_domainPkgs:     [...string] | *[]
	_domainDepDirs:  [...string] | *[]
	_extraWatchPaths: [...string] | *[]
	_extraScopeInclude: [...string] | *[]
	_domainExclude:  [...string] | *[]
	_domainNotRun:   [...{tests: [...string], reason: string}] | *[]
	_domainNeeds:    [...string] | *[]
	_domainShards:   int | *1
	_domainEnvFile:    string | *".enact/env/rust-test/enve.cue"
	_domainExtraEnv:   string | *""
	_domainUses:       [...] | *_rustTestServices
	_domainTestTarget: schema.#BuildCachePack
	title:            "PostHog Rust Tests (\(_domainTitle))"
	kind:             "service"
	domain:           "ingestion"
	technology:       "rust"
	environment_file: _domainEnvFile
	root:             "."
	cargo: workspace: "rust"
	workspace_scope: {include_dependencies: false, include: list.Concat([_rustTestScopeInclude, _extraScopeInclude])}
	watch_paths: list.Concat([
		_rustTestSharedWatchPaths,
		[for d in _domainDirs {"rust/\(d)/**"}],
		[for d in _domainDepDirs {"rust/\(d)/**"}],
		_extraWatchPaths,
	])
	uses: _domainUses
	jobs: test: {
		environment_file:   _domainEnvFile
		technology:         "rust"
		cargo_target_cache: false
		caches:             list.Concat([_rustJobCaches, [{target: _domainTestTarget}]])
		if len(_domainNeeds) > 0 {
			needs: _domainNeeds
		}
		pr_pass_reuse:    true
		worker:           "ax102"
		arch:             "x86_64"
		arch_reason:      "Compiles & runs domain Rust tests in-place on ax102 X64 using warm rust-test-target pack"
		shards:           _domainShards
		max_shards:       _domainShards
		recorder:         "own_linux"
		resources:        {cpus: 8, memory_mb: 12288}
		record_resources: resources
		tasks: [{
			dir: "rust"
			if len(_domainPkgs) > 0 {
				command: "env \(_domainExtraEnv)ENACT_RUST_WARM_PKGS=\(strings.Join(_domainTestTarget._pkgs, ",")) ENACT_RUST_DOMAIN_PKGS=\(strings.Join(_domainPkgs, ",")) ../showcase/scripts/run_rust_tests.sh {targets}"
			}
			if len(_domainPkgs) == 0 {
				command: "env \(_domainExtraEnv)ENACT_RUST_WARM_PKGS=\(strings.Join(_domainTestTarget._pkgs, ",")) ../showcase/scripts/run_rust_tests.sh {targets}"
			}
			timeout: "60m"
		}]
		target_scope: {
			fallback: "none"
			rules:    _rustTestScopeRules
			tests:    [for d in _domainDirs for f in ["src/lib.rs", "src/main.rs", "src/bin/*.rs", "tests/*.rs"] {"rust/\(d)/\(f)"}]
			if len(_domainExclude) > 0 {
				exclude: _domainExclude
			}
			if len(_domainNotRun) > 0 {
				not_run: _domainNotRun
			}
		}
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
			worker:           "ax102"
			resources:        {cpus: 8, memory_mb: 16384}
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
			"capture-apm-metrics", "capture-load-gen", "capture-logs",
			"prometheus-rw-proto",
		]
		_domainPkgs: [
			"capture-apm-metrics", "capture-load-gen", "capture-logs",
			"prometheus-rw-proto",
		]
	}
	"rust_lint_replay": _rustLintDomain & {
		name:           "rust_lint_replay"
		_domainTitle:   "replay"
		_domainDepDirs: ["common", "capture", "ai-research/replay-core-v4"]
		_domainDirs: [
			"replay-anonymizer", "replay-anonymizer-node",
			"ai-research/replay-core-v4-node", "ai-research/replay-parquet-sink-v4",
			"ai-research/replay-recorder-v4",
		]
		_domainPkgs: [
			"posthog-replay-anonymizer", "replay-anonymizer-node",
			"replay-core-v4-node", "replay-parquet-sink-v4", "replay-recorder-v4",
		]
	}
	"rust_lint_cohorts": _rustLintDomain & {
		name:           "rust_lint_cohorts"
		_domainTitle:   "cohorts"
		_domainDepDirs: ["common"]
		_domainDirs: [
			"cohort-core", "cohort-event-shuffler", "cohort-seeder",
			"hypercache-server",
		]
		_domainPkgs: [
			"cohort-core", "cohort-event-shuffler", "cohort-seeder",
			"hypercache-server",
		]
	}
	"rust_lint_flags": _rustLintDomain & {
		name:           "rust_lint_flags"
		_domainTitle:   "flags & property-defs"
		_domainDepDirs: ["common", "personhog-*"]
		_domainDirs: [
			"flags-consumer", "property-vals-rs",
		]
		_domainPkgs: [
			"flags-consumer", "property-vals-rs",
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

	// Per-domain Rust test suites (mirroring `rust_lint_*`), each consuming the shared
	// full-workspace `rust-test-target` pack and only the services its tests need.
	"rust_test_common": _rustTestDomain & {
		name:              "rust_test_common"
		_domainTitle:      "common/*"
		_domainDirs:       pipeline.components.rust_lint_common._domainDirs
		_domainPkgs:       pipeline.components.rust_lint_common._domainPkgs
		_domainTestTarget: _rustTestTargetCommon
		depends_on:   ["test_env", "proto", "geoip", "test_db"]
		_domainNeeds: ["test_db:template"]
		_domainNotRun: [
			{
				tests:  ["rust/common/k8s-awareness/tests/k3s_integration.rs"]
				reason: "needs a container runtime (k3s in Docker via testcontainers); services here run rootless under enve, without one"
			},
			{
				tests: [
					"rust/common/alloc/src/lib.rs",
					"rust/common/continuous_profiling/src/lib.rs",
					"rust/common/hogvm/src/bin/debug_rule.rs",
					"rust/common/hogvm/src/bin/run.rs",
					"rust/common/hogvm/src/bin/stl_dump.rs",
					"rust/common/lifecycle/src/lib.rs",
					"rust/common/liveness/src/lib.rs",
					"rust/common/profiler/src/lib.rs",
					"rust/common/serve_metrics/src/lib.rs",
					"rust/common/symbol_data/src/lib.rs",
				]
				reason: "compiles with 0 #[test] functions under cargo-nextest; excluded so receipt binding and pr_pass_reuse exact-cover succeed"
			},
		]
	}
	"rust_test_personhog": _rustTestDomain & {
		name:              "rust_test_personhog"
		_domainTitle:      "personhog"
		_domainDepDirs:    ["common"]
		_domainDirs:       pipeline.components.rust_lint_personhog._domainDirs
		_domainPkgs:       pipeline.components.rust_lint_personhog._domainPkgs
		_domainTestTarget: _rustTestTargetPersonhog
		depends_on:     ["test_env", "proto", "geoip", "test_db"]
		_domainNeeds:   ["test_db:template"]
		_domainNotRun: [
			{
				tests:  ["rust/personhog-coordination/tests/k3s_integration.rs"]
				reason: "needs a container runtime (k3s in Docker via testcontainers); services here run rootless under enve, without one"
			},
			{
				tests: [
					"rust/personhog-changelog-relay/src/main.rs",
					"rust/personhog-identity/src/bin/publisher.rs",
					"rust/personhog-identity/src/main.rs",
					"rust/personhog-leader/src/main.rs",
					"rust/personhog-parity-monitor/src/main.rs",
					"rust/personhog-proto/src/lib.rs",
					"rust/personhog-replica/src/main.rs",
					"rust/personhog-stateright/src/lib.rs",
					"rust/personhog-stateright/src/main.rs",
					"rust/personhog-writer/src/main.rs",
				]
				reason: "compiles with 0 #[test] functions under cargo-nextest; excluded so receipt binding and pr_pass_reuse exact-cover succeed"
			},
		]
	}
	"rust_test_ingestion": _rustTestDomain & {
		name:              "rust_test_ingestion"
		_domainTitle:      "ingestion"
		_domainDepDirs:    ["common", "personhog-*"]
		_domainDirs:       pipeline.components.rust_lint_ingestion._domainDirs
		_domainPkgs:       pipeline.components.rust_lint_ingestion._domainPkgs
		_domainTestTarget: _rustTestTargetIngestion
		depends_on:     ["test_env", "proto", "test_db"]
		_domainNeeds:   ["test_db:template"]
		_domainExclude: ["rust/usage-ingestion/tests/{e2e,load,counters}.rs"]
		_domainNotRun: [
			{
				tests:  ["rust/kafka-assigner/tests/k3s_integration.rs"]
				reason: "needs a container runtime (k3s in Docker via testcontainers); services here run rootless under enve, without one"
			},
			{
				tests: [
					"rust/ingestion-consumer/src/main.rs",
					"rust/ingestion-control-plane/src/main.rs",
					"rust/ingestion-worker-proto/src/lib.rs",
					"rust/kafka-assigner-proto/src/lib.rs",
					"rust/kafka-assigner/src/main.rs",
					"rust/kafka-deduplicator/src/main.rs",
					"rust/logs-ingestion/src/bin/logs-ingestion-bench.rs",
					"rust/logs-ingestion/src/bin/logs-ingestion.rs",
					"rust/usage-ingestion-proto/src/lib.rs",
					"rust/usage-ingestion/src/main.rs",
				]
				reason: "compiles with 0 #[test] functions under cargo-nextest; excluded so receipt binding and pr_pass_reuse exact-cover succeed"
			},
		]
		jobs: test_ignored: {
			environment_file:   ".enact/env/rust-test/enve.cue"
			technology:         ["rust", "python"]
			cargo_target_cache: false
			caches:             list.Concat([_rustJobCaches, [{target: _rustTestTargetIngestion}]])
			needs:              ["test_db:template"]
			pr_pass_reuse:      true
			worker:             "ax102"
			arch:               "x86_64"
			arch_reason:        "Runs usage-ingestion ignored tests on ax102 X64 using warm rust-test-target-ingestion pack"
			recorder:           "own_linux"
			resources:          {cpus: 8, memory_mb: 12288}
			record_resources:   resources
			tasks: [{dir: "rust", command: "env ENACT_RUST_WARM_PKGS=\(strings.Join(_rustTestTargetIngestion._pkgs, ",")) ENACT_RUST_DOMAIN_PKGS=usage-ingestion ../showcase/scripts/run_rust_tests.sh --ignored {targets}", timeout: "75m"}]
			target_scope: {
				fallback: "none"
				rules:    _rustTestScopeRules
				tests:    ["rust/usage-ingestion/tests/{e2e,load,counters}.rs"]
			}
		}
	}
	"rust_test_capture": _rustTestDomain & {
		name:              "rust_test_capture"
		_domainTitle:      "capture"
		_domainDepDirs:    ["common"]
		_domainDirs:       pipeline.components.rust_lint_capture._domainDirs
		_domainPkgs:       pipeline.components.rust_lint_capture._domainPkgs
		_domainTestTarget: _rustTestTargetCapture
		_domainEnvFile:    ".enact/env/rust-test/enve.cue"
		_domainExtraEnv:   "ENACT_RUST_NO_TEST_DB=1 "
		_domainUses:       _rustPgRedisKafkaServices
		depends_on:     ["test_env", "proto", "geoip"]
		_domainNotRun: [
			{
				tests: [
					"rust/capture-apm-metrics/src/main.rs",
					"rust/capture-logs/src/main.rs",
					"rust/prometheus-rw-proto/src/lib.rs",
				]
				reason: "compiles with 0 #[test] functions under cargo-nextest; excluded so receipt binding and pr_pass_reuse exact-cover succeed"
			},
		]
	}
	"rust_test_replay": _rustTestDomain & {
		name:              "rust_test_replay"
		_domainTitle:      "replay"
		_domainDepDirs:    ["common", "capture", "ai-research/replay-core-v4"]
		_domainDirs:       pipeline.components.rust_lint_replay._domainDirs
		_domainPkgs:       pipeline.components.rust_lint_replay._domainPkgs
		_domainTestTarget: _rustTestTargetReplay
		_domainEnvFile:    ".enact/env/rust-test-pg-redis/enve.cue"
		_domainExtraEnv:   "ENACT_RUST_NO_TEST_DB=1 "
		_domainUses:       _rustPgRedisServices
		depends_on:        ["test_env", "proto"]
	}
	"rust_test_cohorts": _rustTestDomain & {
		name:              "rust_test_cohorts"
		_domainTitle:      "cohorts"
		_domainDepDirs:    ["common"]
		_domainDirs:       pipeline.components.rust_lint_cohorts._domainDirs
		_domainPkgs:       pipeline.components.rust_lint_cohorts._domainPkgs
		_domainTestTarget: _rustTestTargetCohorts
		depends_on:     ["test_env", "proto", "test_db"]
		_domainNeeds:   ["test_db:template"]
		_domainNotRun: [
			{
				tests: [
					"rust/cohort-event-shuffler/src/main.rs",
					"rust/cohort-seeder/src/main.rs",
					"rust/hypercache-server/src/main.rs",
				]
				reason: "compiles with 0 #[test] functions under cargo-nextest; excluded so receipt binding and pr_pass_reuse exact-cover succeed"
			},
		]
	}
	"rust_test_flags": _rustTestDomain & {
		name:              "rust_test_flags"
		_domainTitle:      "flags & property-defs"
		_domainDepDirs:    ["common", "personhog-*"]
		_domainDirs:       pipeline.components.rust_lint_flags._domainDirs
		_domainPkgs:       pipeline.components.rust_lint_flags._domainPkgs
		_domainTestTarget: _rustTestTargetFlags
		depends_on:        ["test_env", "proto", "geoip", "test_db"]
		_domainNeeds:      ["test_db:template"]
		_domainNotRun: [
			{
				tests: [
					"rust/flags-consumer/src/main.rs",
					"rust/property-vals-rs/src/main.rs",
				]
				reason: "compiles with 0 #[test] functions under cargo-nextest; excluded so receipt binding and pr_pass_reuse exact-cover succeed"
			},
		]
	}
	"rust_test_misc": _rustTestDomain & {
		name:              "rust_test_misc"
		_domainTitle:      "misc"
		_domainDepDirs:    ["common"]
		_domainDirs:       pipeline.components.rust_lint_misc._domainDirs
		_domainPkgs:       pipeline.components.rust_lint_misc._domainPkgs
		_domainTestTarget: _rustTestTargetMisc
		depends_on:     ["test_env", "proto", "geoip", "test_db"]
		_domainNeeds:   ["test_db:template"]
		_domainNotRun: [
			{
				tests: [
					"rust/affected-services/src/main.rs",
					"rust/batch-import-worker/src/main.rs",
					"rust/deltalite/python/src/lib.rs",
					"rust/embedding-worker/src/main.rs",
				]
				reason: "compiles with 0 #[test] functions under cargo-nextest; excluded so receipt binding and pr_pass_reuse exact-cover succeed"
			},
		]
	}

	// RFC 1486 per-service Rust pilot: 3 dedicated `#Component`s with exact Cargo.toml
	// transitive local path deps, minimal service stacks, and tight sparse cones.
	"rust_feature_flags": _rustService & {
		name:           "rust_feature_flags"
		_svcTitle:      "feature-flags"
		_svcDirs:       ["feature-flags"]
		_svcPkgs:       ["feature-flags"]
		_svcDepDirs: [
			"common/alloc", "common/cache", "common/compression", "common/continuous_profiling",
			"common/cookieless", "common/database", "common/geoip", "common/health",
			"common/hypercache", "common/kafka", "common/lifecycle", "common/limiters",
			"common/liveness", "common/metrics", "common/redis", "common/s3",
			"common/types", "usage-ingestion-proto",
		]
		_svcTestTarget:  _rustTestTargetFlags
		_svcTestEnvFile: ".enact/env/rust-test-pg-redis/enve.cue"
		_svcUses:        _rustPgRedisServices
		_svcNeeds:       ["test_db:template"]
		_svcScopeBase:   _rustTestScopeInclude
		_svcExtraWatchPaths: [
			".enact/env/rust-test-pg-redis/**",
			"proto/**/*.proto",
			"posthog/api/feature_flag.py",
			"posthog/models/feature_flag/flags_cache.py",
			"posthog/models/feature_flag/feature_flag.py",
		]
		depends_on:  ["test_env", "proto", "geoip", "test_db"]
		_svcExclude: ["rust/feature-flags/tests/stall_recovery.rs"]
		_svcNotRun: [
			{
				tests:  ["rust/feature-flags/src/bin/flags_cache_builder.rs", "rust/feature-flags/src/bin/warm-flags-cache.rs"]
				reason: "built only with its required feature, which ci-rust.yml's test job doesn't enable: cargo builds no test binary of it"
			},
			{
				tests:  ["rust/feature-flags/src/main.rs"]
				reason: "compiles with 0 #[test] functions under cargo-nextest; excluded so receipt binding and pr_pass_reuse exact-cover succeed"
			},
		]
		jobs: test_ignored: {
			environment_file:   ".enact/env/rust-test-pg-redis/enve.cue"
			cargo_target_cache: false
			caches:             list.Concat([_rustJobCaches, [{target: _rustTestTargetFlags}]])
			needs:              ["test_db:template"]
			pr_pass_reuse:      true
			worker:             "ax102"
			arch:               "x86_64"
			arch_reason:        "Runs feature-flags ignored tests on ax102 X64 using warm rust-test-target-flags pack"
			recorder:           "own_linux"
			resources:          {cpus: 10, memory_mb: 12288}
			record_resources:   resources
			tasks: [{dir: "rust", command: "env ENACT_RUST_WARM_PKGS=\(strings.Join(_rustTestTargetFlags._pkgs, ",")) ENACT_RUST_DOMAIN_PKGS=feature-flags ../showcase/scripts/run_rust_tests.sh --ignored {targets}", timeout: "75m"}]
			target_scope: {
				fallback: "none"
				rules:    _rustTestScopeRules
				tests:    ["rust/feature-flags/tests/stall_recovery.rs"]
			}
		}
	}
	"rust_cymbal": _rustService & {
		name:      "rust_cymbal"
		_svcTitle: "cymbal"
		_svcDirs:  ["cymbal", "cymbal-proto"]
		_svcPkgs:  ["cymbal", "cymbal-proto"]
		_svcDepDirs: [
			"common/alloc", "common/compression", "common/continuous_profiling", "common/database",
			"common/dns", "common/health", "common/hogvm", "common/ingestion-response",
			"common/ingestion_warnings", "common/kafka", "common/lifecycle", "common/liveness",
			"common/metrics", "common/posthog", "common/redis", "common/symbol_data",
			"common/temporal", "common/types", "personhog-common", "personhog-proto",
		]
		_svcTestTarget:  _rustTestTargetFlags
		_svcTestEnvFile: ".enact/env/rust-test/enve.cue"
		_svcUses:        _rustPgRedisKafkaServices
		_svcNeeds:       ["test_db:template"]
		_svcScopeBase:   _rustTestScopeInclude
		_svcExtraWatchPaths: [
			".enact/env/rust-test/**",
			"proto/**/*.proto",
		]
		depends_on: ["test_env", "proto", "geoip", "test_db"]
		_svcNotRun: [
			{
				tests: [
					"rust/cymbal-proto/src/lib.rs",
					"rust/cymbal/src/bin/hermes.rs",
					"rust/cymbal/src/main.rs",
					"rust/cymbal/tests/utils.rs",
				]
				reason: "compiles with 0 #[test] functions under cargo-nextest; excluded so receipt binding and pr_pass_reuse exact-cover succeed"
			},
		]
		jobs: test_ignored: {
			environment_file:   ".enact/env/rust-test/enve.cue"
			cargo_target_cache: false
			caches:             list.Concat([_rustJobCaches, [{target: _rustTestTargetFlags}]])
			needs:              ["test_db:template"]
			pr_pass_reuse:      true
			worker:             "ax102"
			arch:               "x86_64"
			arch_reason:        "Runs cymbal ignored tests on ax102 X64 using warm rust-test-target-flags pack"
			recorder:           "own_linux"
			resources:          {cpus: 10, memory_mb: 12288}
			record_resources:   resources
			tasks: [{dir: "rust", command: "env ENACT_RUST_WARM_PKGS=\(strings.Join(_rustTestTargetFlags._pkgs, ",")) ENACT_RUST_DOMAIN_PKGS=cymbal,cymbal-proto ../showcase/scripts/run_rust_tests.sh --ignored {targets}", timeout: "75m"}]
			target_scope: {
				fallback: "none"
				rules:    _rustTestScopeRules
				tests:    ["rust/cymbal/src/modes/processing/stages/rate_limiting/limiter.rs"]
			}
		}
	}
	"rust_replay_core_v4": _rustService & {
		name:           "rust_replay_core_v4"
		_svcTitle:      "replay-core-v4"
		_svcDirs:       ["ai-research/replay-core-v4"]
		_svcPkgs:       ["replay-core-v4"]
		_svcDepDirs:    []
		_svcTestTarget: _rustTestTargetReplay
		_svcTestEnvFile: ".enact/env/rust/enve.cue"
		_svcUses:        []
		_svcTestMemMb:   8192
		_svcScopeBase:   _rustBuildScopeInclude
		_svcExtraScopeInclude: [
			"nodejs/src/ingestion/pipelines/sessionreplay/ml-mirror/keys/encryption-vector.json",
		]
		_svcExtraWatchPaths: [
			"nodejs/src/ingestion/pipelines/sessionreplay/ml-mirror/keys/encryption-vector.json",
			"nodejs/src/ingestion/pipelines/sessionreplay/ai-research/v4-keys/encryption-vector-v4.json",
		]
		depends_on: ["root"]
	}
	// Phase B per-service Rust rollout: capture, property-defs-rs, cohort-stream-processor.
	"rust_capture": _rustService & {
		name:           "rust_capture"
		_svcTitle:      "capture"
		_svcDirs:       ["capture"]
		_svcPkgs:       ["capture"]
		_svcDepDirs: [
			"common/alloc", "common/compression", "common/continuous_profiling", "common/health",
			"common/ingestion_warnings", "common/kafka", "common/lifecycle", "common/limiters",
			"common/liveness", "common/redis", "common/types",
		]
		_svcTestTarget:   _rustTestTargetCapture
		_svcTestEnvFile:  ".enact/env/rust-test/enve.cue"
		_svcUses:         _rustKafkaRedisServices
		_svcTestExtraEnv: "ENACT_RUST_NO_POSTGRES=1 "
		_svcScopeBase:    _rustBuildScopeInclude
		_svcExtraScopeInclude: [
			"products/ai_observability/shared/crosslang/ai_event_limits.json",
		]
		_svcExtraWatchPaths: [
			".enact/env/rust-test/**",
			"products/ai_observability/shared/crosslang/ai_event_limits.json",
		]
		depends_on: ["test_env", "proto"]
		_svcNotRun: [
			{
				tests:  ["rust/capture/src/main.rs"]
				reason: "compiles with 0 #[test] functions under cargo-nextest; excluded so receipt binding and pr_pass_reuse exact-cover succeed"
			},
		]
	}
	"rust_property_defs_rs": _rustService & {
		name:           "rust_property_defs_rs"
		_svcTitle:      "property-defs-rs"
		_svcDirs:       ["property-defs-rs"]
		_svcPkgs:       ["property-defs-rs"]
		_svcDepDirs: [
			"common/alloc", "common/continuous_profiling", "common/database", "common/health",
			"common/kafka", "common/lifecycle", "common/liveness", "common/metrics",
			"personhog-proto",
		]
		_svcTestTarget:   _rustTestTargetFlags
		_svcTestEnvFile:  ".enact/env/rust-test-pg-redis/enve.cue"
		_svcUses:         _rustPgOnlyServices
		_svcTestExtraEnv: "ENACT_RUST_NO_TEST_DB=1 "
		_svcScopeBase:    _rustBuildScopeInclude
		_svcExtraWatchPaths: [
			".enact/env/rust-test-pg-redis/**",
			"proto/**/*.proto",
		]
		depends_on: ["test_env", "proto"]
		_svcNotRun: [
			{
				tests:  ["rust/property-defs-rs/src/main.rs"]
				reason: "compiles with 0 #[test] functions under cargo-nextest; excluded so receipt binding and pr_pass_reuse exact-cover succeed"
			},
		]
	}
	"rust_cohort_stream_processor": _rustService & {
		name:           "rust_cohort_stream_processor"
		_svcTitle:      "cohort-stream-processor"
		_svcDirs:       ["cohort-stream-processor"]
		_svcPkgs:       ["cohort-stream-processor"]
		_svcDepDirs: [
			"cohort-core", "common/alloc", "common/cohort-team-access", "common/database",
			"common/health", "common/hogvm", "common/kafka", "common/lifecycle",
			"common/liveness", "common/types",
		]
		_svcTestTarget:     _rustTestTargetCohorts
		_svcTestEnvFile:    ".enact/env/rust/enve.cue"
		_svcUses:           _rustKafkaSeaweedServices
		_svcTestNoServices: true
		_svcScopeBase:      _rustBuildScopeInclude
		_svcExtraWatchPaths: [
			".enact/env/rust-test/**",
		]
		depends_on:  ["test_env", "proto"]
		_svcExclude: ["rust/cohort-stream-processor/tests/{cascade_consumer,events_consumer,merge_consumer,merge_durability,ownership_fence,seed_consumer}.rs"]
		_svcNotRun: [
			{
				tests:  ["rust/cohort-stream-processor/src/main.rs"]
				reason: "compiles with 0 #[test] functions under cargo-nextest; excluded so receipt binding and pr_pass_reuse exact-cover succeed"
			},
		]
		jobs: test_ignored: {
			environment_file:   ".enact/env/rust-test/enve.cue"
			cargo_target_cache: false
			caches:             list.Concat([_rustJobCaches, [{target: _rustTestTargetCohorts}]])
			pr_pass_reuse:      true
			worker:             "ax102"
			arch:               "x86_64"
			arch_reason:        "Runs cohort-stream-processor ignored tests on ax102 X64 using warm rust-test-target-cohorts pack"
			recorder:           "own_linux"
			resources:          {cpus: 10, memory_mb: 12288}
			record_resources:   resources
			tasks: [{dir: "rust", command: "env ENACT_RUST_WARM_PKGS=\(strings.Join(_rustTestTargetCohorts._pkgs, ",")) ENACT_RUST_DOMAIN_PKGS=cohort-stream-processor ../showcase/scripts/run_rust_tests.sh --ignored {targets}", timeout: "75m"}]
			target_scope: {
				fallback: "none"
				rules:    _rustTestScopeRules
				tests:    ["rust/cohort-stream-processor/tests/{cascade_consumer,events_consumer,merge_consumer,merge_durability,ownership_fence,seed_consumer}.rs"]
			}
		}
	}
}

_rustService: {
	_svcTitle:             string
	_svcDirs:              [...string]
	_svcPkgs:              [...string]
	_svcDepDirs:           [...string] | *[]
	_svcTestTarget:        schema.#BuildCachePack
	_svcTestEnvFile:       string | *".enact/env/rust/enve.cue"
	_svcUses:              [...] | *[]
	_svcTestNoServices:    bool | *false
	_svcTestExtraEnv:      string | *""
	_svcNeeds:             [...string] | *[]
	_svcExclude:           [...string] | *[]
	_svcNotRun:            [...{tests: [...string], reason: string}] | *[]
	_svcExtraWatchPaths:   [...string] | *[]
	_svcExtraScopeInclude: [...string] | *[]
	_svcScopeBase:         [...string] | *_rustBuildScopeInclude
	_svcTestMemMb:         int | *12288
	_svcShards:            int | *1
	title:                 "PostHog Rust Service (\(_svcTitle))"
	kind:                  "service"
	domain:                "ingestion"
	technology:            "rust"
	environment_file:      _svcTestEnvFile
	root:                  "."
	cargo: workspace:      "rust"
	workspace_scope: {include_dependencies: false, include: list.Concat([_svcScopeBase, _svcExtraScopeInclude])}
	watch_paths: list.Concat([
		_rustWorkspaceEveryCrate,
		[
			".enact/env/rust/**",
			"clippy.toml",
			"showcase/scripts/rust_ci_env.sh",
			"showcase/scripts/run_rust_lint.sh",
			"showcase/scripts/rust_affected_crates.sh",
			"showcase/scripts/run_rust_tests.sh",
			".enact/recorders/rust_footprint.py",
			"showcase/scripts/rust_footprint.py",
			"showcase/scripts/rust_nextest.toml",
		],
		[for d in _svcDirs {"rust/\(d)/**"}],
		[for d in _svcDepDirs {"rust/\(d)/**"}],
		_svcExtraWatchPaths,
	])
	if len(_svcUses) > 0 {
		uses: _svcUses
	}
	jobs: {
		lint: {
			environment_file:   ".enact/env/rust/enve.cue"
			technology:         "rust"
			cargo_target_cache: false
			direct:             true
			services:           false
			pr_pass_reuse:      true
			arch:               "x86_64"
			arch_reason:        "Reuses warm linux-x86_64 rust-clippy-target cache pack"
			resources:          {cpus: 4.0, memory_mb: 10240}
			caches:             list.Concat([_rustJobCaches, [{target: _rustClippyTarget}]])
			target_scope: {
				select_in_job: true
				tests:         [for d in _svcDirs {"rust/\(d)/Cargo.toml"}]
				rules: list.Concat([
					[{match: ["clippy.toml", "showcase/scripts/run_rust_lint.sh"], action: "full_component"}],
					_rustCrateRules,
				])
			}
			tasks: [{
				dir:     "rust"
				command: "../showcase/scripts/run_rust_lint.sh --packages \(strings.Join(_svcPkgs, ",")) {targets}"
				timeout: "30m"
			}]
		}
		test: {
			environment_file:   _svcTestEnvFile
			technology:         "rust"
			cargo_target_cache: false
			if len(_svcUses) == 0 || _svcTestNoServices {
				services: false
			}
			caches: list.Concat([_rustJobCaches, [{target: _svcTestTarget}]])
			if len(_svcNeeds) > 0 {
				needs: _svcNeeds
			}
			pr_pass_reuse:    true
			worker:           "ax102"
			arch:             "x86_64"
			arch_reason:      "Compiles & runs per-service Rust tests in-place on X64 using warm rust-test-target pack"
			shards:           _svcShards
			max_shards:       _svcShards
			recorder:         "own_linux"
			resources:        {cpus: 10, memory_mb: _svcTestMemMb}
			record_resources: resources
			tasks: [{
				dir:     "rust"
				command: "env \(_svcTestExtraEnv)ENACT_RUST_WARM_PKGS=\(strings.Join(_svcTestTarget._pkgs, ",")) ENACT_RUST_DOMAIN_PKGS=\(strings.Join(_svcPkgs, ",")) ../showcase/scripts/run_rust_tests.sh {targets}"
				timeout: "60m"
			}]
			target_scope: {
				fallback: "none"
				rules:    _rustTestScopeRules
				tests:    [for d in _svcDirs for f in ["src/lib.rs", "src/main.rs", "src/bin/*.rs", "tests/*.rs"] {"rust/\(d)/\(f)"}]
				if len(_svcExclude) > 0 {
					exclude: _svcExclude
				}
				if len(_svcNotRun) > 0 {
					not_run: _svcNotRun
				}
			}
		}
	}
}
