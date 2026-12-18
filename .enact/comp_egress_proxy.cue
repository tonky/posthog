package replay

pipeline: components: egress_proxy: {
	name:        "egress_proxy"
	kind:        "service"
	root:        "products/tasks/services/egress-proxy"
	depends_on:  ["root"]
	technology:  "go"
	watch_paths: ["products/tasks/services/egress-proxy/**", ".enact/comp_egress_proxy.cue"]
	workspace_scope: include: ["products/tasks/services/egress-proxy", "bin"]
	recorder: "trace"
	target_scope: tests: ["products/tasks/services/egress-proxy/**/*_test.go"]
	resources: {cpus: 2, memory_mb: 2048}
	test: #"bash -c 'pkgs=(); for t in "$@"; do p="./${t#products/tasks/services/egress-proxy/}"; p="${p%/*}"; case " ${pkgs[*]} " in *" $p "*) ;; *) pkgs+=("$p") ;; esac; done; [ ${#pkgs[@]} -eq 0 ] && pkgs=(./...); exec go test "${pkgs[@]}"' _ {targets}"#
}
