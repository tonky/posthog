#!/usr/bin/env python3
"""Diff two canonical PostHog boot-surface JSON dumps and classify product locality."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def diff_dict_entries(base: dict[str, Any], head: dict[str, Any]) -> dict[str, Any]:
    added = sorted(k for k in head if k not in base)
    removed = sorted(k for k in base if k not in head)
    changed = sorted(k for k in base if k in head and base[k] != head[k])
    return {"added": added, "removed": removed, "changed": changed}


def diff_list_by_key(
    base: list[dict[str, Any]], head: list[dict[str, Any]], key_fn
) -> dict[str, Any]:
    b_map = {key_fn(x): x for x in base}
    h_map = {key_fn(x): x for x in head}
    return diff_dict_entries(b_map, h_map)


def is_owned_by_product(dotted_or_path: str, product: str) -> bool:
    return (
        dotted_or_path.startswith(f"products.{product}.")
        or dotted_or_path.startswith(f"products/{product}/")
        or dotted_or_path == product
    )


def analyze_compact(base: dict[str, Any], head: dict[str, Any], product: str) -> dict[str, Any]:
    bs = base["surfaces"]
    hs = head["surfaces"]
    surface_diffs: dict[str, Any] = {}
    cross_product_reasons: list[str] = []
    local_changes: list[str] = []

    # 1. URLs (checks both canonical keys AND ordered resolution sequence per 074-sol §2)
    b_urls_obj = bs.get("urls", {})
    h_urls_obj = hs.get("urls", {})
    if (
        b_urls_obj.get("digest") != h_urls_obj.get("digest")
        or b_urls_obj.get("ordered_resolution_digest") != h_urls_obj.get("ordered_resolution_digest")
    ):
        be = b_urls_obj.get("entries", {})
        he = h_urls_obj.get("entries", {})
        d = diff_dict_entries(be, he)
        entries = []
        for kind in ("added", "removed", "changed"):
            for k in d[kind]:
                u = he.get(k) or be.get(k)
                cb = u["callback"]
                owned = is_owned_by_product(cb, product)
                entries.append({"kind": kind, "key": k, "callback": cb, "owned": owned})
                (local_changes if owned else cross_product_reasons).append(f"urls:{kind}:{k} ({cb})")
        order_changed = (
            b_urls_obj.get("ordered_resolution_digest")
            != h_urls_obj.get("ordered_resolution_digest")
        )
        if order_changed and not entries:
            entries.append(
                {
                    "kind": "reordered",
                    "base_ordered_resolution_digest": b_urls_obj.get("ordered_resolution_digest"),
                    "head_ordered_resolution_digest": h_urls_obj.get("ordered_resolution_digest"),
                    "owned": False,
                }
            )
            cross_product_reasons.append("urls:reordered:resolution_order_changed")
        surface_diffs["urls"] = entries

    # 2. OpenAPI
    if bs.get("openapi", {}).get("digest") != hs.get("openapi", {}).get("digest"):
        bo, ho = bs.get("openapi", {}), hs.get("openapi", {})
        oa_diff: dict[str, Any] = {}
        if bo.get("paths") != ho.get("paths"):
            pd = diff_dict_entries(bo.get("paths", {}), ho.get("paths", {}))
            oa_diff["paths"] = pd
            for kind in ("added", "removed", "changed"):
                for p in pd[kind]:
                    if f"/{product}/" in p or p.endswith(f"/{product}"):
                        local_changes.append(f"openapi.paths:{kind}:{p}")
                    else:
                        cross_product_reasons.append(f"openapi.paths:{kind}:{p}")
        if bo.get("components") != ho.get("components"):
            oa_diff["components"] = "changed"
            cross_product_reasons.append("openapi.components:changed")
        if bo.get("other") != ho.get("other"):
            oa_diff["other"] = "changed"
            cross_product_reasons.append("openapi.other:changed")
        surface_diffs["openapi"] = oa_diff

    # 3. Models & Migrations
    if bs.get("models_and_migrations", {}).get("digest") != hs.get("models_and_migrations", {}).get("digest"):
        bm, hm = bs["models_and_migrations"], hs["models_and_migrations"]
        mm_diff: dict[str, Any] = {}
        if bm.get("models") != hm.get("models"):
            md = diff_dict_entries(bm.get("models", {}), hm.get("models", {}))
            mm_diff["models"] = md
            for kind in ("added", "removed", "changed"):
                for k in md[kind]:
                    m = hm["models"].get(k) or bm["models"].get(k)
                    owned = is_owned_by_product(m["class"], product) or m.get("app_label") == product
                    (local_changes if owned else cross_product_reasons).append(f"model:{kind}:{k} ({m['class']})")
        if bm.get("migration_leaf_nodes") != hm.get("migration_leaf_nodes"):
            ld = diff_dict_entries(bm.get("migration_leaf_nodes", {}), hm.get("migration_leaf_nodes", {}))
            mm_diff["migration_leaf_nodes"] = ld
            for k in sorted(set(ld["added"] + ld["removed"] + ld["changed"])):
                (local_changes if k == product else cross_product_reasons).append(f"migration_leaf:{k}")
        if bm.get("max_migration_files") != hm.get("max_migration_files"):
            fd = diff_dict_entries(bm.get("max_migration_files", {}), hm.get("max_migration_files", {}))
            mm_diff["max_migration_files"] = fd
            for k in sorted(set(fd["added"] + fd["removed"] + fd["changed"])):
                (local_changes if is_owned_by_product(k, product) else cross_product_reasons).append(f"max_migration:{k}")
        surface_diffs["models_and_migrations"] = mm_diff

    # 4. Signals
    if bs.get("signals", {}).get("digest") != hs.get("signals", {}).get("digest"):
        be, he = bs["signals"]["entries"], hs["signals"]["entries"]
        sd = diff_dict_entries(be, he)
        surface_diffs["signals"] = sd
        for sig_id in sorted(set(sd["added"] + sd["removed"] + sd["changed"])):
            b_recvs = set(be.get(sig_id, {}).get("receivers", []))
            h_recvs = set(he.get(sig_id, {}).get("receivers", []))
            for r in sorted((h_recvs - b_recvs) | (b_recvs - h_recvs)):
                owned = is_owned_by_product(r, product) or is_owned_by_product(sig_id, product)
                (local_changes if owned else cross_product_reasons).append(f"signal:{sig_id}:{r}")

    # 5. Settings
    if bs.get("settings", {}).get("digest") != hs.get("settings", {}).get("digest"):
        sd = diff_dict_entries(bs["settings"]["entries"], hs["settings"]["entries"])
        surface_diffs["settings"] = sd
        for kind in ("added", "removed", "changed"):
            for k in sd[kind]:
                cross_product_reasons.append(f"settings:{kind}:{k}")

    # 6. Warehouse Sources
    if bs.get("warehouse_sources", {}).get("digest") != hs.get("warehouse_sources", {}).get("digest"):
        be, he = bs["warehouse_sources"]["entries"], hs["warehouse_sources"]["entries"]
        wd = diff_dict_entries(be, he)
        ws_detail: dict[str, Any] = {}
        for kind in ("added", "removed", "changed"):
            for src_id in wd[kind]:
                obj = he.get(src_id) or be.get(src_id)
                cls_path = obj.get("class", "") if isinstance(obj, dict) else ""
                bf = be.get(src_id, {}).get("fields", {})
                hf = he.get(src_id, {}).get("fields", {})
                sub_changed = sorted(sk for sk in set(bf) | set(hf) if bf.get(sk) != hf.get(sk))
                ws_detail[src_id] = {"kind": kind, "class": cls_path, "changed_fields": sub_changed}
                if is_owned_by_product(cls_path, product):
                    local_changes.append(f"warehouse_sources:{kind}:{src_id}({','.join(sub_changed)})")
                else:
                    cross_product_reasons.append(f"warehouse_sources:{kind}:{src_id}({cls_path})")
        surface_diffs["warehouse_sources"] = ws_detail

    # 7. Temporal
    if bs.get("temporal", {}).get("digest") != hs.get("temporal", {}).get("digest"):
        be, he = bs["temporal"]["queues"], hs["temporal"]["queues"]
        td = diff_dict_entries(be, he)
        surface_diffs["temporal"] = td
        for q in sorted(set(td["added"] + td["removed"] + td["changed"])):
            bw = be.get(q, {}).get("workflows", {})
            hw = he.get(q, {}).get("workflows", {})
            ba = be.get(q, {}).get("activities", {})
            ha = he.get(q, {}).get("activities", {})
            for kind, dmap, prefix in (
                ("wf", diff_dict_entries(bw, hw), "temporal.wf"),
                ("act", diff_dict_entries(ba, ha), "temporal.act"),
            ):
                src_b, src_h = (bw, hw) if kind == "wf" else (ba, ha)
                for ch in ("added", "removed"):
                    for k in dmap[ch]:
                        cp = src_h.get(k) or src_b.get(k) or ""
                        (local_changes if is_owned_by_product(cp, product) else cross_product_reasons).append(f"{prefix}:{q}:{ch}:{k}")

    if not surface_diffs:
        classification = "surface-local (identical)"
    elif cross_product_reasons:
        classification = "surface-crosses-products"
    else:
        classification = "surface-local"

    return {
        "format": "compact-entry-hashes-v1",
        "product": product,
        "classification": classification,
        "changed_surfaces": sorted(surface_diffs.keys()),
        "local_changes": local_changes,
        "cross_product_reasons": cross_product_reasons,
        "details": surface_diffs,
    }


def analyze(base_path: Path, head_path: Path, product: str) -> dict[str, Any]:
    base = json.loads(base_path.read_text(encoding="utf-8"))
    head = json.loads(head_path.read_text(encoding="utf-8"))
    if base.get("format") == "compact-entry-hashes-v1" and head.get("format") == "compact-entry-hashes-v1":
        return analyze_compact(base, head, product)

    surface_diffs: dict[str, Any] = {}
    cross_product_reasons: list[str] = []
    local_changes: list[str] = []

    # 1. URLs
    if base.get("urls") != head.get("urls"):
        b_urls = {f"{u['pattern']}|{u['namespace']}|{u['name']}": u for u in base["urls"]}
        h_urls = {f"{u['pattern']}|{u['namespace']}|{u['name']}": u for u in head["urls"]}
        d = diff_dict_entries(b_urls, h_urls)
        entries = []
        for kind in ("added", "removed", "changed"):
            for k in d[kind]:
                u = h_urls.get(k) or b_urls.get(k)
                cb = u["callback"]
                owned = is_owned_by_product(cb, product)
                entries.append({"kind": kind, "key": k, "callback": cb, "owned": owned})
                if owned:
                    local_changes.append(f"urls:{kind}:{u['pattern']} ({cb})")
                else:
                    cross_product_reasons.append(f"urls:{kind}:{u['pattern']} ({cb})")
        surface_diffs["urls"] = entries

    # 2. OpenAPI
    if base.get("openapi") != head.get("openapi"):
        b_oa = base.get("openapi", {})
        h_oa = head.get("openapi", {})
        oa_diff: dict[str, Any] = {}
        top_keys = sorted(set(b_oa.keys()) | set(h_oa.keys()))
        for tk in top_keys:
            if b_oa.get(tk) == h_oa.get(tk):
                continue
            if tk == "paths" and isinstance(b_oa.get(tk), dict) and isinstance(h_oa.get(tk), dict):
                pd = diff_dict_entries(b_oa[tk], h_oa[tk])
                oa_diff["paths"] = pd
                for kind in ("added", "removed", "changed"):
                    for p in pd[kind]:
                        if f"/{product}/" in p or p.endswith(f"/{product}"):
                            local_changes.append(f"openapi.paths:{kind}:{p}")
                        else:
                            cross_product_reasons.append(f"openapi.paths:{kind}:{p}")
            elif tk == "components" and isinstance(b_oa.get(tk), dict) and isinstance(h_oa.get(tk), dict):
                comp_diff = {}
                for ck in sorted(set(b_oa[tk].keys()) | set(h_oa[tk].keys())):
                    if b_oa[tk].get(ck) != h_oa[tk].get(ck):
                        if isinstance(b_oa[tk].get(ck), dict) and isinstance(h_oa[tk].get(ck), dict):
                            cd = diff_dict_entries(b_oa[tk][ck], h_oa[tk][ck])
                            comp_diff[ck] = cd
                            for kind in ("added", "removed", "changed"):
                                for name in cd[kind]:
                                    cross_product_reasons.append(f"openapi.components.{ck}:{kind}:{name}")
                        else:
                            comp_diff[ck] = "changed"
                            cross_product_reasons.append(f"openapi.components.{ck}:changed")
                oa_diff["components"] = comp_diff
            else:
                oa_diff[tk] = "changed"
                cross_product_reasons.append(f"openapi.{tk}:changed")
        surface_diffs["openapi"] = oa_diff

    # 3. Models & Migrations
    if base.get("models_and_migrations") != head.get("models_and_migrations"):
        bm = base["models_and_migrations"]
        hm = head["models_and_migrations"]
        mm_diff: dict[str, Any] = {}

        if bm.get("models") != hm.get("models"):
            b_mod = {f"{m['app_label']}.{m['model_name']}": m for m in bm["models"]}
            h_mod = {f"{m['app_label']}.{m['model_name']}": m for m in hm["models"]}
            md = diff_dict_entries(b_mod, h_mod)
            mm_diff["models"] = md
            for kind in ("added", "removed", "changed"):
                for k in md[kind]:
                    m = h_mod.get(k) or b_mod.get(k)
                    owned = is_owned_by_product(m["class"], product) or m["app_label"] == product
                    if owned:
                        local_changes.append(f"model:{kind}:{k} ({m['class']})")
                    else:
                        cross_product_reasons.append(f"model:{kind}:{k} ({m['class']})")

        if bm.get("migration_leaf_nodes") != hm.get("migration_leaf_nodes"):
            ld = diff_dict_entries(bm["migration_leaf_nodes"], hm["migration_leaf_nodes"])
            mm_diff["migration_leaf_nodes"] = {
                k: {"base": bm["migration_leaf_nodes"].get(k), "head": hm["migration_leaf_nodes"].get(k)}
                for k in sorted(set(ld["added"] + ld["removed"] + ld["changed"]))
            }
            for k in sorted(set(ld["added"] + ld["removed"] + ld["changed"])):
                if k == product:
                    local_changes.append(
                        f"migration_leaf:{k}:{bm['migration_leaf_nodes'].get(k)}->{hm['migration_leaf_nodes'].get(k)}"
                    )
                else:
                    cross_product_reasons.append(f"migration_leaf:{k}")

        if bm.get("max_migration_files") != hm.get("max_migration_files"):
            fd = diff_dict_entries(bm["max_migration_files"], hm["max_migration_files"])
            mm_diff["max_migration_files"] = {
                k: {"base": bm["max_migration_files"].get(k), "head": hm["max_migration_files"].get(k)}
                for k in sorted(set(fd["added"] + fd["removed"] + fd["changed"]))
            }
            for k in sorted(set(fd["added"] + fd["removed"] + fd["changed"])):
                if is_owned_by_product(k, product):
                    local_changes.append(
                        f"max_migration:{k}:{bm['max_migration_files'].get(k)}->{hm['max_migration_files'].get(k)}"
                    )
                else:
                    cross_product_reasons.append(f"max_migration:{k}")

        surface_diffs["models_and_migrations"] = mm_diff

    # 4. Signals
    if base.get("signals") != head.get("signals"):
        sd = diff_dict_entries(base["signals"], head["signals"])
        sig_entries = []
        for sig_id in sorted(set(sd["added"] + sd["removed"] + sd["changed"])):
            b_recvs = {json.dumps(r, sort_keys=True) for r in base["signals"].get(sig_id, [])}
            h_recvs = {json.dumps(r, sort_keys=True) for r in head["signals"].get(sig_id, [])}
            added_r = [json.loads(x) for x in sorted(h_recvs - b_recvs)]
            removed_r = [json.loads(x) for x in sorted(b_recvs - h_recvs)]
            sig_entries.append({"signal": sig_id, "added": added_r, "removed": removed_r})
            for r in added_r + removed_r:
                if is_owned_by_product(r["receiver"], product) or is_owned_by_product(sig_id, product):
                    local_changes.append(f"signal:{sig_id}:{r['receiver']}")
                else:
                    cross_product_reasons.append(f"signal:{sig_id}:{r['receiver']}")
        surface_diffs["signals"] = sig_entries

    # 5. Settings (conservatively always global if changed)
    if base.get("settings") != head.get("settings"):
        sd = diff_dict_entries(base["settings"], head["settings"])
        surface_diffs["settings"] = sd
        for kind in ("added", "removed", "changed"):
            for k in sd[kind]:
                cross_product_reasons.append(f"settings:{kind}:{k}")

    # 6. Warehouse Sources
    if base.get("warehouse_sources") != head.get("warehouse_sources"):
        b_ws = base["warehouse_sources"]
        h_ws = head["warehouse_sources"]
        wd = diff_dict_entries(b_ws, h_ws)
        ws_detail: dict[str, Any] = {}
        for kind in ("added", "removed", "changed"):
            for src_id in wd[kind]:
                obj = h_ws.get(src_id) or b_ws.get(src_id)
                cls_path = obj.get("class", "") if isinstance(obj, dict) else ""
                sub_changed = []
                if kind == "changed" and isinstance(b_ws.get(src_id), dict) and isinstance(h_ws.get(src_id), dict):
                    sub_changed = sorted(
                        sk for sk in set(b_ws[src_id].keys()) | set(h_ws[src_id].keys())
                        if b_ws[src_id].get(sk) != h_ws[src_id].get(sk)
                    )
                ws_detail[src_id] = {"kind": kind, "class": cls_path, "changed_fields": sub_changed}
                if is_owned_by_product(cls_path, product):
                    local_changes.append(f"warehouse_sources:{kind}:{src_id}({','.join(sub_changed)})")
                else:
                    cross_product_reasons.append(f"warehouse_sources:{kind}:{src_id}({cls_path})")
        surface_diffs["warehouse_sources"] = ws_detail

    # 7. Temporal
    if base.get("temporal") != head.get("temporal"):
        b_t = base["temporal"]
        h_t = head["temporal"]
        td = diff_dict_entries(b_t, h_t)
        t_detail: dict[str, Any] = {}
        for q in sorted(set(td["added"] + td["removed"] + td["changed"])):
            b_wf = {f"{w['name']}|{w['class']}": w for w in b_t.get(q, {}).get("workflows", [])}
            h_wf = {f"{w['name']}|{w['class']}": w for w in h_t.get(q, {}).get("workflows", [])}
            b_ac = {f"{a['name']}|{a['callable']}": a for a in b_t.get(q, {}).get("activities", [])}
            h_ac = {f"{a['name']}|{a['callable']}": a for a in h_t.get(q, {}).get("activities", [])}
            wf_d = diff_dict_entries(b_wf, h_wf)
            ac_d = diff_dict_entries(b_ac, h_ac)
            t_detail[q] = {"workflows": wf_d, "activities": ac_d}
            for kind in ("added", "removed"):
                for k in wf_d[kind]:
                    cls_path = (h_wf.get(k) or b_wf.get(k))["class"]
                    if is_owned_by_product(cls_path, product):
                        local_changes.append(f"temporal.wf:{q}:{kind}:{k}")
                    else:
                        cross_product_reasons.append(f"temporal.wf:{q}:{kind}:{k}")
                for k in ac_d[kind]:
                    cb_path = (h_ac.get(k) or b_ac.get(k))["callable"]
                    if is_owned_by_product(cb_path, product):
                        local_changes.append(f"temporal.act:{q}:{kind}:{k}")
                    else:
                        cross_product_reasons.append(f"temporal.act:{q}:{kind}:{k}")
        surface_diffs["temporal"] = t_detail

    if not surface_diffs:
        classification = "surface-local (identical)"
    elif cross_product_reasons:
        classification = "surface-crosses-products"
    else:
        classification = "surface-local"

    return {
        "product": product,
        "classification": classification,
        "changed_surfaces": sorted(surface_diffs.keys()),
        "local_changes": local_changes,
        "cross_product_reasons": cross_product_reasons,
        "details": surface_diffs,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--head", required=True, type=Path)
    parser.add_argument("--product", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    res = analyze(args.base, args.head, args.product)
    args.out.write_text(json.dumps(res, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"DIFF product={args.product} class={res['classification']} "
        f"surfaces={res['changed_surfaces']} local={len(res['local_changes'])} "
        f"cross={len(res['cross_product_reasons'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
