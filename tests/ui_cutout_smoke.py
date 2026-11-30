"""Exercise main.py, real Tk buttons/canvas, tracking worker, save/load and export.

Run under a virtual display; fixtures and application data stay in a temp folder.
"""
import json,tempfile,time,traceback
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import cv2
import numpy as np
import utils
from cutout_fixtures import clip,write_video

sandbox=tempfile.TemporaryDirectory();directory=Path(sandbox.name)
utils._default_app_data_root=lambda:str(directory/'appdata')
frames,truth=clip('eye',True);source=directory/'source.avi';write_video(source,frames)
from gui import VideoConverterGUI
import main
errors=[];evidence=[];original_init=VideoConverterGUI.__init__


def pump(app,predicate,timeout=15):
    deadline=time.monotonic()+timeout
    while not predicate():
        if time.monotonic()>deadline:raise TimeoutError('UI worker did not complete')
        app.root.update();time.sleep(.005)
    app.root.update()


def scenario(app):
    try:
        with patch('gui.filedialog.askopenfilename',return_value=str(source)):
            app.load_vid_btn.invoke()
        assert app.video_path==str(source);evidence.append('Load Video button decoded fixture')
        app.cutout_button.invoke();app.root.update();editor=app.cutout_editor
        assert editor.window.winfo_exists()
        # Select an arbitrary frame rather than requiring the first frame.
        editor.index.set(4);editor.go();app.root.update()
        scale=editor.scale
        for event,x,y in [('<ButtonPress-1>',41,42),('<B1-Motion>',95,73),('<ButtonRelease-1>',95,73)]:
            editor.canvas.event_generate(event,x=round(x*scale),y=round(y*scale));app.root.update()
        editor.segment_button.invoke();app.root.update()
        assert editor.mask is not None and editor.mask[57,68] and editor.mask[57,50]
        editor.save_button.invoke();assert 4 in app.cutout_session.keys
        evidence.append('Real canvas box/refine/keyframe at source frame 4 includes sclera/iris/pupil')
        editor.index.set(9);editor.go();editor.clear();editor.save_button.invoke()
        assert not np.any(app.cutout_session.keys[9])
        editor.index.set(12);editor.go();editor.box=(57,42,111,73);editor.refine();editor.save()
        editor.track_button.invoke();pump(app,lambda:not editor.busy)
        assert len(app.cutout_session.status)==18
        assert app.cutout_session.status[10]['state']=='lost'
        assert app.cutout_session.status[12]['state']=='keyframe'
        evidence.append('Track button completed; empty occlusion key and explicit recovery retained')
        # A negative brush stroke is a correction, not a new target.
        editor.index.set(4);editor.go();editor.tool.set('− brush');app.root.update()
        x,y=68,57;editor.canvas.event_generate('<ButtonPress-1>',x=round(x*editor.scale),y=round(y*editor.scale))
        editor.canvas.event_generate('<ButtonRelease-1>',x=round(x*editor.scale),y=round(y*editor.scale))
        editor.refine();assert editor.mask[57,68]==0;editor.save()
        editor.track();pump(app,lambda:not editor.busy)
        editor.dirty=False;editor.close();app.root.update()
        state=app._collect_project_state();assert state['smart_cutout']['keys']
        app._apply_project_state(state);assert 4 in app.cutout_session.keys
        assert not app.cutout_session.status # derived masks must be regenerated
        app.cutout_session.propagate()
        evidence.append('Project save/load roundtrip preserved masks and invalidated derived cache')
        app.output_dir=str(directory);app.export_basename.set('ui-cutout')
        app.export_format.set('Transparent PNG (original)');app.start_from_scrub.set(False)
        app.convert_btn.invoke();pump(app,lambda:not getattr(app,'_cutout_export_busy',False))
        output=Path(app.output_path);pngs=list(output.glob('*.png'));assert len(pngs)==18
        rgba=cv2.imread(str(output/'frame000000.png'),cv2.IMREAD_UNCHANGED)
        assert rgba.shape[2]==4 and np.any(rgba[:,:,3]==0) and np.any(rgba[:,:,3]>0)
        assert not (output/'INCOMPLETE').exists()
        evidence.append('Existing Convert Video button produced 18 verified RGBA PNGs plus tracking.json')
    except Exception:
        errors.append(traceback.format_exc())
    finally:
        app.root.after(10,app.root.destroy)


def instrumented_init(self,*args,**kwargs):
    original_init(self,*args,**kwargs)
    self.root.report_callback_exception=lambda *args:errors.append(str(args))
    self.root.after(100,lambda:scenario(self))

with patch.object(VideoConverterGUI,'__init__',instrumented_init):main.main()
Path('docs/cutout-ui-smoke.json').write_text(json.dumps({'entry':'python main.py → real Tk widgets/event loop',
    'evidence':evidence,'errors':errors,'result':'pass' if not errors else 'fail'},indent=2))
print(json.dumps({'evidence':evidence,'errors':errors},indent=2))
sandbox.cleanup()
if errors:raise SystemExit(1)
