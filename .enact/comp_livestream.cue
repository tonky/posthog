package replay

pipeline: components: livestream: {
	name:        "livestream"
	kind:        "service"
	root:        "livestream"
	depends_on:  ["root"]
	technology:  "go"
	watch_paths: ["livestream/**", ".enact/comp_livestream.cue"]
	workspace_scope: include: ["livestream", "bin"]
	recorder: "trace"
	target_scope: tests: ["livestream/**/*_test.go"]
	resources: {cpus: 4, memory_mb: 2048}
	test: #"bash -c 'pkgs=(); for t in "$@"; do p="./${t#livestream/}"; p="${p%/*}"; case " ${pkgs[*]} " in *" $p "*) ;; *) pkgs+=("$p") ;; esac; done; [ ${#pkgs[@]} -eq 0 ] && pkgs=(./...); exec go test -p 2 "${pkgs[@]}"' _ {targets}"#
}
