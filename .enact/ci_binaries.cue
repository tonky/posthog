package replay

pipeline: ci: binaries: {
	dest:   "job_local"
	inputs: []
	semantics_version: 1
	fetch: """
		set -euo pipefail
		case "$(uname -m)" in
		  aarch64|arm64) P=linux-aarch64; S_enact="f2d98c585fd60cbf34c9c655d48fcd3c2a756085af19f56bfaf9dc441a03a5a6"; S_enve="ff69a7cda4c0a1556ece20cff3620d755409d639a6a624c7691b8e0c7c58fc04"; S_loader="46ebc2270b6f7c2c7a5285e44025df404b50f5f2ea9ad66865125a38c59671b2" ;;
		  *) P=linux-x86_64; S_enact="399063dab1b0c785d983eccb5aafebc7f38afa470216adb878a53ade35a7094a"; S_enve="7d0a340510538d9119551ab8a7257dc3584c8ce6b017e1133ca880aa1bcd346d"; S_loader="8f1b54b7b1e9389b147b96a97f005f6cb7d6ddf14830428120e32073f9fb7ee0" ;;
		esac
		tag="enact-bin-84e02671dcf0c45b-cb-e21ae1a1dc65"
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
