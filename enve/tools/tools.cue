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
	version: "3.14.7"
	src: {
		"aarch64-darwin": "https://github.com/astral-sh/python-build-standalone/releases/download/20260929/cpython-3.14.7%2B20260929-aarch64-apple-darwin-install_only_stripped.tar.gz"
		"aarch64-linux":  "https://github.com/astral-sh/python-build-standalone/releases/download/20260929/cpython-3.14.7%2B20260929-aarch64-unknown-linux-gnu-install_only_stripped.tar.gz"
		"x86_64-linux":   "https://github.com/astral-sh/python-build-standalone/releases/download/20260929/cpython-3.14.7%2B20260929-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
	}
	sha256: {
		"aarch64-darwin": "44b4716f4e63bc85e1c07ea2aca730d13a0ec3557d06526d84a13b1d111cf4f9"
		"aarch64-linux":  "9b8bd45d06fc3fcdc56f2713a62535fe1c019816461ae87c170dd56184dd3f4d"
		"x86_64-linux":   "da5357f47b1d9c8d4c439004d463d893ef688a44c27438a62b47073d26d1377e"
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
