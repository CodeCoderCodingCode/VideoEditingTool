import json,time,tempfile,platform
from pathlib import Path
from core.cutout import CutoutSession
from cutout_fixtures import clip,write_video
from cutout_metrics import summarize

results=[]
with tempfile.TemporaryDirectory() as directory:
 for kind in ['object','bodypart','eye','animal']:
  for hard in [False,True]:
   frames,truth=clip(kind,hard);path=Path(directory)/'input.avi';write_video(path,frames)
   session=CutoutSession(path)
   # The identical ideal first-frame annotation used in the old VideoMask baseline.
   session.set_key(0,truth[0]);started=time.perf_counter();session.propagate()
   elapsed=time.perf_counter()-started
   masks=[session.mask(i) for i in range(len(frames))]
   losses=[i for i,s in session.status.items() if s['state']=='lost']
   automatic={'seconds':elapsed,'loss_frames':losses,**summarize(masks,truth)}
   # Assisted result is separate: a new ideal manual annotation at frame 12.
   session.set_key(12,truth[12]);started=time.perf_counter();session.propagate()
   assisted={'seconds':time.perf_counter()-started,'manual_correction_frames':[12],
             'loss_frames':[i for i,s in session.status.items() if s['state']=='lost'],
             **summarize([session.mask(i) for i in range(len(frames))],truth)}
   results.append({'case':kind,'hard':hard,'automatic':automatic,'assisted':assisted});session.close()
Path('docs/cutout-current-synthetic.json').write_text(json.dumps({'platform':platform.platform(),
 'scope':'Synthetic geometry only, 180x120, 18 frames, lossless FFV1. Not human-annotated real footage. '
 'No general accuracy improvement claim. Assisted scores include one extra oracle manual correction; not a fair automatic baseline comparison.',
 'results':results},indent=2))
for r in results:print(r['case'],r['hard'],round(r['automatic']['mean_iou'],3),round(r['assisted']['mean_iou'],3),r['automatic']['loss_frames'])
