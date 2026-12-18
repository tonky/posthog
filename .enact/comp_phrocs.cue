package replay

pipeline: components: phrocs: {
	name:        "phrocs"
	kind:        "service"
	root:        "tools/phrocs"
	depends_on:  ["root"]
	technology:  "go"
	watch_paths: ["tools/phrocs/**", ".enact/comp_phrocs.cue"]
	workspace_scope: include: ["tools/phrocs", "bin"]
	recorder: "trace"
	target_scope: tests: ["tools/phrocs/**/*_test.go"]
	resources: {cpus: 2, memory_mb: 2048}
	test: #"bash -c 'pkgs=(); for t in "$@"; do rel="${t#tools/phrocs/}"; case "$rel" in */*) p="./${rel%/*}" ;; *) p="." ;; esac; case " ${pkgs[*]} " in *" $p "*) ;; *) pkgs+=("$p") ;; esac; done; [ ${#pkgs[@]} -eq 0 ] && pkgs=(./...); exec go test "${pkgs[@]}"' _ {targets}"#
}
