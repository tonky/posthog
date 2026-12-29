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

// Slim Playwright E2E runtime execution environment for `e2e:test` shards.
// Consumes prebuilt outputs from `e2e_build:build`, `frontend:build`, `plugin_transpiler:build`, and `test_db:template`.
// Uses JVM Apache Kafka KRaft (not Nisshi) and etcd for PersonHog leader transactional writes.
// Drops Rust, Go, WebKit (E2E specs run Chromium-only), libclang, lld, DynamoDB, azurite,
// VictoriaMetrics, pgbouncer, protobuf, and proto/shell/Rust/Go linters.
profiles: dev: schema.#Profile & {
	name: "posthog-ci-e2e"
	tools: [
		tools.Python,
		tools.Uv,
		pkgs.postgresql_15,
		tools.ClickHouse,
		pkgs.redis,
		tools.Node,
		tools.Pnpm,
		// Chromium-only Playwright browsers (uses pre-cached posthog-cache.tonky.dev NAR).
		pkgs.#PlaywrightBrowsers & {version: "1.60.0", features: ["chromium-headless-shell", "chromium"]},
		// Core git only (drops ~250 MB of perl, gettext, and duplicate python3 pulled by full pkgs.git).
		{pname: "gitMinimal"},
		tools.TzdirShim,
		// libstdc++ for binary wheels (grpcio, numpy, pyarrow) and prebuilt native/Rust binaries.
		{pname: "gcc-unwrapped", attr: "gcc-unwrapped.lib"},
		{pname: "rdkafka", libraries: true},
		// libomp for xgboost's macOS wheel.
		{pname: "openmp", attr: "llvmPackages.openmp", libraries: true, platforms: ["aarch64-darwin"]},
		{pname: "jq"},
		// test_databases.sh runs `sqlx migrate run --source rust/persons_migrations`.
		{pname: "sqlx-cli"},
		// flock in test_databases.sh and exclusive.sh.
		{pname: "util-linux"},
		// bin/download-mmdb uses curl + brotli.
		{pname: "curl"},
		{pname: "brotli"},
		{pname: "ripgrep"},
		{pname: "bash"},
		{pname: "coreutils"},
		{pname: "diffutils"},
		{pname: "gnused"},
		{pname: "etcd"},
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
		TEMPORAL_HOST:                              "127.0.0.1"
		TEMPORAL_PORT:                              "${ENVE_SERVICE_TEMPORAL_PORT}"
		TEMPORAL_ADDRESS:                           "127.0.0.1:${ENVE_SERVICE_TEMPORAL_PORT}"
		OBJECT_STORAGE_ENABLED:                     "True"
		// Presigned-URL tests match `^http://localhost:\d+/`; ClickHouse S3 staging uses 127.0.0.1.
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
		// Avoid cluster-only *.svc.cluster.local defaults (10-20 s EAI_AGAIN on OrbStack).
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
			command:  "postgres -D \"$DATA_DIR\" -k \"$SOCKET_DIR\" -p $PORT -c max_connections=150 -c shared_buffers=64MB -c work_mem=4MB -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c autovacuum=off -c wal_level=minimal -c max_wal_senders=0 -c idle_in_transaction_session_timeout=300000 -c max_prepared_transactions=10"
			// initdb takes over the 30 s default hook budget on a loaded shared runner host.
			lifecycle: {
				timeout: "2m"
				init: [
					"initdb -D \"$DATA_DIR\" -U postgres --auth-local=trust --auth-host=trust --locale=C.UTF-8 --encoding=UTF8",
				]
			}
		}
		redis: {
			// DB allocation: 0 Rust, 1 Rust flags, 2 Rust ignored, 3 /flags integration, 16+n Python shard, 32+n AI-gateway.
			command: "rm -f \"$DATA_DIR/dump.rdb\" && exec redis-server --port $PORT --dir \"$DATA_DIR\" --daemonize no --databases 48 --save '' --appendonly no"
		}
		clickhouse: {
			directory: "../../.."
			// Its S3 client signs with environment credentials: the job's cache keys would
			// sign requests the fixture store (anonymous Admin) rejects (test_backups 403).
			environment: {AWS_ACCESS_KEY_ID: "", AWS_SECRET_ACCESS_KEY: ""}
			timeout: "90s"
			ports: {native: 9000, interserver: 9009, keeper: 9181, raft: 9234}
			files: "config.template.xml": source: "infra/clickhouse/config.xml"
			command: "infra/clickhouse/start.sh"
			lifecycle: {
				preStart: {run: "showcase/scripts/exclusive.sh clickhouse-host-udfs infra/clickhouse/build_host_udfs.sh", timeout: "10m"}
				postStart: "clickhouse-client --port $PORT_NATIVE -q 'SELECT 1; SYSTEM FLUSH LOGS;'"
			}
		}
		// JVM Apache Kafka KRaft (single-node, 256 MB heap): personhog-leader requires Kafka
		// transactional producers (`InitProducerId`), which Nisshi 0.9.0 rejects
		// (`TransactionalIdAuthorizationFailed`). See LEARNINGS.md.
		kafka: {
			environment: {
				KAFKA_HEAP_OPTS:            "-Xms128m -Xmx256m"
				KAFKA_JVM_PERFORMANCE_OPTS: "-server -XX:+UseSerialGC"
			}
			command: "sh -c 'cd \"$DATA_DIR\" && trap \"kill -TERM \\$p 2>/dev/null || true; for i in 1 2 3 4 5 6 7 8; do kill -0 \\$p 2>/dev/null || exit 0; sleep 0.5; done; kill -KILL \\$p 2>/dev/null || true; wait \\$p 2>/dev/null || true; exit 0\" TERM INT; kafka-server-start.sh server.properties --override group.initial.rebalance.delay.ms=3000 --override group.min.session.timeout.ms=3000 & p=$!; wait $p'"
		}
		// Under heavy E2E startup load (15 PostHog services + Chromium on 4 vCPUs), the
		// default 5s/3-retry `temporal operator cluster health` CLI probe can time out and
		// trip `enve up --no-restart`; give liveness checks headroom.
		temporal: {
			healthCheck: {
				interval: "15s"
				timeout:  "15s"
				retries:  5
			}
		}
		etcd: {
			port: 2379
			ports: peer: 2380
			command: "etcd --name default --data-dir \"$DATA_DIR\" --listen-client-urls http://127.0.0.1:$PORT --advertise-client-urls http://127.0.0.1:$PORT --listen-peer-urls http://127.0.0.1:$PORT_PEER --initial-advertise-peer-urls http://127.0.0.1:$PORT_PEER --initial-cluster default=http://127.0.0.1:$PORT_PEER"
			readinessProbe: command: "etcdctl --endpoints=http://127.0.0.1:$PORT endpoint health"
		}
		seaweedfs: _seaweedfs_base & {
			directory: "../../.."
			port:      19000
			ports: {master: 19001, volume: 19002, filer: 8888, s3_grpc: 29000, master_grpc: 29001, volume_grpc: 29002, filer_grpc: 18888}
			lifecycle: postStart: {run: "bash showcase/scripts/seaweedfs_setup.sh", timeout: "90s"}
		}
	}
}
