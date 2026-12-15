#!/usr/bin/env bash
# ci-actionlint.yml's "Run actionlint", as upstream runs it: every workflow with its
# `parallel:` step groups flattened by upstream's awk script (actionlint 1.7.12 can't parse
# them, and checks their steps once flattened), linted with upstream's config, shellcheck
# reporting errors only (upstream's SHELLCHECK_OPTS).
set -euo pipefail

flat="$(mktemp -d)"
cfg="$(mktemp "${TMPDIR:-/tmp}/actionlint.XXXXXX.yaml")"
trap 'rm -rf "$flat" "$cfg"' EXIT
for workflow in .github/workflows/*.yml .github/workflows/*.yaml; do
    [ -e "$workflow" ] || continue
    # Normalize both upstream `parallel:` blocks and act/enact `background: true` / `- wait:` steps
    # so actionlint 1.7.12 still validates all YAML, expressions, runner labels, and inline shellcheck.
    awk -f .github/scripts/flatten-parallel-steps-for-actionlint.awk "$workflow" \
        | sed -E '/^[[:space:]]*background:[[:space:]]*true[[:space:]]*$/d; s/^([[:space:]]*-[[:space:]]*)wait:[[:space:]]*(.*)$/\1run: "true" # wait: \2/' \
        > "$flat/$(basename "$workflow")"
done
extra_labels="$(
    {
        printf 'tonky-ci\nmac1\nubuntu-26.04\n'
        grep -hoE 'tonky-ci-[a-z0-9-]+' "$flat"/* 2>/dev/null || true
    } | sort -u | tr '\n' ' '
)"
awk -v extra="$extra_labels" '
    { print }
    /^    labels:[[:space:]]*$/ {
        n = split(extra, items, " ")
        for (i = 1; i <= n; i++) {
            if (items[i] != "") print "        - " items[i]
        }
    }
' .github/actionlint.yaml > "$cfg"
# actionlint 1.7.12 writes each `run:` script to shellcheck's StdinPipe via
# io.WriteString BEFORE calling cmd.Start() (process.go:32), deadlocking on any
# single `run:` step >= 64 KiB (e.g. generated `enact-gate` in ci.yml at ~69.5 KiB).
# Partition workflows dynamically: normal workflows run full actionlint+shellcheck;
# any workflow with a single `run:` step >= 60 KiB runs actionlint -shellcheck ""
# (retaining full YAML/expression/label/needs checks) without pipe deadlock.
normal=()
oversized=()
for wf in "$flat"/*; do
    [ -e "$wf" ] || continue
    if awk '
        /^[[:space:]]*run: \|/ {
            match($0, /^[[:space:]]*/); rindent = RLENGTH
            inrun = 1; bytes = 0; next
        }
        inrun {
            if ($0 ~ /^[[:space:]]*$/) { bytes += 1; next }
            match($0, /^[[:space:]]*/)
            if (RLENGTH > rindent) { bytes += length($0) + 1; next }
            if (bytes >= 60000) { found = 1; exit 0 }
            inrun = 0
        }
        END { exit (found || (inrun && bytes >= 60000)) ? 0 : 1 }
    ' "$wf"; then
        oversized+=("$wf")
    else
        normal+=("$wf")
    fi
done
if [ "${#normal[@]}" -gt 0 ]; then
    SHELLCHECK_OPTS=--severity=error actionlint -config-file "$cfg" "${normal[@]}"
fi
if [ "${#oversized[@]}" -gt 0 ]; then
    actionlint -shellcheck "" -config-file "$cfg" "${oversized[@]}"
    # Preserve inline ShellCheck error coverage on oversized workflows via temp files
    # on disk (never StdinPipe), using Actionlint's `${{ ... }}` -> `________` normalization.
    python3 - "${oversized[@]}" <<'PY'
import pathlib, re, shutil, subprocess, sys, tempfile

sc = shutil.which("shellcheck")
if not sc:
    sys.exit("shellcheck not found in PATH")

rc = 0
with tempfile.TemporaryDirectory() as td:
    for wf in sys.argv[1:]:
        lines = pathlib.Path(wf).read_text().splitlines()
        i = 0
        while i < len(lines):
            m = re.match(r"^(\s*)(-\s+)?run:\s*\|[-+]?\s*$", lines[i])
            if not m:
                i += 1
                continue
            indent = len(m.group(1)) + (len(m.group(2)) if m.group(2) else 0)
            start = i + 2
            i += 1
            body = []
            min_ind = None
            while i < len(lines):
                if lines[i].strip() == "":
                    body.append("")
                    i += 1
                    continue
                cur = len(lines[i]) - len(lines[i].lstrip(" "))
                if cur > indent:
                    if min_ind is None or cur < min_ind:
                        min_ind = cur
                    body.append(lines[i])
                    i += 1
                else:
                    break
            stripped = "\n".join(
                l[min_ind:] if min_ind and len(l) >= min_ind else l for l in body
            )
            norm = re.sub(r"\$\{\{[^}]*\}\}", "________", stripped)
            p = pathlib.Path(td) / f"{pathlib.Path(wf).name}_{start}.sh"
            p.write_text(norm + "\n")
            res = subprocess.run(
                [sc, "--norc", "--severity=error", "--shell=bash", str(p)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                sys.stderr.write(f"{wf}:{start}: shellcheck failed:\n{res.stdout}{res.stderr}")
                rc = 1
sys.exit(rc)
PY
fi
