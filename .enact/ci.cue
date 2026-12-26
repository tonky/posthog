package replay

import (
	"list"
	"enact.dev/schema"
)

_pgMigrationKeyGlobs: [
	"rust/persons_migrations/**",
	"posthog/**/migrations/*.py",
	"!posthog/clickhouse/migrations/**",
	"!posthog/async_migrations/migrations/**",
	"ee/**/migrations/*.py",
	"!ee/clickhouse/migrations/**",
	"products/**/migrations/*.py",
	"!products/*/clickhouse/**",
]

let J = pipeline.#jobs

_preflightStage: {
	name:      "preflight"
	select:    [J.typecheck]
	fail_fast: true
	services:  "disabled"
}

_testStage: {
	name:      "tests"
	matrix:    true
	select:    [J.test]
	fail_fast: false
	services:  "on_demand"
}

_pyFullComponentPaths: [
	"showcase/scripts/run_sharded_pytest.sh",
	"showcase/scripts/compiled_modules.py",
	"showcase/scripts/run_sharded_pytest.py",
	"showcase/scripts/product_pytest.py",
]

_pyShardedComponents: [
	"base_api",
	"base_core",
	"base_hogql",
	"base_models",
	"base_temporal",
	"dagster",
	"ee",
	"py_ai_observability",
	"py_analytics_core",
	"py_batch_exports",
	"py_batch_exports_temporal",
	"py_cdp",
	"py_collab_workspace",
	"py_conversations",
	"py_customer_analytics",
	"py_data_warehouse",
	"py_engineering_analytics",
	"py_error_tracking",
	"py_experiments",
	"py_exports",
	"py_feature_flags",
	"py_governance_security",
	"py_growth",
	"py_logs",
	"py_marketing_analytics",
	"py_mcp_and_ai",
	"py_observability_alerts",
	"py_platform_products",
	"py_posthog_ai",
	"py_product_analytics",
	"py_replay_vision",
	"py_revenue_endpoints",
	"py_review_hog",
	"py_session_replay",
	"py_signals",
	"py_slack_app",
	"py_surveys",
	"py_tasks",
	"py_visual_review",
	"py_warehouse_data",
	"py_warehouse_sources",
	"py_warehouse_sources_catalog",
	"py_web_analytics",
	"py_wizard",
	"py_workflows",
	"warehouse_sources",
]

_pyCollectionIdentity: {
	command: "python3 showcase/scripts/collection_identity.py"
	inputs: [
		"posthog/conftest.py",
		"posthog/cloud_utils.py",
		"showcase/scripts/collection_identity.py",
		"showcase/pytest_plugins/pytest_attested_exclusions.py",
	]
}

pipeline: schema.#Pipeline & {
	name: "posthog-onboard"

	analysis: {
		record: "auto"
	}

	env: {
		ENACT_PR_PASS_REUSE:                "on"
	}

	toolchain: {
		node: {
			package_manager: "pnpm"
		}
		python: {
			package_manager: "uv"
			install:         "bash showcase/scripts/setup_python.sh backend"
			outputs:         [".venv/pyvenv.cfg", ".venv/.replay-provisioned.json"]
			venv_seed: {
				enabled: false
				key_files: [
					"showcase/scripts/setup_python.sh",
					"showcase/scripts/backend_runtime.py",
				]
			}
		}
	}

	ci: {
		gate:                true
		dev_mode:            true
		plan_artifact:       true
		git_seed:            true
		base_branch:         "onboard"
		publish_environment: "enact-publisher"
		detect:              {cpus: 4, memory_mb: 6144, prefer: "ax102"}
		soft_placement:      {fallback_seconds: 15, ranked_fallback: true, weight_by_planned_host: true}
		history:             {workflow: ".github/workflows/ci.yml"}
		scheduler: {max_matrix_size: 128, max_queue_wait_s: 120}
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
			repo:          "tonky/posthog"
			branch:        "onboard"
			indexed_packs: true
			pnpm_max_concurrency: 16
			pr: {
				secrets: {
					bucket:            "R2_PR_BUCKET"
					access_key_id:     "R2_PR_ACCESS_KEY_ID"
					secret_access_key: "R2_PR_SECRET_ACCESS_KEY"
				}
				ttl_days: 14
			}
		}
		budget: {enforce: false, untraced_tests: 10, wall_minutes: 10}
		// Start waiting hosted jobs longest first, as many at once as we get hosted machines.
		// Jobs for ax102 are never held back: its dispatcher picks the longest itself.
		matrix_window: 20
		// Every self-hosted job gets a label of its own, so that GitHub hands it to the machine
		// the dispatcher started for it. Without it any job of the same size can take that machine.
		row_fleet_label: "tonky-ci-row"
		// Two suites on one hosted machine while jobs wait for machines. Alone: suites whose
		// databases, ports or groups have fixed names, that need most of a machine, or whose
		// tests act on or read the whole server: `base_core` and `ee` stop ClickHouse merges or
		// empty its query log, and the xmin sync in `py_warehouse_sources_catalog` skips rows
		// while any other database has a transaction open.
		side_by_side: {
			slowdown: 1.25
			alone: [
				"dagster", "e2e*", "nodejs*", "mcp", "base_core", "base_temporal*", "ee",
				"py_batch_exports*", "py_warehouse_sources_catalog",
			]
		}
		workers: {
			github: {
				preset:             "github-public"
				labels:             ["ubuntu-26.04"]
				quota_group:        "github-public"
				tier:               "on_demand"
				available:          20
				cost_per_min:       0
				// With 32 s of startup, the 93 s a job takes besides its suites (median of 104).
				setup_overhead_sec: 61
				throughput:         1.0
				timeout_minutes:    60
			}
			mac1: {
				labels:             ["self-hosted", "Linux", "ARM64", "tonky-ci"]
				host_id:            "mac1"
				tier:               "dedicated"
				available:          0
				cost_per_min:       0.010
				setup_overhead_sec: 74
				throughput:         1.0
				timeout_minutes:    60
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
			standard: {
				labels:          ["self-hosted", "Linux", "X64", "tonky-ci"]
				host_id:         "ibp8"
				tier:            "dedicated"
				available:       0
				cost_per_min:    0.010
				timeout_minutes: 60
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
				labels:          ["self-hosted", "Linux", "X64", "tonky-ci"]
				host_id:         "l7"
				tier:            "dedicated"
				available:       0
				cost_per_min:    0.006
				throughput:      1.35
				timeout_minutes: 60
				pool: {
					cpus:      16
					memory_mb: 12288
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
			ax102: {
				labels:             ["self-hosted", "Linux", "X64", "tonky-ci"]
				host_id:            "ax102"
				tier:               "dedicated"
				available:          1
				cost_per_min:       0.008
				// 70 s with the 2 s warm start, the median of its test jobs.
				setup_overhead_sec: 68
				// Measured 1.28 over 1,611 test files; 1.35 to 1.45 plan a large PR best.
				throughput:         1.4
				timeout_minutes:    60
				pool: {
					cpus:      28
					memory_mb: 114688
					quantization: {
						label_prefix:       "tonky-ci"
						cpu_step:           1
						memory_step_mb:     1024
						runtime_reserve_mb: 1024
						min: {cpus: 1, memory_mb: 2048}
						max: {cpus: 16, memory_mb: 32768}
						control: {cpus: 2, memory_mb: 6144}
					}
				}
			}
		}
	}

	caches: {
		"geolite2-mmdb": {
			name:             "GeoLite2 City MMDB database"
			paths:            ["share/GeoLite2-City.mmdb", "share/GeoLite2-City.json"]
			// Bump version for every intentional DB refresh; restore prefix matches same version.
			version:          "3"
			scope:            "shared"
			arch_independent: true
			optional:         true
			key:              ["bin/download-mmdb"]
			pin_sha256: "share/GeoLite2-City.mmdb": "818a6606dbe8aadecf5fbd460e5989bd626e33ae06de1e387fe5ccc76b04dcaa"
			// Private GHA L1 only (NOT public R2, per MaxMind EULA); seeded manually on `onboard`.
			seed: {
				worker:  "github"
				command: "bash bin/download-mmdb && sha256sum share/GeoLite2-City.mmdb"
			}
			used_by: {
				components: [
					"base_api",
					"base_core",
					"base_hogql",
					"base_models",
					"base_temporal",
					"dagster",
					"e2e",
					"ee",
					"py_ai_observability",
					"py_analytics_core",
					"py_batch_exports",
					"py_batch_exports_temporal",
					"py_cdp",
					"py_collab_workspace",
					"py_conversations",
					"py_customer_analytics",
					"py_data_warehouse",
					"py_engineering_analytics",
					"py_error_tracking",
					"py_experiments",
					"py_exports",
					"py_feature_flags",
					"py_governance_security",
					"py_growth",
					"py_logs",
					"py_marketing_analytics",
					"py_mcp_and_ai",
					"py_observability_alerts",
					"py_platform_products",
					"py_posthog_ai",
					"py_product_analytics",
					"py_replay_vision",
					"py_revenue_endpoints",
					"py_review_hog",
					"py_session_replay",
					"py_signals",
					"py_slack_app",
					"py_surveys",
					"py_tasks",
					"py_visual_review",
					"py_warehouse_data",
					"py_warehouse_sources",
					"py_warehouse_sources_catalog",
					"py_web_analytics",
					"py_wizard",
					"py_workflows",
					"rust_common",
					"warehouse_sources",
				]
				jobs: [J.test]
			}
		}
		"e2e-pnpm-store": {
			name:                "E2E scoped pnpm store"
			paths:               [".enact/state/e2e-pnpm-store"]
			version:             "1"
			scope:               "shared"
			host:                true
			cache_pack:          true
			cache_pack_symlinks: "relative-within-root"
			key: [
				".enact/env/e2e/enve.lock",
				".enact/env/nodejs-rust/enve.lock",
				"package.json",
				"pnpm-workspace.yaml",
				"pnpm-lock.yaml",
				"nodejs/package.json",
				"playwright/package.json",
				".enact/e2e-frontend-shims/package.json",
				".enact/e2e-frontend-shims/pnpm-workspace.yaml",
				".enact/e2e-frontend-shims/pnpm-lock.yaml",
				".enact/e2e-frontend-shims/patches/dayjs@1.11.11.patch",
				"showcase/scripts/setup_e2e_runner.sh",
			]
			seed: {
				worker:           "github"
				environment_file: ".enact/env/nodejs-rust/enve.cue"
				command:          "bash showcase/scripts/setup_e2e_runner.sh --seed-store"
			}
			used_by: {
				components: ["e2e"]
				jobs:       [J.test]
			}
		}
		"live-pg-migrations": {
			name: "Live Postgres migration snapshots"
			save: {
				when:    "validated_failure"
				command: "python3 .enact/e2e/live_migrate_cache.py verify --only pg \"$HOME/.cache/enact/snapshots\""
			}
			paths:      ["~/.cache/enact/snapshots/live-v1"]
			version:    "1"
			scope:      "shared"
			cache_pack: true
			key: list.Concat([[
				".enact/env/py/enve.lock",
				"uv.lock",
				"products/db_routing.yaml",
				"posthog/product_db_config.py",
				"posthog/product_db_router.py",
				".enact/e2e/live_migrate_cache.py",
				"showcase/scripts/test_databases.sh",
				"showcase/scripts/template_inputs.py",
				"showcase/scripts/build_test_db_template.sh",
				"posthog/management/commands/setup_test_environment.py",
			], _pgMigrationKeyGlobs])
			seed: {
				worker:           "github"
				environment_file: ".enact/env/py/enve.cue"
				install:          ["python"]
				services:         ["postgres", "clickhouse", "redis"]
				command:          "python3 .enact/e2e/live_posthog.py seed-snapshots --only pg"
			}
			used_by: {
				components: ["e2e"]
				jobs:       [J.test]
			}
		}
		"live-ch-migrations": {
			name: "Live ClickHouse migration snapshots"
			save: {
				when:    "validated_failure"
				command: "python3 .enact/e2e/live_migrate_cache.py verify --only ch \"$HOME/.cache/enact/snapshots\""
			}
			paths:      ["~/.cache/enact/snapshots/ch-v1"]
			version:    "1"
			scope:      "shared"
			cache_pack: true
			key: [
				".enact/env/py/enve.lock",
				"uv.lock",
				"infra/clickhouse/config.xml",
				".enact/e2e/live_migrate_cache.py",
				"posthog/clickhouse/migrations/*.py",
				"ee/clickhouse/migrations/*.py",
				"products/*/clickhouse/**/*.py",
			]
			seed: {
				worker:           "github"
				environment_file: ".enact/env/py/enve.cue"
				install:          ["python"]
				services:         ["postgres", "clickhouse", "redis"]
				command:          "python3 .enact/e2e/live_posthog.py seed-snapshots --only ch"
			}
			used_by: {
				components: ["e2e"]
				jobs:       [J.test]
			}
		}
	}

	components: {
		for _name in _pyShardedComponents {
			(_name): jobs: test: collection_identity: _pyCollectionIdentity
		}
	}

	services: {
		postgres:         {name: "postgres", enact: kind: schema.#ServiceKind.Postgres}
		redis:            {name: "redis", enact: kind: schema.#ServiceKind.Redis}
		clickhouse:       {name: "clickhouse", enact: kind: schema.#ServiceKind.ClickHouse}
		kafka:            {name: "kafka", enact: kind: schema.#ServiceKind.Kafka}
		seaweedfs:        {name: "seaweedfs", enact: {kind: schema.#ServiceKind.ObjectStorage, buckets: ["posthog", "ducklake-dev", "ai-blobs"]}}
		"seaweedfs-open": {name: "seaweedfs-open", enact: buckets: ["posthog"]}
		"valkey-cluster": name: "valkey-cluster"
		dynamodb:         name: "dynamodb"
		maildev:          name: "maildev"
		temporal:         name: "temporal"
		etcd:             name: "etcd"
		azurite:          name: "azurite"
	}

	workflows: {
		ci: {
			layout:      "staged"
			services:    "on_demand"
			concurrency: {scope: "branch", cancel_in_progress: true}
			triggers: {
				pull_request: branches: ["onboard"]
				warm_branches: ["onboard"]
			}
			stages: [_preflightStage, _testStage]
		}
		local: {layout: "staged", services: "on_demand", stages: [_preflightStage, _testStage]}
	}
}
