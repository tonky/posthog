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
		// `hoglint compare` (`product_structure:lint`, ~2.6 GiB) in the matrix stage so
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
	select: list.Concat([
		[
			J.test, J.test_typescript, J.test_hono, J.test_ignored, J.rust_ingestion_e2e, J.webkit,
			{component: "products", job: J.typecheck},
			{component: "frontend", job: J.typecheck},
			{component: "mcp", job: J.typecheck},
			{component: "desktop", job: J.typecheck},
			{component: "dagster", job: J.typecheck},
			{component: "rust_services", job: J.lint},
			{component: "cli", job: J.lint},
			{component: "product_structure", job: J.lint},
			J.audit, J.jscpd,
		],
		// `frontend:build` is an outputs producer consumed by `e2e:test` via `needs:`;
		// omitting it from direct `_testStage` selection keeps pure Jest unit-test edits
		// from scheduling `frontend:build` when `e2e:test` is not selected.
		[for name, c in pipeline.components if name != "frontend" && (c.build != _|_ || c.jobs.build != _|_) {
			component: name, job: J.build
		}],
	])
	fail_fast: false
	services:  "on_demand"
}

_hogvmNativeInputs: [
	".enact/env/nodejs/enve.lock", ".enact/env/rust/enve.lock", "rust/Cargo.toml", ".cargo/config*", "rust/.cargo/config*",
	"rust/common/.cargo/config*", "rust/common/hogvm/.cargo/config*", "rust/common/hogvm/node/.cargo/config*",
	"rust-toolchain*", "rust/rust-toolchain*", "rust/common/hogvm/Cargo.toml", "rust/common/hogvm/build.rs",
	"rust/common/hogvm/src/**", "rust/common/hogvm/node/Cargo.toml", "rust/common/hogvm/node/Cargo.lock",
	"rust/common/hogvm/node/build.rs", "rust/common/hogvm/node/src/**", "rust/common/hogvm/node/package.json",
	"rust/common/hogvm/node/turbo.json", "turbo.json", "showcase/scripts/run_nodejs_tests.sh",
	"showcase/scripts/build_hogvm.sh", "showcase/scripts/rust_ci_env.sh",
]
_replayAnonymizerInputs: [
	".enact/env/nodejs/enve.lock", ".enact/env/rust/enve.lock", "rust/Cargo.toml", "rust/Cargo.lock", ".cargo/config*", "rust/.cargo/config*",
	"rust-toolchain*", "rust/rust-toolchain*", "rust/replay-anonymizer/Cargo.toml", "rust/replay-anonymizer/src/**",
	"rust/replay-anonymizer-node/Cargo.toml", "rust/replay-anonymizer-node/src/**",
	"rust/replay-anonymizer-node/package.json", "rust/replay-anonymizer-node/tsconfig.json",
	"rust/replay-anonymizer-node/turbo.json", "turbo.json", "showcase/scripts/build_e2e.sh",
	"showcase/scripts/run_nodejs_tests.sh", "showcase/scripts/rust_ci_env.sh",
]

_replayCoreV4Inputs: [
	".enact/env/nodejs/enve.lock", ".enact/env/rust/enve.lock", "rust/Cargo.toml", "rust/Cargo.lock", ".cargo/config*", "rust/.cargo/config*",
	"rust-toolchain*", "rust/rust-toolchain*", "rust/ai-research/replay-core-v4/Cargo.toml", "rust/ai-research/replay-core-v4/src/**",
	"rust/ai-research/replay-core-v4-node/Cargo.toml", "rust/ai-research/replay-core-v4-node/src/**",
	"rust/ai-research/replay-core-v4-node/package.json", "rust/ai-research/replay-core-v4-node/tsconfig.json",
	"rust/ai-research/replay-core-v4-node/turbo.json", "turbo.json", "showcase/scripts/native_addon_cache.py",
]
_nativeAddonOutputsInputs: list.Concat([_hogvmNativeInputs, _replayAnonymizerInputs, _replayCoreV4Inputs])
_nativeAddonOutputsKey: "native-addon-outputs-v1-${{ runner.os }}-${{ runner.arch }}-${{ hashFiles(" + strings.Join([for file in _nativeAddonOutputsInputs {"'\(file)'"}], ", ") + ") }}"

pipeline: schema.#Pipeline & {
	resource_forecast: {
		mode:          "bounded"
		memory_margin: 1.10
		cpu_margin:    1.25
		min_attempts:  3
		min: {cpus: 1.0, memory_mb: 2048}
		max: {cpus: 8.0, memory_mb: 16384}
	}

	env: {
		ENACT_PR_PASS_REUSE: "on"
		// Run Pyrefly live in non-blocking advisory mode until mirror false-red rate is measured (490-opus #2).
		ENACT_PYREFLY_MODE:  "advisory"
	}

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
		"storybook-runner-deps": {
			name:             "Storybook runner pnpm store"
			paths:            [".enact/state/storybook-runner-pnpm-store"]
			version:          "1"
			scope:            "shared"
			host:             true
			arch_independent: true
			key: [
				".enact/env/storybook/enve.lock",
				".enact/storybook-runner/package.json",
				".enact/storybook-runner/pnpm-workspace.yaml",
				".enact/storybook-runner/pnpm-lock.yaml",
				".enact/storybook-runner/patches/jest-junit@16.0.0.patch",
			]
			seed: {
				worker:  "github"
				command: "bash showcase/scripts/setup_storybook_runner.sh --seed-store"
			}
			used_by: {
				components: ["storybook"]
				jobs:       [J.test, J.webkit]
			}
		}
		"native-addon-outputs": {
			name:         "ABI-keyed verified prebuilt Node.js native addons"
			paths:        [".enact/state/native-addons"]
			scope:        "shared"
			key:          [_nativeAddonOutputsKey]
			restore_keys: ["native-addon-outputs-v1-${{ runner.os }}-${{ runner.arch }}-"]
			seed: {
				worker:  "github"
				install: ["node"]
				command: "bash -ec 'python3 showcase/scripts/native_addon_cache.py ensure && python3 showcase/scripts/native_addon_cache.py verify'"
			}
			used_by: {
				components: ["nodejs", "nodejs_cdp", "nodejs_replay", "nodejs_servers", "e2e_build"]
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
		"live-pg-migrations": {
			name: "Live Postgres migration snapshots"
			save: {
				when:    "validated_failure"
				command: "python3 showcase/scripts/live_migrate_cache.py verify --only pg \"$HOME/.cache/enact/snapshots\""
			}
			paths:   ["~/.cache/enact/snapshots/live-v1"]
			version: "1"
			scope:   "shared"
			key: [
				".enact/env/py/enve.lock",
				"uv.lock",
				"products/db_routing.yaml",
				"posthog/product_db_config.py",
				"posthog/product_db_router.py",
				"showcase/scripts/live_migrate_cache.py",
				"showcase/scripts/test_databases.sh",
				"showcase/scripts/template_inputs.py",
				"rust/persons_migrations/**",
				"posthog/**/migrations/**",
				"!posthog/clickhouse/migrations/**",
				"ee/**/migrations/**",
				"!ee/clickhouse/migrations/**",
				"products/**/migrations/**",
				"!products/*/clickhouse/**",
			]
			seed: {
				worker:         "github"
				install:        ["python"]
				services:       ["postgres", "clickhouse", "redis"]
				restore_caches: ["backend-templates"]
				command:        "python3 showcase/scripts/live_posthog.py seed-snapshots --only pg"
			}
			used_by: {
				components: ["e2e", "mcp_integration"]
				jobs:       [J.test]
			}
		}
		"live-ch-migrations": {
			name: "Live ClickHouse migration snapshots"
			save: {
				when:    "validated_failure"
				command: "python3 showcase/scripts/live_migrate_cache.py verify --only ch \"$HOME/.cache/enact/snapshots\""
			}
			paths:   ["~/.cache/enact/snapshots/ch-v1"]
			version: "1"
			scope:   "shared"
			key: [
				".enact/env/py/enve.lock",
				"uv.lock",
				"infra/clickhouse/config.xml",
				"showcase/scripts/live_migrate_cache.py",
				"posthog/clickhouse/migrations/**",
				"ee/clickhouse/migrations/**",
				"products/*/clickhouse/**",
			]
			seed: {
				worker:         "github"
				install:        ["python"]
				services:       ["postgres", "clickhouse", "redis"]
				restore_caches: ["backend-templates"]
				command:        "python3 showcase/scripts/live_posthog.py seed-snapshots --only ch"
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
				// All other backend/nodejs/rust/e2e suites consume the template via `needs: ["test_db:template"]`
				// job outputs; keep `backend-templates` only on `test_db:template` (producer) and `mcp_integration:test`
				// (which does not depend on `test_db:template`).
				components: ["test_db", "mcp_integration"]
				jobs:       [J.template, J.test]
			}
		}
		"rust-cargo-registry": {
			name:             "Cargo registry & git cache"
			paths:            ["~/.cargo/registry/index", "~/.cargo/registry/cache", "~/.cargo/git/db"]
			version:          "1"
			scope:            "shared"
			arch_independent: true
			optional:         true
			refresh:          "rolling"
			key:              ["rust/Cargo.lock"]
			used_by: {
				components: ["rust_services", "live_flags_rust", "personhog_gate", "flags_integration", "cli", "deltalite", "e2e_build"]
				jobs:       [J.test_build, J.test, J.lint, J.build]
			}
		}
		"geolite2-mmdb": {
			name:             "GeoLite2 City MMDB database"
			paths:            ["share/GeoLite2-City.mmdb", "share/GeoLite2-City.json"]
			version:          "1"
			scope:            "shared"
			arch_independent: true
			optional:         true
			refresh:          "rolling"
			key:              ["bin/download-mmdb"]
			used_by: {
				components: ["rust_services", "flags_integration", "e2e", "mcp_integration", "base", "products", "dagster", "warehouse_sources"]
				jobs:       [J.test, J.test_ignored]
			}
		}
	}

	toolchain: {
		node: package_manager: "pnpm"
		python: {
			package_manager: "uv"
			install:         "bash showcase/scripts/setup.sh backend"
			outputs:         [".venv/pyvenv.cfg", ".venv/.replay-provisioned.json"]
			venv_seed: {
				enabled: true
				key_files: [
					"showcase/scripts/setup.sh",
					"showcase/scripts/backend_runtime.py",
				]
			}
		}
	}

	ci: {
		gate:                true
		plan_artifact:       true
		publish_environment: "enact-publisher"
		detect:              {cpus: 6, memory_mb: 6144, prefer: "mac1"}
		soft_placement:   {fallback_seconds: 15, ranked_fallback: true, weight_by_planned_host: true}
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
			pr: {
				secrets: {
					bucket:            "R2_PR_BUCKET"
					access_key_id:     "R2_PR_ACCESS_KEY_ID"
					secret_access_key: "R2_PR_SECRET_ACCESS_KEY"
				}
				ttl_days: 14
			}
		}
		binaries: {
			dest:   "job_local"
			inputs: []
			fetch: """
				set -euo pipefail
				case "$(uname -m)" in
				  aarch64|arm64) P=linux-aarch64; S_enact="ac5693a5bbcb16b3ca6796c88fc05ba51cf0d44e7b643c505530d5cc80473cb8"; S_enve="9dbb6bac081c80b786738bc586142969dfbca34e7d073487386f75ff862dcf1e"; S_loader="9f1fe1ab2285068a3ab8ff190d5c765ebb1fb561d966854329e94006faf70c12" ;;
				  *) P=linux-x86_64; S_enact="6b7907ca07b0573385e89a979abf266ffa6153e1adea48595c3ef0b906461675"; S_enve="485f6451b6ebdeed4fc5fb977aba43df036553cb8581bdac00072f9493a2bfb4"; S_loader="7092905f3ce00245ca8ed8e0a12de307167293b78a8fe7580075f4687f67d927" ;;
				esac
				tag="enact-bin-3a0ee04d54aaf23b-cb-e21ae1a1dc65"
				base="https://github.com/tonky/posthog/releases/download/$tag"
				dest="${ENACT_BINARIES_DIR:?}/$P"
				mkdir -p "$dest"
				bins=(enact enve enact-ebpf-loader)
				verify_bins() { local s="${2:-}"; printf '%s  %s\\n%s  %s\\n%s  %s\\n' "$S_enact" "$1/enact$s" "$S_enve" "$1/enve$s" "$S_loader" "$1/enact-ebpf-loader$s" | sha256sum -c --quiet -; }
				dl() { for b in "${bins[@]}"; do curl -fsSL --retry 4 --retry-all-errors --retry-delay 2 --connect-timeout 20 --max-time 120 "$base/$b-$P" -o "$1/$b$2"; done; }
				if [ -n "${ENACT_HOST_CACHE:-}" ] && [ -d "$ENACT_HOST_CACHE" ]; then
				  cdir="$ENACT_HOST_CACHE/shared/enact-bin/$tag/$P"
				  mkdir -p "$cdir"
				  ( flock -x 9
				    trap 'rm -f "$cdir"/*.tmp.$$' EXIT
				    if [ ! -f "$cdir/.complete" ] || ! verify_bins "$cdir"; then
				      rm -f "$cdir/.complete"
				      dl "$cdir" ".tmp.$$"
				      verify_bins "$cdir" ".tmp.$$"
				      for b in "${bins[@]}"; do chmod +x "$cdir/$b.tmp.$$" && mv -f "$cdir/$b.tmp.$$" "$cdir/$b"; done
				      touch "$cdir/.complete"
				    fi
				    cp -p "$cdir/enact" "$cdir/enve" "$cdir/enact-ebpf-loader" "$dest/"
				  ) 9>"$cdir/.lock"
				else
				  dl "$dest" "" && chmod +x "$dest/enact" "$dest/enve" "$dest/enact-ebpf-loader"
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
				throughput:      1.6
				timeout_minutes: 120
				pool: {
					cpus:      16
					memory_mb: 36864
					quantization: {
						label_prefix:       "tonky-ci"
						cpu_step:           1
						memory_step_mb:     1024
						runtime_reserve_mb: 1024
						min: {cpus: 1, memory_mb: 2048}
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
						runtime_reserve_mb: 1024
						min: {cpus: 1, memory_mb: 2048}
						max: {cpus: 6, memory_mb: 13312}
						control: {cpus: 2, memory_mb: 6144}
					}
				}
			}
			l7: {
				// A second X64 host (16t, ~13 GiB free), up to 8c/8G allocations when idle.
				// A gate lane holding l7 drains its dispatcher to zero.
				labels: ["self-hosted", "Linux", "X64", "tonky-ci"], host_id: "l7", tier: "dedicated", available: 1, cost_per_min: 0.006, throughput: 1.35, timeout_minutes: 120
				pool: {
					cpus: 16, memory_mb: 13312
					quantization: {
						label_prefix:       "tonky-ci"
						cpu_step:           1
						memory_step_mb:     1024
						runtime_reserve_mb: 1024
						min: {cpus: 1, memory_mb: 2048}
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
