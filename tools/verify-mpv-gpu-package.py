"""Verify the isolated native MPV runtime before deployment."""
import hashlib
import json
from pathlib import Path
import sys

package=Path(sys.argv[1]).resolve()
info=json.loads((package/'BUILDINFO.json').read_text(encoding='utf-8'))
seen=set()
for record in info['files']:
    name=record['name']
    if Path(name).name!=name or name.casefold() in seen:
        raise RuntimeError('Invalid or duplicate native package filename')
    seen.add(name.casefold())
    target=(package/name).resolve()
    if not target.is_relative_to(package) or not target.is_file():
        raise RuntimeError('Missing or escaped native package member')
    if target.stat().st_size!=record['bytes'] or hashlib.sha256(target.read_bytes()).hexdigest()!=record['sha256']:
        raise RuntimeError('Native package content does not match manifest: '+name)
if not {'mpv.exe','mpv.com'}.issubset(seen):
    raise RuntimeError('Native package is missing MPV')
if any('lossless' in name or name.endswith('.spv') for name in seen):
    raise RuntimeError('Owner LSFG shader assets must not be packaged')
print(f"Verified {len(seen)} native binaries; owner shader assets excluded")
