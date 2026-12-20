package replay

pipeline: ci: binaries: {
	dest:   "job_local"
	inputs: []
	semantics_version: 2
	fetch: """
		set -euo pipefail
		case "$(uname -m)" in
		  aarch64|arm64) P=linux-aarch64; S_enact="d92b176858ae3f814b104ad22e7a7152121ed110a2147cb62c4419b5901fe12c"; S_enve="931b0a50565ad53cea1918ae6c1a16ac8c183d9b5b58e49635de701958821507"; S_loader="354aa10b8117d94df31a68998dfb9a75bc3532680f5619907a761ee2fbfd9721" ;;
		  *) P=linux-x86_64; S_enact="53b5c373c6dd76c54f543237fc72ce5dd3344422910d730ef04f10f0a3739c2f"; S_enve="2a194b1efc2ad3cf30ceca285bd9b40cfbdeb99308a7d835c643601c2571c5ee"; S_loader="d36b6790667ddd1627d3ab768401bac8b6651daafa48181f7ee42b526bd12683" ;;
		esac
		tag="enact-bin-106052250ff193fc-cb-a5d71ffc7382"
		base="https://github.com/tonky/posthog/releases/download/$tag"
		dest="${ENACT_BINARIES_DIR:?}/$P"
		mkdir -p "$dest"
		bins=(enact enve enact-ebpf-loader)
		verify_bins() { local s="${2:-}"; printf '%s  %s\\n%s  %s\\n%s  %s\\n' "$S_enact" "$1/enact$s" "$S_enve" "$1/enve$s" "$S_loader" "$1/enact-ebpf-loader$s" | sha256sum -c --quiet -; }
		dl() { for b in "${bins[@]}"; do curl -fsSL --retry 4 --retry-all-errors --retry-delay 2 --connect-timeout 20 --max-time 120 "$base/$b-$P" -o "$1/$b$2"; done; }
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
