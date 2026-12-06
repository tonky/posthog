package replay

import (
	"list"
	"strings"
	"enact.dev/schema"
)

let J = pipeline.#jobs

_preflightStage: {
	name: "preflight"
	select: list.Concat([
		[
			J.fmt, J.migrate, J.schema_check,
			{component: "agent_proxy", job: J.typecheck},
			{component: "oauth_proxy", job: J.typecheck},
		],
		// Keep heavy Rust `cargo clippy` lints (`rust_services:lint`, `cli:lint`) and cold
		// `hoglint compare` (`product_structure:lint`, ~6.5 GiB) in the matrix stage so
		// `Stage: Preflight` stays lightweight and avoids pulling Rust caches or stalling on memory.
		[for name, c in pipeline.components if name != "rust_services" && name != "cli" && name != "product_structure" && (c.lint != _|_ || c.jobs.lint != _|_) {
			component: name, job: J.lint
		}],
	])
	fail_fast: true
	services:  "disabled"
}

_testStage: {
	name:   "tests"
	matrix: true
	select: [
		J.test, J.test_typescript, J.test_hono, J.test_ignored, J.rust_ingestion_e2e, J.webkit,
		{component: "products", job: J.typecheck},
		{component: "frontend", job: J.typecheck},
		{component: "mcp", job: J.typecheck},
		{component: "desktop", job: J.typecheck},
		{component: "dagster", job: J.typecheck},
		{component: "rust_services", job: J.lint},
		{component: "cli", job: J.lint},
		{component: "product_structure", job: J.lint},
		J.audit, J.build, J.jscpd,
	]
	fail_fast: false
	services:  "on_demand"
}

_hogvmNativeInputs: [
	"enve.lock", "enve.cue", "rust/Cargo.toml", ".cargo/config*", "rust/.cargo/config*",
	"rust/common/.cargo/config*", "rust/common/hogvm/.cargo/config*", "rust/common/hogvm/node/.cargo/config*",
	"rust-toolchain*", "rust/rust-toolchain*", "rust/common/hogvm/Cargo.toml", "rust/common/hogvm/build.rs",
	"rust/common/hogvm/src/**", "rust/common/hogvm/node/Cargo.toml", "rust/common/hogvm/node/Cargo.lock",
	"rust/common/hogvm/node/build.rs", "rust/common/hogvm/node/src/**", "rust/common/hogvm/node/package.json",
	"rust/common/hogvm/node/turbo.json", "turbo.json", ".enact/*.cue", "showcase/scripts/run_nodejs_tests.sh",
	"showcase/scripts/build_hogvm.sh", "showcase/scripts/rust_ci_env.sh",
]
_hogvmNativeKey: "hogvm-native-v1-${{ runner.os }}-${{ runner.arch }}-${{ hashFiles(" + strings.Join([for file in _hogvmNativeInputs {"'\(file)'"}], ", ") + ") }}"

_replayAnonymizerInputs: [
	"enve.lock", "enve.cue", "rust/Cargo.toml", "rust/Cargo.lock", ".cargo/config*", "rust/.cargo/config*",
	"rust-toolchain*", "rust/rust-toolchain*", "rust/replay-anonymizer/Cargo.toml", "rust/replay-anonymizer/src/**",
	"rust/replay-anonymizer-node/Cargo.toml", "rust/replay-anonymizer-node/src/**",
	"rust/replay-anonymizer-node/package.json", "rust/replay-anonymizer-node/tsconfig.json",
	"rust/replay-anonymizer-node/turbo.json", "turbo.json", ".enact/*.cue", "showcase/scripts/build_e2e.sh",
	"showcase/scripts/run_nodejs_tests.sh", "showcase/scripts/rust_ci_env.sh",
]
_replayAnonymizerKey: "replay-anonymizer-v1-${{ runner.os }}-${{ runner.arch }}-${{ hashFiles(" + strings.Join([for file in _replayAnonymizerInputs {"'\(file)'"}], ", ") + ") }}"

pipeline: schema.#Pipeline & {
	services: {
		postgres:         {name: "postgres", enact: kind: schema.#ServiceKind.Postgres}
		redis:            {name: "redis", enact: kind: schema.#ServiceKind.Redis}
		clickhouse:       {name: "clickhouse", enact: kind: schema.#ServiceKind.ClickHouse}
		kafka:            {name: "kafka", enact: kind: schema.#ServiceKind.Kafka}
		seaweedfs:        {name: "seaweedfs", enact: {kind: schema.#ServiceKind.ObjectStorage, buckets: ["posthog", "ducklake-dev", "ai-blobs"]}}
		"seaweedfs-open": {name: "seaweedfs-open", enact: buckets: ["posthog"]}
		temporal:         {name: "temporal", enact: kind: schema.#ServiceKind.Temporal}
		etcd:             name: "etcd"
		"valkey-cluster": name: "valkey-cluster"
		azurite:          name: "azurite"
		dynamodb:         name: "dynamodb"
		maildev:          name: "maildev"
	}

	caches: {
		"desktop-pnpm-store": {
			name:    "Desktop & Agent nested pnpm store"
			paths:   [".enact/state/desktop-pnpm-store"]
			version: "1"
			scope:   "shared"
			key: [
				".enact/env/js/enve.lock",
				"products/desktop/package.json",
				"products/desktop/pnpm-lock.yaml",
				"products/desktop/pnpm-workspace.yaml",
				"packages/agent/package.json",
				"packages/agent/pnpm-lock.yaml",
				"packages/agent/pnpm-workspace.yaml",
			]
			used_by: {
				components: ["desktop"]
				jobs:       [J.typecheck, J.test]
			}
		}
		"agent-pnpm-store": {
			name:    "Agent nested pnpm store"
			paths:   [".enact/state/agent-pnpm-store"]
			version: "1"
			scope:   "shared"
			key: [
				".enact/env/js/enve.lock",
				"packages/agent/package.json",
				"packages/agent/pnpm-lock.yaml",
				"packages/agent/pnpm-workspace.yaml",
			]
			used_by: {
				components: ["agent"]
				jobs:       [J.build, J.test]
			}
		}
		"hogvm-native": {
			name:         "Standalone HogVM native target"
			paths:        ["rust/common/hogvm/node/target"]
			scope:        "shared"
			key:          [_hogvmNativeKey]
			restore_keys: [_hogvmNativeKey]
			used_by: {
				components: ["nodejs", "nodejs_cdp", "nodejs_replay", "nodejs_servers", "e2e"]
				jobs:       [J.build, J.test, J.rust_ingestion_e2e]
			}
		}
		"replay-anonymizer-native": {
			name:         "Replay anonymizer native release target"
			paths:        ["rust/target/release"]
			scope:        "shared"
			key:          [_replayAnonymizerKey]
			restore_keys: [_replayAnonymizerKey]
			used_by: {
				components: ["nodejs", "nodejs_cdp", "nodejs_replay", "nodejs_servers", "e2e"]
				jobs:       [J.build, J.test, J.rust_ingestion_e2e]
			}
		}
		// Snapshot storage contract across all three namespaces (v3, live-v1, ch-v1):
		//   - Hosted GHA runners (`ENACT_HOST_CACHE` unset): `showcase/scripts/snapshot_root.sh`
		//     resolves `ENACT_TEMPLATE_SNAPSHOT_DIR=$HOME/.cache/enact/snapshots`, matching the
		//     `actions/cache` restore/verify/save paths below.
		//   - Managed self-hosted runners (writable `$ENACT_HOST_CACHE/repo`): `snapshot_root.sh`
		//     sets `ENACT_TEMPLATE_SNAPSHOT_DIR=$ENACT_HOST_CACHE/repo/pg-templates` outside the
		//     keyed `test_databases.sh`, so all three namespaces persist directly on the host
		//     volume with flock + atomic pointer renames (no `host: true`, which is checkout-
		//     relative and capped at 64 MiB/file). Because `~/.cache/enact/snapshots` stays
		//     untouched on self-hosted jobs, `save.command` reports `eligible=false` and skips
		//     redundant `actions/cache/save` uploads.
		"live-migrations": {
			name: "Live Postgres and ClickHouse migration snapshots"
			save: {
				when:    "validated_failure"
				command: "python3 showcase/scripts/live_migrate_cache.py verify \"$HOME/.cache/enact/snapshots\""
			}
			paths:   ["~/.cache/enact/snapshots/live-v1", "~/.cache/enact/snapshots/ch-v1"]
			version: "1"
			scope:   "shared"
			key: [
				"enve.cue",
				"enve.lock",
				".enact/env/e2e/enve.cue",
				".enact/env/e2e/enve.lock",
				".enact/env/py/enve.cue",
				".enact/env/py/enve.lock",
				"uv.lock",
				"products/db_routing.yaml",
				"posthog/product_db_config.py",
				"posthog/product_db_router.py",
				"infra/clickhouse/config.xml",
				"showcase/scripts/live_posthog.py",
				"showcase/scripts/live_posthog.sh",
				"showcase/scripts/live_migrate_cache.py",
				"showcase/scripts/snapshot_root.sh",
				"showcase/scripts/test_databases.sh",
				"showcase/scripts/template_inputs.py",
				"showcase/scripts/template_lock.sh",
				"rust/persons_migrations/**",
				"posthog/**/migrations/**",
				"ee/**/migrations/**",
				"products/**/migrations/**",
				"posthog/clickhouse/migrations/**",
				"ee/clickhouse/migrations/**",
				"products/*/clickhouse/**",
			]
			seed: {
				worker:   "github"
				install:  ["python"]
				services: ["postgres", "clickhouse", "redis"]
				command:  "python3 showcase/scripts/live_posthog.py seed-snapshots"
			}
			used_by: {
				components: ["e2e", "mcp_integration"]
				jobs:       [J.test]
			}
		}
		"backend-templates": {
			name: "Backend database templates"
			save: {
				when:    "validated_failure"
				command: "python3 showcase/scripts/template_publications.py \"$HOME/.cache/enact/snapshots/v3\""
			}
			paths:   ["~/.cache/enact/snapshots/v3"]
			version: "4"
			scope:   "shared"
			key: [
				"enve.cue",
				"enve.lock",
				".enact/env/py/enve.cue",
				".enact/env/py/enve.lock",
				"uv.lock",
				"products/db_routing.yaml",
				"posthog/product_db_config.py",
				"posthog/product_db_router.py",
				"showcase/scripts/test_databases.sh",
				"showcase/scripts/template_inputs.py",
				"showcase/scripts/snapshot_root.sh",
				"showcase/scripts/template_lock.sh",
				"showcase/scripts/build_test_db_template.sh",
				"showcase/scripts/template_publications.py",
				"rust/persons_migrations/**",
				"posthog/**/migrations/**",
				"ee/**/migrations/**",
				"products/**/migrations/**",
				"posthog/management/commands/setup_test_environment.py",
			]
			seed: {
				worker:   "github"
				install:  ["python"]
				services: ["postgres", "clickhouse", "redis"]
				command:  "bash showcase/scripts/build_test_db_template.sh"
			}
			used_by: {
				components: list.Concat([
					["base", "products", "dagster"],
					_nodejsSuites,
					["rust_services", "flags_integration", "e2e", "mcp_integration"],
				])
				jobs: [J.test, J.rust_ingestion_e2e]
			}
		}
	}

	toolchain: {
		node: package_manager: "pnpm"
		python: {
			package_manager: "uv"
			install:         "bash showcase/scripts/setup.sh backend"
			outputs:         [".venv/pyvenv.cfg", ".venv/.replay-provisioned.json"]
		}
	}

	ci: {
		gate:             true
		soft_placement:   {fallback_seconds: 15}
		history:          {workflow: ".github/workflows/ci.yml"}
		diagnostic_paths: [
			".enact/state/nodejs/*.services.log",
			".enact/state/e2e/shard-*/failed/**",
			".enact/state/e2e/shard-*/run/test-results/**",
			"playwright/test-results/**",
		]
		rerun: {
			labels:          ["rerun", "showcase"]
			branch_prefixes: ["showcase/"]
		}
		scheduler: max_matrix_size: 128
		kept_workflows: [
			".github/workflows/boot-surface-shadow.yml",
			".github/workflows/cd-sandbox-base-image.yml",
			".github/workflows/ci-python.yml", ".github/workflows/ci-security.yaml",
			".github/workflows/update-ai-costs.yml", ".github/workflows/update-sandbox-agent-version.yml",
		]
		remote_cache: {
			secrets: {
				endpoint:               "R2_ENDPOINT"
				bucket:                 "R2_BUCKET"
				access_key_id:          "R2_ACCESS_KEY_ID"
				secret_access_key:      "R2_SECRET_ACCESS_KEY"
				read_access_key_id:     "R2_READ_ACCESS_KEY_ID"
				read_secret_access_key: "R2_READ_SECRET_ACCESS_KEY"
			}
			public_url: "https://posthog-cache.tonky.dev"
			public_key: "enve-r2-1:ckHPTeWVef6mba+1AwWHjKYCsUWKPfP9IXPm5YXNoHg="
			repo:       "tonky/posthog"
			branch:     "enact"
		}
		binaries: {
			dest:   "job_local"
			inputs: [".enact/ci.cue"]
			fetch: """
				set -euo pipefail
				case "$(uname -m)" in
				  aarch64|arm64)
				    P=linux-aarch64
				    S_enact="c9603c22903a9b690713c1b2f54b14b6a75a142b879af292111fd4038e6dfadd"
				    S_enve="d78635dbc6e4b4b53a1513803adc8820bd35a6502cc2b338b48619423d6b155c"
				    S_loader="44c8ad37bbf888e130d43bc135ab731ce3f283ab13aa90f53d46a93f3fff66e3"
				    ;;
				  *)
				    P=linux-x86_64
				    S_enact="4cf3ff24971d1957867784ececba5aff6433069bfc28e0556d89e6b2adf0f15c"
				    S_enve="7180ed5031992354190f1378012af6817391dbe3a61892c9d102c84dbfa05f5a"
				    S_loader="c9d179acd719a9b1e5d4b89c1a24e63b9346f40e258d97a81a8a9f19c431f189"
				    ;;
				esac
				tag="enact-bin-b50d0407929771ad"
				base="https://github.com/tonky/posthog/releases/download/$tag"
				dest="${ENACT_BINARIES_DIR:?}/$P"
				mkdir -p "$dest"
				verify_bins() {
				  local d="$1"
				  printf '%s  %s
%s  %s
%s  %s
' "$S_enact" "$d/enact" "$S_enve" "$d/enve" "$S_loader" "$d/enact-ebpf-loader" | sha256sum -c --quiet -
				}
				if [ -n "${ENACT_HOST_CACHE:-}" ] && [ -d "$ENACT_HOST_CACHE" ]; then
				  cdir="$ENACT_HOST_CACHE/shared/enact-bin/$tag/$P"
				  mkdir -p "$cdir"
				  (
				    flock -x 9
				    if [ ! -f "$cdir/.complete" ] || ! verify_bins "$cdir"; then
				      rm -f "$cdir/.complete"
				      curl -fsSL --retry 4 --retry-all-errors --retry-delay 2 --connect-timeout 20 --max-time 120 "$base/enact-$P"             -o "$cdir/enact.tmp"
				      curl -fsSL --retry 4 --retry-all-errors --retry-delay 2 --connect-timeout 20 --max-time 120 "$base/enve-$P"              -o "$cdir/enve.tmp"
				      curl -fsSL --retry 4 --retry-all-errors --retry-delay 2 --connect-timeout 20 --max-time 120 "$base/enact-ebpf-loader-$P" -o "$cdir/enact-ebpf-loader.tmp"
				      chmod +x "$cdir/enact.tmp" "$cdir/enve.tmp" "$cdir/enact-ebpf-loader.tmp"
				      mv -f "$cdir/enact.tmp"             "$cdir/enact"
				      mv -f "$cdir/enve.tmp"              "$cdir/enve"
				      mv -f "$cdir/enact-ebpf-loader.tmp" "$cdir/enact-ebpf-loader"
				      verify_bins "$cdir"
				      touch "$cdir/.complete"
				    fi
				  ) 9>"$cdir/.lock"
				  cp -p "$cdir/enact" "$cdir/enve" "$cdir/enact-ebpf-loader" "$dest/"
				else
				  curl -fsSL --retry 4 --retry-all-errors --retry-delay 2 --connect-timeout 20 --max-time 120 "$base/enact-$P"             -o "$dest/enact"
				  curl -fsSL --retry 4 --retry-all-errors --retry-delay 2 --connect-timeout 20 --max-time 120 "$base/enve-$P"              -o "$dest/enve"
				  curl -fsSL --retry 4 --retry-all-errors --retry-delay 2 --connect-timeout 20 --max-time 120 "$base/enact-ebpf-loader-$P" -o "$dest/enact-ebpf-loader"
				  chmod +x "$dest/enact" "$dest/enve" "$dest/enact-ebpf-loader"
				fi
				verify_bins "$dest"
				"""
		}
		allow_broad: branch_prefixes: ["mirror-broad/"]
		budget: {enforce: false, untraced_tests: 10, wall_minutes: 30}
		workers: {
			github: {
				// Standard x86_64 public capacity (20-VM quota_group). Public spill uses x64 only;
				// self-hosted keeps mac1 ARM64 + ibp8/l7 x64 (avoids noisy ubuntu-24.04-arm VMs).
				preset: "github-public", labels: ["ubuntu-26.04"], quota_group: "github-public"
				tier: "on_demand", available: 20, cost_per_min: 0
				// Calibrated from measured ~80s cold preparation on ubuntu-24.04.
				setup_overhead_sec: 80
				throughput:         0.75
				timeout_minutes:    120
			}
			"mac1": {
				labels:          ["self-hosted", "Linux", "ARM64", "tonky-ci"]
				host_id:         "mac1"
				tier:            "dedicated"
				available:       1
				cost_per_min:    0.010
				throughput:      1.35
				timeout_minutes: 120
				pool: {
					cpus:      16
					memory_mb: 36864
					quantization: {
						label_prefix:       "tonky-ci"
						cpu_step:           1
						memory_step_mb:     1024
						runtime_reserve_mb: 2048
						min: {cpus: 1, memory_mb: 4096}
						max: {cpus: 6, memory_mb: 13312}
						control: {cpus: 2, memory_mb: 6144}
					}
				}
			}
			"standard": {
				labels:          ["self-hosted", "Linux", "X64", "tonky-ci"]
				host_id:         "ibp8"
				tier:            "dedicated"
				available:       1
				cost_per_min:    0.010
				timeout_minutes: 120
				pool: {
					cpus:      14
					memory_mb: 28672
					quantization: {
						label_prefix:       "tonky-ci"
						cpu_step:           1
						memory_step_mb:     1024
						runtime_reserve_mb: 2048
						min: {cpus: 1, memory_mb: 4096}
						max: {cpus: 6, memory_mb: 13312}
						control: {cpus: 2, memory_mb: 6144}
					}
				}
			}
			l7: {
				// A second X64 host (16t, ~13 GiB free), up to 8c/8G allocations when idle.
				// A gate lane holding l7 drains its dispatcher to zero.
				labels: ["self-hosted", "Linux", "X64", "tonky-ci"], host_id: "l7", tier: "dedicated", available: 1, cost_per_min: 0.006, throughput: 0.95, timeout_minutes: 120
				pool: {
					cpus: 16, memory_mb: 13312
					quantization: {
						label_prefix:       "tonky-ci"
						cpu_step:           1
						memory_step_mb:     1024
						runtime_reserve_mb: 2048
						min: {cpus: 1, memory_mb: 4096}
						max: {cpus: 8, memory_mb: 8192}
						control: {cpus: 2, memory_mb: 6144}
					}
				}
			}
		}
	}

	workflows: {
		ci: {
			layout:      "staged"
			services:    "on_demand"
			concurrency: {scope: "branch", cancel_in_progress: true}
			triggers: {
				pull_request: branches: ["enact"]
			}
			stages:      [_preflightStage, _testStage]
		}
		local: {layout: "staged", services: "on_demand", stages: [_preflightStage, _testStage]}
	}
}
