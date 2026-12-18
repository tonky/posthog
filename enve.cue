package enve

import (
	"github.com/tonky/enve/schema/v1:schema"
	"github.com/tonky/enve/pkgs:pkgs"
)

_python: schema.#ArchiveBuildSpec & {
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

_node: pkgs.nodejs & {version: "26"}

_pnpm: schema.#ArchiveBuildSpec & {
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

_uv: schema.#ArchiveBuildSpec & {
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

profiles: dev: schema.#Profile & {
	name: "posthog-ci-js"
	tools: [
		_node,
		_pnpm,
		pkgs.go & {version: "1.26"},
		_uv,
		pkgs.git,
		"bash",
		"coreutils",
		"diffutils",
		"findutils",
		"gawk",
		"gnugrep",
		"gnused",
		"jq",
		"ripgrep",
		"curl",
		_python,
		"gnumake",
		"pkg-config",
		"openssl",
		{pname: "gcc-unwrapped", attr: "gcc-unwrapped.lib"},
		{pname: "gcc", platforms: ["linux"]},
		{pname: "binutils", platforms: ["linux"]},
	]
	environment: {
		TZ:                                         "UTC"
		TEST:                                       "1"
		NO_PROXY:                                   "127.0.0.1,localhost,::1"
		COREPACK_ENABLE_DOWNLOAD_PROMPT:            "0"
		NPM_CONFIG_MANAGE_PACKAGE_MANAGER_VERSIONS: "false"
		npm_config_manage_package_manager_versions: "false"
		TURBO_ENV_MODE:                             "loose"
		UV_PYTHON_PREFERENCE:                       "only-system"
		UV_PYTHON_DOWNLOADS:                        "never"
	}
}
