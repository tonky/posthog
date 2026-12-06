#!/usr/bin/env bash
set -euo pipefail
case "$(uname -m)" in
  aarch64|arm64) P=linux-aarch64; S_enact="023c7b0c4274beb29d8c05e4ac986e9d21cab4b651a12d5ad734782311476e88"; S_enve="d78635dbc6e4b4b53a1513803adc8820bd35a6502cc2b338b48619423d6b155c"; S_loader="44c8ad37bbf888e130d43bc135ab731ce3f283ab13aa90f53d46a93f3fff66e3" ;;
  *) P=linux-x86_64; S_enact="e9cde06cd9783a862a4443b05fb2081dae38d4a664ffd1a9f9b48680d998b462"; S_enve="7180ed5031992354190f1378012af6817391dbe3a61892c9d102c84dbfa05f5a"; S_loader="15dedcd2963efd514b87626b5ff2fb2c6d03659891b395df911db35688596f30" ;;
esac
tag="enact-bin-4fd084e65d2ffeb1"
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
