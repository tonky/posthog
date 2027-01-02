package enve

import (
	"github.com/tonky/enve/schema/v1:schema"
	"github.com/tonky/enve/pkgs:pkgs"
	"posthog.com/enve/tools"
)

_seaweedfs_base: {
	// Seaweed imports AWS keys as an admin identity; cache credentials must stay outside the fixture.
	environment: {AWS_ACCESS_KEY_ID: "", AWS_SECRET_ACCESS_KEY: ""}
	// `weed server` 4.48 spawns `git describe --dirty` (scanning the whole monorepo and overflowing the eBPF ringbuf) and deadlocks on SIGTERM/SIGINT past enve's 10s stopGrace.
	command: "sh -c 'cd \"$DATA_DIR\" && export GIT_CEILING_DIRECTORIES=\"${PWD%/*}\" && trap \"kill -TERM \\$p 2>/dev/null || true; for i in 1 2 3 4; do kill -0 \\$p 2>/dev/null || exit 0; sleep 0.5; done; kill -KILL \\$p 2>/dev/null || true; wait \\$p 2>/dev/null || true; exit 0\" TERM INT; weed server -ip=127.0.0.1 -master.telemetry=false -master.raftHashicorp -s3 -s3.port=$PORT -s3.port.grpc=$PORT_S3_GRPC -s3.port.iceberg=0 -s3.port.lance=0 -master.port=$PORT_MASTER -master.port.grpc=$PORT_MASTER_GRPC -volume.port=$PORT_VOLUME -volume.port.grpc=$PORT_VOLUME_GRPC -filer.port=$PORT_FILER -filer.port.grpc=$PORT_FILER_GRPC -dir=\"$DATA_DIR\" -volume.max=1000 -master.volumePreallocate=false & p=$!; wait $p'"
}

// Slim Node.js + Rust native-addon/ingestion-e2e + Django setup + NodeJS service-stack environment
// for nodejs_cdp, nodejs_replay, nodejs_servers, and nodejs.
// Extends `.enact/env/nodejs/enve.cue` with Rust compile tools (rust, mold, sccache, libclang, lld,
// protobuf, perl) while dropping Playwright browsers, GTK4/Mesa/GStreamer/FFmpeg, JDK17, Go,
// temporal, azurite, etcd, pgbouncer, and shell/proto linters from root `enve.cue`.
// Keeps VictoriaMetrics (victoria-metrics + vmalert) for nodejs_servers scenarios.
profiles: dev: schema.#Profile & {
	name: "posthog-ci-nodejs-rust"
	tools: [
		tools.Rust,
		{pname: "mold", platforms: ["linux"]},
		tools.Sccache,
		{pname: "libclang", attr: "llvmPackages.libclang.lib", libraries: true, platforms: ["linux"]},
		{pname: "lld", attr: "llvmPackages_23.lld", version: "23.1.3", platforms: ["aarch64-darwin"]},
		{pname: "protobuf"},
		{pname: "perl"},
		tools.Python,
		tools.Uv,
		pkgs.postgresql_15,
		tools.ClickHouse,
		tools.Nisshi,
		pkgs.redis,
		tools.Node,
		tools.Pnpm,
		{pname: "gitMinimal"},
		{pname: "gcc-unwrapped", attr: "gcc-unwrapped.lib"},
		{pname: "gcc", platforms: ["linux"]},
		{pname: "binutils", platforms: ["linux"]},
		{pname: "gnumake"},
		{pname: "pkg-config"},
		{pname: "openssl", attr: "openssl.dev"},
		{pname: "rdkafka", libraries: true},
		tools.RdkafkaHeaders,
		{pname: "openmp", attr: "llvmPackages.openmp", libraries: true, platforms: ["aarch64-darwin"]},
		{pname: "jq"},
		// rust/bin/migrate-entry and test_databases.sh invoke sqlx.
		{pname: "sqlx-cli"},
		{pname: "util-linux"},
		{pname: "curl"},
		{pname: "brotli"},
		{pname: "jdk21_headless"},
		tools.DynamoDbLocal,
		{pname: "ripgrep"},
		{pname: "bash"},
		{pname: "coreutils"},
		{pname: "diffutils"},
		{pname: "gnused"},
	]

	environment: {
		TZ:                                         "UTC"
		PGTZ:                                       "UTC"
		DATABASE_URL:                               "postgres://posthog:posthog@127.0.0.1:${ENVE_SERVICE_POSTGRES_PORT}/posthog"
		PGHOST:                                     "127.0.0.1"
		PGPORT:                                     "${ENVE_SERVICE_POSTGRES_PORT}"
		PGUSER:                                     "posthog"
		PGPASSWORD:                                 "posthog"
		PGDATABASE:                                 "posthog"
		POSTHOG_DB_USER:                            "posthog"
		POSTHOG_DB_PASSWORD:                        "posthog"
		POSTHOG_POSTGRES_HOST:                      "127.0.0.1"
		POSTHOG_POSTGRES_PORT:                      "${ENVE_SERVICE_POSTGRES_PORT}"
		REDIS_URL:                                  "redis://127.0.0.1:${ENVE_SERVICE_REDIS_PORT}"
		REDIS_PORT:                                 "${ENVE_SERVICE_REDIS_PORT}"
		CLICKHOUSE_HOST:                            "127.0.0.1"
		CLICKHOUSE_HTTP_PORT:                       "${ENVE_SERVICE_CLICKHOUSE_PORT}"
		CLICKHOUSE_TCP_PORT:                        "${ENVE_SERVICE_CLICKHOUSE_PORT_NATIVE}"
		CLICKHOUSE_DATABASE:                        "test_posthog"
		CLICKHOUSE_TEST_CLUSTER_HOST:               "127.0.0.1"
		CLICKHOUSE_TEST_CLUSTER_DATABASE:           "posthog_test"
		CLICKHOUSE_LOGS_CLUSTER_HOST:               "127.0.0.1"
		CLICKHOUSE_LOGS_CLUSTER_PORT:               "${ENVE_SERVICE_CLICKHOUSE_PORT_NATIVE}"
		KAFKA_HOSTS:                                "127.0.0.1:${ENVE_SERVICE_KAFKA_PORT}"
		KAFKA_URL:                                  "127.0.0.1:${ENVE_SERVICE_KAFKA_PORT}"
		OBJECT_STORAGE_ENABLED:                     "True"
		OBJECT_STORAGE_ENDPOINT:                    "http://localhost:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		OBJECT_STORAGE_ACCESS_KEY_ID:               "object_storage_root_user"
		OBJECT_STORAGE_SECRET_ACCESS_KEY:           "object_storage_root_password"
		NOTEBOOKS_FRAME_STORE_S3_ENDPOINT:          "http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		BATCH_EXPORT_OBJECT_STORAGE_ENDPOINT:       "http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		IDENTITY_MATCHING_S3_ENDPOINT:              "http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		DICTIONARY_STAGING_S3_ENDPOINT:             "http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		DATA_DELETION_STAGING_S3_ENDPOINT:          "http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		DATAWAREHOUSE_BUCKET_DOMAIN:                "127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		CLICKHOUSE_POSTGRES_HOST:                   "127.0.0.1"
		CLICKHOUSE_OBJECT_STORAGE_HOST:             "127.0.0.1"
		AWS_ENDPOINT_URL:                           "http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		SECRET_KEY:                                 "6b01eee4f945ca25045b5aab440b953461faf08693a9abbf1166dc7c6b9772da"
		DJANGO_SECRET_KEY:                          "6b01eee4f945ca25045b5aab440b953461faf08693a9abbf1166dc7c6b9772da"
		DEBUG:                                      "0"
		CDP_API_URL:                                "http://127.0.0.1:1"
		EMBEDDING_API_URL:                          "http://127.0.0.1:1"
		TEST:                                       "1"
		SKIP_SERVICE_VERSION_REQUIREMENTS:          "1"
		npm_config_manage_package_manager_versions: "false"
		NPM_CONFIG_MANAGE_PACKAGE_MANAGER_VERSIONS: "false"
		TURBO_ENV_MODE:                             "loose"
		COREPACK_ENABLE_DOWNLOAD_PROMPT:            "0"
		BUILD_LIBRDKAFKA:                           "0"
		NO_PROXY:                                   "127.0.0.1,localhost,::1"
	}

	services: {
		postgres: {
			database: "posthog"
			user:     "posthog"
			port:     5432
			command:  "postgres -D \"$DATA_DIR\" -k \"$SOCKET_DIR\" -p $PORT -c max_connections=1000 -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c autovacuum=off -c idle_in_transaction_session_timeout=300000 -c max_prepared_transactions=10"
			lifecycle: {
				timeout: "2m"
				init: [
					"initdb -D \"$DATA_DIR\" -U postgres --auth-local=trust --auth-host=trust --locale=C.UTF-8 --encoding=UTF8",
				]
			}
		}
		redis: {
			command: "rm -f \"$DATA_DIR/dump.rdb\" && exec redis-server --port $PORT --dir \"$DATA_DIR\" --daemonize no --databases 48 --save '' --appendonly no"
		}
		"valkey-cluster": {
			port: 6390
			ports: bus: 16390
			command: "rm -f \"$DATA_DIR/nodes.conf\" && exec redis-server --port $PORT --cluster-port $PORT_BUS --dir \"$DATA_DIR\" --daemonize no --save '' --appendonly no --cluster-enabled yes --cluster-config-file nodes.conf --cluster-node-timeout 5000"
			readinessProbe: command: "redis-cli -p $PORT ping"
			lifecycle: postStart:    "redis-cli -p $PORT cluster addslots $(seq 0 16383) >/dev/null && until redis-cli -p $PORT cluster info | rg -q '^cluster_state:ok'; do sleep 0.1; done"
		}
		clickhouse: {
			directory:   "../../.."
			environment: {AWS_ACCESS_KEY_ID: "", AWS_SECRET_ACCESS_KEY: ""}
			timeout: "90s"
			ports: {native: 9000, interserver: 9009, keeper: 9181, raft: 9234}
			files: "config.template.xml": source: "infra/clickhouse/config.xml"
			command: "infra/clickhouse/start.sh"
			lifecycle: {
				preStart: {run: "showcase/scripts/exclusive.sh clickhouse-host-udfs infra/clickhouse/build_host_udfs.sh", timeout: "10m"}
				postStart: """
					clickhouse-client --port $PORT_NATIVE -q 'SELECT 1; SYSTEM FLUSH LOGS;' && exec python3 -c 'import os, subprocess, sys, time
					port = os.environ["PORT_NATIVE"]
					deadline = time.monotonic() + 15.0
					attempt = 0
					last_err = ""
					query = "SELECT count() FROM system.zookeeper WHERE path = " + chr(39) + "/" + chr(39)
					while True:
						rem = deadline - time.monotonic()
						if rem < 0.05:
							break
						attempt += 1
						grace = min(0.5, max(0.05, rem * 0.25))
						cap = min(3.0, max(0.05, rem - grace))
						r = subprocess.run(
							["timeout", "--signal=TERM", f"--kill-after={grace:.3f}s", f"{cap:.3f}s", "clickhouse-client", "--port", port, "-q", query],
							stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
						)
						if r.returncode == 0:
							if attempt > 1:
								print(f"clickhouse keeper ready after {attempt} attempts", file=sys.stderr)
							sys.exit(0)
						msg = (r.stderr or "").strip()
						if msg:
							last_err = " | ".join(line.strip() for line in msg.splitlines()[-3:] if line.strip())[:500]
						rem = deadline - time.monotonic()
						if rem <= 0:
							break
						time.sleep(min(0.25, rem))
					detail = last_err or "no answer from Keeper in 15 s"
					print(f"clickhouse keeper not ready after {attempt} attempts: {detail}", file=sys.stderr)
					sys.exit(1)
					'
					"""
			}
		}
		// Native Rust Kafka-compatible broker (Nisshi v0.9.0) — ~20 MB RAM, <1s ready (replaces JVM Apache Kafka).
		kafka: {
			package: "nisshi"
			timeout: "15s"
			command: "cd \"$DATA_DIR\" && exec nisshi --listener-url tcp://127.0.0.1:$PORT --advertised-listener-url tcp://127.0.0.1:$PORT --storage-engine memory://nisshi/"
			lifecycle: preStart: "true"
			healthCheck: {
				port:    9092
				command: "nisshi topic list --broker tcp://127.0.0.1:$PORT"
				timeout: "5s"
			}
			readinessProbe: {
				port:    9092
				command: "nisshi topic list --broker tcp://127.0.0.1:$PORT"
				timeout: "10s"
			}
		}
		seaweedfs: _seaweedfs_base & {
			directory: "../../.."
			port:      19000
			ports: {master: 19001, volume: 19002, filer: 8888, s3_grpc: 29000, master_grpc: 29001, volume_grpc: 29002, filer_grpc: 18888}
			lifecycle: postStart: {run: "bash showcase/scripts/seaweedfs_setup.sh", timeout: "90s"}
		}
		"seaweedfs-open": schema.#SeaweedfsService & _seaweedfs_base & {
			port: 8333
			ports: {master: 9333, volume: 18080, filer: 18889, s3_grpc: 28333, master_grpc: 19333, volume_grpc: 28080, filer_grpc: 28889}
		}
		dynamodb: {
			port:    18010
			command: "dynamodb-local -inMemory -sharedDb -disableTelemetry -port $PORT"
			readinessProbe: command: "curl -s -o /dev/null http://127.0.0.1:$PORT/"
			timeout: "60s"
		}
		maildev: {
			directory: "../../.."
			port:      1080
			ports: smtp: 1025
			command: "node infra/maildev/node_modules/maildev/bin/maildev --ip 127.0.0.1 --web $PORT --smtp $PORT_SMTP --mail-directory \"$DATA_DIR\" --silent"
			readinessProbe: path: "/healthz"
			lifecycle: preStart: {run: "showcase/scripts/exclusive.sh maildev-node-modules bash infra/maildev/install.sh", timeout: "5m"}
		}
	}
}
