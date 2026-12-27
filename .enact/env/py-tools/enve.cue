package enve

import (
	"github.com/tonky/enve/schema/v1:schema"
	"posthog.com/enve/tools"
)

// The py-uv environment plus an SSH client, for the repository's own Python tools: hogli
// runs `ssh-add`, and the CI job container has none.
profiles: dev: schema.#Profile & {
	name: "posthog-ci-py-tools"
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
		{pname: "openssh"},
	]

	environment: {
		TZ:       "UTC"
		NO_PROXY: "127.0.0.1,localhost,::1"
	}
}
