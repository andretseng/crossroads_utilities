# /// script
# requires-python = ">=3.12"
# dependencies = ["openpyxl>=3.1,<4", "olefile>=0.46,<1"]
# ///
"""Direct Python reader for OrCAD Capture .DSN connectivity (no EDA runtime)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
import struct
from collections import defaultdict
import olefile
from eda_common import diagnostic, finish, fingerprint


class ParseError(ValueError):
    pass


class Reader:
    def __init__(self, data: bytes): self.data, self.pos = data, 0
    def seek(self, pos):
        if pos < 0 or pos > len(self.data): raise ParseError(f"invalid stream offset {pos}")
        self.pos = pos
    def read(self, n):
        if n < 0 or self.pos+n > len(self.data): raise ParseError(f"truncated OrCAD stream at {self.pos}")
        out=self.data[self.pos:self.pos+n]; self.pos += n; return out
    def skip(self,n): self.read(n)
    def u8(self): return self.read(1)[0]
    def u16(self): return struct.unpack("<H",self.read(2))[0]
    def i16(self): return struct.unpack("<h",self.read(2))[0]
    def u32(self): return struct.unpack("<I",self.read(4))[0]
    def i32(self): return struct.unpack("<i",self.read(4))[0]
    def lstr(self):
        n=self.u16()
        raw=self.read(n)
        if self.u8()!=0: raise ParseError("OrCAD length string missing NUL")
        return raw.decode("cp1252",errors="replace")
    def zstr(self):
        end=self.data.find(b"\0",self.pos)
        if end<0: raise ParseError("OrCAD string missing NUL")
        raw=self.data[self.pos:end]; self.pos=end+1
        return raw.decode("cp1252",errors="replace")


@dataclass
class Prefix:
    kind: int
    properties: list[tuple[int,int]]
    stops: list[int]


def prefixes(r: Reader) -> Prefix:
    start=r.pos
    last=None
    for count in range(10,0,-1):
        try:
            r.seek(start); kind=None; stops=[]; props=[]
            for i in range(count):
                at=r.pos; current=r.u8()
                if kind is None: kind=current
                if current != kind: raise ParseError("prefix type mismatch")
                if i < count-1:
                    n=r.u32(); r.skip(4); stops.append(at+9+n)
                else:
                    n=r.i16()
                    if n > 4096: raise ParseError("invalid short prefix count")
                    for _ in range(max(0,n)): props.append((r.u32(),r.u32()))
            return Prefix(kind,props,stops)
        except (ParseError,struct.error,IndexError) as e:
            last=e
    r.seek(start)
    raise ParseError(f"invalid OrCAD prefix at {start}: {last}")


def preamble(r: Reader):
    if r.data[r.pos:r.pos+4] != b"\xff\xe4\x5c\x39": return
    r.skip(4); n=r.u32(); r.skip(n)


def skip_structure(r: Reader):
    p=prefixes(r); preamble(r)
    if p.stops:
        end=max(p.stops)
        if end < r.pos or end > len(r.data): raise ParseError("invalid structure boundary")
        r.seek(end)


def parse_symbol_display(r: Reader):
    #
    prefixes(r); preamble(r); r.skip(4+2+2+2+1+1+2)


def parse_pin(r: Reader) -> dict:
    p=prefixes(r); preamble(r)
    idx=r.u16(); idx=idx if idx < 32768 else 65536-idx
    x,y=r.i16(),r.i16(); wire_id,net_id=r.u32(),r.u32()
    for _ in range(r.u16()): parse_symbol_display(r)
    return {"index":idx,"x":x,"y":y,"wire_id":wire_id,"net_id":net_id,"properties":p.properties}


def parse_wire(r: Reader) -> dict:
    p=prefixes(r); preamble(r)
    db_id,net_id,color=r.u32(),r.u32(),r.u32()
    x1,y1,x2,y2=r.i32(),r.i32(),r.i32(),r.i32(); junction=r.u8()
    aliases=[]
    for _ in range(r.u16()):
        prefixes(r); preamble(r); r.skip(4+4+4+4+4); aliases.append(r.lstr())
    for _ in range(r.u16()): parse_symbol_display(r)
    r.skip(8)
    return {"id":db_id,"net_id":net_id,"start":(x1,y1),"end":(x2,y2),"junctions":junction,"aliases":aliases,"bus":p.kind==21}


def parse_instance(r: Reader) -> dict:
    p=prefixes(r); preamble(r); r.skip(8)
    package=r.lstr(); db_id=r.u32(); box=[r.i16() for _ in range(4)]
    x,y=r.i16(),r.i16(); transform=r.u16(); r.skip(2)
    for _ in range(r.u16()): parse_symbol_display(r)
    r.skip(1)
    ref=r.lstr(); value_idx=r.u32(); r.skip(10)
    pins=[parse_pin(r) for _ in range(r.u16())]
    source_package=r.lstr(); section=r.u16()
    return {"package":package,"db_id":db_id,"reference":ref,"value_idx":value_idx,"pins":pins,"section":section,"source_package":source_package,"properties":p.properties,"x":x,"y":y,"box":box,"transform":transform}


def parse_connector(r: Reader, kind: str) -> dict:
    start = r.pos
    p = prefixes(r)
    expected = {"globals": 37, "ports": 23, "off_page": 38}[kind]
    if p.kind != expected or not p.stops:
        raise ParseError(f"Invalid {kind} record at {start}: type {p.kind}")
    end = max(p.stops)
    if not r.pos <= end <= len(r.data):
        raise ParseError(f"Invalid connector boundary at {start}")
    preamble(r)
    name_index, library_index = r.u32(), r.u32()
    symbol, db_id = r.lstr(), r.u32()
    y, x, y2, x2, x1, y1 = (r.i16() for _ in range(6))
    color, orientation = r.u8(), r.u8()
    r.skip(2)
    for _ in range(r.u16()):
        parse_symbol_display(r)
    flag = r.u8()
    if flag == 2:
        skip_structure(r)
    elif flag != {"globals": 33, "ports": 34, "off_page": 35}[kind]:
        raise ParseError(f"Unsupported connector symbol flag {flag} at {start}")
    if r.pos > end:
        raise ParseError(f"Connector crosses its record boundary at {start}")
    r.seek(end)
    return {"kind": kind, "name_index": name_index, "library_index": library_index,
            "symbol": symbol, "id": db_id, "x": x, "y": y,
            "box": [x1, y1, x2, y2], "orientation": orientation,
            "properties": [list(pair) for pair in p.properties], "offset": start, "end": end}


def parse_page(data: bytes) -> dict:
    r=Reader(data); p=prefixes(r); preamble(r)
    if p.kind != 10: raise ParseError("page stream does not start with Page structure")
    name,size_name=r.lstr(),r.lstr(); settings=r.read(156)
    def skip_n_structures():
        for _ in range(r.u16()): skip_structure(r)
    # Title blocks are framed records. Primitive lists 2 and 3 use their own
    # fixed framing and do not have the normal prefix/preamble wrapper.
    skip_n_structures()
    for _ in range(r.u16()):
        r.skip(9+4); r.lstr(); r.skip(16)
    for _ in range(r.u16()):
        r.skip(9+4); r.lstr(); r.skip(16); r.skip(r.u16()*4)
    net_table=defaultdict(list)
    for _ in range(r.u16()):
        net_name=r.lstr().upper(); net_id=r.u32(); net_table[net_id].append(net_name)
    wires=[parse_wire(r) for _ in range(r.u16())]
    instances=[]; skipped_instances=[]
    for _ in range(r.u16()):
        at=r.pos
        p0=prefixes(r); r.seek(at)
        if p0.kind==13: instances.append(parse_instance(r))
        else:
            skipped_instances.append({"kind": p0.kind, "offset": at})
            skip_structure(r)
    # Preserve connector bodies and their exact stream locators.
    connector_counts = {}
    connectors = []
    for kind, trailer in (("ports", 0), ("globals", 5), ("off_page", 5)):
        count = r.u16()
        connector_counts[kind] = count
        for _ in range(count):
            connectors.append(parse_connector(r, kind))
            r.skip(trailer)
    # Remaining lists carry no additional scalar-pin links.
    return {"name":name,"size":size_name,"net_table":dict(net_table),"wires":wires,"instances":instances,
            "connector_counts": connector_counts, "connectors": connectors,
            "skipped_instances": skipped_instances}


def parse_device(r: Reader) -> dict:
    prefixes(r); preamble(r); unit=r.lstr(); cell=r.lstr(); pins=[]; ignored=[]
    for _ in range(r.u16()):
        n=r.i16()
        if n==-1: pins.append(None); ignored.append(False); continue
        r.seek(r.pos-2); pins.append(r.lstr()); flags=r.u8(); ignored.append(bool(flags&0x80))
    return {"unit":unit,"cell":cell,"pins":pins,"ignored":ignored}


def parse_package_stream(data: bytes) -> dict:
    r=Reader(data); cells=r.u16()
    for _ in range(cells):
        skip_structure(r)
        for _ in range(r.u16()): skip_structure(r)
    prefixes(r); preamble(r); name=r.lstr(); r.lstr(); refdes=r.lstr(); r.lstr(); footprint=r.lstr()
    devices=[parse_device(r) for _ in range(r.u16())]
    return {"name":name,"refdes":refdes,"footprint":footprint,"devices":devices}


def parse_package_record(r: Reader) -> dict:
    prefixes(r); preamble(r); name=r.lstr(); r.lstr(); refdes=r.lstr(); r.lstr(); footprint=r.lstr()
    devices=[parse_device(r) for _ in range(r.u16())]
    return {"name":name,"refdes":refdes,"footprint":footprint,"devices":devices}


def parse_cache(data: bytes, diagnostics=None) -> dict[str,dict]:
    """Read Cache table 4, which contains the package pin maps used on pages."""
    r=Reader(data); found={}
    for table in range(5):
        groups=r.u16()
        for _ in range(groups):
            group_name=r.lstr(); variants=r.u16()
            for _ in range(variants):
                r.lstr(); r.skip(8); kind=r.u16(); start=r.pos
                if start+9>len(data): raise ParseError("truncated Cache record")
                end=start+9+struct.unpack_from("<I",data,start+1)[0]
                if end<start or end>len(data): raise ParseError("invalid Cache record length")
                if table==4 and kind==31:
                    try:
                        pkg=parse_package_record(Reader(data[start:end]))
                        found[pkg["name"].casefold()]=pkg
                        found[group_name.casefold()]=pkg
                    except ParseError as exc:
                        if diagnostics is None:
                            raise
                        diagnostics.append(diagnostic("orcad_cache", str(exc), {"stream": "Cache", "offset": start}, "error"))
                r.seek(end)
    return found


def parse_library_strings(data: bytes) -> tuple[list[str],str]:
    r=Reader(data)
    intro=r.read(32)
    if not intro.startswith(b"OrCAD Windows Design"): raise ParseError("not an OrCAD design Library stream")
    major,minor=r.u16(),r.u16(); r.skip(12)
    font_count=r.u16(); r.skip(max(0,font_count-1)*60)
    defaults=r.u16(); r.skip(defaults*2+8)
    for _ in range(8): r.lstr()
    r.skip(156)
    count=r.u32() if major>=3 else r.u16()
    if count>2_000_000: raise ParseError(f"unreasonable Library string count {count}")
    strings=[r.lstr() for _ in range(count)]
    for _ in range(r.u16()): r.lstr(); r.lstr()
    root=r.lstr() if r.pos < len(r.data) else ""
    return strings,root



def resolve_connectivity(pages, strings, net_nodes, net_aliases, diagnostics, path):
    """Resolve local aliases, folder-scoped off-page interfaces and global nets.

    Capture allows same-page connection by identifier name. The native page
    net table establishes connector-to-net association without guessing from
    symbol bounding boxes or using the PCB netlist to construct joins.
    """
    parent = {}
    edges = []
    connectors = []
    def ensure(key):
        parent.setdefault(key, key)
    def find(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key
    def union(a, b, rule, evidence):
        ensure(a); ensure(b)
        if find(a) != find(b):
            parent[find(b)] = find(a)
            edges.append({"rule": rule, "from": {"page": a[0], "net_id": a[1]},
                          "to": {"page": b[0], "net_id": b[1]}, "connectors": evidence})
    for key in net_nodes:
        ensure(key)
    for page in pages:
        page_key = page.get("stream", page["name"])
        for net_id, names in page["net_table"].items():
            key = (page_key, net_id)
            ensure(key)
            net_aliases[key].update(n.upper() for n in names if n)
    for key in net_aliases:
        ensure(key)
    local_names = {}
    for key in list(parent):
        for name in sorted(net_aliases[key]):
            alias = (key[0], name)
            if alias in local_names:
                union(local_names[alias], key, "page_alias", [])
            else:
                local_names[alias] = key
    interfaces = {}
    globals_by_name = {}
    pending = []
    blocked = set()
    for page in pages:
        page_key = page.get("stream", page["name"])
        folder = page_key.split("/Pages/", 1)[0]
        decoded = page.get("connectors", [])
        if sum(page.get("connector_counts", {}).values()) != len(decoded):
            diagnostics.append(diagnostic("orcad_connectors", "Connector inventory is incomplete",
                {"file": str(path), "page": page_key}))
        for raw in decoded:
            source = {"file": str(path), "page": page_key, "record_offset": raw["offset"],
                      "record_end": raw["end"], "object_id": raw["id"]}
            index = raw["name_index"]
            name = strings[index].strip() if 0 <= index < len(strings) else ""
            props = {strings[a]: strings[b] for a, b in raw["properties"]
                     if 0 <= a < len(strings) and 0 <= b < len(strings)}
            connector = {**raw, "name": name, "resolved_properties": props, "source": source,
                         "scope": folder, "status": "unresolved"}
            connectors.append(connector)
            if not name:
                diagnostics.append(diagnostic("orcad_connector_name", "Missing connector logical name", source))
                continue
            key = local_names.get((page_key, name.upper()))
            if key is None:
                diagnostics.append(diagnostic("orcad_connector_attachment", "Connector has no matching page net identifier", source))
                continue
            connector["local_net"] = {"page": key[0], "net_id": key[1]}
            connector["attachment"] = "page_net_identifier"
            override = next((v for k,v in props.items() if k.casefold() == "name"), name)
            if override.strip().upper() != name.upper() or len(props) != len(raw["properties"]):
                diagnostics.append(diagnostic("orcad_connector_override", "Connector properties need scope resolution", source))
                blocked.add(find(key))
                continue
            if raw["kind"] == "ports":
                diagnostics.append(diagnostic("orcad_hierarchy", "Hierarchical port requires instance-path resolution", source))
                blocked.add(find(key))
                continue
            if raw["kind"] == "globals":
                group = globals_by_name
                group_key = name.upper()
                rule = "global_identifier"
            elif raw["kind"] == "off_page":
                group = interfaces
                group_key = (folder, name.upper())
                rule = "folder_off_page"
            else:
                diagnostics.append(diagnostic("orcad_connector_kind", "Unsupported connector kind", source))
                continue
            pending.append((connector, key, group, group_key, rule))
    # Resolve only after inspecting every connector: a later override or
    # unresolved hierarchical port must not inherit an earlier global join.
    blocked_keys = {key for key in parent if find(key) in blocked}
    for connector, key, group, group_key, rule in pending:
        if key in blocked_keys:
            continue
        source = connector["source"]
        connector["status"] = "resolved"
        if group_key in group:
            other, other_source = group[group_key]
            union(other, key, rule, [other_source, source])
        else:
            group[group_key] = (key, source)
    # A global identifier also connects same-name local aliases, even where no
    # duplicate power symbol was placed. Off-page connectors do not do this.
    for (page_key, name), key in local_names.items():
        if name in globals_by_name and key not in blocked_keys:
            other, source = globals_by_name[name]
            union(other, key, "global_alias", [source])
    groups = defaultdict(list)
    aliases = defaultdict(set)
    members = defaultdict(list)
    joins = defaultdict(list)
    connector_sources = defaultdict(list)
    for key in parent:
        root_key = find(key)
        groups[root_key].extend(net_nodes[key])
        aliases[root_key].update(net_aliases[key])
        members[root_key].append({"page": key[0], "net_id": key[1]})
    for edge in edges:
        joins[find((edge["from"]["page"], edge["from"]["net_id"]))].append(edge)
    for c in connectors:
        if c["status"] == "resolved":
            key = (c["local_net"]["page"], c["local_net"]["net_id"])
            connector_sources[find(key)].append(c["source"])
    name_groups = defaultdict(set)
    for root_key, nodes in groups.items():
        if nodes:
            for name in aliases[root_key]:
                name_groups[name].add(root_key)
    nets = []
    for root_key, nodes in groups.items():
        if not nodes:
            continue
        names = sorted(aliases[root_key])
        page_key, net_id = root_key
        name = names[0] if names else f"N${page_key}:{net_id}"
        if names and len(name_groups[name]) > 1:
            name = f"{name}@{page_key}:{net_id}"
        pages_in_net = sorted({m["page"] for m in members[root_key]})
        nets.append({"name": name, "code": str(len(nets)+1), "nodes": nodes, "aliases": names,
                     "scope": page_key if len(pages_in_net) == 1 else "cross_page",
                     "source": {"file": str(path), "page": page_key, "net_id": net_id,
                                "local_nets": members[root_key], "connectors": connector_sources[root_key]},
                     "joins": joins[root_key]})
    return nets, connectors


def parse_orcad(path: Path) -> dict:
    diagnostics = []
    try: ole=olefile.OleFileIO(str(path))
    except Exception as e: raise ParseError(f"cannot open compound OrCAD file: {e}") from e
    try:
        entries={"/".join(parts):parts for parts in ole.listdir()}
        def stream(name):
            parts=entries.get(name)
            if parts is None: raise ParseError(f"missing OrCAD stream {name}")
            return ole.openstream(parts).read()
        strings,root=parse_library_strings(stream("Library"))
        packages=parse_cache(stream("Cache"), diagnostics)
        package_streams=[k for k in entries if k.startswith("Packages/") and len(k.split("/"))==2]
        for key in package_streams:
            try:
                pkg=parse_package_stream(stream(key)); packages[pkg["name"].casefold()]=pkg
            except ParseError as exc:
                diagnostics.append(diagnostic("orcad_package", str(exc), {"file": str(path), "stream": key}, "error"))
        page_keys=[k for k in entries if k.startswith("Views/") and "/Pages/" in k]
        if root:
            wanted=root.casefold()
            rooted=[k for k in page_keys if k.split("/")[1].casefold()==wanted]
            if rooted:
                if len(rooted) != len(page_keys):
                    diagnostics.append(diagnostic("orcad_views", "Non-root views omitted", {"streams": sorted(set(page_keys)-set(rooted))}))
                page_keys=rooted
        pages=[]
        for k in sorted(page_keys):
            page = parse_page(stream(k))
            page["stream"] = k
            pages.append(page)
    finally: ole.close()
    components=[]; net_nodes=defaultdict(list); net_aliases=defaultdict(set); unconnected=[]
    for page in pages:
        page_key = page.get("stream", page["name"])
        if any(w["bus"] for w in page["wires"]):
            diagnostics.append(diagnostic("orcad_bus", "Bus expansion unsupported", {"file": str(path), "page": page_key}))
        if page.get("skipped_instances"):
            diagnostics.append(diagnostic("orcad_hierarchy", "Unsupported placed structures retained as omissions",
                {"file": str(path), "page": page_key, "records": page["skipped_instances"]}))
        wire_by_id={w["id"]:w for w in page["wires"] if not w["bus"]}
        for w in page["wires"]:
            aliases=page["net_table"].get(w["net_id"],[])+w["aliases"]
            for name in aliases: net_aliases[(page_key,w["net_id"])].add(name.upper())
        for inst in page["instances"]:
            package_key=inst["package"].casefold()
            package_key=package_key.removesuffix(".normal").removesuffix(".convert")
            pkg=packages.get(package_key) or packages.get(inst["source_package"].casefold(),{})
            devices=pkg.get("devices",[]); section=inst["section"]
            pinmap=devices[section]["pins"] if section < len(devices) else []
            comp={"ref":inst["reference"],"value":strings[inst["value_idx"]] if inst["value_idx"]<len(strings) else "",
                  "footprint":pkg.get("footprint",""),"sheet":page["name"],"fields":{"package":inst["package"]},
                  "source":{"file":str(path),"page":page_key,"instance_id":inst["db_id"]}}
            if comp["ref"]: components.append(comp)
            for pin in inst["pins"]:
                n=pin["index"]
                pin_name=pinmap[n-1] if 0<n<=len(pinmap) else None
                if not pin_name:
                    diagnostics.append(diagnostic("orcad_pin_map", "Pin has no package mapping",
                        {**comp["source"], "ref": comp["ref"], "pin_index": n}, "error"))
                    continue
                if n-1 < len(devices[section]["ignored"]) and devices[section]["ignored"][n-1]:
                    diagnostics.append(diagnostic("orcad_ignored_pin", "Package marks pin ignored",
                        {**comp["source"], "ref": comp["ref"], "pin": pin_name}, "info"))
                    continue
                wire=wire_by_id.get(pin["wire_id"])
                net_id=wire["net_id"] if wire else pin["net_id"]
                names=set(x.upper() for x in page["net_table"].get(net_id,[])) | net_aliases[(page_key,net_id)]
                node = {"ref":inst["reference"],"pin":str(pin_name),"pinfunction":"","pintype":"",
                        "source": {**comp["source"], "net_id": net_id, "wire_id": pin["wire_id"]}}
                if not wire and not net_id and not names:
                    unconnected.append(node)
                    continue
                key = (page_key, net_id)
                if not net_id:
                    key = (page_key, f'wire:{pin["wire_id"]}')
                    diagnostics.append(diagnostic("orcad_zero_net", "Wired pin lacks a net ID; wire-local group only", node["source"]))
                net_aliases[key].update(names)
                net_nodes[key].append(node)
    nets, connectors = resolve_connectivity(pages, strings, net_nodes, net_aliases, diagnostics, path)
    comps={}
    for c in components:
        if c["ref"] not in comps: comps[c["ref"]]={**c,"occurrences":[]}
        comps[c["ref"]]["occurrences"].append({"sheet":c["sheet"],"source":c["source"],"fields":c["fields"]})
    return finish({"format":"orcad-dsn-native","design_source":str(path),"tool":"OrCAD Capture DSN (Python)",
            "source":fingerprint(path),"upstream_sources":[fingerprint(path)],
            "sheets":[p["name"] for p in pages],"components":list(comps.values()),"nets":nets,
            "diagnostics":diagnostics,"unconnected_pins":unconnected,"connectors":connectors})


def main():
    import argparse
    p=argparse.ArgumentParser(description=__doc__); p.add_argument("dsn",type=Path); p.add_argument("-o","--output",type=Path)
    a=p.parse_args(); data=parse_orcad(a.dsn); text=json.dumps(data,indent=2,ensure_ascii=False)
    if a.output: a.output.write_text(text+"\n",encoding="utf-8")
    else: print(text)

if __name__=="__main__": main()
