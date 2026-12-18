package enve

import (
	"github.com/tonky/enve/schema/v1:schema"
	"github.com/tonky/enve/pkgs:pkgs"
	"posthog.com/enve/tools"
)

profiles: dev: schema.#Profile & {
	name: "posthog-ci-js"
	tools: [
		tools.Node,
		tools.Pnpm,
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
		// pnpm install can build native packages on a cold machine (node-gyp, node-rdkafka).
		tools.Python,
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
	}
}
