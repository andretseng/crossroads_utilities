"""Resolve CCS linked resources using .cproject macros and .settings path variables."""
from pathlib import Path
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
    # Exact linked file names and project-relative aliases such as src/io.c.
    for item in links:
        if not item['exists']: continue
        real=Path(item['real_path'])
        if item['kind']=='file' and (raw==item['name'] or Path(raw).name==Path(item['name']).name): return real
        if item['kind']=='folder' and (raw==item['name'] or raw.startswith(item['name'].rstrip('/')+'/')):
            tail=raw[len(item['name']):].lstrip('/')
            hit=real/tail
            if hit.exists(): return hit.resolve()
    return None
