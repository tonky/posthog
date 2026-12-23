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
			"products/account_audits/backend/**",
			"products/agent_transcripts/backend/**",
			"products/authorization/backend/**",
			"products/board_specs/backend/**",
			"products/commands/backend/**",
			"products/cross_project_dashboards/backend/**",
			"products/event_definitions/backend/**",
			"products/groups/backend/**",
			"products/highlights/backend/**",
			"products/knowledge_writer/backend/**",
			"products/links/backend/**",
			"products/live_debugger/backend/**",
			"products/llm_analytics/backend/**",
			"products/mcp_registry/backend/**",
			"products/product_tours/backend/**",
			"products/release/backend/**",
			"products/session_replay/backend/**",
			"products/subscriptions/backend/**",
			"products/ui_customization/backend/**",
			"products/uptime_monitoring/backend/**",
			"products/user_interviews/backend/**",
			"products/warehouse_sources/backend/**",
			"products/warehouse_suggestions/backend/**",
			"products/experiments/stats/**",
			"products/conftest.py",
			"products/__init__.py",
			"products/*/__init__.py",
			"products/data_catalog/evals/**",
			"products/posthog_ai/eval_harness/**",
			"products/posthog_ai/evals/**",
			"products/posthog_ai/scripts/**",
			"products/signals/eval/**",
			"products/signals/evals/**",
			"products/signals/scripts/**",
			"products/stamphog/packages/**",
			"products/ai_observability/shared/**",
			"products/replay_vision/shared/**",
			"products/mcp_analytics/shared/**",
			"products/canvas/packages/canvas_builder/manifest.json",
			"products/knowledge_writer/merge_check/**",
			".enact/comp_base.cue",
		]
	}
}
