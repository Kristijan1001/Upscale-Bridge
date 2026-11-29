"""Execute the production menu under MPV's own Lua runtime with safe fake player state."""
import json
import os
from pathlib import Path
import subprocess

root=Path(__file__).resolve().parents[1]
mpv=Path(r'C:\Library\General\Utilities\Programs\Media Programs\Media Player Video\mpv.com')
proof=root/'.private'/'lsfg-menu-proof'
proof.mkdir(parents=True,exist_ok=True)
log=proof/'mpv-lua.log'
result=subprocess.run([str(mpv),'--no-config','--load-scripts=no','--idle=yes','--vo=null',
    '--ao=null','--terminal=no','--script='+str(root/'tests'/'lsfg_menu.lua'),
    '--log-file='+str(log)],capture_output=True,timeout=15,
    env=dict(os.environ,JUB_LSFG_MENU_SCRIPT=str(root/'pc/native/lsfg/playkit/Custom_LSFG_3_1.lua')))
text=log.read_text(encoding='utf-8',errors='replace')
assert result.returncode==0 and 'JUB_LSFG_MENU_PASS' in text and 'JUB_LSFG_MENU_FAIL' not in text, text[-4000:]
report={'nativeGpuMenu':True,'existingFiltersPreserved':True,'noDuplicateVsFilter':True,
        'fullFlowAndRaster':True,'presentationRestoredOnOff':True,'explicitUserChangesPreserved':True,
        'legacyModeSwitch':True,'noSilentCompatibilityFallback':True,'optionalStatusUniqueRates':True,'recentErrorDeltas':True,'noAutomaticStats':True,'runtime':'actual PlayKit MPV Lua with fake player properties',
        'mediaPlayed':False}
(proof/'proof.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
print('LSFG menu lifecycle passed in actual MPV Lua runtime (no media/GPU work)')
