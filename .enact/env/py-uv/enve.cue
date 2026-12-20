package enve

import (
	"github.com/tonky/enve/schema/v1:schema"
	"github.com/tonky/enve/pkgs:pkgs"
	"posthog.com/enve/tools"
)

// Minimal standalone Python + uv execution environment for service-free Python components
// (stripe_mock). Drops Node/pnpm, Go, Rust, rdkafka, gcc, and all DB/broker services.
profiles: dev: schema.#Profile & {
	name: "posthog-ci-py-uv"
	tools: [
		tools.Python,
		tools.Uv,
		pkgs.git,
		{pname: "bash"},
		{pname: "coreutils"},
	]

	environment: {
		TZ:       "UTC"
		NO_PROXY: "127.0.0.1,localhost,::1"
	}
}
