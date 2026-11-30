"""Procedural test drawings with independent geometry ground truth (not real video).

These are engineering fixtures, not independently human-annotated eye/animal clips.
"""
import cv2
import numpy as np


def clip(kind, hard=False):
    frames, labels = [], []
    for i in range(18):
        frame = np.full((120, 180, 3), (65, 95, 125), np.uint8)
        mask = np.zeros(frame.shape[:2], np.uint8)
        if kind == 'eye':
            cx, cy = 60 + i * 2, 57
            if not (hard and 8 <= i <= 10):
                cv2.ellipse(mask, (cx, cy), (24, 12), 0, 0, 360, 255, -1)
                frame[mask > 0] = (220, 225, 235)
                cv2.circle(frame, (cx, cy), 9, (40, 110, 80), -1)
                cv2.circle(frame, (cx, cy), 4, (10, 10, 10), -1)
                cv2.circle(frame, (cx - 3, cy - 3), 2, (255, 255, 255), -1)
        else:
            cx = 38 + i * (5 if hard else 2)
            cy = 58 + round(4 * np.sin(i / 3))
            if kind == 'object':
                points = np.array([[cx-16,cy-14],[cx+18,cy-14],[cx+23,cy+6],[cx+4,cy+18],[cx-17,cy+10]])
                cv2.fillPoly(mask, [points], 255)
            elif kind == 'bodypart':
                cv2.rectangle(mask,(cx-10,cy-15),(cx+10,cy+25),255,-1)
                cv2.circle(mask,(cx,cy-12),14,255,-1)
                for j in range(4): cv2.rectangle(mask,(cx-12+j*7,cy-33),(cx-8+j*7,cy-10),255,-1)
            else:
                cv2.ellipse(mask,(cx,cy),(24+round(i/6),12),0,0,360,255,-1)
                cv2.circle(mask,(cx+24,cy-11),10,255,-1)
                cv2.line(mask,(cx-20,cy),(cx-34,cy-18),255,4)
                for j in [-13,12]:cv2.line(mask,(cx+j,cy+6),(cx+j+round(5*np.sin(i)),cy+29),255,5)
            frame[mask > 0] = (60, 185, 210)
            # Texture is independent of the tracker and moves with the target.
            for y in range(cy-28,cy+30,7):
                for x in range(cx-20,cx+25,7):
                    if 0<=x<180 and 0<=y<120 and mask[y,x]:cv2.circle(frame,(x,y),1,(20,50,80),-1)
            if hard and 8 <= i <= 10:
                # Full occlusion, no visible target ground truth.
                frame[:] = (65,95,125);mask[:] = 0
                # A distant lookalike must not be automatically reacquired.
                cv2.rectangle(frame,(8,8),(24,22),(60,185,210),-1)
        frames.append(frame);labels.append(mask)
    return frames, labels


def write_video(path, frames):
    writer=cv2.VideoWriter(str(path),cv2.VideoWriter_fourcc(*'FFV1'),12,(frames[0].shape[1],frames[0].shape[0]))
    if not writer.isOpened(): raise RuntimeError('Lossless test writer unavailable')
    for frame in frames:writer.write(frame)
    writer.release()
