"""Check already-captured combined GPU patches; does not start playback."""
from pathlib import Path
import json, re, sys
root=Path(__file__).resolve().parents[3]
managed_hdr='--managed-hdr' in sys.argv
proof=root/('.private/lsfg-gpu-combined-hdr' if managed_hdr else '.private/lsfg-gpu-combined')
log=(proof/'general_lsfg_x2.log').read_text(encoding='utf-8',errors='replace')
pattern=re.compile(r'lsfg-probe: pair=(\d+) phase=(\d+) patch=(\d+) min=([\d.-]+) max=([\d.-]+) mean=([\d.-]+) invalid=(\d+)')
rows=[dict(pair=int(m[1]),phase=int(m[2]),patch=int(m[3]),low=float(m[4]),high=float(m[5]),mean=float(m[6]),invalid=int(m[7])) for line in log.splitlines() if (m:=pattern.search(line))]
assert len(rows)>=12 and all(r['invalid']==0 for r in rows), rows
samples={(r['pair'],r['phase'],r['patch']):r for r in rows}
errors=[]
for row in rows:
    if row['phase']:
        original=samples[row['pair'],0,row['patch']]
        errors.append(abs(row['mean']-original['mean']))
    expected=[0,0.5,1][row['patch']]
    assert abs(row['mean']-expected)<0.02, row
assert errors and max(errors)<0.001, errors
summary=json.loads((proof/'summary.json').read_text())
for run in summary.values():
    assert run['exit_code']==0 and run['window_end']['output']['w']==3840 and run['window_end']['output']['h']==2160, run
    assert run['steady']['drop_delta']==0 and run['steady']['decoder_drop_delta']==0, run['steady']
native=summary['general_lsfg_x2']['steady']['native_stats_delta']
assert native['interpolated']>0 and native['fallback']==0, native
report={'patch_samples':len(rows),'source_pairs':len({r['pair'] for r in rows}),'max_original_generated_patch_mean_difference':max(errors),'invalid_components':sum(r['invalid'] for r in rows),'baseline':summary['general']['steady'],'native_x2':summary['general_lsfg_x2']['steady'],'note':'Both runs below nominal23.976fps by media-clock wall progress; comparison does not guarantee realtime or zero cost. Controlled target: '+('BT2020/PQ HDR with SDR work-space' if managed_hdr else 'BT709/BT1886 SDR')}
(proof/'verified.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2))
