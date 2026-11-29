from __future__ import annotations
import argparse, hashlib, json, os, pathlib, re, shutil, subprocess
ROOT=pathlib.Path(__file__).resolve().parents[1]
PRIVATE=ROOT/'.private'
COMPILER=PRIVATE/'toolchains/llvm-mingw-20261020-ucrt-x86_64'
DEPS=PRIVATE/'toolchains/mpv-gpu-deps'
BUILD=PRIVATE/'mpv-gpu-build'

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--destination',type=pathlib.Path,default=PRIVATE/'mpv-gpu-candidate'); a=ap.parse_args()
    destination=a.destination.resolve()
    if not destination.is_relative_to(PRIVATE.resolve()): raise RuntimeError('Package output must remain inside project private directory')
    destination.mkdir(parents=True,exist_ok=True)
    roots=[DEPS/'sysroot/ucrt64/bin',COMPILER/'bin',COMPILER/'x86_64-w64-mingw32/bin']
    available={}
    for folder in roots:
        for f in folder.glob('*.dll'): available.setdefault(f.name.casefold(),f)
    objdump=COMPILER/'bin/llvm-readobj.exe'
    pending=[BUILD/'mpv.exe',BUILD/'mpv.com']; chosen={}; external=set(); system=set()
    while pending:
        source=pending.pop(); key=source.name.casefold()
        if key in chosen: continue
        chosen[key]=source
        result=subprocess.run([str(objdump),'--coff-imports',str(source)],capture_output=True,text=True,check=True)
        for dll in re.findall(r'^\s+Name:\s+(\S+\.dll)\s*$',result.stdout,re.M|re.I):
            lookup=dll.casefold()
            if lookup in chosen: continue
            if lookup=='vsscript.dll': external.add('VSScript.dll from existing PlayKit directory'); continue
            if lookup in available: pending.append(available[lookup]); continue
            if lookup.startswith(('api-ms-','ext-ms-')) or (pathlib.Path(os.environ['SystemRoot'])/'System32'/dll).is_file(): system.add(dll); continue
            raise RuntimeError(f'Unresolved non-system dependency {dll} required by {source.name}')
    files=[]
    for _,source in sorted(chosen.items()):
        target=destination/source.name; shutil.copy2(source,target)
        files.append({'name':target.name,'bytes':target.stat().st_size,'sha256':hashlib.sha256(target.read_bytes()).hexdigest(),'source':str(source.relative_to(ROOT))})
    license_dir=destination/'licenses';license_dir.mkdir(exist_ok=True)
    for name in ['LICENSE.GPL','LICENSE.LGPL','Copyright']:
        shutil.copy2(ROOT/'research/mpv-lsfg-vk'/name,license_dir/name)
    package_licenses=DEPS/'sysroot/ucrt64/share/licenses'
    if package_licenses.is_dir(): shutil.copytree(package_licenses,license_dir/'msys2',dirs_exist_ok=True)
    source_commit=subprocess.run(['git','-C',str(ROOT/'research/mpv-lsfg-vk'),'rev-parse','HEAD'],capture_output=True,text=True,check=True).stdout.strip()
    data={'sourceCommit':source_commit,'sourceTreePatched':True,'dllCount':sum(x['name'].lower().endswith('.dll') for x in files),'bytes':sum(x['bytes'] for x in files),'externalDependencies':sorted(external),'systemDependencies':sorted(system),'files':files}
    (destination/'BUILDINFO.json').write_text(json.dumps(data,indent=2),encoding='utf-8')
    shutil.copy2(DEPS/'packages.lock.json',destination/'packages.lock.json')
    print(json.dumps({'path':str(destination),'files':len(files),'dlls':data['dllCount'],'MiB':round(data['bytes']/1048576,1),'external':sorted(external)},indent=2))
if __name__=='__main__':main()
