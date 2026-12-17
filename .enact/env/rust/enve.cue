package enve

import (
	"github.com/tonky/enve/schema/v1:schema"
	"posthog.com/enve/tools"
)

// Slim service-free Rust compile/lint/test execution environment for
// rust_services:{fmt,lint,build,test_build}, cli, funnel_udf, and mcp_integration:build.
// Drops uv/Python .venv, Node/pnpm, Go, Playwright browsers, all DB/broker services,
// JDK/DynamoDB, etcd, pgbouncer, VictoriaMetrics, and shell/proto linters.
profiles: dev: schema.#Profile & {
	name: "posthog-ci-rust"
	tools: [
		tools.Rust,
		{pname: "cargo-nextest"},
		tools.CargoShear,
		// Core git only (drops perl/gettext/python3 extras pulled by full pkgs.git).
		{pname: "git-minimal", attr: "gitMinimal"},
		{pname: "gcc-unwrapped", attr: "gcc-unwrapped.lib"},
		{pname: "gcc", platforms: ["linux"]},
		{pname: "binutils", platforms: ["linux"]},
		// Fast parallel ELF linker on Linux (`-fuse-ld=mold`) + compilation cache (`RUSTC_WRAPPER=sccache`).
		{pname: "mold", platforms: ["linux"]},
		tools.Sccache,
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
		// Stdlib python3 for rust_footprint.py; uv is used by deltalite:build (maturin venv).
		tools.Python,
		tools.Uv,
		{pname: "jq"},
		{pname: "util-linux"},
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
		TZ:       "UTC"
		PGTZ:     "UTC"
		TEST:     "1"
		NO_PROXY: "127.0.0.1,localhost,::1"
	}
}
