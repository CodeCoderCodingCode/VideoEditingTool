import json
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np
from core.cutout import CutoutSession, segment, export_rgba
from cutout_fixtures import clip, write_video
from cutout_metrics import score


class CutoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.frames,self.truth=clip('object',True)
        self.source=self.root/'fixture.avi';write_video(self.source,self.frames)
        self.session=CutoutSession(self.source)
    def tearDown(self):self.session.close();self.tmp.cleanup()

    def test_arbitrary_keyframe_tracks_both_directions(self):
        self.session.set_key(4,self.truth[4]);self.session.propagate()
        self.assertEqual(len(self.session.status),18)
        self.assertGreater(score(self.session.mask(2),self.truth[2])['iou'],.7)
        self.assertGreater(score(self.session.mask(6),self.truth[6])['iou'],.7)

    def test_occlusion_latches_until_explicit_reacquisition(self):
        self.session.set_key(0,self.truth[0]);self.session.set_key(12,self.truth[12])
        self.session.propagate()
        for i in [8,9,10,11]:
            self.assertEqual(self.session.status[i]['state'],'lost')
            self.assertEqual(np.count_nonzero(self.session.mask(i)),0)
        self.assertEqual(self.session.status[12]['state'],'keyframe')
        self.assertGreater(np.count_nonzero(self.session.mask(13)),0)

    def test_eye_prompt_includes_white_iris_and_pupil_and_negative_correction(self):
        frames,truth=clip('eye');frame=frames[0]
        mask=segment(frame,(33,42,87,73),[(44,57,2,True),(60,57,3,True),(16,16,3,False)])
        self.assertGreater(score(mask,truth[0])['iou'],.85)
        self.assertTrue(mask[57,42] and mask[57,60] and mask[57,68])
        corrected=segment(frame,prior=mask,strokes=[(60,57,3,False)])
        self.assertEqual(corrected[57,60],0)
        self.assertGreater(np.count_nonzero(corrected),0)

    def test_project_roundtrip_and_source_mismatch(self):
        self.session.set_key(4,self.truth[4]);state=json.loads(json.dumps(self.session.state()))
        restored=CutoutSession(self.source,state)
        try:np.testing.assert_array_equal(restored.mask(4),self.truth[4])
        finally:restored.close()
        wrong={**state,'source_sha256':'wrong'}
        with self.assertRaisesRegex(ValueError,'another video'):CutoutSession(self.source,wrong)

    def test_cancel_and_correction_invalidate_export_readiness(self):
        self.session.set_key(0,self.truth[0])
        with self.assertRaises(InterruptedError):self.session.propagate(cancelled=lambda:True)
        with self.assertRaises(ValueError):export_rgba(self.session,self.root/'unprepared')
        self.session.propagate();self.session.set_key(12,self.truth[12])
        with self.assertRaises(ValueError):export_rgba(self.session,self.root/'stale')

    def test_alpha_export_and_lost_frames_and_transforms(self):
        self.session.set_key(0,self.truth[0]);self.session.set_key(12,self.truth[12]);self.session.propagate()
        folder=self.root/'export';export_rgba(self.session,folder,mirror=True,rotate=True)
        images=list(folder.glob('*.png'));self.assertEqual(len(images),18)
        rgba=cv2.imread(str(folder/'frame000000.png'),cv2.IMREAD_UNCHANGED)
        self.assertEqual(rgba.shape,(180,120,4));self.assertTrue(np.any(rgba[:,:,3]==0))
        self.assertTrue(np.any(rgba[:,:,3]==255))
        self.assertEqual(np.count_nonzero(cv2.imread(str(folder/'frame000009.png'),-1)[:,:,3]),0)
        self.assertFalse((folder/'INCOMPLETE').exists());self.assertTrue((folder/'tracking.json').exists())
        with self.assertRaises(FileExistsError):export_rgba(self.session,folder)
        with self.assertRaises(InterruptedError):export_rgba(self.session,self.root/'cancelled',cancelled=lambda:True)
        self.assertTrue((self.root/'cancelled'/'INCOMPLETE').exists())


if __name__=='__main__':unittest.main()
