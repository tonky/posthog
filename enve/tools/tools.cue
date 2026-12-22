package tools

import (
	"github.com/tonky/enve/schema/v1:schema"
	"github.com/tonky/enve/pkgs:pkgs"
)

// Pinned python-build-standalone CPython 3.14.7 (PGO + full LTO + BOLT + tail-call + mimalloc).
// Replaces nixpkgs python3 (--with-lto only) for ~25% faster pure-Python execution on x86_64
// (keeps test_markdown_safety.py ReDoS tests well under their untouched 1.0s timeout).
// Kept unpatched on Linux: patchelf 0.15.2 corrupts BOLT-rewritten x86_64 ELF headers, and
// install_only_stripped already links only manylinux glibc with RPATH=$ORIGIN/../lib.
Python: schema.#ArchiveBuildSpec & {
	pname:   "python3"
	version: "3.14.10"
	src: {
		"aarch64-darwin": "https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.14.10%2B20261201-aarch64-apple-darwin-install_only_stripped.tar.gz"
		"aarch64-linux":  "https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.14.10%2B20261201-aarch64-unknown-linux-gnu-install_only_stripped.tar.gz"
		"x86_64-linux":   "https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.14.10%2B20261201-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
	}
	sha256: {
		"aarch64-darwin": "3106ec6408d5b9ebbb759ca09a1206e5191223d571af57de5fb34fe8c30fa703"
		"aarch64-linux":  "c621a9b25eeca6cd6f5d0d7c5b555c3a5d6035703986b0e14625cc181e83a34c"
		"x86_64-linux":   "5fb0ad8fb10728de5e0edc7d70b816263cbeed6760cea9d0bcd9846fd2039589"
	}
	buildInputs: [
		{pname: "coreutils"},
	]
	installPhase: """
		set -eu
		if [ -d "$src/bin" ]; then
			srcdir="$src"
		else
			srcdir="$src/python"
		fi
		mkdir -p "$out"
		cp -a "$srcdir"/. "$out/"
		"$out/bin/python3" --version
		"$out/bin/python3" -c "import ssl, sqlite3, ctypes, zlib"
		"""
}

// Upstream .nvmrc is 26.13.1; locked nixpkgs snapshot serves 26.10.0 (satisfies package.json engines ">=26 <27").
Node: pkgs.nodejs & {version: "26"}
// package.json's `packageManager` pnpm, exactly (checked by posthog-usecase-tests).
Pnpm: schema.#ArchiveBuildSpec & {
	pname:   "pnpm"
	version: "11.28.5"
	src:     "https://registry.npmjs.org/pnpm/-/pnpm-11.28.5.tgz"
	sha256:  "1ef4e447a68713656064f3f174c0f44719960a043a3fe2299169d08cf1dbf8ee"
	installPhase: """
		set -eu
		mkdir -p "$out/lib/pnpm" "$out/bin"
		cp -R "$src"/. "$out/lib/pnpm/"
		chmod 0755 "$out/lib/pnpm/bin/pnpm.cjs" "$out/lib/pnpm/bin/pnpx.cjs"
		ln -s ../lib/pnpm/bin/pnpm.cjs "$out/bin/pnpm"
		ln -s ../lib/pnpm/bin/pnpx.cjs "$out/bin/pnpx"
		"""
}

// PostHog pyproject.toml requires uv >= 0.13.4 (locked nixpkgs snapshot ships 0.12.22).
Uv: schema.#ArchiveBuildSpec & {
	pname:   "uv"
	version: "0.13.9"
	src: {
		"aarch64-darwin": "https://github.com/astral-sh/uv/releases/download/0.13.9/uv-aarch64-apple-darwin.tar.gz"
		"aarch64-linux":  "https://github.com/astral-sh/uv/releases/download/0.13.9/uv-aarch64-unknown-linux-musl.tar.gz"
		"x86_64-linux":   "https://github.com/astral-sh/uv/releases/download/0.13.9/uv-x86_64-unknown-linux-musl.tar.gz"
	}
	sha256: {
		"aarch64-darwin": "5aeca67f2283f75235de40d0bd9c0a5bbc5fce23b6d48b3bf9fa1b2db08382ca"
		"aarch64-linux":  "37fbb7c5bc66cf99c12aa881949d216181e201dec449772c4329e56487d61179"
		"x86_64-linux":   "58ccf5f1792b8a5a88d01bc910ea131a8b3db4a319a17ad5fad75e0845a3e271"
	}
	buildInputs: [{pname: "findutils"}]
	installPhase: """
		set -eu
		mkdir -p "$out/bin"
		cp "$(find "$src" -type f -name uv | head -n 1)" "$out/bin/uv"
		cp "$(find "$src" -type f -name uvx | head -n 1)" "$out/bin/uvx"
		chmod 0755 "$out/bin/uv" "$out/bin/uvx"
		"$out/bin/uv" --version
		"""
}

// Compose's ClickHouse 26.9.5.2 release binaries (docker-compose.base.yml: 26.9.5.2-posthog).
ClickHouse: schema.#ArchiveBuildSpec & {
	pname:   "clickhouse"
	version: "26.9.5.2"
	src: {
		"aarch64-darwin": "https://github.com/ClickHouse/ClickHouse/releases/download/v26.9.5.2-stable/clickhouse-macos-aarch64"
		"aarch64-linux":  "https://github.com/ClickHouse/ClickHouse/releases/download/v26.9.5.2-stable/clickhouse-common-static-26.9.5.2-arm64.tgz"
		"x86_64-linux":   "https://github.com/ClickHouse/ClickHouse/releases/download/v26.9.5.2-stable/clickhouse-common-static-26.9.5.2-amd64.tgz"
	}
	sha256: {
		"aarch64-darwin": "3ce96b2f4a946ed8210dd354aafee95d6158edc118c3a4d5cfd598b0f9593ffa"
		"aarch64-linux":  "fbee6f3e5578c3863850bde127a2e9803757f027af2fbe10449f73d1859925f0"
		"x86_64-linux":   "873c7a13d4421c89a625abd9ee28f5ef1c6388cfba907269206594a02f8e4ffc"
	}
	buildInputs: [{pname: "findutils"}]
	installPhase: """
		set -eu
		mkdir -p "$out/bin"
		cp "$(find "$src" -type f \\( -path "$src/clickhouse" -o -path '*/usr/bin/clickhouse' \\) | head -n 1)" "$out/bin/clickhouse"
		chmod 0755 "$out/bin/clickhouse"
		"$out/bin/clickhouse" --version
		for tool in server client local; do ln -s clickhouse "$out/bin/clickhouse-$tool"; done
		"""
}

// Pinned Rust 1.91.1 release archives (dtolnay/rust-toolchain 1.91.1) with Linux auto-patchelf.
Rust: schema.#ArchiveBuildSpec & {
	pname:   "rust"
	version: "1.91.1"
	src: {
		"aarch64-darwin": "https://static.rust-lang.org/dist/rust-1.91.1-aarch64-apple-darwin.tar.xz"
		"aarch64-linux":  "https://static.rust-lang.org/dist/rust-1.91.1-aarch64-unknown-linux-gnu.tar.xz"
		"x86_64-linux":   "https://static.rust-lang.org/dist/rust-1.91.1-x86_64-unknown-linux-gnu.tar.xz"
	}
	sha256: {
		"aarch64-darwin": "5c8c9ed5bc7ad5e3910e8599fa7c51aa78709f78397ba9110614036b6f5bc193"
		"aarch64-linux":  "be340c296bd18ad50a8af4f6c22fc744018f269f94474bdaf705da946803d64a"
		"x86_64-linux":   "db178028da493a663b2e344a142076fb0f72adea4120043983f488de9cf95214"
	}
	buildInputs: [
		{pname: "findutils"},
		{pname: "gnugrep"},
		{pname: "gnused"},
		{pname: "gawk"},
		{pname: "coreutils"},
		{pname: "auto-patchelf", platforms: ["linux"]},
		{pname: "patchelf", platforms: ["linux"]},
		{pname: "glibc", platforms: ["linux"]},
		{pname: "gcc-unwrapped", attr: "gcc-unwrapped.lib", platforms: ["linux"]},
		{pname: "zlib", platforms: ["linux"]},
	]
	installPhase: """
		set -eu
		installer=$(find "$src" -maxdepth 2 -name install.sh | head -n 1)
		dir=${installer%/install.sh}
		components=$(grep -E '^(rustc|cargo|rust-std-.*|clippy-preview|rustfmt-preview)$' "$dir/components" | paste -sd, -)
		bash "$installer" --prefix="$out" --components="$components" --disable-ldconfig --without=rust-docs
		rm -rf "$out/share/doc" "$out/lib/rustlib/uninstall.sh" "$out/lib/rustlib/install.log"
		# rustc strips Mach-O outputs (`strip = "debuginfo"`, cargo's default without debuginfo:
		# release, CARGO_PROFILE_DEV_DEBUG=0) with `rust-objcopy <flag> <file>`. This one (LLVM 21)
		# leaves the string table 4-byte aligned after an odd indirect symbol table, and macOS 27's
		# dyld refuses to dlopen such a proc-macro ("mis-aligned LINKEDIT string pool"); Rust 1.98's
		# LLVM fixed it. Apple's strip keeps the alignment: rustc's strips go to it.
		if [ "$(uname -s)" = Darwin ]; then
			tools=$(dirname "$(find "$out/lib/rustlib" -path '*/bin/rust-objcopy' | head -n 1)")
			mv "$tools/rust-objcopy" "$tools/rust-objcopy-llvm"
			cat > "$tools/rust-objcopy" <<'EOF'
		#!/bin/sh
		# rustc's Mach-O strips go to Apple's strip (posthog overlay enve.cue), the rest to LLVM's.
		if [ "$#" -eq 2 ] && [ -f "$2" ]; then
			case "$1" in
			--strip-debug) exec /usr/bin/strip -S "$2" ;;
			--discard-all) exec /usr/bin/strip -x "$2" ;;
			--strip-all) exec /usr/bin/strip "$2" ;;
			esac
		fi
		exec "$(dirname "$0")/rust-objcopy-llvm" "$@"
		EOF
			chmod 0755 "$tools/rust-objcopy"
			"$tools/rust-objcopy" --version
		fi
		if [ "$(uname -s)" = Linux ]; then
			auto-patchelf --paths "$out" --libs $(printf '%s' "$LIBRARY_PATH" | tr ':' ' ')
			root=$(cd /nix/store && pwd -P)
			outreal=$(cd "$out" && pwd -P)
			shopt -s globstar
			for elf in "$out"/**; do
				[ -f "$elf" ] && [ ! -L "$elf" ] || continue
				interp=$(patchelf --print-interpreter "$elf" 2>/dev/null) || interp=
				case "$interp" in "$root"/*) patchelf --set-interpreter "/nix/store/${interp#"$root"/}" "$elf" ;; esac
				rpath=$(patchelf --print-rpath "$elf" 2>/dev/null) || continue
				fixed=
				for entry in ${rpath//:/ }; do
					case "$entry" in
					"$outreal"/lib | "$out"/lib)
						rel=$(realpath --relative-to="$(dirname "$elf")" "$out/lib")
						case "$rel" in .) entry='$ORIGIN' ;; *) entry='$ORIGIN'/$rel ;; esac
						;;
					"$root"/*) entry="/nix/store/${entry#"$root"/}" ;;
					esac
					case ":$fixed:" in *":$entry:"*) ;; *) fixed=${fixed:+$fixed:}$entry ;; esac
				done
				[ "$fixed" = "$rpath" ] || patchelf --set-rpath "$fixed" "$elf"
			done
		fi
		"$out/bin/rustc" --version
		"$out/bin/cargo" --version
		"$out/bin/cargo-clippy" --version
		"$out/bin/rustfmt" --version
		for bin in "$out"/lib/rustlib/*/bin; do
			"$bin/rust-objcopy" --version
			"$bin/rust-lld" -flavor gnu --version
		done
		"""
}

// Pinned cargo-shear 1.1.12 (1.14 flags dev-target-only deps that upstream lint ignores).
CargoShear: schema.#ArchiveBuildSpec & {
	pname:   "cargo-shear"
	version: "1.1.12"
	src: {
		"aarch64-darwin": "https://github.com/Boshen/cargo-shear/releases/download/v1.1.12/cargo-shear-aarch64-apple-darwin.tar.gz"
		"aarch64-linux":  "https://github.com/Boshen/cargo-shear/releases/download/v1.1.12/cargo-shear-aarch64-unknown-linux-musl.tar.gz"
		"x86_64-linux":   "https://github.com/Boshen/cargo-shear/releases/download/v1.1.12/cargo-shear-x86_64-unknown-linux-musl.tar.gz"
	}
	sha256: {
		"aarch64-darwin": "491e376ad485d49d3ca927900ada2a832af8d75079c29550905be56b72020301"
		"aarch64-linux":  "aba8fcb4e37d3d04c6d46dcb666698756711e03fd8037ffc400ced226fade50f"
		"x86_64-linux":   "5acdc881727cf1875288d0c0097229d5a23d9ccdd8fd77042538022caa1eda50"
	}
	installPhase: """
		set -eu
		mkdir -p "$out/bin"
		cp "$src/cargo-shear" "$out/bin/cargo-shear"
		chmod 0755 "$out/bin/cargo-shear"
		"$out/bin/cargo-shear" --version
		"""
}

// Pinned sccache 0.21.0 (adds SCCACHE_BASEDIRS with OUT_DIR stripping, .rmeta pipelining,
// local dep-info generation, and explicit SCCACHE_S3_RW_MODE; nixpkgs is still on 0.19.0).
Sccache: schema.#ArchiveBuildSpec & {
	pname:   "sccache"
	version: "0.21.0"
	src: {
		"aarch64-darwin": "https://github.com/mozilla/sccache/releases/download/v0.21.0/sccache-v0.21.0-aarch64-apple-darwin.tar.gz"
		"aarch64-linux":  "https://github.com/mozilla/sccache/releases/download/v0.21.0/sccache-v0.21.0-aarch64-unknown-linux-musl.tar.gz"
		"x86_64-linux":   "https://github.com/mozilla/sccache/releases/download/v0.21.0/sccache-v0.21.0-x86_64-unknown-linux-musl.tar.gz"
	}
	sha256: {
		"aarch64-darwin": "64d017986906adbec6cadbae46d3c43ede9ce9a330c5a79fc4f00aaa80abecb1"
		"aarch64-linux":  "3665b29aa28a6bf40eb13cbc559a0597822d3cf6c868015de1dacd8372266918"
		"x86_64-linux":   "178e37c0b0d48f8f95f72b6ea9e1f2c1327be93822dc98de36d25c851dc65c80"
	}
	buildInputs: [{pname: "findutils"}]
	installPhase: """
		set -eu
		mkdir -p "$out/bin"
		cp "$(find "$src" -type f -name sccache | head -n 1)" "$out/bin/sccache"
		chmod 0755 "$out/bin/sccache"
		"$out/bin/sccache" --version
		"""
}

// amazon/dynamodb-local:3.3.1 on Zulu JDK 21 (dated v3.x archive with multi-platform sqlite4java).
DynamoDbLocal: schema.#ArchiveBuildSpec & {
	pname:   "dynamodb-local"
	version: "3.3.1"
	src:     "https://d1ni2b6xgvw0s0.cloudfront.net/v3.x/dynamodb_local_2026-07-31.tar.gz"
	sha256:  "f80bcec477f85f57e2c77f8d54aa6b672a8403fceff0c450560aee1cf6c21163"
	installPhase: """
		set -eu
		mkdir -p "$out/share/dynamodb-local" "$out/bin"
		cp -R DynamoDBLocal.jar DynamoDBLocal_lib "$out/share/dynamodb-local/"
		cat > "$out/bin/dynamodb-local" <<'LAUNCHER'
		#!/bin/sh
		home="$(cd "$(dirname "$(readlink -f "$0")")/../share/dynamodb-local" && pwd)"
		exec java -Djava.library.path="$home/DynamoDBLocal_lib" -jar "$home/DynamoDBLocal.jar" "$@"
		LAUNCHER
		chmod 0755 "$out/bin/dynamodb-local"
		"""
}

// Nisshi 0.9.0 — native Rust Kafka-compatible broker (replaces JVM Apache Kafka in E2E).
// Verified release archives from https://github.com/nisshi-io/nisshi/releases/tag/v0.9.0.
Nisshi: schema.#ArchiveBuildSpec & {
	pname:   "nisshi"
	version: "0.9.0"
	src: {
		"aarch64-darwin": "https://github.com/nisshi-io/nisshi/releases/download/v0.9.0/nisshi-aarch64-apple-darwin.tar.gz"
		"aarch64-linux":  "https://github.com/nisshi-io/nisshi/releases/download/v0.9.0/nisshi-aarch64-unknown-linux-musl.tar.gz"
		"x86_64-linux":   "https://github.com/nisshi-io/nisshi/releases/download/v0.9.0/nisshi-x86_64-unknown-linux-musl.tar.gz"
	}
	sha256: {
		"aarch64-darwin": "1feb5953bbd8f96497183655f6c6eeaf5b2609b013c8b9d417208e54213c41c8"
		"aarch64-linux":  "e9e6a656e24fd05c141f85916c5947fdcfd7dee63212fc66e0d2aa682d62cdfe"
		"x86_64-linux":   "45000d791b9a0566caab966801c8ba938f7c3cb8ac77414a17083f4e385c65af"
	}
	buildInputs: [{pname: "findutils"}]
	installPhase: """
		set -eu
		mkdir -p "$out/bin"
		cp "$(find "$src" -type f -name nisshi | head -n 1)" "$out/bin/nisshi"
		chmod 0755 "$out/bin/nisshi"
		ln -s nisshi "$out/bin/tansu"
		"$out/bin/nisshi" --version
		"""
}

// Pre-built Linux LD_PRELOAD shim remapping /usr/share/zoneinfo -> $TZDIR so Python test
// jobs don't need gcc + binutils at runtime.
TzdirShim: schema.#GenericBuildSpec & {
	pname:     "tzdir-shim"
	version:   "2.0.0"
	src:       "../../../enve/tools/tzdir-shim"
	platforms: ["linux"]
	libraries: true
	buildInputs: [
		{pname: "gcc"},
		{pname: "binutils"},
	]
	buildScript: """
		set -eu
		mkdir -p "$out/lib"
		gcc -shared -fPIC -O2 -fno-stack-protector "$src/tzdir_shim.c" -o "$out/lib/tzdir-shim-v2.so"
		"""
}

// Exposes rdkafka.dev/include/librdkafka/*.h at $out/include/*.h so node-rdkafka
// (BUILD_LIBRDKAFKA=0) finds bare `#include "rdkafkacpp.h"` on CPATH.
RdkafkaHeaders: schema.#GenericBuildSpec & {
	pname:   "rdkafka-headers"
	version: "2.15.0"
	src:     "../../../enve/rdkafka-headers"
	buildInputs: [
		{pname: "rdkafka", attr: "rdkafka.dev"},
		{pname: "coreutils"},
	]
	buildScript: """
		set -eu
		mkdir -p "$out/include"
		IFS=':'
		found=0
		for dir in ${CPATH:-}; do
			if [ -d "$dir/librdkafka" ]; then
				cp -a "$dir/librdkafka"/. "$out/include/"
				found=1
				break
			fi
		done
		if [ "$found" -ne 1 ]; then
			echo "ERROR: librdkafka headers not found in CPATH=${CPATH:-}" >&2
			exit 1
		fi
		test -f "$out/include/rdkafkacpp.h"
		"""
}
