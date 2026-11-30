"""Run before GUI edits. Old VideoMask uses its first-frame mask for every frame."""
import json,time
from pathlib import Path
from PIL import Image
from cutout_fixtures import clip
from cutout_metrics import summarize
from gui import VideoConverterGUI

class Value:
    def __init__(self,value):self.value=value
    def get(self):return self.value

results=[]
for kind in ['object','bodypart','eye','animal']:
 for hard in [False,True]:
    frames,truth=clip(kind,hard)
    app=VideoConverterGUI.__new__(VideoConverterGUI)
    app.roi_mode=Value('VideoMask');app.roi_feather=Value(0);app.roi_poly_shapes=[]
    app._roi_mask_img=Image.fromarray(truth[0]);app._roi_cache={}
    started=time.perf_counter()
    masks=[(app._get_roi_mask_for_frame(frame,roi_override={'mode':'VideoMask','polylines':[]},frame_index=i)*255).astype('uint8') for i,frame in enumerate(frames)]
    results.append({'case':kind,'hard':hard,'seconds':time.perf_counter()-started,**summarize(masks,truth)})
Path('docs/cutout-baseline-synthetic.json').write_text(json.dumps({'source_commit':'0b4b90909fd329a70cbb6d565ed53627ca9ebdc1',
 'scope':'Old VideoMask with ideal annotated first mask; synthetic engineering fixtures only; no human annotated real clips',
 'tracking_loss_reporting':'not implemented','results':results},indent=2))
print('Recorded 8 synthetic baseline cases from existing GUI mask method')
