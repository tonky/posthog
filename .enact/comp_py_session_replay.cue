package replay

import (
	"enact.dev/schema"
	"list"
)

pipeline: components: {
	"py_session_replay": {
		name:             "py_session_replay"
		title:            "PostHog Session Replay backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-temporal/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/session_replay/backend/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_session_replay.cue",
			".enact/session_replay/**",
			".enact/timings/py_session_replay.json",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py", ".enact/env/py-temporal",
			".enact/session_replay", ".enact/timings/py_session_replay.json",
		]
		recorder:         "own"
		shards:           2
		// Its command needs a list of tests, which a suite run whole does not get.
		min_shards:       2
		max_shards:       4
		resources:        {cpus: 2, memory_mb: 4096}
		record_resources: {cpus: 2, memory_mb: 4096}
		target_scope: {
			full_component_paths: list.Concat([_pyFullComponentPaths, [
				".enact/session_replay/run_session_replay_pytest.py",
				".enact/session_replay/session_replay_witness_plugin.py",
			]])
			placeholder_files: _pyPlaceholderFiles
			tests: [
				"products/session_replay/backend/**/test_*.py",
				"products/session_replay/backend/**/*_test.py",
			]
			not_run: [
				{
					tests:  ["products/session_replay/backend/queries/test/listing_recordings/test_utils.py"]
					reason: "Non-test helper module matched by test_*.py (0 collected tests)"
				},
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "bash -c 'export PYTHONPATH=\"$PWD/showcase/scripts:${PYTHONPATH:-}\"; exec python3 .enact/session_replay/run_session_replay_pytest.py \"$1\"' _ @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services:         ["postgres", "redis", "clickhouse", "kafka", "seaweedfs", "temporal"]
			}]
		}
		uses: [
			{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
			{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
			{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
			{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
			{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
			{protocol: schema.#Protocol.Http, target: pipeline.services.temporal},
		]
	}
}
