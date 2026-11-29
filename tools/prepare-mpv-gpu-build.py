from __future__ import annotations
import argparse, concurrent.futures, hashlib, io, json, pathlib, re, sys, tarfile, urllib.request
ROOT=pathlib.Path(__file__).resolve().parents[1]
BASE=ROOT/'.private/toolchains/mpv-gpu-deps'
REPO='https://repo.msys2.org/mingw/ucrt64/'
PREFIX='mingw-w64-ucrt-x86_64-'
ROOTS=['ffmpeg','libplacebo','libass','luajit','mujs','lcms2','libarchive','uchardet','rubberband','libjpeg-turbo','vulkan-loader','vulkan-headers','spirv-cross','shaderc','pkgconf','ffnvcodec-headers','vapoursynth','cppwinrt','amf-headers','libdvdnav']
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
def fetch(url,path):
    if path.is_file(): return
    with opener.open(url,timeout=90) as r, path.with_suffix(path.suffix+'.part').open('wb') as f:
        while b:=r.read(1024*1024): f.write(b)
    path.with_suffix(path.suffix+'.part').replace(path)
def read_db(path):
    records={}
    import zstandard
    raw=zstandard.ZstdDecompressor().decompress(path.read_bytes(),max_output_size=64*1024*1024)
    with tarfile.open(fileobj=io.BytesIO(raw),mode='r:') as archive:
        for item in archive:
            if not item.isfile() or not item.name.endswith('/desc'): continue
            sections={}
            name=None
            for line in archive.extractfile(item).read().decode().splitlines():
                if line.startswith('%') and line.endswith('%'): name=line.strip('%'); sections[name]=[]
                elif line and name: sections[name].append(line)
            records[sections['NAME'][0]]=sections
    return records
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--download',action='store_true'); ap.add_argument('--extract',action='store_true'); a=ap.parse_args()
    BASE.mkdir(parents=True,exist_ok=True)
    pinned=ROOT/'tools/mpv-gpu-packages.lock.json'
    if pinned.is_file():
        lock=json.loads(pinned.read_text(encoding='utf-8'))
    else:
        fetch(REPO+'ucrt64.db',BASE/'ucrt64.db'); records=read_db(BASE/'ucrt64.db')
        providers={}
        for n,r in records.items():
            for p in r.get('PROVIDES',[]): providers[re.split('[<>=]',p)[0]]=n
        pending=[PREFIX+n for n in ROOTS]; selected={}
        while pending:
            n=re.split('[<>=]',pending.pop())[0]
            if n in selected: continue
            n=n if n in records else providers.get(n,n)
            if n not in records: raise RuntimeError(f'Missing dependency {n}')
            r=records[n]; selected[n]=r; pending.extend(r.get('DEPENDS',[]))
        lock=[{k:r[k][0] for k in ['NAME','VERSION','FILENAME','CSIZE','ISIZE','SHA256SUM']} for _,r in sorted(selected.items())]
    (BASE/'packages.lock.json').write_text(json.dumps(lock,indent=2))
    print(json.dumps({'packages':len(lock),'downloadMiB':round(sum(int(r['CSIZE']) for r in lock)/1048576,1),'installedMiB':round(sum(int(r['ISIZE']) for r in lock)/1048576,1),'roots':ROOTS},indent=2),flush=True)
    if not a.download: return
    cache=BASE/'packages'; cache.mkdir(exist_ok=True)
    def one(r):
        p=cache/r['FILENAME']; fetch(REPO+r['FILENAME'],p)
        digest=hashlib.sha256(p.read_bytes()).hexdigest()
        if digest!=r['SHA256SUM']: raise RuntimeError(f'Checksum mismatch: {p.name}')
        print('Verified '+p.name,flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool: list(pool.map(one,lock))
    if not a.extract: return
    import zstandard
    target=BASE/'sysroot'; target.mkdir(exist_ok=True)
    for r in lock:
        p=cache/r['FILENAME']; stamp=target/(r['NAME']+'.installed')
        if stamp.is_file() and stamp.read_text()==r['SHA256SUM']: continue
        with p.open('rb') as f, zstandard.ZstdDecompressor().stream_reader(f) as z, tarfile.open(fileobj=z,mode='r|') as archive:
            for item in archive:
                parts=pathlib.PurePosixPath(item.name).parts
                if not parts or parts[0]!='ucrt64': continue
                destination=(target/item.name).resolve()
                if not destination.is_relative_to(target.resolve()): raise RuntimeError('Unsafe path')
                if item.isdir(): destination.mkdir(parents=True,exist_ok=True)
                elif item.isfile():
                    destination.parent.mkdir(parents=True,exist_ok=True)
                    with archive.extractfile(item) as src,destination.open('wb') as dst:
                        while b:=src.read(1024*1024): dst.write(b)
        stamp.write_text(r['SHA256SUM'])
    print('Dependency sysroot ready: '+str(target/'ucrt64'),flush=True)
if __name__=='__main__': main()





