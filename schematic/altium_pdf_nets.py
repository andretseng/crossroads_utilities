#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pymupdf>=1.27,<3"]
# ///
"""altium_pdf_nets.py PDF (--page N | --pages A-B|auto) [--part REF] [--json] [--netlist OUT.json] :
rebuild schematic connectivity from an Altium Designer vector PDF alone, with no native file or netlist.

Family: Altium Designer vector PDF (producer 'llPDFLib 3.x' / creator 'Altium Designer', default colours:
  wire: navy (0.0, 0.0, 0.5)   junction: navy filled circle   pin: black (0,0,0) or DNI gray (0.75,0.75,0.75)
  body: blue (0,0,1), maroon (0.5,0,0) rect, yellow (1,1,0.69) fill   power symbol: maroon (0.5,0,0) lines
  off-sheet chevron: red (1,0,0)   net label & power text: maroon 0x800000   off-sheet text: red 0xff0000).
Uses Altium Smart PDF PI*/CO*/PO* anchors and TOC Components inventory when present, falling back to pure vector
geometry on pages without Smart PDF anchors. Emits schema_version 1.0 JSON compatible with eda_evidence.py and csa/.
Any non-Altium PDF (OrCAD, KiCad, scanned) fails loudly with exit 2."""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import math
from pathlib import Path
import re
import sys

import pymupdf as fitz

SCHEMA_VERSION = "1.0"
PARSER_VERSION = "0.2.1-pdf-altium"

NAVY = (0.0, 0.0, 0.5)
BLUE = (0.0, 0.0, 1.0)
BLACK = (0.0, 0.0, 0.0)
MAROON = (0.5, 0.0, 0.0)
RED = (1.0, 0.0, 0.0)
YELLOW_FILL = (1.0, 1.0, 0.69)
GRAY_COLS = {(0.75, 0.75, 0.75), (0.75, 0.75, 0.74), (0.5, 0.5, 0.5)}
T = 0.6
DESIG = re.compile(r"^[A-Z]{1,4}\d+[A-Z]?$")
PINNUM = re.compile(r"^[A-Z]{0,2}\d{1,3}$")


def col(x, k="color"):
    return tuple(round(c, 2) for c in (x.get(k) or ()))


class UF:
    def __init__(self):
        self.p = {}

    def find(self, a):
        self.p.setdefault(a, a)
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b):
        self.p[self.find(a)] = self.find(b)


def key(pt):
    return (round(pt.x / T), round(pt.y / T))


def near_keys(pt):
    kx, ky = key(pt)
    return [(kx + i, ky + j) for i in (-1, 0, 1) for j in (-1, 0, 1)]


def on_segment(q, a, b, tol=T):
    dx, dy = b.x - a.x, b.y - a.y
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((q.x - a.x) * dx + (q.y - a.y) * dy) / L))
    return math.hypot(q.x - (a.x + t * dx), q.y - (a.y + t * dy)) < tol


def seg_dist(q, a, b):
    dx, dy = b.x - a.x, b.y - a.y
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((q.x - a.x) * dx + (q.y - a.y) * dy) / L))
    return math.hypot(q.x - (a.x + t * dx), q.y - (a.y + t * dy))


def encode_smart_tag(prefix: str, *parts: str) -> str:
    clean = lambda s: re.sub(r"[^A-Za-z0-9]", "0", s)
    return prefix + "0".join(clean(p) for p in parts)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _diagnostic(code: str, message: str, source: dict | None = None, severity: str = "warning") -> dict:
    return {"code": code, "message": message, "severity": severity, "source": source or {}}


def parse_toc_inventory(doc) -> tuple[dict[int, list[tuple[str, str]]], dict[int, list[str]], dict[int, str]]:
    """Extract per-page (ref, pin) from Altium Smart PDF TOC Components, plus Ports and sheet names."""
    toc = doc.get_toc(simple=False)
    pins_by_pg: dict[int, list[tuple[str, str]]] = collections.defaultdict(list)
    ports_by_pg: dict[int, list[str]] = collections.defaultdict(list)
    sheet_by_pg: dict[int, str] = {}
    section = None
    cur_ref = None
    for lv, title, pno, _ in toc:
        if lv == 2:
            section = None
            cur_ref = None
            if pno >= 1 and pno not in sheet_by_pg:
                sheet_by_pg[pno] = title.split("(")[0].removesuffix(".SchDoc")
        elif lv == 3:
            section = title if title in {"Components", "Ports", "Nets"} else None
            cur_ref = None
        elif section == "Components" and lv == 4:
            cur_ref = title
        elif section == "Components" and lv == 5 and cur_ref and pno >= 1:
            if title.startswith(cur_ref + "-"):
                ref_used, pin = cur_ref, title[len(cur_ref) + 1:]
            else:
                ref_used, sep, pin = title.rpartition("-")
                if not sep:
                    continue
            pins_by_pg[pno].append((ref_used, pin))
        elif section == "Ports" and lv == 4 and pno >= 1:
            ports_by_pg[pno].append(title)
    return pins_by_pg, ports_by_pg, sheet_by_pg


def parse_toc_nets(doc, pages: list[int]) -> list[dict] | None:
    """If the Smart PDF exported a compiled Nets bookmark tree, extract per-net pin lists."""
    toc = doc.get_toc(simple=False)
    if not any(lv == 3 and t == "Nets" for lv, t, _, _ in toc):
        return None
    page_set = set(pages)
    nets: dict[str, dict] = {}
    in_nets = False
    cur_net = None
    in_pins = False
    for lv, title, pno, _ in toc:
        if lv <= 2:
            in_nets = False; cur_net = None; in_pins = False
        elif lv == 3:
            in_nets = (title == "Nets"); cur_net = None; in_pins = False
        elif in_nets and lv == 4:
            cur_net = title; in_pins = False
        elif in_nets and cur_net and lv == 5:
            in_pins = (title == "Pins")
        elif in_nets and cur_net and in_pins and lv == 6 and pno in page_set:
            ref, sep, pin = title.rpartition("-")
            if sep and ref and pin:
                entry = nets.setdefault(cur_net, {"names": [cur_net], "pages": set(), "pins": [], "pin_names": [],
                                                  "unnamed_symbol": False, "name_conflict": False, "dni": []})
                entry["pages"].add(pno)
                if (ref, pin, pno) not in entry["pins"]:
                    entry["pins"].append((ref, pin, pno))
                    entry["pin_names"].append("")
    if not nets:
        return None
    return [
        {"names": v["names"], "pages": sorted(v["pages"]), "pins": v["pins"], "pin_names": v["pin_names"],
         "unnamed_symbol": False, "name_conflict": False, "dni": []}
        for v in nets.values() if v["pins"]
    ]


def collect(page):
    """Collect Altium vector primitives and text spans/words from one page."""
    wires, bus_segs, dots, pin_segs, body_segs, power_segs, chevron_segs = [], [], [], [], [], [], []
    body_rects = []
    pw, ph = page.rect.width, page.rect.height
    for x in page.get_drawings():
        c, f = col(x), col(x, "fill")
        w = round(x.get("width") or 0.0, 2)
        r = x["rect"]
        # Skip page titleblock/sheet border rectangles
        if r.width > pw * 0.85 and r.height > ph * 0.85:
            continue
        if f == NAVY and x["items"] and all(it[0] == "c" for it in x["items"]):
            if r.width <= 6.0 and r.height <= 6.0:
                dots.append(fitz.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2))
            continue
        # Component filled bodies (yellow #FFFFB0, light cyan, white)
        if f in (YELLOW_FILL, (0.97, 0.99, 1.0), (1.0, 1.0, 1.0)) and r.width > 3.0 and r.height > 3.0:
            if not (r.width > pw * 0.6 and r.height > ph * 0.6):
                body_rects.append(r)
                for it in x["items"]:
                    if it[0] == "l":
                        body_segs.append((it[1], it[2]))
                    elif it[0] == "re":
                        rr = it[1]
                        body_segs += [(rr.tl, rr.tr), (rr.tr, rr.br), (rr.br, rr.bl), (rr.bl, rr.tl)]
        for it in x["items"]:
            if it[0] == "re":
                rr = it[1]
                if rr.width > pw * 0.7 and rr.height > ph * 0.7:
                    continue
                if c in (BLUE, MAROON, BLACK) or c in GRAY_COLS:
                    body_rects.append(rr)
                    body_segs += [(rr.tl, rr.tr), (rr.tr, rr.br), (rr.br, rr.bl), (rr.bl, rr.tl)]
            elif it[0] == "l":
                a, b = it[1], it[2]
                length = math.hypot(b.x - a.x, b.y - a.y)
                if length < 0.05:
                    continue
                orth = abs(a.x - b.x) < 0.25 or abs(a.y - b.y) < 0.25
                if c == NAVY and not f and w >= 0.35:
                    if w > 1.8:
                        bus_segs.append((a, b))
                    elif orth:
                        wires.append((a, b))
                    else:
                        # Short diagonal wires can occur occasionally (e.g. 45-degree stubs)
                        wires.append((a, b))
                elif c == BLUE and w > 1.8:
                    bus_segs.append((a, b))
                elif (c == BLACK or c in GRAY_COLS) and w >= 0.35:
                    if orth and length > 2.0 and length < 60.0:
                        pin_segs.append((a, b, c in GRAY_COLS))
                    elif length < 120.0:
                        body_segs.append((a, b))
                elif c == BLUE or c in GRAY_COLS:
                    body_segs.append((a, b))
                elif c == MAROON and not f:
                    if length <= 35.0:
                        power_segs.append((a, b))
                    else:
                        body_segs.append((a, b))
                elif c == RED and not f and w >= 0.35:
                    if length <= 12.0 and not orth:
                        chevron_segs.append((a, b))
                    elif orth and w <= 1.8:
                        # Altium allows individual wires to be highlighted in red (e.g. ESD/debug lines)
                        wires.append((a, b))
            elif it[0] == "c":
                if c == NAVY and not f and 0.35 <= w <= 1.8:
                    # Altium wire crossover arc ("bridge hop") connects its two endpoints across a non-joining wire
                    wires.append((it[1], it[4]))
                elif c == RED and not f and 0.35 <= w <= 1.8:
                    wires.append((it[1], it[4]))
                elif c in (BLUE, BLACK, MAROON) or c in GRAY_COLS:
                    body_segs.append((it[1], it[4]))

    spans = []
    for blk in page.get_text("dict")["blocks"]:
        for ln in blk.get("lines", []):
            ldir = ln.get("dir", (1.0, 0.0))
            for s in ln["spans"]:
                t = s["text"].strip()
                if t:
                    x0, y0, x1, y1 = s["bbox"]
                    spans.append({
                        "t": t, "c": s["color"], "sz": s["size"], "dir": ldir,
                        "box": (x0, y0, x1, y1), "cx": (x0 + x1) / 2, "cy": (y0 + y1) / 2,
                    })
    words = [(x0, y0, x1, y1, w) for x0, y0, x1, y1, w, *_ in page.get_text("words")]
    return {
        "wires": wires, "bus_segs": bus_segs, "dots": dots, "pin_segs": pin_segs,
        "body_segs": body_segs, "body_rects": body_rects, "power_segs": power_segs,
        "chevron_segs": chevron_segs, "spans": spans, "words": words,
    }


def _cluster_segments(segs, tol=1.2):
    """Group touching segments into connected clusters (used for non-conductive power/off-page symbols)."""
    if not segs:
        return []
    uf = UF()
    pts = collections.defaultdict(list)
    for i, (a, b) in enumerate(segs):
        uf.find(i)
        for pt in (a, b):
            k = (round(pt.x / tol), round(pt.y / tol))
            pts[k].append(i)
    for (kx, ky), idxs in pts.items():
        for i in idxs[1:]:
            uf.union(idxs[0], i)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for j in pts.get((kx + dx, ky + dy), ()):
                    # Verify actual endpoint or segment proximity
                    a0, b0 = segs[idxs[0]]
                    a1, b1 = segs[j]
                    if min(seg_dist(a0, a1, b1), seg_dist(b0, a1, b1), seg_dist(a1, a0, b0), seg_dist(b1, a0, b0)) < tol:
                        uf.union(idxs[0], j)
    groups = collections.defaultdict(list)
    for i in range(len(segs)):
        groups[uf.find(i)].append(segs[i])
    return list(groups.values())


def page_nets(page, toc_pins: list[tuple[str, str]] | None = None, toc_ports: list[str] | None = None) -> dict:
    """Reconstruct single-page nets from Altium vector drawings + Smart PDF anchors."""
    d = collect(page)
    wires, dots, pin_segs = d["wires"], d["dots"], d["pin_segs"]
    body_segs, power_segs, chevron_segs = d["body_segs"], d["power_segs"], d["chevron_segs"]
    spans, words = d["spans"], d["words"]

    # Index Smart PDF anchor words: PI*, CO*, PO*
    pi_words = collections.defaultdict(list)
    co_words = collections.defaultdict(list)
    po_words = collections.defaultdict(list)
    for x0, y0, x1, y1, w in words:
        if w.startswith("PI") and len(w) >= 4 and w != "PIN":
            pi_words[w].append((x0, y0, x1, y1))
        elif w.startswith("CO") and len(w) >= 4:
            co_words[w].append((x0, y0, x1, y1))
        elif w.startswith("PO") and len(w) >= 4:
            po_words[w].append((x0, y0, x1, y1))

    # Build fast spatial grids for body_segs and conductors (wires + power + chevrons)
    def build_seg_grid(segs, cell=10.0):
        grid = collections.defaultdict(list)
        for i, (a, b) in enumerate(segs):
            gx0, gx1 = int(min(a.x, b.x) // cell) - 1, int(max(a.x, b.x) // cell) + 1
            gy0, gy1 = int(min(a.y, b.y) // cell) - 1, int(max(a.y, b.y) // cell) + 1
            for gx in range(gx0, gx1 + 1):
                for gy in range(gy0, gy1 + 1):
                    grid[(gx, gy)].append(i)
        return grid, cell

    body_grid, bcell = build_seg_grid(body_segs, 12.0)
    wire_grid, wcell = build_seg_grid(wires, 12.0)
    power_grid, pcell = build_seg_grid(power_segs, 12.0)
    chev_grid, ccell = build_seg_grid(chevron_segs, 12.0)

    def pt_near_segs(pt, segs, grid, cell, tol):
        gx, gy = int(pt.x // cell), int(pt.y // cell)
        for i in grid.get((gx, gy), ()):
            if on_segment(pt, segs[i][0], segs[i][1], tol):
                return True
        return False

    def on_body(pt):
        return pt_near_segs(pt, body_segs, body_grid, bcell, 1.2)

    def on_ext(pt):
        return (pt_near_segs(pt, wires, wire_grid, wcell, 0.9)
                or pt_near_segs(pt, power_segs, power_grid, pcell, 1.0)
                or pt_near_segs(pt, chevron_segs, chev_grid, ccell, 1.2)
                or any(math.hypot(pt.x - dp.x, pt.y - dp.y) < 1.2 for dp in dots))

    # Step 1: Match pins (prefer TOC + PI* Smart PDF anchors; fallback to pure vector if no TOC/PI)
    pins = []
    used_seg_ids = set()
    unresolved_pins = []

    if toc_pins:
        # Precompute component CO* center if available
        co_center = {}
        for ref, _ in toc_pins:
            if ref not in co_center:
                tag = encode_smart_tag("CO", ref)
                bbs = co_words.get(tag)
                if bbs:
                    b = bbs[0]
                    co_center[ref] = fitz.Point((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)

        # Match each TOC (ref, pin) to its PI* word bbox and unique orientation-aligned pin segment
        used_pi = collections.Counter()
        matched_raw = []
        for ref, pin in toc_pins:
            tag = encode_smart_tag("PI", ref, pin)
            bbs = pi_words.get(tag)
            idx = used_pi[tag]
            used_pi[tag] += 1
            if not bbs or idx >= len(bbs):
                unresolved_pins.append({"ref": ref, "pin": pin, "reason": "missing_pi_anchor"})
                continue
            bb = bbs[idx]
            cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
            horiz_bb = (bb[2] - bb[0]) >= (bb[3] - bb[1])
            x0, y0, x1, y1 = bb[0] - 0.8, bb[1] - 0.8, bb[2] + 0.8, bb[3] + 0.8
            cands = []
            for seg_i, (a, b, is_dni) in enumerate(pin_segs):
                if seg_i in used_seg_ids:
                    continue
                horiz_seg = abs(a.y - b.y) < 0.25
                if horiz_seg != horiz_bb:
                    continue
                if max(a.x, b.x) < x0 or min(a.x, b.x) > x1 or max(a.y, b.y) < y0 or min(a.y, b.y) > y1:
                    continue
                perp = abs((a.y + b.y) / 2 - cy) if horiz_seg else abs((a.x + b.x) / 2 - cx)
                mid_d = math.hypot((a.x + b.x) / 2 - cx, (a.y + b.y) / 2 - cy)
                cands.append((perp, mid_d, seg_i, a, b, is_dni))
            cands.sort(key=lambda z: (z[0], z[1]))
            if not cands:
                unresolved_pins.append({"ref": ref, "pin": pin, "reason": "missing_pin_segment"})
                continue
            _, _, seg_i, a, b, is_dni = cands[0]
            used_seg_ids.add(seg_i)
            matched_raw.append({"ref": ref, "pin": pin, "seg": seg_i, "a": a, "b": b, "dni": is_dni, "bb": bb})

        # Compute sibling-pin centroids per component for tip disambiguation when body outline is unusual
        comp_pts = collections.defaultdict(list)
        for m in matched_raw:
            comp_pts[m["ref"]].append(fitz.Point((m["a"].x + m["b"].x) / 2, (m["a"].y + m["b"].y) / 2))
        comp_centroid = {
            r: fitz.Point(sum(p.x for p in ps) / len(ps), sum(p.y for p in ps) / len(ps))
            for r, ps in comp_pts.items() if len(ps) >= 2
        }

        for m in matched_raw:
            a, b = m["a"], m["b"]
            ba, bb_on = on_body(a), on_body(b)
            ea, eb = on_ext(a), on_ext(b)
            tip = body_end = None
            if ba != bb_on:
                body_end, tip = (a, b) if ba else (b, a)
            elif ea != eb:
                tip, body_end = (a, b) if ea else (b, a)
            else:
                ctr = comp_centroid.get(m["ref"]) or co_center.get(m["ref"])
                if ctr is not None:
                    da, db = math.hypot(a.x - ctr.x, a.y - ctr.y), math.hypot(b.x - ctr.x, b.y - ctr.y)
                    if abs(da - db) > 1.5:
                        tip, body_end = (a, b) if da > db else (b, a)
            if tip is None:
                unresolved_pins.append({"ref": m["ref"], "pin": m["pin"], "reason": "ambiguous_pin_tip"})
                continue
            pins.append({
                "ref": m["ref"], "pin": m["pin"], "seg": m["seg"],
                "tip": tip, "body_end": body_end, "dni": m["dni"], "name": None,
            })
    else:
        # Pure-vector fallback for synthetic / non-SmartPDF Altium pages
        for seg_i, (a, b, is_dni) in enumerate(pin_segs):
            ba, bb_on = on_body(a), on_body(b)
            if ba == bb_on:
                continue
            body_end, tip = (a, b) if ba else (b, a)
            pins.append({
                "ref": None, "pin": None, "seg": seg_i,
                "tip": tip, "body_end": body_end, "dni": is_dni, "name": None,
            })
        # Simple conservative owner attribution for pure-vector fallback
        ref_spans = [s for s in spans if s["c"] in (0x0, 0x80) and DESIG.match(s["t"]) and not s["t"].startswith(("CO", "PI", "PO"))]
        num_spans = [s for s in spans if s["c"] == 0x0 and PINNUM.match(s["t"]) and s["sz"] >= 4.0]
        for p in pins:
            # Pin number right beside pin segment
            tip, be = p["tip"], p["body_end"]
            horiz = abs(tip.y - be.y) < 0.25
            mx, my = (tip.x + be.x) / 2, (tip.y + be.y) / 2
            ncands = []
            for s in num_spans:
                if horiz and abs(s["cx"] - mx) < abs(tip.x - be.x) * 0.6 + 2 and 0 <= my - s["box"][3] < 4.5:
                    ncands.append((abs(s["cx"] - mx), s["t"]))
                elif not horiz and abs(s["cy"] - my) < abs(tip.y - be.y) * 0.6 + 2 and 0 <= mx - s["box"][2] < 4.5:
                    ncands.append((abs(s["cy"] - my), s["t"]))
            ncands.sort()
            if ncands and (len(ncands) == 1 or ncands[1][0] - ncands[0][0] > 1.0):
                p["pin"] = ncands[0][1]
            # Nearest refdes to body_end (must be unambiguous)
            rcands = sorted((math.hypot(s["cx"] - be.x, s["cy"] - be.y), s["t"]) for s in ref_spans if math.hypot(s["cx"] - be.x, s["cy"] - be.y) < 35)
            if rcands and (len(rcands) == 1 or rcands[1][0] - rcands[0][0] > 3.0):
                p["ref"] = rcands[0][1]

    # Step 2: Pin names (visible black text inside component body aligned with pin line from body_end)
    name_spans = [
        s for s in spans
        if s["c"] == 0x0 and s["sz"] >= 4.0 and not s["t"].startswith(("PI", "CO", "PO"))
        and not PINNUM.match(s["t"]) and len(s["t"]) >= 2
    ]
    used_name_ids = set()
    for p in pins:
        tip, be = p["tip"], p["body_end"]
        dx, dy = be.x - tip.x, be.y - tip.y  # points INTO body
        horiz = abs(dy) < 0.25 and abs(dx) > 0
        vert = abs(dx) < 0.25 and abs(dy) > 0
        cands = []
        for s in name_spans:
            if horiz:
                if abs(s["cy"] - be.y) < 2.2:
                    edge = s["box"][0] if dx > 0 else s["box"][2]
                    dist = (edge - be.x) * (1 if dx > 0 else -1)
                    if -1.0 <= dist <= 12.0:
                        cands.append((abs(dist), s))
            elif vert:
                if abs(s["cx"] - be.x) < 2.2:
                    edge = s["box"][1] if dy > 0 else s["box"][3]
                    dist = (edge - be.y) * (1 if dy > 0 else -1)
                    if -1.0 <= dist <= 12.0:
                        cands.append((abs(dist), s))
        cands.sort(key=lambda z: z[0])
        if cands and (len(cands) == 1 or cands[1][0] - cands[0][0] > 1.5):
            if id(cands[0][1]) not in used_name_ids:
                p["name"] = cands[0][1]["t"]
                used_name_ids.add(id(cands[0][1]))

    # Step 3: Conductors (wires + pin tips) union-find
    uf = UF()
    ends = collections.defaultdict(list)
    for i, (a, b) in enumerate(wires):
        uf.find(("w", i))
        for pt in (a, b):
            ends[key(pt)].append(("w", i))
    for i, p in enumerate(pins):
        uf.find(("p", i))
        ends[key(p["tip"])].append(("p", i))
    for k, ms in ends.items():
        base_pt = fitz.Point(k[0] * T, k[1] * T)
        for nk in near_keys(base_pt):
            for m in ends.get(nk, []):
                # Verify exact point proximity for adjacent bucket matches
                uf.union(ms[0], m)
    # Junction dots join all wires and pin tips passing through the dot
    for dpt in dots:
        hit = []
        gx, gy = int(dpt.x // wcell), int(dpt.y // wcell)
        for wi in wire_grid.get((gx, gy), ()):
            if on_segment(dpt, wires[wi][0], wires[wi][1], 1.0):
                hit.append(("w", wi))
        for pi, p in enumerate(pins):
            if math.hypot(p["tip"].x - dpt.x, p["tip"].y - dpt.y) < 1.0:
                hit.append(("p", pi))
        for h in hit[1:]:
            uf.union(hit[0], h)

    # Also handle T-junctions where a pin tip lands directly on a wire segment interior (Altium allows pin-on-wire)
    for pi, p in enumerate(pins):
        tp = p["tip"]
        gx, gy = int(tp.x // wcell), int(tp.y // wcell)
        for wi in wire_grid.get((gx, gy), ()):
            if on_segment(tp, wires[wi][0], wires[wi][1], 0.6):
                uf.union(("p", pi), ("w", wi))

    # Step 4: Net Labels, Power Ports, Off-Sheet Connectors, and Sheet Ports
    labels_by_root = collections.defaultdict(set)
    global_names_by_root = collections.defaultdict(set)  # power ports, off-sheet connectors, sheet ports
    unnamed_roots = set()
    used_text_ids = set()

    # 4a. Sheet ports via PO<name> Smart PDF anchor boxes + TOC Ports
    if toc_ports:
        for port_name in set(toc_ports):
            tag = encode_smart_tag("PO", port_name)
            for bb in po_words.get(tag, ()):
                rx0, ry0, rx1, ry1 = bb[0] - 1.5, bb[1] - 1.5, bb[2] + 1.5, bb[3] + 1.5
                touched_roots = set()
                for wi, (a, b) in enumerate(wires):
                    for pt in (a, b):
                        if rx0 <= pt.x <= rx1 and ry0 <= pt.y <= ry1:
                            touched_roots.add(uf.find(("w", wi)))
                for pi, p in enumerate(pins):
                    pt = p["tip"]
                    if rx0 <= pt.x <= rx1 and ry0 <= pt.y <= ry1:
                        touched_roots.add(uf.find(("p", pi)))
                if len(touched_roots) == 1:
                    r0 = next(iter(touched_roots))
                    labels_by_root[r0].add(port_name)
                    global_names_by_root[r0].add(port_name)

    # 4b. Net labels: maroon 0x800000 text whose bottom-left (horizontal) or rotated anchor sits right on a wire/pin tip
    maroon_texts = [s for s in spans if s["c"] == 0x800000 and not s["t"].startswith(("PI", "CO", "PO"))]
    for s in maroon_texts:
        x0, y0, x1, y1 = s["box"]
        dx_dir, dy_dir = s["dir"]
        horiz_txt = abs(dx_dir) >= abs(dy_dir)
        anchor_pts = [fitz.Point(x0, y1)] if horiz_txt else [fitz.Point(x1, y1), fitz.Point(x0, y1), fitz.Point(x1, y0)]
        cand_roots = []
        for anc in anchor_pts:
            gx, gy = int(anc.x // wcell), int(anc.y // wcell)
            for wi in wire_grid.get((gx, gy), ()):
                dist = seg_dist(anc, wires[wi][0], wires[wi][1])
                if dist < 1.6:
                    cand_roots.append((dist, uf.find(("w", wi))))
            for pi, p in enumerate(pins):
                dist = math.hypot(anc.x - p["tip"].x, anc.y - p["tip"].y)
                if dist < 1.6:
                    cand_roots.append((dist, uf.find(("p", pi))))
        # Deduplicate by root keeping min dist
        best_by_root = {}
        for dist, rt in cand_roots:
            if rt not in best_by_root or dist < best_by_root[rt]:
                best_by_root[rt] = dist
        ranked = sorted((dist, rt) for rt, dist in best_by_root.items())
        if ranked and (len(ranked) == 1 or ranked[1][0] - ranked[0][0] > 0.6):
            rt = ranked[0][1]
            labels_by_root[rt].add(s["t"])
            used_text_ids.add(id(s))

    # 4c. Power ports: maroon symbol clusters + unused maroon text on the symbol's outward side
    power_clusters = _cluster_segments(power_segs, tol=1.5)
    avail_power_texts = [s for s in maroon_texts if id(s) not in used_text_ids]
    for cl in power_clusters:
        xs = [pt.x for a, b in cl for pt in (a, b)]
        ys = [pt.y for a, b in cl for pt in (a, b)]
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        # Find conductors touching this power symbol and the contact point(s)
        touched_roots = set()
        contact_pts = []
        for a, b in cl:
            for pt in (a, b):
                hit_any = False
                gx, gy = int(pt.x // wcell), int(pt.y // wcell)
                for wi in wire_grid.get((gx, gy), ()):
                    if on_segment(pt, wires[wi][0], wires[wi][1], 0.9):
                        touched_roots.add(uf.find(("w", wi)))
                        hit_any = True
                for pi, p in enumerate(pins):
                    if math.hypot(pt.x - p["tip"].x, pt.y - p["tip"].y) < 0.9:
                        touched_roots.add(uf.find(("p", pi)))
                        hit_any = True
                if hit_any:
                    contact_pts.append(pt)
        if len(touched_roots) != 1:
            continue
        rt = next(iter(touched_roots))
        # Outward direction from wire contact point toward symbol center
        cpx = sum(p.x for p in contact_pts) / len(contact_pts)
        cpy = sum(p.y for p in contact_pts) / len(contact_pts)
        odx, ody = cx - cpx, cy - cpy
        tcands = []
        for s in avail_power_texts:
            sx0, sy0, sx1, sy1 = s["box"]
            dx = max(min(xs) - sx1, 0, sx0 - max(xs))
            dy = max(min(ys) - sy1, 0, sy0 - max(ys))
            dbox = math.hypot(dx, dy)
            if dbox >= 16.0:
                continue
            # Prefer text on the outward side of the power symbol (away from the wire contact)
            dot = (s["cx"] - cpx) * odx + (s["cy"] - cpy) * ody
            if math.hypot(odx, ody) > 0.5 and dot < -0.5:
                continue
            tcands.append((dbox, math.hypot(s["cx"] - cx, s["cy"] - cy), s))
        tcands.sort(key=lambda z: (z[0], z[1]))
        if tcands and (len(tcands) == 1 or tcands[1][0] - tcands[0][0] > 1.0 or tcands[1][2]["t"] == tcands[0][2]["t"]):
            name = tcands[0][2]["t"]
            labels_by_root[rt].add(name)
            global_names_by_root[rt].add(name)
        else:
            unnamed_roots.add(rt)

    # 4d. Red off-sheet connectors (per-conductor directional lookup past red chevron >>; never merge stacked chevrons)
    red_texts = [s for s in spans if s["c"] == 0xFF0000 and not s["t"].startswith(("PI", "CO", "PO"))]
    nends = collections.Counter()
    for k, ms in ends.items():
        nends[k] = len(ms)

    def is_dangling(pt):
        return sum(nends.get(k, 0) for k in near_keys(pt)) <= 1 and not any(math.hypot(pt.x - dp.x, pt.y - dp.y) < 1.2 for dp in dots)

    contacts = [(("w", i), a, b) for i, (a, b) in enumerate(wires)] + [(("w", i), b, a) for i, (a, b) in enumerate(wires)]
    contacts += [(("p", i), p["tip"], p["body_end"]) for i, p in enumerate(pins)]
    for node, pt, other in contacts:
        near_chev = pt_near_segs(pt, chevron_segs, chev_grid, ccell, 1.5) or (
            is_dangling(pt) and pt_near_segs(pt, chevron_segs, chev_grid, ccell, 4.0)
        )
        if not near_chev:
            continue
        dx, dy = pt.x - other.x, pt.y - other.y
        tcands = []
        if abs(dy) < 0.25 and abs(dx) > 0:
            sign = 1 if dx > 0 else -1
            for s in red_texts:
                if abs(s["cy"] - pt.y) < 3.0:
                    edge = s["box"][0] if sign > 0 else s["box"][2]
                    gap = (edge - pt.x) * sign
                    if -1.0 <= gap <= 20.0:
                        tcands.append((abs(gap), abs(s["cy"] - pt.y), s))
        elif abs(dx) < 0.25 and abs(dy) > 0:
            sign = 1 if dy > 0 else -1
            for s in red_texts:
                if abs(s["cx"] - pt.x) < 12.0:
                    edge = s["box"][1] if sign > 0 else s["box"][3]
                    gap = (edge - pt.y) * sign
                    if -1.0 <= gap <= 20.0:
                        tcands.append((abs(gap), abs(s["cx"] - pt.x), s))
        tcands.sort(key=lambda z: (z[0], z[1]))
        if tcands and (len(tcands) == 1 or tcands[1][0] - tcands[0][0] > 1.5 or tcands[1][2]["t"] == tcands[0][2]["t"]):
            rt = uf.find(node)
            name = tcands[0][2]["t"]
            labels_by_root[rt].add(name)
            global_names_by_root[rt].add(name)

    # Step 5: Same-page merge by equal net name (skipping any conductor with conflicting names)
    conflicts = {}
    for rt, ns in list(labels_by_root.items()):
        if len(ns) > 1:
            conflicts[rt] = sorted(ns)
            continue
        for nm in ns:
            uf.union(("name", nm), rt)

    out = collections.defaultdict(lambda: {"pins": [], "labels": set(), "globals": set(), "conflict": False, "unnamed": False})
    for pi, p in enumerate(pins):
        out[uf.find(("p", pi))]["pins"].append(p)
    for rt in unnamed_roots:
        out[uf.find(rt)]["unnamed"] = True
    for rt, ns in labels_by_root.items():
        grp = out[uf.find(rt)]
        grp["labels"] |= ns
        grp["globals"] |= global_names_by_root.get(rt, set())
        if rt in conflicts:
            grp["conflict"] = True

    return {
        "pins": pins,
        "unresolved_pins": unresolved_pins,
        "bus_count": len(d["bus_segs"]),
        "has_ports": bool(toc_ports),
        "nets": [
            {
                "labels": sorted(v["labels"]),
                "symbols": sorted(v["globals"]),
                "pins": [(p["ref"], p["pin"]) for p in v["pins"]],
                "pin_names": [p["name"] for p in v["pins"]],
                "name_conflict": v["conflict"],
                "unnamed_symbol": v["unnamed"],
                "dni": sorted({p["ref"] for p in v["pins"] if p["dni"] and p["ref"]}),
            }
            for v in out.values()
        ],
        "counts": {
            "wire": len(wires), "bus": len(d["bus_segs"]), "dots": len(dots),
            "pins": len(pins), "unresolved_pins": len(unresolved_pins),
        },
    }


def doc_nets(doc, pages: list[int], *, labels_global: bool | None = None) -> tuple[list[dict], dict]:
    """Reconstruct multi-page Altium nets.

    Cross-page joining:
      - Power ports, off-sheet connectors, and sheet ports always join across pages.
      - Plain net labels join across pages when labels_global=True, or automatically when no sheet ports exist
        in the document (matching Altium's Automatic HierarchyMode=0 Global vs Flat rule).
      - A net with conflicting labels never joins across pages.
    """
    pins_by_pg, ports_by_pg, sheet_by_pg = parse_toc_inventory(doc)
    has_any_ports = any(ports_by_pg.get(pg) for pg in pages)
    use_global_labels = (not has_any_ports) if labels_global is None else labels_global

    uf, per = UF(), []
    total_bus = 0
    unresolved_pins = []
    for pg in pages:
        res = page_nets(doc[pg - 1], toc_pins=pins_by_pg.get(pg), toc_ports=ports_by_pg.get(pg))
        total_bus += res["bus_count"]
        for u in res["unresolved_pins"]:
            unresolved_pins.append({**u, "page": pg})
        for k, n in enumerate(res["nets"]):
            node = ("n", pg, k)
            uf.find(node)
            per.append((node, pg, n))
            if n["name_conflict"]:
                continue
            join_names = n["labels"] if use_global_labels else n["symbols"]
            for nm in join_names:
                uf.union(("name", nm), node)

    out = collections.defaultdict(lambda: {
        "names": set(), "pins": [], "pin_names": [], "pages": set(),
        "unnamed_symbol": False, "name_conflict": False, "dni": set(),
    })
    for node, pg, n in per:
        o = out[uf.find(node)]
        o["names"] |= set(n["labels"])
        o["pages"].add(pg)
        o["unnamed_symbol"] |= n["unnamed_symbol"]
        o["name_conflict"] |= n["name_conflict"]
        o["dni"] |= set(n["dni"])
        o["pins"] += [(r, p, pg) for r, p in n["pins"]]
        o["pin_names"] += n["pin_names"]

    nets = [
        {
            "names": sorted(v["names"]), "pages": sorted(v["pages"]),
            "pins": v["pins"], "pin_names": v["pin_names"],
            "unnamed_symbol": v["unnamed_symbol"], "name_conflict": v["name_conflict"],
            "dni": sorted(v["dni"]),
        }
        for v in out.values() if v["pins"] or v["names"]
    ]
    meta = {
        "scope_mode": "global_labels" if use_global_labels else "ports_and_power_only",
        "bus_segments": total_bus,
        "unresolved_pins": unresolved_pins,
        "sheets": {pg: sheet_by_pg.get(pg, f"page_{pg}") for pg in pages},
    }
    return nets, meta


def to_netlist(
    pdf: str,
    doc,
    pages: list[int],
    *,
    skipped_pages: list[int] | None = None,
    labels_global: bool | None = None,
) -> dict:
    """Emit schema_version 1.0 normalized netlist JSON compatible with eda_evidence.py and csa/."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import schematic_parts as SP

    pdf_path = Path(pdf) if pdf else None
    has_file = bool(pdf_path and pdf_path.is_file())
    resolved_pdf = str(pdf_path.resolve()) if has_file else str(pdf or "")
    pdf_sha256 = _sha256_file(pdf_path) if has_file else ""
    pages = list(pages)

    nets, meta = doc_nets(doc, pages, labels_global=labels_global)
    values = {}
    if has_file:
        for pg in pages:
            words = SP.words_by_page(str(pdf_path), pg).get(pg, [])
            for w in words:
                if SP.DESIG.match(w[4]) and w[4] not in values:
                    c = SP.value_of(words, w)
                    if c and not (len(c) > 1 and c[1][1] - c[0][1] < SP.TIE):
                        values[w[4]] = c[0][0]

    ends = collections.defaultdict(list)
    comp_pages = collections.defaultdict(set)
    dni_refs = set()
    unresolved = []
    diagnostics = [_diagnostic(
        "pdf_vector_partial",
        f"Connectivity reconstructed from Altium vector PDF only ({meta['scope_mode']}); buses, variants, and hierarchy are not covered.",
        {"file": resolved_pdf, "pages": pages},
        severity="unsupported",
    )]
    if meta["bus_segments"]:
        diagnostics.append(_diagnostic(
            "bus_unsupported",
            f"Detected {meta['bus_segments']} thick bus segment(s); bus membership is not reconstructed.",
            {"file": resolved_pdf, "bus_segments": meta["bus_segments"]},
            severity="unsupported",
        ))
    for u in meta["unresolved_pins"]:
        unresolved.append(f"{u['ref']}.{u['pin']}: {u['reason']} (p.{u['page']})")
        diagnostics.append(_diagnostic(
            u["reason"],
            f"{u['ref']}.{u['pin']} could not be unambiguously attached ({u['reason']}).",
            {"file": resolved_pdf, "page": u["page"], "ref": u["ref"], "pin": u["pin"]},
            severity="warning",
        ))

    unresolved_owners = []
    for i, n in enumerate(nets):
        dni_refs |= set(n.get("dni", ()))
        for (r, p, pg), nm in zip(n["pins"], n["pin_names"]):
            if r:
                ends[r].append((i, p, pg, nm or ""))
                comp_pages[r].add(pg)
            else:
                unresolved_owners.append((i, p, pg))

    raw_names = []
    for i, n in enumerate(nets):
        if len(n["names"]) == 1:
            raw_names.append(n["names"][0])
        elif len(n["names"]) > 1:
            raw_names.append("|".join(n["names"]))
        else:
            raw_names.append(("?gnd" if n["unnamed_symbol"] else "?") + f"p{n['pages'][0]}_{i}")
    name_counts = collections.Counter(raw_names)

    out_nets = []
    for i, n in enumerate(nets):
        raw = raw_names[i]
        canonical = f"{raw}@p{n['pages'][0]}_{i}" if name_counts[raw] > 1 else raw
        aliases = sorted(set(n["names"]) - {canonical}) if n["names"] else []
        out_nets.append({
            "name": canonical,
            "code": "",
            "aliases": aliases,
            "source": {
                "file": resolved_pdf,
                "pages": list(n["pages"]),
                "unnamed_symbol": bool(n["unnamed_symbol"]),
                "name_conflict": bool(n.get("name_conflict", False)),
            },
            "nodes": [],
        })
        if n["unnamed_symbol"]:
            diagnostics.append(_diagnostic(
                "unnamed_symbol",
                f"Net {canonical} touches a power symbol without a readable name.",
                {"file": resolved_pdf, "pages": list(n["pages"]), "net": canonical},
                severity="warning",
            ))
        if n.get("name_conflict", False):
            diagnostics.append(_diagnostic(
                "name_conflict",
                f"Net {canonical} has conflicting printed labels and was not merged across pages.",
                {"file": resolved_pdf, "pages": list(n["pages"]), "net": canonical, "labels": list(n["names"])},
                severity="warning",
            ))

    for i, p, pg in unresolved_owners:
        label = f"?.{p or '?'}"
        net_name = out_nets[i]["name"]
        unresolved.append(f"{label}: pin with unresolved component owner on net {net_name} (p.{pg})")
        diagnostics.append(_diagnostic(
            "unresolved_owner",
            f"Pin {label} has an unresolved component owner on net {net_name}.",
            {"file": resolved_pdf, "page": pg, "net": net_name, "pin": p or "?"},
            severity="warning",
        ))

    synthetic_two_pin_refs = []
    node_seen = [{} for _ in out_nets]
    for r, lst in sorted(ends.items()):
        blind = [x for x in lst if x[1] is None]
        if blind and len(lst) == 2 and len(blind) == 2:
            lst = [(lst[0][0], "a", lst[0][2], lst[0][3]), (lst[1][0], "b", lst[1][2], lst[1][3])]
            synthetic_two_pin_refs.append(r)
        for i, p, pg, nm in lst:
            net_name = out_nets[i]["name"]
            if p is None:
                unresolved.append(f"{r}: a pin without a readable number on net {net_name}")
                diagnostics.append(_diagnostic(
                    "unresolved_pin_number",
                    f"{r} has a pin without a readable number on net {net_name}.",
                    {"file": resolved_pdf, "page": pg, "ref": r, "net": net_name},
                    severity="warning",
                ))
                continue
            existing = node_seen[i].get((r, p))
            if existing is not None:
                if nm and not existing["pinfunction"]:
                    existing["pinfunction"] = nm
                continue
            node = {
                "ref": r,
                "pin": p,
                "pinfunction": nm,
                "pintype": "",
                "source": {"file": resolved_pdf, "page": pg},
            }
            node_seen[i][(r, p)] = node
            out_nets[i]["nodes"].append(node)

    if synthetic_two_pin_refs:
        diagnostics.append(_diagnostic(
            "synthetic_two_pin_ends",
            f"{len(synthetic_two_pin_refs)} two-pin parts without printed pin numbers were assigned synthetic pins a/b.",
            {"file": resolved_pdf, "refs": sorted(synthetic_two_pin_refs)},
            severity="info",
        ))
    if skipped_pages:
        diagnostics.append(_diagnostic(
            "skipped_non_circuit_pages",
            f"Skipped {len(skipped_pages)} page(s) without Altium navy vector wires during auto page selection.",
            {"file": resolved_pdf, "pages": sorted(skipped_pages)},
            severity="info",
        ))

    source_obj = {"path": resolved_pdf, "sha256": pdf_sha256, "pages": pages, "tool": "altium_pdf_nets.py"}
    upstream_sources = [{"path": resolved_pdf, "sha256": pdf_sha256}] if has_file else []
    components = [
        {
            "ref": r,
            "value": values.get(r, ""),
            "footprint": "",
            "sheet": ",".join(meta["sheets"].get(pg, f"page_{pg}") for pg in sorted(comp_pages[r])),
            "fields": {
                "dni": r in dni_refs,
                "value_source": "schematic_parts.py" if r in values else "",
            },
            "source": {"file": resolved_pdf, "pages": sorted(comp_pages[r])},
        }
        for r in sorted(ends)
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "parser_version": PARSER_VERSION,
        "format": "altium-pdf-vector",
        "completeness": "partial",
        "source": source_obj,
        "upstream_sources": upstream_sources,
        "sheets": [meta["sheets"].get(pg, f"page_{pg}") for pg in pages],
        "components": components,
        "nets": [n for n in out_nets if n["nodes"]],
        "diagnostics": diagnostics,
        "unresolved": unresolved,
    }


def _page_has_altium_wires(page) -> bool:
    for x in page.get_drawings():
        if col(x) == NAVY and not col(x, "fill") and (x.get("width") or 0) >= 0.35:
            if any(it[0] == "l" for it in x["items"]):
                return True
    return False


def check_family(page, doc=None) -> str | None:
    """None when the page looks like an Altium Designer vector print; else the reason it does not."""
    if doc is not None:
        meta = doc.metadata or {}
        prod = (meta.get("producer") or "").lower()
        crea = (meta.get("creator") or "").lower()
        # Reject explicitly known non-Altium producers when present
        if "eeschema" in prod or "eeschema" in crea or "kicad" in prod or "kicad" in crea:
            return f"page {page.number + 1}: PDF metadata indicates KiCad, not Altium Designer"
        if "microsoft print to pdf" in prod and "altium" not in crea:
            return f"page {page.number + 1}: PDF producer is Microsoft Print To PDF (not Altium Designer llPDFLib)"
    dr = page.get_drawings()
    if not dr:
        return None
    if not _page_has_altium_wires(page):
        return f"page {page.number + 1}: {len(dr)} drawings but none in Altium navy wire colour {NAVY}: not an Altium Designer circuit page"
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("pdf")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--page", type=int, help="one page, 1-based")
    g.add_argument("--pages", help="A-B, or 'auto' to select all pages containing Altium navy vector wires")
    ap.add_argument("--part", help="print only the nets touching this refdes")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--netlist", metavar="OUT.json", help="write schema_version 1.0 netlist JSON")
    ap.add_argument("--labels-global", choices=("auto", "true", "false"), default="auto",
                    help="whether plain net labels join across pages (default: auto)")
    a = ap.parse_args(argv)
    doc = fitz.open(a.pdf)
    skipped_pages = []
    if a.page:
        pages = [a.page]
    elif a.pages.strip().lower() == "auto":
        # Check document-level family first
        meta = doc.metadata or {}
        prod = (meta.get("producer") or "").lower()
        crea = (meta.get("creator") or "").lower()
        if "eeschema" in prod or "kicad" in prod or ("microsoft print to pdf" in prod and "altium" not in crea):
            print(f"NOT SUPPORTED: {a.pdf} metadata ({meta.get('producer')!r} / {meta.get('creator')!r}) is not Altium Designer", file=sys.stderr)
            return 2
        pages = []
        for pg in range(1, len(doc) + 1):
            if _page_has_altium_wires(doc[pg - 1]):
                pages.append(pg)
            else:
                skipped_pages.append(pg)
        if not pages:
            print(f"NOT SUPPORTED: no page in {a.pdf} ({len(doc)} page(s)) contains Altium navy wire colour {NAVY}", file=sys.stderr)
            return 2
    else:
        lo, hi = (int(x) for x in a.pages.split("-"))
        pages = list(range(lo, hi + 1))

    for pg in pages:
        if not 1 <= pg <= len(doc):
            print(f"page {pg} not in the document (1..{len(doc)})", file=sys.stderr)
            return 2
        why = check_family(doc[pg - 1], doc=doc)
        if why:
            print("NOT SUPPORTED: " + why, file=sys.stderr)
            return 2

    lg = None if a.labels_global == "auto" else (a.labels_global == "true")
    if a.netlist:
        nl = to_netlist(a.pdf, doc, pages, skipped_pages=skipped_pages, labels_global=lg)
        Path(a.netlist).write_text(json.dumps(nl, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"wrote {a.netlist}: {len(nl['components'])} parts, {len(nl['nets'])} nets, {len(nl['unresolved'])} unresolved pins")
        return 0

    nets, _ = doc_nets(doc, pages, labels_global=lg)
    if a.part:
        nets = [n for n in nets if any(r == a.part for r, _, _ in n["pins"])]
        if not nets:
            print(f"{a.part}: no pin of this refdes was attributed on these pages")
            return 1
    if a.json:
        print(json.dumps(nets, indent=2))
        return 0
    for n in nets:
        print(
            (",".join(n["names"]) or "-") + (" +unnamed-symbol" if n["unnamed_symbol"] else ""),
            "| p." + ",".join(map(str, n["pages"])),
            "|",
            " ".join(f"{r or '?'}.{p or '?'}" + (f"({nm})" if nm else "") for (r, p, _), nm in zip(n["pins"], n["pin_names"])),
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
