package enve

import (
	"github.com/tonky/enve/schema/v1:schema"
	"github.com/tonky/enve/pkgs:pkgs"
	"posthog.com/enve/tools"
)

// Slim Rust integration-test environment for pg+redis-only domains (e.g., rust_test_flags, rust_test_replay).
// Keeps the exact same Rust/OpenSSL/mold/libclang compiler closure as `.enact/env/rust/enve.cue`
// plus ONLY `postgres` and `redis` services (drops ClickHouse, Kafka/JDK, SeaweedFS, etcd, valkey-cluster, sccache).
profiles: dev: schema.#Profile & {
	name: "posthog-ci-rust-test-pg-redis"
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
		// Python/uv for rust_footprint.py.
		tools.Python,
		tools.Uv,
		pkgs.postgresql_15,
		pkgs.redis,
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
		TZ:                                "UTC"
		PGTZ:                              "UTC"
		DATABASE_URL:                      "postgres://posthog:posthog@127.0.0.1:${ENVE_SERVICE_POSTGRES_PORT}/posthog"
		PGHOST:                            "127.0.0.1"
		PGPORT:                            "${ENVE_SERVICE_POSTGRES_PORT}"
		PGUSER:                            "posthog"
		PGPASSWORD:                        "posthog"
		PGDATABASE:                        "posthog"
		POSTHOG_DB_USER:                   "posthog"
		POSTHOG_DB_PASSWORD:               "posthog"
		POSTHOG_POSTGRES_HOST:             "127.0.0.1"
		POSTHOG_POSTGRES_PORT:             "${ENVE_SERVICE_POSTGRES_PORT}"
		REDIS_URL:                         "redis://127.0.0.1:${ENVE_SERVICE_REDIS_PORT}"
		REDIS_PORT:                        "${ENVE_SERVICE_REDIS_PORT}"
		SECRET_KEY:                        "6b01eee4f945ca25045b5aab440b953461faf08693a9abbf1166dc7c6b9772da"
		DJANGO_SECRET_KEY:                 "6b01eee4f945ca25045b5aab440b953461faf08693a9abbf1166dc7c6b9772da"
		DEBUG:                             "0"
		CDP_API_URL:                       "http://127.0.0.1:1"
		EMBEDDING_API_URL:                 "http://127.0.0.1:1"
		TEST:                              "1"
		SKIP_SERVICE_VERSION_REQUIREMENTS: "1"
		NO_PROXY:                          "127.0.0.1,localhost,::1"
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
	}
}
