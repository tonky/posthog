package enve

import (
	"github.com/tonky/enve/schema/v1:schema"
	"github.com/tonky/enve/pkgs:pkgs"
)

// Minimal pure-Go execution environment for egress_proxy, livestream, and phrocs.
// Drops Python, Node/pnpm, Rust, rdkafka, gcc, and all DB/broker services.
profiles: dev: schema.#Profile & {
	name: "posthog-ci-go"
	tools: [
		pkgs.go & {version: "1.26"},
		{pname: "gitMinimal"},
		{pname: "ripgrep"},
		{pname: "bash"},
		{pname: "coreutils"},
	]

	environment: {
		TZ:       "UTC"
		NO_PROXY: "127.0.0.1,localhost,::1"
	}
}
