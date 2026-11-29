"""Private owner-only proof shader extraction; never package its output."""
import argparse,ctypes,json,struct
from pathlib import Path
parser=argparse.ArgumentParser()
parser.add_argument('--dll',type=Path,default=Path(r'C:\Program Files (x86)\Steam\steamapps\common\Lossless Scaling\Lossless.dll'))
parser.add_argument('--out',type=Path,required=True)
a=parser.parse_args(); a.out.mkdir(parents=True,exist_ok=True)
k=ctypes.WinDLL('kernel32',use_last_error=True)
k.LoadLibraryExW.argtypes=[ctypes.c_wchar_p,ctypes.c_void_p,ctypes.c_uint]; k.LoadLibraryExW.restype=ctypes.c_void_p
k.FindResourceW.argtypes=[ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p]; k.FindResourceW.restype=ctypes.c_void_p
k.LoadResource.argtypes=[ctypes.c_void_p,ctypes.c_void_p]; k.LoadResource.restype=ctypes.c_void_p
k.SizeofResource.argtypes=[ctypes.c_void_p,ctypes.c_void_p]; k.SizeofResource.restype=ctypes.c_uint
k.LockResource.argtypes=[ctypes.c_void_p];k.LockResource.restype=ctypes.c_void_p
k.FreeLibrary.argtypes=[ctypes.c_void_p]
module=k.LoadLibraryExW(str(a.dll),None,0x22)
if not module: raise ctypes.WinError(ctypes.get_last_error())
ids={'mipmaps':255,'generate':256,**{f'alpha[{i}]':267+i for i in range(4)},**{f'beta[{i}]':275+i for i in range(5)},**dict(zip((f'gamma[{i}]' for i in range(5)),[257,259,260,261,262])),**dict(zip((f'delta[{i}]' for i in range(10)),[257,263,264,265,266,258,271,272,273,274]))}
try:
    for name,index in ids.items():
        resource=k.FindResourceW(module,ctypes.c_void_p(index+98),ctypes.c_void_p(10))
        if not resource: raise RuntimeError(f'Missing owned SPIR-V resource {index+98}')
        data=ctypes.string_at(k.LockResource(k.LoadResource(module,resource)),k.SizeofResource(module,resource))
        words=list(struct.unpack('<'+'I'*(len(data)//4),data))
        if words[0]!=0x07230203: raise RuntimeError(f'Resource {index+98} is not SPIR-V')
        # Native SPIR-V resources use Windows register bands (UBO 0,
        # samplers 16, sampled images 32, storage images 48). The Android
        # backend was written for compact bindings emitted by its DXBC
        # translator. Preserve resource identity while compacting decorations.
        bindings=[]
        i=5
        while i<len(words):
            count,op=words[i]>>16,words[i]&65535
            if not count: raise ValueError('Malformed SPIR-V instruction')
            if op==71 and count>=4 and words[i+2]==33: bindings.append(words[i+3])
            i+=count
        compact={value:index for index,value in enumerate(sorted(set(bindings)))}
        i=5
        while i<len(words):
            count,op=words[i]>>16,words[i]&65535
            if op==71 and count>=4 and words[i+2]==33: words[i+3]=compact[words[i+3]]
            i+=count
        if name=='generate':
            i=5
            while i<len(words):
                count,op=words[i]>>16,words[i]&65535
                if not count: raise ValueError('Malformed SPIR-V instruction')
                if op==17 and count>=2 and words[i+1]==56: words[i+1]=1
                if op==25 and count>=9 and words[i+7]==2: words[i+8]=2
                i+=count
        data=struct.pack('<'+'I'*len(words),*words)
        (a.out/(name+'.spv')).write_bytes(data)
finally: k.FreeLibrary(module)
print(json.dumps({'privateShaderCount':len(ids),'quality':'FP32 full flow, RGBA16F output','proprietaryAssetsPackaged':False}))
