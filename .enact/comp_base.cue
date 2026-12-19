package replay

pipeline: components: {
	"base_src": {
		name:       "base_src"
		title:      "PostHog Core Python Source"
		kind:       "library"
		technology: "python"
		root:       "."
		depends_on: ["py-root"]
		watch_paths: [
			"posthog/[!d]*/**",
			"posthog/d[!a]*/**",
			"posthog/*",
			"manage.py",
			".enact/comp_base.cue",
		]
	}
}
