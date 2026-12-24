package replay

pipeline: ci: binaries: {
	dest:   "job_local"
	inputs: []
	semantics_version: 11
	fetch: """
		set -euo pipefail
		case "$(uname -m)" in
		  aarch64|arm64) P=linux-aarch64; S_enact="4454f442f0d527d258535d7c91c878b253a986d8a2ebc640ba4fe5ae5b7daf0c"; S_enve="fe216b0ee98cf8c9a8f210f190396acaee69d6800854d405a6aedddac68ba365"; S_loader="f8fc52921df1e01fc662ea76fb962c57220793129292d019f00281caade90c06" ;;
		  *) P=linux-x86_64; S_enact="37898fb06b10a8137cb7c16ee7881090bf2f68f1b6ef8f2d79054aec040f5da2"; S_enve="914982c5aeaf561f9a7ef24f08b38b05a762b8c541c7744c7e4100b86708522a"; S_loader="c9b96c1fd47e12b2767ecf75960ff6633047fbdce08b998070c0369105c53984" ;;
		esac
		C_enact="d7f880599f82"
		tag="v0.1.0-dev.33"
		base="https://github.com/tonky/posthog/releases/download/$tag"
		dest="${ENACT_BINARIES_DIR:?}/$P"
		mkdir -p "$dest"
		bins=(enact enve enact-ebpf-loader)
		verify_bins() { local s="${2:-}"; printf '%s  %s\\n%s  %s\\n%s  %s\\n' "$S_enact" "$1/enact$s" "$S_enve" "$1/enve$s" "$S_loader" "$1/enact-ebpf-loader$s" | sha256sum -c --quiet -; }
		dl() { for b in "${bins[@]}"; do curl -fsSL --retry 6 --retry-all-errors --retry-max-time 90 --connect-timeout 20 --max-time 120 "$base/$b-$P" -o "$1/$b$2" || return 1; done; }
		if [ -n "${ENACT_HOST_CACHE:-}" ] && [ -d "$ENACT_HOST_CACHE" ]; then
		  cdir="$ENACT_HOST_CACHE/shared/enact-bin/$tag/$P"
		  mkdir -p "$cdir"
		  ( flock -x 9
		    trap 'rm -f "$cdir"/*.tmp.$$' EXIT
		    if [ ! -f "$cdir/.complete" ] || ! verify_bins "$cdir"; then
		      rm -f "$cdir/.complete"
		      dl "$cdir" ".tmp.$$"
		      verify_bins "$cdir" ".tmp.$$"
		      for b in "${bins[@]}"; do chmod +x "$cdir/$b.tmp.$$" && mv -f "$cdir/$b.tmp.$$" "$cdir/$b"; done
		      touch "$cdir/.complete"
		    fi
		    cp -p "$cdir/enact" "$cdir/enve" "$cdir/enact-ebpf-loader" "$dest/"
		  ) 9>"$cdir/.lock"
		else
		  dl "$dest" "" && chmod +x "$dest/enact" "$dest/enve" "$dest/enact-ebpf-loader"
		fi
		verify_bins "$dest"
		"""
}
