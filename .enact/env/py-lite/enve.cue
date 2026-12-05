package enve

import (
	"github.com/tonky/enve/schema/v1:schema"
	"github.com/tonky/enve/pkgs:pkgs"
	"posthog.com/enve/tools"
)

// Slim service-free Python (+ Node for jscpd & node:test) execution environment for
// lint, format, typecheck, audit, migration-check, helper_tests, and service-free pytest jobs.
// Drops all 7 backend services (postgres, clickhouse, redis, kafka/JDK-17, temporal, seaweedfs, azurite),
// sqlx-cli, pnpm, Rust, Go, Playwright browsers, libclang, and proto/shell linters.
profiles: dev: schema.#Profile & {
	name: "posthog-ci-py-lite"
	tools: [
		tools.Python,
		tools.Uv,
		// duplication runs `npx --yes jscpd@5.1.1`; github_scripts runs `node --test`.
		tools.Node,
		pkgs.git,
		// libstdc++ for binary wheels (grpcio, numpy, pyarrow) and cc/ld for run_sharded_pytest.py's Linux tzdir-shim + cold sdists.
		{pname: "gcc-unwrapped", attr: "gcc-unwrapped.lib"},
		{pname: "gcc", platforms: ["linux"]},
		{pname: "binutils", platforms: ["linux"]},
		{pname: "gnumake"},
		{pname: "pkg-config"},
		{pname: "openssl", attr: "openssl.dev"},
		// libomp for xgboost's macOS wheel.
		{pname: "openmp", attr: "llvmPackages.openmp", libraries: true, platforms: ["aarch64-darwin"]},
		// github_scripts' test_sandbox_agent_release.py invokes jq.
		{pname: "jq"},
		// flock in exclusive.sh.
		{pname: "util-linux"},
		// bin/download-mmdb uses curl + brotli.
		{pname: "curl"},
		{pname: "brotli"},
		{pname: "ripgrep"},
		{pname: "bash"},
		{pname: "coreutils"},
		{pname: "diffutils"},
		{pname: "gnused"},
	]

	environment: {
		TZ:                                "UTC"
		SECRET_KEY:                        "6b01eee4f945ca25045b5aab440b953461faf08693a9abbf1166dc7c6b9772da"
		DJANGO_SECRET_KEY:                 "6b01eee4f945ca25045b5aab440b953461faf08693a9abbf1166dc7c6b9772da"
		DEBUG:                             "0"
		// Avoid cluster-only *.svc.cluster.local defaults (10-20 s EAI_AGAIN on OrbStack).
		CDP_API_URL:                       "http://127.0.0.1:1"
		EMBEDDING_API_URL:                 "http://127.0.0.1:1"
		TEST:                              "1"
		SKIP_SERVICE_VERSION_REQUIREMENTS: "1"
		NO_PROXY:                          "127.0.0.1,localhost,::1"
	}
}
