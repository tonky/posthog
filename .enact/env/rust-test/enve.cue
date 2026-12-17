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
	command: "sh -c 'cd \"$DATA_DIR\" && export GIT_CEILING_DIRECTORIES=\"${PWD%/*}\" && trap \"kill -TERM \\$p 2>/dev/null || true; for i in 1 2 3 4; do kill -0 \\$p 2>/dev/null || exit 0; sleep 0.5; done; kill -KILL \\$p 2>/dev/null || true; wait \\$p 2>/dev/null || true; exit 0\" TERM INT; weed server -ip=127.0.0.1 -master.raftHashicorp -s3 -s3.port=$PORT -s3.port.grpc=$PORT_S3_GRPC -s3.port.iceberg=0 -s3.port.lance=0 -master.port=$PORT_MASTER -master.port.grpc=$PORT_MASTER_GRPC -volume.port=$PORT_VOLUME -volume.port.grpc=$PORT_VOLUME_GRPC -filer.port=$PORT_FILER -filer.port.grpc=$PORT_FILER_GRPC -dir=\"$DATA_DIR\" -volume.max=1000 -master.volumePreallocate=false & p=$!; wait $p'"
}

// Slim Rust integration-test environment for rust_services:{test,test_ignored} and personhog_gate.
// Keeps the exact same Rust/OpenSSL/mold/sccache/libclang compiler closure as `.enact/env/rust/enve.cue`
// plus ONLY the services and tools needed by Rust integration tests (postgres, redis, valkey-cluster,
// clickhouse, kafka, seaweedfs, seaweedfs-open, etcd, pgbouncer, sqlx-cli, cargo-nextest, python/uv).
// Drops Node/pnpm, Playwright browsers, Chromium/WebKit, GTK4/Mesa/GStreamer/FFmpeg, Go, Temporal,
// Azurite, VictoriaMetrics, JDK21/DynamoDB, Maildev, and shell/proto/Go/Python linters from root `enve.cue`.
profiles: dev: schema.#Profile & {
	name: "posthog-ci-rust-test"
	tools: [
		tools.Rust,
		{pname: "cargo-nextest"},
		// Core git only (drops perl/gettext/python3 extras pulled by full pkgs.git).
		{pname: "git-minimal", attr: "gitMinimal"},
		{pname: "gcc-unwrapped", attr: "gcc-unwrapped.lib"},
		{pname: "gcc", platforms: ["linux"]},
		{pname: "binutils", platforms: ["linux"]},
		// Fast parallel ELF linker on Linux (`-fuse-ld=mold`).
		{pname: "mold", platforms: ["linux"]},
		{pname: "gnumake"},
		{pname: "perl"},
		{pname: "pkg-config"},
		{pname: "openssl", attr: "openssl.dev"},
		// bindgen's libclang (librocksdb-sys), loaded by name: upstream's Ubuntu runners ship it.
		{pname: "libclang", attr: "llvmPackages.libclang.lib", libraries: true, platforms: ["linux"]},
		// Apple Silicon linker (`-fuse-ld=lld`).
		{pname: "lld", attr: "llvmPackages_23.lld", version: "23.1.3", platforms: ["aarch64-darwin"]},
		// tonic/prost build scripts in rust/ invoke protoc.
		{pname: "protobuf"},
		// Python/uv for rust_footprint.py and test_ignored's usage-ingestion ClickHouse/Kafka setup.
		tools.Python,
		tools.Uv,
		pkgs.postgresql_15,
		tools.ClickHouse,
		pkgs.redis,
		{pname: "etcd"},
		// rust/feature-flags/tests/stall_recovery.rs spawns local pgbouncer.
		{pname: "pgbouncer"},
		{pname: "sqlx-cli"},
		{pname: "openmp", attr: "llvmPackages.openmp", libraries: true, platforms: ["aarch64-darwin"]},
		{pname: "jq"},
		{pname: "util-linux"},
		{pname: "curl"},
		{pname: "brotli"},
		{pname: "ripgrep"},
		{pname: "bash"},
		{pname: "coreutils"},
		{pname: "diffutils"},
		{pname: "findutils"},
		{pname: "gawk"},
		{pname: "gnugrep"},
		{pname: "gnused"},
	]

	environment: {
		TZ:                                   "UTC"
		PGTZ:                                 "UTC"
		DATABASE_URL:                         "postgres://posthog:posthog@127.0.0.1:${ENVE_SERVICE_POSTGRES_PORT}/posthog"
		PGHOST:                               "127.0.0.1"
		PGPORT:                               "${ENVE_SERVICE_POSTGRES_PORT}"
		PGUSER:                               "posthog"
		PGPASSWORD:                           "posthog"
		PGDATABASE:                           "posthog"
		POSTHOG_DB_USER:                      "posthog"
		POSTHOG_DB_PASSWORD:                  "posthog"
		POSTHOG_POSTGRES_HOST:                "127.0.0.1"
		POSTHOG_POSTGRES_PORT:                "${ENVE_SERVICE_POSTGRES_PORT}"
		REDIS_URL:                            "redis://127.0.0.1:${ENVE_SERVICE_REDIS_PORT}"
		REDIS_PORT:                           "${ENVE_SERVICE_REDIS_PORT}"
		CLICKHOUSE_HOST:                      "127.0.0.1"
		CLICKHOUSE_HTTP_PORT:                 "${ENVE_SERVICE_CLICKHOUSE_PORT}"
		CLICKHOUSE_TCP_PORT:                  "${ENVE_SERVICE_CLICKHOUSE_PORT_NATIVE}"
		CLICKHOUSE_DATABASE:                  "test_posthog"
		CLICKHOUSE_TEST_CLUSTER_HOST:         "127.0.0.1"
		CLICKHOUSE_TEST_CLUSTER_DATABASE:     "posthog_test"
		CLICKHOUSE_LOGS_CLUSTER_HOST:         "127.0.0.1"
		CLICKHOUSE_LOGS_CLUSTER_PORT:         "${ENVE_SERVICE_CLICKHOUSE_PORT_NATIVE}"
		KAFKA_HOSTS:                          "127.0.0.1:${ENVE_SERVICE_KAFKA_PORT}"
		KAFKA_URL:                            "127.0.0.1:${ENVE_SERVICE_KAFKA_PORT}"
		OBJECT_STORAGE_ENABLED:               "True"
		OBJECT_STORAGE_ENDPOINT:              "http://localhost:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		OBJECT_STORAGE_ACCESS_KEY_ID:         "object_storage_root_user"
		OBJECT_STORAGE_SECRET_ACCESS_KEY:     "object_storage_root_password"
		NOTEBOOKS_FRAME_STORE_S3_ENDPOINT:    "http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		BATCH_EXPORT_OBJECT_STORAGE_ENDPOINT: "http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		IDENTITY_MATCHING_S3_ENDPOINT:        "http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		DICTIONARY_STAGING_S3_ENDPOINT:       "http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		DATA_DELETION_STAGING_S3_ENDPOINT:    "http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		DATAWAREHOUSE_BUCKET_DOMAIN:          "127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		CLICKHOUSE_POSTGRES_HOST:             "127.0.0.1"
		CLICKHOUSE_OBJECT_STORAGE_HOST:       "127.0.0.1"
		AWS_ENDPOINT_URL:                     "http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT}"
		SECRET_KEY:                           "6b01eee4f945ca25045b5aab440b953461faf08693a9abbf1166dc7c6b9772da"
		DJANGO_SECRET_KEY:                    "6b01eee4f945ca25045b5aab440b953461faf08693a9abbf1166dc7c6b9772da"
		DEBUG:                                "0"
		CDP_API_URL:                          "http://127.0.0.1:1"
		EMBEDDING_API_URL:                    "http://127.0.0.1:1"
		TEST:                                 "1"
		SKIP_SERVICE_VERSION_REQUIREMENTS:    "1"
		NO_PROXY:                             "127.0.0.1,localhost,::1"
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
				postStart: "clickhouse-client --port $PORT_NATIVE -q 'SELECT 1; SYSTEM FLUSH LOGS;'"
			}
		}
		kafka: command: "cd \"$DATA_DIR\" && exec kafka-server-start.sh server.properties --override group.initial.rebalance.delay.ms=3000 --override group.min.session.timeout.ms=3000"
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
		etcd: {
			port: 2379
			ports: peer: 2380
			command: "etcd --name default --data-dir \"$DATA_DIR\" --listen-client-urls http://127.0.0.1:$PORT --advertise-client-urls http://127.0.0.1:$PORT --listen-peer-urls http://127.0.0.1:$PORT_PEER --initial-advertise-peer-urls http://127.0.0.1:$PORT_PEER --initial-cluster default=http://127.0.0.1:$PORT_PEER"
			readinessProbe: command: "etcdctl --endpoints=http://127.0.0.1:$PORT endpoint health"
		}
	}
}
