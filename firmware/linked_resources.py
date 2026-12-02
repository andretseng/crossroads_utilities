"""Resolve CCS linked resources using .cproject macros and .settings path variables."""
from pathlib import Path, PurePosixPath
import os
import re
import sys
import xml.etree.ElementTree as ET


def linked_resources(project):
    project = Path(project).resolve()
    macros = {}
    cp = project / '.cproject'
    if cp.is_file():
        try:
            for e in ET.parse(cp).getroot().iter('stringMacro'):
                if e.get('name') and e.get('value') is not None:
                    macros[e.get('name')] = e.get('value')
        except ET.ParseError:
            pass
    prefs = {}
    settings = project / '.settings'
    if settings.is_dir():
        for f in settings.glob('*.prefs'):
            for line in f.read_text(errors='replace').splitlines():
                m = re.match(r'pathvariable\.([^=]+)=(.*)', line)
                if m: prefs[m.group(1)] = m.group(2)
    out=[]
    pp=project/'.project'
    if not pp.is_file(): return out
    try: root=ET.parse(pp).getroot()
    except ET.ParseError: return out
    for link in root.findall('.//linkedResources/link'):
        name=link.findtext('name') or ''
        kind='folder' if link.findtext('type')=='2' else 'file'
        uri=link.findtext('locationURI') or ''
        variable=None; path=None
        m=re.match(r'([^/]+)/(.*)',uri)
        if m:
            variable=m.group(1); base=macros.get(variable,prefs.get(variable))
            if base: path=Path(base).expanduser()/m.group(2)
        elif uri in macros or uri in prefs:
            variable=uri; path=Path(macros.get(uri,prefs.get(uri))).expanduser()
        else:
            path=Path(uri).expanduser()
        if variable and path is None:
            print(f"linked_resources: warning: unknown path variable {variable!r} for link {name!r}", file=sys.stderr)
        out.append({'name':name,'kind':kind,'real_path':str(path.resolve()) if path else None,'variable':variable,'exists':bool(path and path.exists())})
    return out


def resolve_in_project(project, rel):
    project=Path(project).resolve(); raw=str(rel)
    p=Path(raw).expanduser()
    if p.is_absolute() and p.exists(): return p.resolve()
    candidate=project/raw
    if candidate.exists(): return candidate.resolve()
    links=linked_resources(project)
    # A linked FILE answers to its exact name, or to a path with its file name whose directory part is the end of the file's real directory
    # (src/io.c -> .../src/io.c). A different directory is another file: boot/src/io.c used to give the app project's io.c (2026-12-02).
    # Several different targets match: no answer (never the first). Files are decided before folders.
    q=PurePosixPath(raw).parts
    hits=[]
    if q and '..' not in q:
        d=q[:-1]
        for item in links:
            if not item['exists'] or item['kind']!='file': continue
            real=Path(item['real_path']); alias=PurePosixPath(item['name']).parts
            if q==alias or (alias and q[-1]==alias[-1] and (not d or real.parent.parts[-len(d):]==d)):
                if real.resolve() not in hits: hits.append(real.resolve())
    if hits: return hits[0] if len(hits)==1 else None
    for item in links:
        if not item['exists']: continue
        real=Path(item['real_path'])
        if item['kind']=='folder' and (raw==item['name'] or raw.startswith(item['name'].rstrip('/')+'/')):
            tail=raw[len(item['name']):].lstrip('/')
            hit=real/tail
            if hit.exists(): return hit.resolve()
    return None


def same_name_candidates(project, rel, limit=5, scan_limit=50000):
    """([candidate, ...], more) for an error hint: project files and linked files with exactly the base name of `rel` (case-sensitive).
    Advisory only, never a resolution. Tree matches come shallowest first, then linked aliases (`alias -> real path`)."""
    project=Path(project).resolve(); name=PurePosixPath(str(rel)).name
    if not name: return [], False
    skip={'.git','SDKDocs','node_modules','__pycache__','.settings'}
    tree=[]; seen=0; cut=False
    for root,dirs,files in os.walk(project):
        dirs[:]=sorted(x for x in dirs if x not in skip)
        for f in files:
            seen+=1
            if seen>scan_limit: cut=True; break
            if f==name: tree.append((Path(root)/f).relative_to(project).as_posix())
        if cut: break
    tree.sort(key=lambda x:(x.count('/'),x))
    found=list(tree)
    for item in linked_resources(project):
        if item['kind']=='file' and item['exists'] and PurePosixPath(item['name']).name==name:
            found.append(f"{item['name']} -> {item['real_path']}")
    return found[:limit], cut or len(found)>limit
