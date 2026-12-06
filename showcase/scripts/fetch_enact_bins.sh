#!/usr/bin/env bash
set -euo pipefail
case "$(uname -m)" in
  aarch64|arm64) P=linux-aarch64; S_enact="7ec5ecbdf2b403a51791737046828543cef886a620d5ebf042b2c6b4f4e3499b"; S_enve="d78635dbc6e4b4b53a1513803adc8820bd35a6502cc2b338b48619423d6b155c"; S_loader="44c8ad37bbf888e130d43bc135ab731ce3f283ab13aa90f53d46a93f3fff66e3" ;;
  *) P=linux-x86_64; S_enact="241294178bac72766ce5a660cd29a024afa5839ceb71117a06167b18ead355ed"; S_enve="7180ed5031992354190f1378012af6817391dbe3a61892c9d102c84dbfa05f5a"; S_loader="db5389f3f7c54a3000ecc9d0d1dc62c42a78d2c5c073200168385c275dd2b13c" ;;
esac
tag="enact-bin-efe77d3a5b3b208c"
base="https://github.com/tonky/posthog/releases/download/$tag"
dest="${ENACT_BINARIES_DIR:?}/$P"
mkdir -p "$dest"
bins=(enact enve enact-ebpf-loader)
verify_bins() { printf '%s  %s\n%s  %s\n%s  %s\n' "$S_enact" "$1/enact" "$S_enve" "$1/enve" "$S_loader" "$1/enact-ebpf-loader" | sha256sum -c --quiet -; }
dl() { for b in "${bins[@]}"; do curl -fsSL --retry 4 --retry-all-errors --retry-delay 2 --connect-timeout 20 --max-time 120 "$base/$b-$P" -o "$1/$b$2"; done; }
if [ -n "${ENACT_HOST_CACHE:-}" ] && [ -d "$ENACT_HOST_CACHE" ]; then
  cdir="$ENACT_HOST_CACHE/shared/enact-bin/$tag/$P"
  mkdir -p "$cdir"
  ( flock -x 9
    if [ ! -f "$cdir/.complete" ] || ! verify_bins "$cdir"; then
      rm -f "$cdir/.complete"
      dl "$cdir" .tmp
      for b in "${bins[@]}"; do chmod +x "$cdir/$b.tmp" && mv -f "$cdir/$b.tmp" "$cdir/$b"; done
      verify_bins "$cdir" && touch "$cdir/.complete"
    fi
  ) 9>"$cdir/.lock"
  cp -p "$cdir/enact" "$cdir/enve" "$cdir/enact-ebpf-loader" "$dest/"
else
  dl "$dest" "" && chmod +x "$dest/enact" "$dest/enve" "$dest/enact-ebpf-loader"
fi
verify_bins "$dest"
