package enve

import (
	"github.com/tonky/enve/schema/v1:schema"
	"github.com/tonky/enve/pkgs:pkgs"
	"posthog.com/enve/tools"
)

// Slim Playwright/Storybook runtime execution environment for `storybook:test` and `storybook:webkit`.
// Extends `.enact/env/js/enve.cue` with root's exact `playwright-browsers` spec (0 local Nix builds,
// 100% subset of root `enve.lock` across all 3 platforms) while dropping Rust, Go, ClickHouse, Postgres,
// Redis, Kafka, Temporal, SeaweedFS, JDK-21/DynamoDB, and other unrelated root store paths.
profiles: dev: schema.#Profile & {
	name: "posthog-ci-storybook"
	tools: [
		tools.Node,
		tools.Pnpm,
		// Keep the exact same feature set as root enve.cue so storybook reuses the published playwright-browsers NAR.
		pkgs.#PlaywrightBrowsers & {version: "1.60.0", features: ["chromium-headless-shell", "chromium", "webkit"]},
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
		// pnpm install can build native packages on a cold machine (node-gyp, node-rdkafka),
		// and run_storybook_tests.sh uses python3 for target-list handling.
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
