package enve

import (
	"github.com/tonky/enve/schema/v1:schema"
	"github.com/tonky/enve/pkgs:pkgs"
)

// Slim service-free Go lint/build/test execution environment for
// livestream, phrocs, hobby_installer, and clickhouse_udfs.
// Drops Rust, libclang, Playwright, Python/uv, Node/pnpm, and all DB/broker services.
profiles: dev: schema.#Profile & {
	name: "posthog-ci-go"
	tools: [
		pkgs.go & {version: "1.26"},
		{pname: "golangci-lint"},
		pkgs.git,
		{pname: "gcc-unwrapped", attr: "gcc-unwrapped.lib"},
		{pname: "gcc", platforms: ["linux"]},
		{pname: "binutils", platforms: ["linux"]},
		{pname: "gnumake"},
		{pname: "pkg-config"},
		{pname: "jq"},
		{pname: "ripgrep"},
		{pname: "bash"},
		{pname: "coreutils"},
		{pname: "diffutils"},
		{pname: "gnused"},
	]

	environment: {
		TZ:       "UTC"
		TEST:     "1"
		NO_PROXY: "127.0.0.1,localhost,::1"
	}
}
