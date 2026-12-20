package replay

pipeline: ci: binaries: {
	dest:   "job_local"
	inputs: []
	semantics_version: 3
	fetch: """
		set -euo pipefail
		case "$(uname -m)" in
		  aarch64|arm64) P=linux-aarch64; S_enact="4e08d40d8e2917a7587077ff04f4047d56675ce1786d0e363d15385d5b08bc61"; S_enve="06d458618850e9393db9209224604308b4b53a67943c2f8b19849012710771d3"; S_loader="354aa10b8117d94df31a68998dfb9a75bc3532680f5619907a761ee2fbfd9721" ;;
		  *) P=linux-x86_64; S_enact="5bafd4b0435c56313fa7b9c6c772fc59591f3374068ba453cfdcaee19e29ed11"; S_enve="02ed1974aa0c3565b38b58d69174825a2f7690153c264ffa41377ed7175bdd6d"; S_loader="d36b6790667ddd1627d3ab768401bac8b6651daafa48181f7ee42b526bd12683" ;;
		esac
		tag="enact-bin-2647f6aa514209b9-cb-a5d71ffc7382"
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
