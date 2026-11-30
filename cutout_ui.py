"""Tk editing of arbitrary parts, source-frame keyframes and explicit track recovery."""
import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox

import cv2
import numpy as np
from PIL import Image, ImageTk

from core.cutout import segment


class CutoutEditor:
    def __init__(self, app, session):
        self.app, self.session = app, session
        self.window = tk.Toplevel(app.root)
        self.window.title('Smart cutout · local selection and tracking')
        self.window.geometry('1080x800')
        self.window.transient(app.root)
        self.window.grab_set()
        self.index = tk.IntVar(value=int(app.scrub_var.get() or 0))
        self.tool = tk.StringVar(value='Box')
        self.radius = tk.IntVar(value=3)
        self.zoom = tk.DoubleVar(value=1.)
        self.view = tk.StringVar(value='Overlay')
        self.message = tk.StringVar(value='Box a target; + includes, − excludes. Save a keyframe, then Track clip.')
        self.strokes, self.box, self.mask, self.dirty = [], None, None, False
        self.busy, self.cancelled = False, threading.Event()
        self.events = queue.Queue()
        toolbar = ttk.Frame(self.window);toolbar.pack(fill='x',padx=8,pady=6)
        ttk.Label(toolbar,text='Source frame (0 based):').pack(side='left')
        self.frame_entry=ttk.Spinbox(toolbar,from_=0,to=session.count-1,textvariable=self.index,width=7)
        self.frame_entry.pack(side='left')
        ttk.Button(toolbar,text='Go',command=self.go).pack(side='left')
        self.frame_entry.bind('<Return>',lambda _:self.go())
        for tool in ['Box','+ click','− click','+ brush','− brush']:
            ttk.Radiobutton(toolbar,text=tool,value=tool,variable=self.tool).pack(side='left',padx=2)
        ttk.Label(toolbar,text='Radius px:').pack(side='left')
        ttk.Spinbox(toolbar,from_=1,to=80,textvariable=self.radius,width=4).pack(side='left')
        options=ttk.Frame(self.window);options.pack(fill='x',padx=8)
        ttk.Label(options,text='Zoom:').pack(side='left')
        ttk.Scale(options,from_=1,to=6,variable=self.zoom,command=lambda _:self.draw()).pack(side='left')
        for name in ['Overlay','Alpha']:
            ttk.Radiobutton(options,text=name,variable=self.view,value=name,command=self.draw).pack(side='left')
        self.segment_button=ttk.Button(options,text='Refine selection',command=self.refine);self.segment_button.pack(side='left',padx=6)
        self.save_button=ttk.Button(options,text='Save correction keyframe',command=self.save);self.save_button.pack(side='left',padx=6)
        ttk.Button(options,text='Clear selection',command=self.clear).pack(side='left')
        ttk.Button(options,text='Delete keyframe',command=self.delete).pack(side='left')
        viewport=ttk.Frame(self.window);viewport.pack(fill='both',expand=True,padx=8,pady=6)
        self.canvas=tk.Canvas(viewport,bg='#18212a',highlightthickness=0)
        xs=ttk.Scrollbar(viewport,orient='horizontal',command=self.canvas.xview)
        ys=ttk.Scrollbar(viewport,orient='vertical',command=self.canvas.yview)
        self.canvas.configure(xscrollcommand=xs.set,yscrollcommand=ys.set)
        self.canvas.grid(row=0,column=0,sticky='nsew');ys.grid(row=0,column=1,sticky='ns');xs.grid(row=1,column=0,sticky='ew')
        viewport.rowconfigure(0,weight=1);viewport.columnconfigure(0,weight=1)
        self.canvas.bind('<ButtonPress-1>',self.press)
        self.canvas.bind('<B1-Motion>',self.drag)
        self.canvas.bind('<ButtonRelease-1>',self.release)
        self.canvas.bind('<Configure>',lambda _:self.draw())
        footer=ttk.Frame(self.window);footer.pack(fill='x',padx=8,pady=6)
        self.track_button=ttk.Button(footer,text='Track clip (both directions)',command=self.track);self.track_button.pack(side='left')
        ttk.Button(footer,text='Cancel tracking',command=self.cancelled.set).pack(side='left',padx=6)
        ttk.Button(footer,text='Use mask / Close',command=self.close).pack(side='right')
        ttk.Label(self.window,textvariable=self.message,wraplength=1040).pack(fill='x',padx=8,pady=6)
        ttk.Label(self.window,text='Loss is latched: the mask stays empty until a saved correction keyframe. '
                  'Inspect each difficult interval; this CPU tracker has no semantic identity guarantee.',wraplength=1040).pack(fill='x',padx=8,pady=4)
        self.window.protocol('WM_DELETE_WINDOW',self.close)
        self.go(initial=True)
        self.window.after(80,self.poll)

    def go(self,initial=False):
        if self.busy:return
        if self.dirty and not initial:
            if not messagebox.askyesno('Unsaved selection','Discard unsaved selection changes?',parent=self.window):return
        try:
            index=int(self.index.get())
            if not 0<=index<self.session.count:raise ValueError('Frame outside clip')
            self.frame=self.session.frame(index)
            self.current=index
            try:self.mask=self.session.mask(index)
            except ValueError:self.mask=None
            self.strokes=[];self.box=None;self.dirty=False
            status=self.session.status.get(index,{})
            self.message.set(f'Frame {index}: '+status.get('state','not tracked')+' · '+status.get('reason','Select target or add correction'))
            self.draw()
        except Exception as exc:self.message.set(str(exc))

    def point(self,event):
        h,w=self.frame.shape[:2]
        return (max(0,min(w-1,int(self.canvas.canvasx(event.x)/self.scale))),
                max(0,min(h-1,int(self.canvas.canvasy(event.y)/self.scale))))

    def press(self,event):
        if self.busy:return
        self.anchor=self.point(event)
        if self.tool.get()=='Box':self.box=(*self.anchor,*self.anchor)
        else:self.paint(event)

    def drag(self,event):
        if self.busy:return
        if self.tool.get()=='Box':
            point=self.point(event);self.box=(*self.anchor,*point);self.draw()
        elif 'brush' in self.tool.get():self.paint(event)

    def release(self,event):
        if self.busy:return
        if self.tool.get()=='Box':
            x,y=self.point(event);ax,ay=self.anchor
            self.box=(min(x,ax),min(y,ay),max(x,ax)+1,max(y,ay)+1)
            self.dirty=True;self.draw()

    def paint(self,event):
        x,y=self.point(event);radius=max(1,min(80,int(self.radius.get())))
        self.strokes.append((x,y,radius,self.tool.get().startswith('+')))
        self.dirty=True;self.draw()

    def refine(self):
        if self.busy:return
        try:
            self.mask=segment(self.frame,self.box,self.strokes,prior=self.mask if self.box is None else None)
            self.strokes=[];self.box=None;self.dirty=True;self.draw()
            self.message.set('Selection refined. Inspect all parts of the eye, then save the correction keyframe.')
            return True
        except Exception as exc:
            self.message.set(f'Selection failed: {exc}')
            return False

    def save(self):
        if self.busy:return
        if (self.strokes or self.box is not None) and not self.refine():return
        if self.mask is None:
            self.message.set('Refine a selection first, or Clear to mark an invisible frame.');return
        self.session.set_key(self.current,self.mask)
        self.app.roi_mode.set('SmartCutout');self.app._mark_dirty();self.dirty=False
        self.message.set(f'Keyframe {self.current} saved. Track clip again after every correction.')

    def clear(self):
        if self.busy:return
        self.mask=np.zeros(self.frame.shape[:2],np.uint8);self.strokes=[];self.box=None
        self.dirty=True;self.draw();self.message.set('Empty mask: save to mark a blink, occlusion or absent target.')

    def delete(self):
        if self.busy:return
        self.session.delete_key(self.current);self.mask=None;self.dirty=False;self.draw()
        self.app._mark_dirty();self.message.set('Keyframe deleted; run Track clip again.')

    def draw(self):
        if not hasattr(self,'frame'):return
        rgb=cv2.cvtColor(self.frame,cv2.COLOR_BGR2RGB)
        if self.mask is not None:
            a=(self.mask>0)[...,None]
            if self.view.get()=='Alpha':
                yy,xx=np.indices(self.mask.shape)
                board=np.where(((xx//8+yy//8)%2)[...,None],175,110)
                rgb=np.where(a,rgb,board).astype('uint8')
            else:rgb=np.where(a,rgb*.55+np.array([40,240,140])*.45,rgb).astype('uint8')
        h,w=rgb.shape[:2]
        fit=min(max(200,self.canvas.winfo_width())/w,max(180,self.canvas.winfo_height())/h,1.)
        self.scale=fit*float(self.zoom.get())
        image=Image.fromarray(rgb).resize((max(1,round(w*self.scale)),max(1,round(h*self.scale))))
        self.photo=ImageTk.PhotoImage(image)
        self.canvas.delete('all');self.canvas.create_image(0,0,anchor='nw',image=self.photo)
        self.canvas.configure(scrollregion=(0,0,image.width,image.height))
        if self.box is not None:self.canvas.create_rectangle(*(v*self.scale for v in self.box),outline='#ffe35c',width=2)
        for x,y,r,fg in self.strokes:
            self.canvas.create_oval((x-r)*self.scale,(y-r)*self.scale,(x+r)*self.scale,(y+r)*self.scale,
                                    outline='#38ff8a' if fg else '#ff5566',width=2)

    def track(self):
        if self.busy:return
        if self.dirty:
            self.message.set('Save or discard the current selection before tracking.');return
        self.busy=True;self.cancelled.clear()
        for button in [self.track_button,self.segment_button,self.save_button]:button.configure(state='disabled')
        def worker():
            try:
                self.session.propagate(progress=lambda a,b:self.events.put(('progress',(a,b))),cancelled=self.cancelled.is_set)
                losses=sum(s['state']=='lost' for s in self.session.status.values())
                self.events.put(('done',f'Tracked {self.session.count} frames · {losses} lost. Inspect and add corrections.'))
            except Exception as exc:self.events.put(('done',str(exc)))
        self.worker=threading.Thread(target=worker,daemon=True);self.worker.start()

    def poll(self):
        try:
            while True:
                kind,value=self.events.get_nowait()
                if kind=='progress':self.message.set(f'Tracking {value[0]}/{value[1]} · Cancel is available')
                else:
                    self.busy=False
                    for button in [self.track_button,self.segment_button,self.save_button]:button.configure(state='normal')
                    self.message.set(value)
        except queue.Empty:pass
        if self.window.winfo_exists():self.window.after(80,self.poll)

    def close(self):
        if self.busy:
            self.cancelled.set();self.message.set('Cancelling; close again after tracking stops.');return
        if self.dirty and not messagebox.askyesno('Unsaved selection','Discard unsaved selection changes?',parent=self.window):return
        self.app.scrub_var.set(self.current)
        self.window.grab_release();self.window.destroy()
        self.app._refresh_preview_frame(self.current)
