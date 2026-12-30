package replay

pipeline: components: {
	"nodejs_addons": {
		let _addonsKey = [
			".enact/env/nodejs-rust/enve.cue",
			".enact/env/nodejs-rust/enve.lock",
			"showcase/scripts/native_addon_cache.py",
			"rust/Cargo.toml",
			"rust/Cargo.lock",
			"rust/common/hogvm/Cargo.toml",
			"rust/common/hogvm/build.rs",
			"rust/common/hogvm/src/**",
			"rust/common/hogvm/node/**",
			"rust/replay-anonymizer/Cargo.toml",
			"rust/replay-anonymizer/src/**",
			"rust/replay-anonymizer-node/**",
			"rust/ai-research/replay-core-v4/Cargo.toml",
			"rust/ai-research/replay-core-v4/src/**",
			"rust/ai-research/replay-core-v4-node/**",
			"turbo.json",
		]
		name:             "nodejs_addons"
		title:            "Prebuilt Rust native Node.js addons"
		description:      "Builds and publishes the 3 Rust napi .node addons once per arch so nodejs_cdp/replay/servers never compile Rust"
		kind:             "toolchain"
		technology:       "typescript"
		environment_file: ".enact/env/nodejs-rust/enve.cue"
		root:             "."
		watch_paths: [
			".enact/comp_nodejs_addons.cue",
			"showcase/scripts/native_addon_cache.py",
			".enact/env/nodejs-rust/enve.cue",
			".enact/env/nodejs-rust/enve.lock",
			"rust/common/hogvm/Cargo.toml",
			"rust/common/hogvm/build.rs",
			"rust/common/hogvm/src/**",
			"rust/common/hogvm/node/**",
			"rust/replay-anonymizer/Cargo.toml",
			"rust/replay-anonymizer/src/**",
			"rust/replay-anonymizer-node/**",
			"rust/ai-research/replay-core-v4/Cargo.toml",
			"rust/ai-research/replay-core-v4/src/**",
			"rust/ai-research/replay-core-v4-node/**",
		]
		depends_on: ["js-root"]
		workspace_scope: include: [
			"nodejs", "rust", "proto", "common/hogvm",
			"showcase/scripts", "patches", "bin",
			".enact/env/nodejs-rust",
		]
		jobs: build: {
			name:       "Build Native Addons"
			builds:     true
			worker:     "ax102"
			technology: ["typescript", "rust"]
			resources:  {cpus: 4.0, memory_mb: 3584}
			outputs: {
				arch_independent: false
				paths: [
					"rust/common/hogvm/node/index.node",
					"rust/replay-anonymizer-node/index.node",
					"rust/replay-anonymizer-node/dist",
					"rust/ai-research/replay-core-v4-node/index.node",
					"rust/ai-research/replay-core-v4-node/dist",
				]
				key: _addonsKey
			}
			tasks: [{
				name:    "Build native Rust Node.js addons"
				command: "python3 showcase/scripts/native_addon_cache.py ensure"
				timeout: "30m"
			}]
		}
	}
}
