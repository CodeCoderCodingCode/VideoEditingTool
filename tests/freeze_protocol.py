"""Record the fixed QA protocol and implementation before holdout evaluation."""
import hashlib,json,platform
from pathlib import Path

files=['core/cutout.py','cutout_ui.py','gui.py','tests/cutout_fixtures.py','tests/cutout_metrics.py']
state={'baseline_commit':'0b4b90909fd329a70cbb6d565ed53627ca9ebdc1',
       'implementation_hashes':{f:hashlib.sha256(Path(f).read_bytes()).hexdigest() for f in files},
       'synthetic':{'frames':18,'width':180,'height':120,'fps':12,'cases':['object','bodypart','eye','animal'],
                    'hard_absent_frames':[8,9,10],'automatic_keys':[0],'assisted_keys':[0,12],
                    'mask_prompt':'identical ideal geometry annotation at frame 0, not automatic segmentation quality',
                    'baseline':'original GUI VideoMask method, constant first-frame mask'},
       'metrics':{'boundary_tolerance_source_px':2,'empty_empty_iou':'reported separately; excluded from visible_iou',
                  'flicker':'mean absolute change in prediction-minus-annotation error per source pixel',
                  'acceptance':'engineering regression only; no acceptance threshold or claimed real-footage accuracy'},
       'holdout':{'manual_annotations':'not supplied; no pixel IoU or semantic identity-switch rate will be invented',
                  'cheetah':'CC0 HAV0Xunderscore; source slowed to 23% real time, not real-speed validation',
                  'horses':'CC BY 3.0 Field of Dreams; general real-time motion/overlap requires annotation'},
       'platform':platform.platform(),'processor':platform.processor()}
Path('docs/cutout-qa-protocol.json').write_text(json.dumps(state,indent=2))
