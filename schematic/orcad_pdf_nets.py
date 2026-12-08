#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pymupdf>=2.2,<3"]
# ///
"""orcad_pdf_nets.py PDF (--page N | --pages A-B) [--part REF] [--json] : rebuild schematic connectivity from an OrCAD-Capture-style PDF
alone, with no native file or netlist (2026-12-04/05; e63 task 11: the model spent 6 calls writing its own PyMuPDF code and still could not
tell which end of the shunt INA181 IN+ is wired to).

Family: OrCAD Capture vector print with Capture default colours (measured on E63 p.1 and TI PROC190A pp.10-56, both "Microsoft Print To
PDF"). Any other family (KiCad, Altium, changed colours, scanned PDF) fails loudly: a page with drawings but no wire colour exits 2.
Colour roles:
  wire (0.5,0,0.25)   junction: magenta filled circle   pin, power symbol, off-page connector: red (1,0,0)
  part body: blue (0,0,1); a DNI part draws body AND pins gray (0.5,0.5,0.5)
  text: pin number black, refdes/value 0x000080 (gray 0x808080 for DNI), pin name 0x004080, net label / off-page name 0xff0000,
        power-symbol name black
Model:
  conductors = wires + pins only. Symbol graphics (power, off-page) never conduct: stacked off-page diamonds touch each other.
  joins: wire end = wire end; wire end on a junction dot on another wire; wire end = pin tip; pin tip = pin tip.
  a pin = an orthogonal red (or DNI-gray) line with one end on a body outline and the tip off it; its number = black text above
  (horizontal pin) or left of it (vertical pin), unique and unambiguous, else unresolved. Its name = 0x004080 text inside the outline on
  the pin's line (same y for a horizontal pin, same x for a vertical one), nearest to the pin's end, unambiguous and used once, else none.
  owner: the refdes clearly nearest the body (both ways); else the refdes at the offset this page uses for that body shape (learnt from
  the clear cases, must dominate); else unresolved. A refdes printed between two equal bodies stays unresolved, it is never guessed.
  names: a net label = red text just above a horizontal wire (nearest wire, unambiguous); a symbol name = the text in line with the
  conductor end that touches the symbol (power: black text; off-page: red text). Equal names on one page are one net; across pages only
  power-symbol and off-page names join (plain labels joining across pages added nothing on PROC190A). Two names on one conductor: the
  net joins by neither.
Not covered: hierarchical blocks/ports, bus entries, pin numbers that Capture hides (two-pin passives print as REF.?), rotated text.
Measured 2026-12-05 against the PROC190A native netlist, pp.10-56: 0 wrong pin pairs and 0 two-pin parts on a wrong net; 2235 of 4924 pins
placed with their number, 679 two-pin parts placed on the right two nets (141 undecidable). Output = what is certain; the rest is '?' / None.
Needs PyMuPDF (system python3)."""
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
PARSER_VERSION = "0.2.1-pdf-orcad"
WIRE, RED, BLUE, DOT, GRAY = (0.5, 0.0, 0.25), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 1.0), (0.5, 0.5, 0.5)
T = 0.5
DESIG = re.compile(r"^[A-Z]{1,4}\d+[A-Z]?$")                    # only in the refdes colour (values like 0E, 10K start with a digit)
PINNUM = re.compile(r"^[A-Z]{0,2}\d{1,3}$")
XREF = re.compile(r"^\[[\d,\s]*\]$")                             # "[44]": off-page cross-reference page numbers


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


def box_dist(s, bb):
    dx = max(bb[0] - s["box"][2], 0, s["box"][0] - bb[2]); dy = max(bb[1] - s["box"][3], 0, s["box"][1] - bb[3])
    return math.hypot(dx, dy)


def collect(page):
    wire, red, body, gray, dots = [], [], [], [], []
    for x in page.get_drawings():
        c, f = col(x), col(x, "fill")
        if f == DOT and x["items"] and all(it[0] == "c" for it in x["items"]):
            r = x["rect"]; dots.append(fitz.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)); continue
        if c not in (WIRE, RED, BLUE, GRAY):
            continue
        for it in x["items"]:
            new = []
            if it[0] == "l" and abs(it[1].x - it[2].x) + abs(it[1].y - it[2].y) > 0.05:
                new = [(it[1], it[2])]
            elif it[0] == "c" and c != WIRE:
                new = [(it[1], it[4])]
            elif it[0] == "re" and c in (BLUE, GRAY):
                r = it[1]; new = [(r.tl, r.tr), (r.tr, r.br), (r.br, r.bl), (r.bl, r.tl)]
            if c == WIRE:
                wire += new
            elif c == RED:
                red += new
            else:
                body += new; gray += [c == GRAY] * len(new)
    spans = []
    for blk in page.get_text("dict")["blocks"]:
        for ln in blk.get("lines", []):
            for s in ln["spans"]:
                t = s["text"].strip()
                if t:
                    x0, y0, x1, y1 = s["bbox"]
                    spans.append({"t": t, "c": s["color"], "box": (x0, y0, x1, y1), "cx": (x0 + x1) / 2, "cy": (y0 + y1) / 2})
    # a pin drawn twice is one pin (2026-12-08 E63 U4 RDR: two copies claimed one number, so both lost it)
    red = list({(round(a.x, 2), round(a.y, 2), round(b.x, 2), round(b.y, 2)): (a, b) for a, b in red}.values())
    # a DNI part draws its pins gray: a gray line with an end on a wire end or red end is a pin
    conn = {key(pt) for a, b in wire + red for pt in (a, b)}
    keep = []
    for i, sg in enumerate(body):
        if gray[i] and any(k in conn for pt in sg for k in near_keys(pt)):
            red.append(sg)
        else:
            keep.append((sg, gray[i]))
    return wire, red, [s for s, _ in keep], [g for _, g in keep], dots, spans


EARTH = "GND(symbol)"   # net name given by the earth glyph, not by printed text; to_netlist reports it as ground_by_shape


def is_earth(pt, dx, dy, sym) -> bool:
    """True when the symbol lines beyond a conductor end form the earth glyph: >= 4 bars across the approach line, centred on it,
    within 14 pt beyond the end, each shorter than the one before, the first >= 8 pt (E63: 11, 7.7, 4.3, 1.1 pt, 1.6 pt apart)."""
    L = (dx * dx + dy * dy) ** 0.5
    if L == 0:
        return False
    ux, uy = dx / L, dy / L
    bars = []
    for a, b in sym:
        if abs((b.x - a.x) * ux + (b.y - a.y) * uy) > 0.01:     # a bar lies across the approach direction
            continue
        mx, my = (a.x + b.x) / 2 - pt.x, (a.y + b.y) / 2 - pt.y
        ahead, side = mx * ux + my * uy, abs(-mx * uy + my * ux)
        if -0.5 <= ahead <= 14 and side < 0.5:
            bars.append((ahead, a.distance_to(b)))
    bars.sort()
    lens = [ln for _, ln in bars]
    return len(lens) >= 4 and lens[0] >= 8 and all(x > y + 1 for x, y in zip(lens, lens[1:]))


def page_nets(page) -> dict:
    wire, red, body, body_gray, dots, spans = collect(page)
    nums = [s for s in spans if s["c"] == 0 and PINNUM.match(s["t"])]
    refs = [s for s in spans if s["c"] in (0x000080, 0x808080) and DESIG.match(s["t"])]
    # body outlines
    buf = UF(); bidx = collections.defaultdict(list)
    for i, (a, b) in enumerate(body):
        buf.find(i)
        for pt in (a, b):
            for k in near_keys(pt):
                for j in bidx.get(k, []):
                    buf.union(i, j)
            bidx[key(pt)].append(i)
    bbox = collections.defaultdict(lambda: [1e9, 1e9, -1e9, -1e9]); bgray = collections.defaultdict(list)
    for i, (a, b) in enumerate(body):
        g = buf.find(i); bb = bbox[g]; bgray[g].append(body_gray[i])
        bb[0] = min(bb[0], a.x, b.x); bb[1] = min(bb[1], a.y, b.y); bb[2] = max(bb[2], a.x, b.x); bb[3] = max(bb[3], a.y, b.y)
    # pins
    pins = []
    for i, (a, b) in enumerate(red):
        for bend, tip in ((a, b), (b, a)):
            gs = [buf.find(j) for j, (c, d) in enumerate(body) if on_segment(bend, c, d, 0.6)]
            if not gs:
                continue
            g = gs[0]
            # 2026-12-05 (E63 U4, U7): input-type arrowheads (diagonal edges) and the edge strokes of a pin drawn as a thin box lie on
            # the outline too. A pin is orthogonal and its tip leaves the outline.
            if (abs(a.x - b.x) > 0.01 and abs(a.y - b.y) > 0.01) or any(on_segment(tip, c, d, 0.6) for c, d in body):
                break
            if abs(a.y - b.y) < 0.01:
                # the text box must overlap the pin, its centre may lie beyond it (2026-12-08 E63 U4: 5.5 pt pins print "14" centred
                # 1.1 pt outside the pin's end; GHA/EN/FLT lost their driver pins)
                cand = [(a.y - s["box"][3], s) for s in nums if -0.5 <= a.y - s["box"][3] <= 5
                        and s["box"][0] <= max(a.x, b.x) and s["box"][2] >= min(a.x, b.x)]
            elif abs(a.x - b.x) < 0.01:
                # rotated two-digit numbers are taller than a short pin: the text box must overlap the pin, its centre may lie beyond it
                # (2026-12-05 E63 U4: "16" beside SRC1 centred 1.1 pt below the pin's end)
                cand = [(a.x - s["box"][2], s) for s in nums if -0.5 <= a.x - s["box"][2] <= 5
                        and s["box"][1] <= max(a.y, b.y) and s["box"][3] >= min(a.y, b.y)]
            else:
                cand = []
            cand.sort(key=lambda c: c[0])
            num = cand[0][1] if cand and (len(cand) == 1 or cand[1][0] - cand[0][0] > 1.0) else None
            pins.append({"seg": i, "tip": tip, "bend": bend, "num": num, "pin": num["t"] if num else None, "body": g, "dni": all(bgray[g]),
                         "ref": None, "name": None})
            break
    # pin names (2026-12-05 task 12: the model paired U12 pin 27 with the name printed on the text row of pin 26, PA29_AIN31 instead
    # of PA30_AIN32). A name is 0x004080 text inside the outline, centred on the pin's line: horizontal pin -> same y, vertical pin
    # (rotated name) -> same x; the nearest to the pin's outline end, unambiguous, each text to one pin only.
    pnames = [s for s in spans if s["c"] == 0x004080]
    for p in pins:
        e, bb = p["bend"], bbox[p["body"]]
        if abs(e.y - p["tip"].y) < 0.01:                       # horizontal pin
            cand = [(min(abs(s["box"][0] - e.x), abs(s["box"][2] - e.x)), abs(s["cy"] - e.y), s) for s in pnames
                    if abs(s["cy"] - e.y) < 1.6 and bb[0] - 0.5 <= s["cx"] <= bb[2] + 0.5]
        else:                                                  # vertical pin
            cand = [(min(abs(s["box"][1] - e.y), abs(s["box"][3] - e.y)), abs(s["cx"] - e.x), s) for s in pnames
                    if abs(s["cx"] - e.x) < 1.6 and bb[1] - 0.5 <= s["cy"] <= bb[3] + 0.5]
        cand = [c for c in cand if c[0] < 30]
        cand.sort(key=lambda c: c[0])                          # REF and OUT share a row: the one nearer this pin's end
        if cand and (len(cand) == 1 or cand[1][0] - cand[0][0] > 2):
            p["name_span"] = cand[0][2]
    used_n = collections.Counter(id(p["name_span"]) for p in pins if "name_span" in p)
    for p in pins:
        sp = p.pop("name_span", None)
        if sp is not None and used_n[id(sp)] == 1:
            p["name"] = sp["t"]
    # owners: one refdes text to one body outline, matched page-wide nearest first (2026-12-05: a row of vertical DNI resistors prints
    # each refdes right of its body, against the next body; nearest-per-body shifted the whole row by one)
    # a part can be several outline groups (the two plates of a capacitor, the elements of a resistor array): join groups within 2.5 pt
    gl = sorted({p["body"] for p in pins}); cuf = UF(); npins = collections.Counter(p["body"] for p in pins)
    pdir = {p["body"]: ((p["tip"].x > p["bend"].x + 0.01) - (p["tip"].x < p["bend"].x - 0.01),
                        (p["tip"].y > p["bend"].y + 0.01) - (p["tip"].y < p["bend"].y - 0.01)) for p in pins}
    def gap(b1, b2):
        return max(b1[0] - b2[2], b2[0] - b1[2], b1[1] - b2[3], b2[1] - b1[3], 0)
    for x in range(len(gl)):
        cuf.find(gl[x])
        for y in range(x):
            # capacitor plates (E63 C24: 3.2 pt apart): one pin each, pointing away from each other. A column of test points (E63 p.3
            # TP28..) is also one pin each, 5.5 pt apart, but all pins point the same way: never merged.
            # outlines that overlap or nest are one part (PROC190A U27: an AND-gate shape drawn inside its box)
            b1, b2 = bbox[gl[x]], bbox[gl[y]]
            overlap = b1[0] < b2[2] - 0.3 and b2[0] < b1[2] - 0.3 and b1[1] < b2[3] - 0.3 and b2[1] < b1[3] - 0.3
            if overlap or (gap(b1, b2) < 4 and npins[gl[x]] == 1 and npins[gl[y]] == 1
                           and pdir[gl[x]][0] == -pdir[gl[y]][0] and pdir[gl[x]][1] == -pdir[gl[y]][1]):   # capacitor plates, not stacked resistors
                cuf.union(gl[x], gl[y])
    cbox = {}
    for g in gl:
        c = cuf.find(g); bb = bbox[g]; cb = cbox.setdefault(c, list(bb))
        cbox[c] = [min(cb[0], bb[0]), min(cb[1], bb[1]), max(cb[2], bb[2]), max(cb[3], bb[3])]
    for p in pins:
        p["body"] = cuf.find(p["body"])
    bbox.update(cbox)
    bodies = set(cbox)
    # step 1, clear cases: the body's nearest refdes is clearly nearer than its next one, and that text's nearest body is clearly this one
    # (2026-12-05: rows of capacitors / pull-ups print each refdes between two bodies; nearest-first shifted the row by one part)
    def ctr(bb):
        return ((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2)

    def shape(g):
        bb = bbox[g]; return (round(bb[2] - bb[0]), round(bb[3] - bb[1]))
    # repeated: a refdes and a body taken in one round leave the comparison (2026-12-05 E63 R22: C24's refdes, clearly C24's, sat 3.0 pt
    # further than R22's own and kept R22 unclear)
    clear = {}
    while True:
        free_b = [g for g in bodies if g not in clear]; free_t = [k for k in range(len(refs)) if k not in clear.values()]
        tdist = {k: sorted(box_dist(refs[k], bbox[g]) for g in free_b) for k in free_t}
        new = {}
        for g in free_b:
            ds = sorted((box_dist(refs[k], bbox[g]), k) for k in free_t)
            if not ds or ds[0][0] >= 40:
                continue
            d0, k = ds[0]
            d1 = ds[1][0] if len(ds) > 1 else 1e9
            t1 = tdist[k][1] if len(tdist[k]) > 1 else 1e9
            if d1 - d0 > 3 and t1 - d0 > 3:
                new[g] = k
        if not new:
            break
        clear.update(new)
    # step 2: a symbol keeps its refdes at a fixed offset; learn the usual offset per body shape from the clear cases on this page,
    # then give an unclear body the one refdes found at that offset. Still unclear = unresolved.
    offs = collections.defaultdict(collections.Counter)
    for g, k in clear.items():
        c = ctr(bbox[g]); offs[shape(g)][(round(refs[k]["cx"] - c[0]), round(refs[k]["cy"] - c[1]))] += 1
    owner = {g: refs[k]["t"] for g, k in clear.items()}
    taken = set(clear.values()); by_offset = {}
    for g in bodies - set(clear):
        mc = offs[shape(g)].most_common(2)                      # the usual offset must dominate: >= 2 cases and >= 3x the runner-up
        if not mc or mc[0][1] < 2 or (len(mc) > 1 and mc[0][1] < 3 * mc[1][1]):
            continue
        (ox, oy), _ = mc[0]; c = ctr(bbox[g])
        hit = [k for k, r in enumerate(refs) if k not in taken and abs(r["cx"] - c[0] - ox) <= 1.5 and abs(r["cy"] - c[1] - oy) <= 1.5]
        if len(hit) == 1:
            owner[g] = refs[hit[0]]["t"]; taken.add(hit[0]); by_offset[g] = (ox, oy)
    # step 3 (2026-12-05 E63 p.3: R57/R56/R58 stacked 5 pt apart, each refdes left of its body on its row; no clear case to learn from):
    # among the still-unclear bodies of one shape, an offset that gives every one of them exactly one free refdes, distinct, while no
    # other offset does the same, is the symbol's refdes offset. A row end usually rules out the shifted offset.
    rest = sorted(bodies - set(owner)); guf = UF()                # groups: same shape, outlines within 15 pt of each other
    for x in range(len(rest)):
        guf.find(rest[x])
        for y in range(x):
            if shape(rest[x]) == shape(rest[y]) and gap(bbox[rest[x]], bbox[rest[y]]) < 15:
                guf.union(rest[x], rest[y])
    unclear = collections.defaultdict(list)
    for g in rest:
        unclear[guf.find(g)].append(g)
    for _, gs in unclear.items():
        if len(gs) < 2:
            continue
        offsets = set()
        for g in gs:
            c = ctr(bbox[g])
            offsets |= {(round(r["cx"] - c[0]), round(r["cy"] - c[1])) for k, r in enumerate(refs) if k not in taken and box_dist(r, bbox[g]) < 12}
        full = []
        for ox, oy in offsets:
            pick = {}
            for g in gs:
                c = ctr(bbox[g])
                hit = [k for k, r in enumerate(refs) if k not in taken and abs(r["cx"] - c[0] - ox) <= 1.5 and abs(r["cy"] - c[1] - oy) <= 1.5]
                if len(hit) != 1:
                    break
                pick[g] = hit[0]
            if len(pick) == len(gs) and len(set(pick.values())) == len(gs):
                full.append(pick)
        if len({tuple(sorted(pk.items())) for pk in full}) == 1:
            for g, k in full[0].items():
                owner[g] = refs[k]["t"]; taken.add(k); by_offset[g] = "group"
    # step 4, arrays (PROC190A RA2..RA9): adjacent equal elements still without owner, with exactly one free refdes near the group,
    # are one part. Stacked separate resistors print one refdes each, so they never meet this.
    rest = sorted(bodies - set(owner)); auf = UF()
    for x in range(len(rest)):
        auf.find(rest[x])
        for y in range(x):
            if shape(rest[x]) == shape(rest[y]) and gap(bbox[rest[x]], bbox[rest[y]]) < 5:
                auf.union(rest[x], rest[y])
    arrays = collections.defaultdict(list)
    for g in rest:
        arrays[auf.find(g)].append(g)
    for gs in arrays.values():
        if len(gs) < 2:
            continue
        hull = [min(bbox[g][0] for g in gs), min(bbox[g][1] for g in gs), max(bbox[g][2] for g in gs), max(bbox[g][3] for g in gs)]
        near = [k for k, r in enumerate(refs) if box_dist(r, hull) < 12]
        if len(near) == 1 and near[0] not in taken:
            for g in gs:
                owner[g] = refs[near[0]]["t"]; by_offset[g] = "array"
            taken.add(near[0])
    for p in pins:
        p["ref"] = owner.get(p["body"]); p["owner_by"] = "offset" if p["body"] in by_offset else ("clear" if p["body"] in owner else None)
    seen = collections.Counter(id(p["num"]) for p in pins if p["num"])
    for p in pins:
        if p["num"] and seen[id(p["num"])] > 1:
            p["pin"] = None
    pin_of = {p["seg"]: p for p in pins}
    sym = [sg for i, sg in enumerate(red) if i not in pin_of]
    # conductors: wires ("w", i) and pins ("p", i)
    uf = UF(); ends = collections.defaultdict(list)
    for i, (a, b) in enumerate(wire):
        uf.find(("w", i))
        for pt in (a, b):
            ends[key(pt)].append(("w", i))
    for p in pins:
        uf.find(("p", p["seg"])); ends[key(p["tip"])].append(("p", p["seg"]))
    for k, ms in ends.items():
        for nk in near_keys(fitz.Point(k[0] * T, k[1] * T)):
            for m in ends.get(nk, []):
                uf.union(ms[0], m)
    for dpt in dots:
        hit = [("w", i) for i, (a, b) in enumerate(wire) if on_segment(dpt, a, b, 0.8)]
        for h in hit[1:]:
            uf.union(hit[0], h)
    names = collections.defaultdict(set)
    sym_names, used, unnamed = set(), set(), set()                             # used: text spans already taken as a symbol name                                          # names that came from a power symbol or an off-page connector
    # symbol names: a conductor end touching a symbol line; the name is the text in line with that end, beyond it
    texts = [s for s in spans if (s["c"] == 0xFF0000 or (s["c"] == 0 and not PINNUM.match(s["t"]))) and not XREF.match(s["t"]) and len(s["t"]) >= 2]
    contacts = [(("w", i), pt, other) for i, (a, b) in enumerate(wire) for pt, other in ((a, b), (b, a))]
    contacts += [(("p", p["seg"]), p["tip"], red[p["seg"]][0] if red[p["seg"]][1] == p["tip"] else red[p["seg"]][1]) for p in pins]
    # a dangling end (no other conductor end, no junction there) that stops inside an off-page connector's open side touches no symbol
    # line (2026-12-05 E63 U7 OUT -> ">>" IS_A); within 3 pt of a symbol line it is a contact
    nends = collections.Counter()
    for k in ends:
        nends[k] = len(ends[k])
    def dangling(pt):
        return sum(nends.get(k, 0) for k in near_keys(pt)) <= 1 and not any(pt.distance_to(dp) < 1.0 for dp in dots)
    for node, pt, other in contacts:
        if not any(on_segment(pt, c, d, 0.6) for c, d in sym) and not (dangling(pt) and any(on_segment(pt, c, d, 3.0) for c, d in sym)):
            continue
        dx, dy = pt.x - other.x, pt.y - other.y
        if abs(dy) < 0.01 and abs(dx) > 0:                     # horizontal approach: text on the same line, beyond the end
            cand = [(abs(s["cx"] - pt.x), s) for s in texts if abs(s["cy"] - pt.y) < 3 and (s["cx"] - pt.x) * dx > 0 and abs(s["cx"] - pt.x) < 80]
        elif abs(dx) < 0.01 and abs(dy) > 0:                   # vertical approach: text centred on the end, beyond it
            # within 12 pt (2026-12-08, measured: E63 + PROC190A names sit 0-9 pt beyond the end; every hit at 18-25 pt was another
            # symbol's name or a part value, e.g. E63 p.1 earth glyphs took "PVDD" 18 pt below and shorted PVDD to ground)
            cand = [(abs(s["cy"] - pt.y), s) for s in texts if abs(s["cx"] - pt.x) < 12 and (s["cy"] - pt.y) * dy > 0 and abs(s["cy"] - pt.y) < 12]
        else:
            cand = []
        cand.sort(key=lambda c: c[0])
        if cand and (len(cand) == 1 or cand[1][0] - cand[0][0] > 2 or cand[1][1]["t"] == cand[0][1]["t"]):
            names[uf.find(node)].add(cand[0][1]["t"]); sym_names.add(cand[0][1]["t"]); used.add(id(cand[0][1]))
        elif is_earth(pt, dx, dy, sym):                         # 2026-12-08 E63: ground symbols print no name; the earth glyph is the name
            names[uf.find(node)].add(EARTH); sym_names.add(EARTH)
        else:
            unnamed.add(node)                                  # touches a symbol whose name is not printed
    # net labels: red text just above a horizontal wire, nearest wire, unambiguous
    for s in spans:
        if s["c"] != 0xFF0000 or XREF.match(s["t"]) or id(s) in used:   # an off-page name is not also a label of the wire below it
            continue
        cand = sorted((a.y - s["box"][3], i) for i, (a, b) in enumerate(wire)
                      if abs(a.y - b.y) < 0.01 and min(a.x, b.x) - 3 <= s["cx"] <= max(a.x, b.x) + 3 and -0.5 <= a.y - s["box"][3] <= 3)
        if cand and (len(cand) == 1 or cand[1][0] - cand[0][0] > 0.8 or uf.find(("w", cand[0][1])) == uf.find(("w", cand[1][1]))):
            names[uf.find(("w", cand[0][1]))].add(s["t"])
    conflicts = {}
    for root, ns in list(names.items()):                       # equal names on one page are one net
        if len(ns) > 1:                                        # two names on one conductor: one was attached wrongly; merge by neither
            conflicts[root] = sorted(ns); continue
        for n in ns:
            uf.union(("name", n), root)
    out = collections.defaultdict(lambda: {"pins": [], "labels": set()})
    for p in pins:
        out[uf.find(("p", p["seg"]))]["pins"].append(p)
    for node in unnamed:
        out[uf.find(node)]["unnamed_symbol"] = True
    for root, ns in names.items():
        out[uf.find(root)]["labels"] |= ns
        if root in conflicts:
            out[uf.find(root)]["conflict"] = True
    return {"pins": pins,
            "nets": [{"labels": sorted(v["labels"]), "symbols": sorted(v["labels"] & sym_names),
                      "pins": [(p["ref"], p["pin"]) for p in v["pins"]], "pin_names": [p["name"] for p in v["pins"]], "name_conflict": v.get("conflict", False),
                      "unnamed_symbol": v.get("unnamed_symbol", False),
                      "dni": sorted({p["ref"] for p in v["pins"] if p["dni"] and p["ref"]})} for v in out.values()],
            "counts": {"wire": len(wire), "red": len(red), "body": len(body), "dots": len(dots), "refs": len(refs), "pins": len(pins)}}


def doc_nets(doc, pages, labels_global: bool = False) -> list:
    """Nets of several pages joined by name: off-page connector and power-symbol names always join across pages; plain net labels only
    with labels_global (measured against native netlists before relying on it). A net with a name conflict joins by nothing."""
    uf, per = UF(), []
    for pg in pages:
        for k, n in enumerate(page_nets(doc[pg - 1])["nets"]):
            node = ("n", pg, k); uf.find(node); per.append((node, pg, n))
            if n["name_conflict"]:
                continue
            for name in (n["labels"] if labels_global else n["symbols"]):
                uf.union(("name", name), node)
    out = collections.defaultdict(lambda: {
        "names": set(), "pins": [], "pin_names": [], "pages": set(),
        "unnamed_symbol": False, "name_conflict": False, "dni": set(),
    })
    for node, pg, n in per:
        o = out[uf.find(node)]; o["names"] |= set(n["labels"]); o["pages"].add(pg)
        o["unnamed_symbol"] |= n["unnamed_symbol"]; o["name_conflict"] |= n.get("name_conflict", False)
        o["dni"] |= set(n.get("dni", ()))
        o["pins"] += [(r, p, pg) for r, p in n["pins"]]; o["pin_names"] += n["pin_names"]
    return [{"names": sorted(v["names"]), "pages": sorted(v["pages"]), "pins": v["pins"], "pin_names": v["pin_names"],
             "unnamed_symbol": v["unnamed_symbol"], "name_conflict": v["name_conflict"], "dni": sorted(v["dni"])}
            for v in out.values() if v["pins"] or v["names"]]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _diagnostic(code: str, message: str, source: dict | None = None, severity: str = "warning") -> dict:
    return {"code": code, "message": message, "severity": severity, "source": source or {}}


def to_netlist(pdf: str, doc, pages, skipped_pages: list[int] | None = None) -> dict:
    """Emit schema_version 1.0 normalized netlist JSON compatible with both ~/utilities/schematic/eda_evidence.py and ~/utilities/csa.
    Only certain links are written; completeness is always "partial" with unresolved items in diagnostics and unresolved.
    Two-pin parts without printed pin numbers get synthetic ends "a" and "b". Pin names populate node.pinfunction.
    Unnamed nets are named "?p<page>_<n>" ("?gnd..." when touching an unnamed power symbol). Values come from schematic_parts.py."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import schematic_parts as SP
    pdf_path = Path(pdf) if pdf else None
    has_file = bool(pdf_path and pdf_path.is_file())
    resolved_pdf = str(pdf_path.resolve()) if has_file else str(pdf or "")
    pdf_sha256 = _sha256_file(pdf_path) if has_file else ""
    pages = list(pages)
    nets = doc_nets(doc, pages)
    values = {}
    if has_file:
        for pg in pages:
            words = SP.words_by_page(str(pdf_path), pg).get(pg, [])
            for w in words:
                if SP.DESIG.match(w[4]) and w[4] not in values:
                    c = SP.value_of(words, w)
                    if c and not (len(c) > 1 and c[1][1] - c[0][1] < SP.TIE):
                        values[w[4]] = c[0][0]
    ends = collections.defaultdict(list)                      # ref -> [(net index, pin, page, pin_name)]
    comp_pages = collections.defaultdict(set)
    dni_refs = set()
    unresolved = []
    diagnostics = [_diagnostic(
        "pdf_vector_partial",
        "Connectivity reconstructed from OrCAD vector PDF only; hidden pin numbers, unresolved owners, buses, and hierarchy are not covered.",
        {"file": resolved_pdf, "pages": pages},
        severity="unsupported",
    )]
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
        is_dup = name_counts[raw] > 1
        canonical = f"{raw}@p{n['pages'][0]}_{i}" if is_dup else raw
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
                f"Net {canonical} touches a power or off-page symbol without a printed name.",
                {"file": resolved_pdf, "pages": list(n["pages"]), "net": canonical},
                severity="warning",
            ))
        if EARTH in n["names"]:
            diagnostics.append(_diagnostic(
                "ground_by_shape",
                f"Net {canonical} is named by unnamed earth-glyph ground symbols (shape, not printed text); all such symbols join into one net.",
                {"file": resolved_pdf, "pages": list(n["pages"]), "net": canonical},
                severity="info",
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
    node_seen = [{} for _ in out_nets]                        # per net: (ref, pin) -> node dict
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
            f"Skipped {len(skipped_pages)} page(s) without OrCAD vector wires during auto page selection.",
            {"file": resolved_pdf, "pages": sorted(skipped_pages)},
            severity="info",
        ))
    source_obj = {"path": resolved_pdf, "sha256": pdf_sha256, "pages": pages, "tool": "orcad_pdf_nets.py"}
    upstream_sources = [{"path": resolved_pdf, "sha256": pdf_sha256}] if has_file else []
    components = [
        {
            "ref": r,
            "value": values.get(r, ""),
            "footprint": "",
            "sheet": ",".join(f"page_{pg}" for pg in sorted(comp_pages[r])),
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
        "format": "orcad-pdf-vector",
        "completeness": "partial",
        "source": source_obj,
        "upstream_sources": upstream_sources,
        "sheets": [f"page_{pg}" for pg in pages],
        "components": components,
        "nets": [n for n in out_nets if n["nodes"]],
        "diagnostics": diagnostics,
        "unresolved": unresolved,
    }


def check_family(page) -> str | None:
    """None when the page looks like an OrCAD Capture print; else the reason it does not."""
    dr = page.get_drawings()
    if not dr:
        return None                                            # a text-only page (cover, notes): nothing to rebuild, not an error
    if not any(col(x) == WIRE for x in dr):
        return f"page {page.number + 1}: {len(dr)} drawings but none in the OrCAD wire colour {WIRE}: not an OrCAD Capture print with default colours"
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("pdf")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--page", type=int, help="one page, 1-based")
    g.add_argument("--pages", help="A-B, or 'auto' to select all pages containing OrCAD vector wires")
    ap.add_argument("--part", help="print only the nets touching this refdes")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--netlist", metavar="OUT.json", help="write the normalized netlist (components + nets) for ~/utilities/csa etc.")
    a = ap.parse_args(argv)
    doc = fitz.open(a.pdf)
    skipped_pages = []
    if a.page:
        pages = [a.page]
    elif a.pages.strip().lower() == "auto":
        pages = []
        for pg in range(1, len(doc) + 1):
            dr = doc[pg - 1].get_drawings()
            if dr and any(col(x) == WIRE for x in dr):
                pages.append(pg)
            else:
                skipped_pages.append(pg)
        if not pages:
            print(f"NOT SUPPORTED: no page in {a.pdf} ({len(doc)} page(s)) contains OrCAD wire colour {WIRE}", file=sys.stderr)
            return 2
    else:
        lo, hi = (int(x) for x in a.pages.split("-"))
        pages = list(range(lo, hi + 1))
    for pg in pages:
        if not 1 <= pg <= len(doc):
            print(f"page {pg} not in the document (1..{len(doc)})", file=sys.stderr); return 2
        why = check_family(doc[pg - 1])
        if why:
            print("NOT SUPPORTED: " + why, file=sys.stderr); return 2
    if a.netlist:
        nl = to_netlist(a.pdf, doc, pages, skipped_pages=skipped_pages)
        Path(a.netlist).write_text(json.dumps(nl, indent=1, ensure_ascii=False) + "\n")
        print(f"wrote {a.netlist}: {len(nl['components'])} parts, {len(nl['nets'])} nets, {len(nl['unresolved'])} unresolved pins "
              "(two-pin parts without printed numbers use pins a/b)")
        return 0
    nets = doc_nets(doc, pages)
    if a.part:
        nets = [n for n in nets if any(r == a.part for r, _, _ in n["pins"])]
        if not nets:
            print(f"{a.part}: no pin of this refdes was attributed on these pages (absent, or its owner is unresolved)"); return 1
    if a.json:
        print(json.dumps(nets, indent=1)); return 0
    for n in nets:
        print((",".join(n["names"]) or "-") + (" +unnamed-symbol" if n["unnamed_symbol"] else ""), "| p." + ",".join(map(str, n["pages"])), "|",
              " ".join(f"{r or '?'}.{p or '?'}" + (f"({nm})" if nm else "") for (r, p, _), nm in zip(n["pins"], n["pin_names"])))
    print("legend: REF.N(NAME) = pin number and the pin name printed inside the body on that pin's line; REF.? = pin number not printed or ambiguous; ?.N = owner unresolved; - = net without a readable name; +unnamed-symbol = touches a power/off-page symbol whose name is not printed (often ground)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
