package enve

import (
	"github.com/tonky/enve/schema/v1:schema"
	"github.com/tonky/enve/pkgs:pkgs"
	"posthog.com/enve/tools"
)

// Slim service-free Rust + Node execution environment for `cli:test`, whose
// `cli/tests/api_proxy.rs::api_forwards_all_arguments_to_the_script` spawns `node`.
// Keeps `.enact/env/rust/enve.cue` Node-free for all other Rust jobs.
profiles: dev: schema.#Profile & {
	name: "posthog-ci-cli"
	tools: [
		tools.Rust,
		tools.Node,
		{pname: "cargo-nextest"},
		tools.CargoShear,
		pkgs.git,
		{pname: "gcc-unwrapped", attr: "gcc-unwrapped.lib"},
		{pname: "gcc", platforms: ["linux"]},
		{pname: "binutils", platforms: ["linux"]},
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
		// Stdlib python3 for rust_footprint.py + uv identity for RoleLockValidator.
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
