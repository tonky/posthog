package enve

import (
	"github.com/tonky/enve/schema/v1:schema"
	"posthog.com/enve/tools"
)

// Minimal standalone Python + uv execution environment for service-free Python components
// (stripe_mock). Drops Node/pnpm, Go, Rust, rdkafka, gcc, and all DB/broker services.
profiles: dev: schema.#Profile & {
	name: "posthog-ci-py-uv"
	tools: [
		tools.Python,
		tools.Uv,
		{pname: "gcc-unwrapped", attr: "gcc-unwrapped.lib"},
		{pname: "gitMinimal"},
		{pname: "bash"},
		{pname: "coreutils"},
		// bin/download-mmdb uses curl + brotli.
		{pname: "curl"},
		{pname: "brotli"},
	]

	environment: {
		TZ:       "UTC"
		NO_PROXY: "127.0.0.1,localhost,::1"
	}
}
