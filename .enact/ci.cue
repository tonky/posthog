package replay

import (
	"enact.dev/schema"
)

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

pipeline: schema.#Pipeline & {
	name: "posthog-onboard"

	analysis: {
		record: "auto"
	}

	env: ENACT_PR_PASS_REUSE: "on"

	toolchain: {
		node: {
			package_manager: "pnpm"
			cache_pack:      true
		}
		python: {
			package_manager: "uv"
			install:         "bash showcase/scripts/setup.sh backend"
			outputs:         [".venv/pyvenv.cfg", ".venv/.replay-provisioned.json"]
			venv_seed: {
				enabled:    true
				cache_pack: true
				key_files: [
					"showcase/scripts/setup.sh",
					"showcase/scripts/backend_runtime.py",
				]
			}
		}
	}

	ci: {
		gate:                true
		dev_mode:            true
		plan_artifact:       true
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
			repo:       "tonky/posthog"
			branch:     "onboard"
			go_mod_pack:               true
			go_cacheprog:              true
			go_cacheprog_packs:        true
			go_cacheprog_pack_base:    true
			go_cacheprog_pack_default: "onboard"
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
		workers: {
			github: {
				preset:             "github-public"
				labels:             ["ubuntu-26.04"]
				quota_group:        "github-public"
				tier:               "on_demand"
				available:          20
				cost_per_min:       0
				setup_overhead_sec: 80
				throughput:         1.0
				timeout_minutes:    60
			}
			mac1: {
				labels:          ["self-hosted", "Linux", "ARM64", "tonky-ci"]
				host_id:         "mac1"
				tier:            "dedicated"
				available:       1
				cost_per_min:    0.010
				throughput:      1.6
				timeout_minutes: 60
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
				available:       1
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
				available:       1
				cost_per_min:    0.006
				throughput:      1.35
				timeout_minutes: 60
				pool: {
					cpus:      16
					memory_mb: 13312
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
				labels:          ["self-hosted", "Linux", "X64", "tonky-ci"]
				host_id:         "ax102"
				tier:            "dedicated"
				available:       1
				cost_per_min:    0.008
				throughput:      2.0
				timeout_minutes: 60
				pool: {
					cpus:      32
					memory_mb: 122880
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
			version:          "2"
			scope:            "shared"
			arch_independent: true
			optional:         true
			refresh:          "rolling"
			key:              ["bin/download-mmdb"]
			// Private GHA L1 only (NOT public R2, per MaxMind EULA); seeded once on `onboard`.
			seed: {
				worker:  "github"
				command: "bash bin/download-mmdb"
			}
			used_by: {
				components: ["rust_common", "base_hogql", "ee", "dagster", "warehouse_sources", "py_surveys"]
				jobs:       [J.test]
			}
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
