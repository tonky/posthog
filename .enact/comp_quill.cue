package replay

pipeline: components: quill: {
	name:        "quill"
	kind:        "library"
	root:        "packages/quill"
	depends_on:  ["js-root"]
	technology:  "typescript"
	watch_paths: ["packages/quill/**", "frontend/public/geo/ne_10m_admin_1_states_provinces.json", ".enact/comp_quill.cue"]
	workspace_scope: include: ["packages/quill", "frontend/public/geo", "patches", "bin"]
	resources: {cpus: 2, memory_mb: 4096}
	build: "pnpm --filter @posthog/quill-workspace build"
	test:  "pnpm --filter @posthog/quill-workspace build"
}
// gh-hosted verification
