"""Metrics independent of selection/tracking implementation; pixel tolerance=2."""
import cv2
import numpy as np


def score(predicted, reference):
    a,b=predicted>0,reference>0
    union=np.count_nonzero(a|b)
    iou=np.count_nonzero(a&b)/union if union else 1.
    def edge(m):return cv2.morphologyEx(m.astype('uint8'),cv2.MORPH_GRADIENT,np.ones((3,3),np.uint8))>0
    ea,eb=edge(a),edge(b)
    da=cv2.dilate(ea.astype('uint8'),np.ones((5,5),np.uint8))>0
    db=cv2.dilate(eb.astype('uint8'),np.ones((5,5),np.uint8))>0
    precision=np.count_nonzero(ea&db)/max(1,np.count_nonzero(ea))
    recall=np.count_nonzero(eb&da)/max(1,np.count_nonzero(eb))
    f=2*precision*recall/max(1e-12,precision+recall)
    if not ea.any() and not eb.any():f=1.
    return {'iou':float(iou),'boundary_f2px':float(f)}


def summarize(masks, truth):
    scores=[score(a,b) for a,b in zip(masks,truth)]
    # Change in prediction error, not raw mask motion (which penalises correct motion).
    errors=[(a>0).astype('float32')-(b>0).astype('float32') for a,b in zip(masks,truth)]
    flicker=float(np.mean([np.mean(np.abs(b-a)) for a,b in zip(errors,errors[1:])]))
    return {'mean_iou':float(np.mean([s['iou'] for s in scores])),
            'boundary_f2px':float(np.mean([s['boundary_f2px'] for s in scores])),
            'error_change_per_pixel':flicker,'per_frame':scores}
