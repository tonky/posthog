package replay

pipeline: components: quill: {
	name:        "quill"
	kind:        "library"
	root:        "packages/quill"
	depends_on:  ["js-root"]
	technology:  "typescript"
	watch_paths: ["packages/quill/**", "frontend/public/geo/ne_10m_admin_1_states_provinces.json", ".enact/comp_quill.cue"]
	workspace_scope: include: ["packages/quill", "frontend", ".github/scripts/jest-retries.cjs", "showcase/scripts", "patches", "bin"]
	recorder:    "own_linux"
	recorded_by: ["enact-node"]
	target_scope: tests: ["packages/quill/packages/*/src/**/*.test.ts", "packages/quill/packages/*/src/**/*.test.tsx"]
	record_resources: resources
	resources: {cpus: 2, memory_mb: 2560}
	build: "pnpm --filter @posthog/quill-workspace build"
	test:  "bash -c 'ENACT_JEST_BATCHED_MARKER=1 exec ../../showcase/scripts/run_frontend_tests.sh @{targets_file}'"
}
