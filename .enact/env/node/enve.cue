package enve

import (
	"github.com/tonky/enve/schema/v1:schema"
	"posthog.com/enve/tools"
)

// Minimal pure Node.js/TypeScript execution environment for service-free JS/TS components
// (frontend, mcp, quill, agent, agent_proxy, credentials_service, hogvm, oauth_proxy,
// openapi_codegen, replay_shared).
// Drops Python, Go, Rust, rdkafka, gcc, and all DB/broker services.
profiles: dev: schema.#Profile & {
	name: "posthog-ci-node"
	tools: [
		tools.Node,
		tools.Pnpm,
		{pname: "gitMinimal"},
		{pname: "ripgrep"},
		{pname: "bash"},
		{pname: "coreutils"},
		// flock for frontend/src/scenes/terminal tests on macOS and Linux.
		{pname: "util-linux"},
	]

	environment: {
		TZ:                                         "UTC"
		npm_config_manage_package_manager_versions: "false"
		NPM_CONFIG_MANAGE_PACKAGE_MANAGER_VERSIONS: "false"
		TURBO_ENV_MODE:                             "loose"
		COREPACK_ENABLE_DOWNLOAD_PROMPT:            "0"
		NO_PROXY:                                   "127.0.0.1,localhost,::1"
	}
}
