"""Fixed-prompt real-animal smoke. No unprovided ground-truth masks are invented."""
import json,time,tempfile,hashlib
from pathlib import Path
import cv2,numpy as np
from PIL import Image,ImageDraw
from core.cutout import CutoutSession,segment
from cutout_fixtures import write_video

protocol=[{'name':'cheetah','start_seconds':40,'frames':16,'box':[52,92,599,343],
           'positive':[[240,170,6,True],[490,202,3,True]],'negative':[[20,20,6,False]],
           'credit':'HAV0Xunderscore · CC0 · source slowed to 23% real time'},
          {'name':'horses','start_seconds':50,'frames':16,'box':[137,76,241,189],
           'positive':[[190,124,3,True]],'negative':[[120,120,4,False]],
           'credit':'Field of Dreams · CC BY 3.0 · resized/overlaid QA frames'}]
# Persist exact prompts before reading tracker results. No retuning in this script.
Path('docs/cutout-holdout-prompts.json').write_text(json.dumps(protocol,indent=2))
results=[]
with tempfile.TemporaryDirectory() as directory:
 for item in protocol:
  cap=cv2.VideoCapture('tests/holdout/'+item['name']+'.webm');fps=cap.get(cv2.CAP_PROP_FPS)
  cap.set(cv2.CAP_PROP_POS_FRAMES,round(item['start_seconds']*fps));frames=[]
  for _ in range(item['frames']):
   ok,frame=cap.read()
   if not ok:raise ValueError('Holdout decode failed')
   frames.append(cv2.resize(frame,(640,360)))
  cap.release();video=Path(directory)/(item['name']+'.avi');write_video(video,frames)
  start=time.perf_counter();mask=segment(frames[0],item['box'],item['positive']+item['negative']);prompt_seconds=time.perf_counter()-start
  session=CutoutSession(video);session.set_key(0,mask);start=time.perf_counter();session.propagate();seconds=time.perf_counter()-start
  indices=[0,5,10,15];sheet=Image.new('RGB',(1280,4*390),'#101010');draw=ImageDraw.Draw(sheet)
  for row,index in enumerate(indices):
   for column,m in enumerate([mask,session.mask(index)]):
    rgb=cv2.cvtColor(frames[index],cv2.COLOR_BGR2RGB)
    overlay=np.where((m>0)[...,None],rgb*.5+np.array([0,255,100])*.5,rgb).astype('uint8')
    sheet.paste(Image.fromarray(overlay),(column*640,row*390))
    label='Before: original static VideoMask' if column==0 else 'After: conservative local tracking'
    draw.text((column*640+8,row*390+363),f'{label} · frame {index}',fill='white')
   draw.text((8,row*390+377),item['credit'],fill='white')
  figure=Path('docs')/(item['name']+'-alpha-comparison.jpg');sheet.save(figure,quality=88)
  losses=[index for index,s in session.status.items() if s['state']=='lost']
  results.append({**item,'resolution':[640,360],'source_fps':fps,'prepared_clip_fps':12,
       'initial_segmentation_seconds':prompt_seconds,'tracking_seconds':seconds,'lost_frames':losses,
       'fixed_input_corrections':0,'initial_positive_marks':len(item['positive']),
       'initial_negative_marks':len(item['negative']),'human_correction_time':None,
       'visible_iou':None,'boundary_f':None,'semantic_identity_switches':None,'true_reacquisition_delay':None,
       'annotation_gap':'No independently annotated real masks or identity events supplied; do not interpret losses as measured errors',
       'figure':str(figure),'note':'Processing uses all 16 consecutive decoded source frames; prepared clip fps metadata does not change displacement/frame'})
  session.close()
Path('docs/cutout-holdout-results.json').write_text(json.dumps(results,indent=2))
print(json.dumps([{k:r[k] for k in ['name','tracking_seconds','lost_frames']} for r in results]))
