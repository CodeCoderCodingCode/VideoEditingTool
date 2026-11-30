"""Visible-only and eye-component accounting on the frozen synthetic fixtures."""
import json,tempfile
from pathlib import Path
import cv2,numpy as np
from core.cutout import CutoutSession
from cutout_fixtures import clip,write_video
from cutout_metrics import score

results=[]
with tempfile.TemporaryDirectory() as directory:
 for kind in ['object','bodypart','eye','animal']:
  for hard in [False,True]:
   frames,truth=clip(kind,hard);p=Path(directory)/'input.avi';write_video(p,frames)
   session=CutoutSession(p);session.set_key(0,truth[0]);session.propagate()
   for method,predictions in [('baseline-static',[truth[0]]*18),('automatic',[session.mask(i) for i in range(18)])]:
    visible=[score(a,b)['iou'] for a,b in zip(predictions,truth) if np.any(b)]
    absent=[i for i,b in enumerate(truth) if not np.any(b)]
    result={'case':kind,'hard':hard,'method':method,'visible_iou':float(np.mean(visible)),
      'absent_frames':absent,'false_mask_frames_on_absent':sum(bool(np.any(predictions[i])) for i in absent),
      'false_pixels_on_absent':sum(int(np.count_nonzero(predictions[i])) for i in absent)}
    if kind=='eye':
     coverage={key:[] for key in ['sclera','iris','pupil']};leakage=[]
     for i,(mask,gt) in enumerate(zip(predictions,truth)):
      if not np.any(gt):continue
      y,x=np.indices(gt.shape);r=(x-(60+i*2))**2+(y-57)**2
      parts={'sclera':(gt>0)&(r>9**2),'iris':(gt>0)&(r<=9**2)&(r>4**2),'pupil':r<=4**2}
      for name,part in parts.items():coverage[name].append(float(np.count_nonzero((mask>0)&part)/np.count_nonzero(part)))
      leakage.append(float(np.count_nonzero((mask>0)&(gt==0))/max(1,np.count_nonzero(mask))))
     result['eye_component_coverage']={key:float(np.mean(value)) for key,value in coverage.items()}
     result['skin_or_eyelid_leakage_of_prediction']=float(np.mean(leakage))
     result['partial_blink']='unavailable: fixture has open/fully closed only'
    results.append(result)
   session.close()
Path('docs/cutout-visible-metrics.json').write_text(json.dumps(results,indent=2))
print('16 separate method/case results; visible and absent frames kept separate')
