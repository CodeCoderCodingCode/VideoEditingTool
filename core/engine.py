# File: core/engine.py
#
# Lightweight engine abstraction to prepare for future backends (e.g., PyTorch).
# Current app behavior remains unchanged; this module is not wired by default.

from typing import Any, Dict, List, Optional


class BaseEngine:
    """
    Abstract processing engine. Implementations should accept a BGR numpy frame and
    return a processed BGR numpy frame of the same size.
    """

    name = "base"

    def process_frame(
        self,
        frame,
        style_name: str,
        overlays: Optional[List[str]] = None,
        templates: Optional[List[str]] = None,
        params: Optional[Dict[str, Any]] = None,
        preview: bool = False,
    ):
        raise NotImplementedError


class OpenCVEngine(BaseEngine):
    name = "opencv"

    def __init__(self, use_vram: bool = False):
        self.use_vram = bool(use_vram)
        try:
            # Ask filters to toggle CUDA usage where supported
            from filters import set_use_cuda, _cuda_available
            set_use_cuda(self.use_vram)
            print(f"[OpenCVEngine] use_vram={self.use_vram}, cuda_available={_cuda_available()}")

        except Exception:
            print("[OpenCVEngine] CUDA toggle not available in filters")

    def set_use_vram(self, flag: bool):
        self.use_vram = bool(flag)
        try:
            from filters import set_use_cuda, _cuda_available
            set_use_cuda(self.use_vram)
            print(f"[OpenCVEngine] set_use_vram={self.use_vram}, cuda_available={_cuda_available()}")
        except Exception:
            print("[OpenCVEngine] Failed to set CUDA toggle")

    def process_frame(
        self,
        frame,
        style_name: str,
        overlays=None,
        templates=None,
        params=None,
        preview: bool = False,
    ):
        # Late import to avoid circular deps and keep startup snappy
        from filters import apply_style_to_frame

        return apply_style_to_frame(
            frame,
            style_name,
            overlays=overlays,
            templates=templates,
            params=params or {},
            preview=preview,
        )


class TorchEngine(BaseEngine):
    name = "torch"

    def __init__(self, use_vram: bool = False):
        try:
            import torch  # noqa: F401
        except Exception as e:
            self._torch_error = e
            self._torch = None
        else:
            import torch
            self._torch_error = None
            self._torch = torch
        self.use_vram = bool(use_vram)
        self.device = self._pick_device()
        # temporal buffers
        self._trail = []
        self._frame_idx = 0
        if self._torch is None:
            print(f"[TorchEngine] Torch unavailable: {self._torch_error}")
        else:
            print(f"[TorchEngine] torch_version={self._torch.__version__}, cuda_is_available={self._torch.cuda.is_available()} device={self.device}")

    def _pick_device(self):
        if self._torch is None:
            return "cpu"
        try:
            if self.use_vram and self._torch.cuda.is_available():
                return "cuda"
        except Exception:
            pass
        return "cpu"

    def set_use_vram(self, flag: bool):
        self.use_vram = bool(flag)
        self.device = self._pick_device()
        self.reset_temporal()

    def _to_numpy_bgr(self, t):
        # t: float tensor typically in 0..1, shape [1,3,H,W] RGB
        torch = self._torch
        t = t.detach().clamp(0, 1).mul(255.0).round().to(torch.uint8)
        # HWC uint8 RGB on CPU, contiguous
        t = t.squeeze(0).permute(1, 2, 0).contiguous().cpu().numpy()
        # RGB->BGR
        return t[..., ::-1].copy()

    def _from_numpy_bgr(self, frame):
        # frame: uint8 BGR
        import numpy as np
        bgr = frame
        rgb = bgr[..., ::-1].copy()
        t = self._torch.from_numpy(rgb).to(self.device).float() / 255.0  # HWC RGB
        t = t.permute(2, 0, 1).unsqueeze(0)  # 1x3xHxW
        return t

    def reset_temporal(self):
        try:
            self._trail = []
            self._frame_idx = 0
        except Exception:
            pass

    def process_frame(self, frame, style_name, overlays=None, templates=None, params=None, preview: bool = False):
        if self._torch_error is not None or self._torch is None:
            raise RuntimeError(
                f"Torch backend unavailable: {self._torch_error}. Install PyTorch to enable this engine."
            )
        params = params or {}
        # Support a couple of basic torch-only styles; otherwise defer to OpenCV apply_style_to_frame
        if isinstance(style_name, str) and style_name.startswith("Torch:"):
            name = style_name.split(":", 1)[1].strip().lower()
            t = self._from_numpy_bgr(frame)
            if name == "invert":
                out = 1.0 - t
                return self._to_numpy_bgr(out)
            if name == "brightness":
                delta = float(params.get("delta", 0.0)) / 255.0
                out = t + delta
                return self._to_numpy_bgr(out)
            if name == "box blur":
                k = int(params.get("ksize", 5) or 5)
                k = max(1, k)
                # simple avg pooling
                import torch
                out = torch.nn.functional.avg_pool2d(t, kernel_size=k, stride=1, padding=k//2)
                return self._to_numpy_bgr(out)
            if name == "quantize":
                levels = int(params.get("levels", 6) or 6)
                levels = max(2, min(64, levels))
                out = (t * (levels - 1)).round() / (levels - 1)
                return self._to_numpy_bgr(out)
            if name == "sobel":
                import torch


                kx = torch.tensor([[1,0,-1],[2,0,-2],[1,0,-1]], dtype=t.dtype, device=self.device).view(1,1,3,3)
                ky = torch.tensor([[1,2,1],[0,0,0],[-1,-2,-1]], dtype=t.dtype, device=self.device).view(1,1,3,3)
                # luminance
                rgb = t
                luma = 0.299*rgb[:,0:1] + 0.587*rgb[:,1:2] + 0.114*rgb[:,2:3]
                gx = torch.nn.functional.conv2d(luma, kx, padding=1)
                gy = torch.nn.functional.conv2d(luma, ky, padding=1)
                mag = torch.clamp((gx.abs() + gy.abs()), 0, 1)
                out = torch.cat([mag, mag, mag], dim=1)
                return self._to_numpy_bgr(out)
            if name == "sepia":
                import torch
                s = float(params.get("strength", 1.0) or 1.0)
                # 3x3 RGB->Sepia kernel
                K = torch.tensor([[0.393,0.769,0.189],[0.349,0.686,0.168],[0.272,0.534,0.131]], dtype=t.dtype, device=self.device)
                rgb = t.squeeze(0).permute(1,2,0)  # HWC
                sep = torch.tensordot(rgb, K.t(), dims=1).clamp(0,1)
                out = (rgb*(1.0 - s) + sep*s).permute(2,0,1).unsqueeze(0)
                return self._to_numpy_bgr(out)
            if name == "gamma":
                g = max(0.01, float(params.get("gamma", 1.0) or 1.0))
                out = t.pow(1.0/g)
                return self._to_numpy_bgr(out)
            if name == "pixelate":
                import torch
                bsz = int(params.get("block", 8) or 8)
                n,c,h,w = t.shape
                hs = max(1, h//max(1, bsz))
                ws = max(1, w//max(1, bsz))
                small = torch.nn.functional.interpolate(t, size=(hs, ws), mode='bilinear', align_corners=False)
                big = torch.nn.functional.interpolate(small, size=(h, w), mode='nearest')
                return self._to_numpy_bgr(big)
            if name == "zoom":
                import torch
                factor = float(params.get("zoom_factor", params.get("factor", 1.2)) or 1.2)
                factor = max(1.0, min(4.0, factor))
                n, c, h, w = t.shape
                if factor <= 1.001:
                    return self._to_numpy_bgr(t)
                new_h = max(1, int(round(h / factor)))
                new_w = max(1, int(round(w / factor)))
                y1 = max(0, (h - new_h) // 2)
                x1 = max(0, (w - new_w) // 2)
                y2 = min(h, y1 + new_h)
                x2 = min(w, x1 + new_w)
                cropped = t[:, :, y1:y2, x1:x2]
                zoomed = torch.nn.functional.interpolate(cropped, size=(h, w), mode='bilinear', align_corners=False)
                return self._to_numpy_bgr(zoomed)
            if name == "noise":
                import torch
                sigma = float(params.get("sigma", 0.08) or 0.08)
                out = (t + sigma*torch.randn_like(t)).clamp(0.0, 1.0)
                return self._to_numpy_bgr(out)
            if name == "edge glow":
                import torch
                amt = float(params.get("amount", 0.6) or 0.6)
                kx = torch.tensor([[1,0,-1],[2,0,-2],[1,0,-1]], dtype=t.dtype, device=self.device).view(1,1,3,3)
                ky = torch.tensor([[1,2,1],[0,0,0],[-1,-2,-1]], dtype=t.dtype, device=self.device).view(1,1,3,3)
                rgb = t
                luma = 0.299*rgb[:,0:1] + 0.587*rgb[:,1:2] + 0.114*rgb[:,2:3]
                gx = torch.nn.functional.conv2d(luma, kx, padding=1)
                gy = torch.nn.functional.conv2d(luma, ky, padding=1)
                mag = (gx.abs() + gy.abs()).clamp(0,1)
                edge_col = torch.cat([mag, mag, mag], dim=1)
                out = (rgb*(1.0-amt) + edge_col*amt).clamp(0,1)
                return self._to_numpy_bgr(out)
            if name == "thermal vision":
                import torch
                m = int(params.get("map", 1) or 1)
                rgb = t
                luma = (0.299*rgb[:,0:1] + 0.587*rgb[:,1:2] + 0.114*rgb[:,2:3]).clamp(0,1)
                if m == 1:
                    # INFERNO-like: dark->purple->orange->yellow
                    r = luma**0.5
                    g = (luma**1.5)
                    b = (1.0 - luma)**1.5
                else:
                    # HOT-like: dark->red->yellow->white
                    r = luma
                    g = (luma*0.8 + 0.2)
                    b = (luma*0.3)
                out = torch.cat([b.clamp(0,1), g.clamp(0,1), r.clamp(0,1)], dim=1)
                return self._to_numpy_bgr(out)
            if name == "chromatic aberration":
                import torch
                dx = int(params.get("dx", 2) or 2); dy = int(params.get("dy", 1) or 1)
                n,c,h,w = t.shape
                def shift(ch, dx, dy):
                    padl = max(0, dx); padr = max(0, -dx)
                    padt = max(0, dy); padb = max(0, -dy)
                    chp = torch.nn.functional.pad(ch, (padl,padr,padt,padb), mode='reflect')
                    return chp[:, :, padt: padt+h, padl: padl+w]
                r = shift(t[:,0:1], dx, dy)
                b = shift(t[:,2:3], -dx, -dy)
                out = torch.cat([b, t[:,1:2], r], dim=1)
                return self._to_numpy_bgr(out)
            if name == "wave distortion":
                import torch
                amp = float(params.get("amp", 10.0) or 10.0)
                freq = float(params.get("freq", 3.0) or 3.0)
                n,c,h,w = t.shape
                yy, xx = torch.meshgrid(torch.arange(h, device=self.device), torch.arange(w, device=self.device), indexing='ij')
                dx = amp * torch.sin(2*torch.pi * yy / max(1.0, (h/freq)))
                grid_x = (xx + dx).clamp(0, w-1) / (w-1) * 2 - 1
                grid_y = (yy).clamp(0, h-1) / (h-1) * 2 - 1
                grid = torch.stack([grid_x, grid_y], dim=-1).unsqueeze(0).repeat(n,1,1,1)
                out = torch.nn.functional.grid_sample(t, grid, mode='bilinear', padding_mode='reflection', align_corners=True)
                return self._to_numpy_bgr(out)
            if name == "color grade":
                preset = int(params.get("preset", 0) or 0)
                strength = float(params.get("strength", 0.6) or 0.6)
                f = t.clamp(0,1)
                if preset == 0:
                    graded = f.clone()
                    graded[:,2:3] = (graded[:,2:3]*1.2).clamp(0,1)
                    graded[:,1:2] = (graded[:,1:2]*1.05).clamp(0,1)
                    graded[:,0:1] = (graded[:,0:1]*1.15).clamp(0,1)
                elif preset == 1:
                    graded = f.pow(0.9)
                    graded = (graded * torch.tensor([1.05,1.0,0.95], device=self.device).view(1,3,1,1)).clamp(0,1)
                else:
                    graded = f.clone()
                    graded[:,2:3] = (graded[:,2:3]*1.2).clamp(0,1)
                    graded[:,1:2] = (graded[:,1:2]*0.9).clamp(0,1)
                    graded[:,0:1] = (graded[:,0:1]*1.15).clamp(0,1)
                out = (f*(1.0-strength) + graded*strength).clamp(0,1)
                return self._to_numpy_bgr(out)
            if name == "cartoon":
                import torch
                edge_th = int(params.get("edge_th", 150) or 150)
                # box blur approximation
                k = 5
                out = torch.nn.functional.avg_pool2d(t, kernel_size=k, stride=1, padding=k//2)
                # edges
                kx = torch.tensor([[1,0,-1],[2,0,-2],[1,0,-1]], dtype=t.dtype, device=self.device).view(1,1,3,3)
                ky = torch.tensor([[1,2,1],[0,0,0],[-1,-2,-1]], dtype=t.dtype, device=self.device).view(1,1,3,3)
                luma = 0.299*out[:,0:1] + 0.587*out[:,1:2] + 0.114*out[:,2:3]
                gx = torch.nn.functional.conv2d(luma, kx, padding=1)
                gy = torch.nn.functional.conv2d(luma, ky, padding=1)
                mag = (gx.abs() + gy.abs())
                edges = (1.0 - (mag / (mag.max()+1e-6))).clamp(0,1)
                edges = (edges > (edge_th/255.0)).float()
                out = out * edges
                return self._to_numpy_bgr(out)
            if name == "oil paint":
                import torch
                levels = int(params.get("levels", 8) or 8)
                k = 5
                sm = torch.nn.functional.avg_pool2d(t, kernel_size=k, stride=1, padding=k//2)
                lv = max(2, min(64, levels))
                out = (sm * (lv-1)).round() / (lv-1)
                return self._to_numpy_bgr(out)
            if name == "ink sketch":
                import torch
                th = int(params.get("th", 120) or 120)
                luma = (0.299*t[:,0:1] + 0.587*t[:,1:2] + 0.114*t[:,2:3]).clamp(0,1)
                kx = torch.tensor([[1,0,-1],[2,0,-2],[1,0,-1]], dtype=t.dtype, device=self.device).view(1,1,3,3)
                ky = torch.tensor([[1,2,1],[0,0,0],[-1,-2,-1]], dtype=t.dtype, device=self.device).view(1,1,3,3)
                gx = torch.nn.functional.conv2d(luma, kx, padding=1)
                gy = torch.nn.functional.conv2d(luma, ky, padding=1)
                mag = (gx.abs() + gy.abs()).clamp(0,1)
                mask = (1.0 - (mag / (mag.max()+1e-6)))
                bw = (mask > (th/255.0)).float()
                out = torch.cat([bw,bw,bw], dim=1)
                return self._to_numpy_bgr(out)
            if name == "echo trail":
                import torch
                length = int(params.get("length", 8) or 8)
                decay = float(params.get("decay", 0.6) or 0.6)
                self._trail.append(t)
                self._trail = self._trail[-max(1,length):]
                wsum = 0.0
                acc = None
                for i,tt in enumerate(reversed(self._trail)):
                    w = (decay**i)
                    acc = tt*w if acc is None else acc + tt*w
                    wsum += w
                out = (acc / max(wsum,1e-6)).clamp(0,1)
                return self._to_numpy_bgr(out)
            if name == "timeshift blend":
                import torch
                delay = int(params.get("delay", 6) or 6)
                alpha = float(params.get("alpha", 0.5) or 0.5)
                self._trail.append(t)
                if len(self._trail) > delay:
                    past = self._trail[-1-delay]
                else:
                    past = t
                out = (t*(1.0-alpha) + past*alpha).clamp(0,1)
                self._trail = self._trail[-(delay+2):]
                return self._to_numpy_bgr(out)
            if name == "neon flow":
                import torch
                self._frame_idx += 1
                speed = float(params.get("speed", 1.0) or 1.0)
                glow = float(params.get("glow", 0.7) or 0.7)
                sat = float(params.get("sat", 1.2) or 1.2)
                hue_amp = int(params.get("hue", 60) or 60)
                # base saturation boost
                rgb = t
                gray = (0.299*rgb[:,0:1] + 0.587*rgb[:,1:2] + 0.114*rgb[:,2:3]).clamp(0,1)
                base = (gray + sat*(rgb - gray)).clamp(0,1)
                # neon edges
                kx = torch.tensor([[1,0,-1],[2,0,-2],[1,0,-1]], dtype=t.dtype, device=self.device).view(1,1,3,3)
                ky = torch.tensor([[1,2,1],[0,0,0],[-1,-2,-1]], dtype=t.dtype, device=self.device).view(1,1,3,3)
                luma = (0.299*rgb[:,0:1] + 0.587*rgb[:,1:2] + 0.114*rgb[:,2:3]).clamp(0,1)
                gx = torch.nn.functional.conv2d(luma, kx, padding=1)
                gy = torch.nn.functional.conv2d(luma, ky, padding=1)
                mag = (gx.abs() + gy.abs()).clamp(0,1)
                # animated hue: cycle channels with phase
                phase = (self._frame_idx * speed) % 360.0
                rad = (phase/180.0)*3.14159265
                rcol = (0.5*(torch.sin(rad)+1.0)).view(1,1,1,1)
                gcol = (0.5*(torch.sin(rad+2.094)+1.0)).view(1,1,1,1)
                bcol = (0.5*(torch.sin(rad+4.188)+1.0)).view(1,1,1,1)
                neon = torch.cat([bcol.expand_as(mag), gcol.expand_as(mag), rcol.expand_as(mag)], dim=1) * mag
                # glow via avg blur
                k = int(max(3, min(21, int(5 + glow*12))))
                neon_glow = torch.nn.functional.avg_pool2d(neon, kernel_size=k, stride=1, padding=k//2)
                out = (base*(1.0-0.5*glow) + neon_glow*(0.8*glow)).clamp(0,1)
                return self._to_numpy_bgr(out)
            if name == "sharpen":
                import torch
                amt = float(params.get("amount", 1.0) or 1.0)
                k = torch.tensor([[0,-1,0],[-1,5.0+amt,-1],[0,-1,0]], dtype=t.dtype, device=self.device).view(1,1,3,3)
                rgb = t
                out = torch.cat([
                    torch.nn.functional.conv2d(rgb[:,0:1], k, padding=1),
                    torch.nn.functional.conv2d(rgb[:,1:2], k, padding=1),
                    torch.nn.functional.conv2d(rgb[:,2:3], k, padding=1),
                ], dim=1)
                return self._to_numpy_bgr(out)
            if name == "contrast":
                c = float(params.get("contrast", 1.0) or 1.0)
                b = float(params.get("brightness", 0.0) or 0.0)
                out = (t * c + b).clamp(0.0, 1.0)
                return self._to_numpy_bgr(out)
            if name == "saturation":
                s = float(params.get("s", 1.0) or 1.0)
                rgb = t
                gray = (0.299*rgb[:,0:1] + 0.587*rgb[:,1:2] + 0.114*rgb[:,2:3]).clamp(0,1)
                out = (gray + s*(rgb - gray)).clamp(0.0, 1.0)
                return self._to_numpy_bgr(out)
            if name == "gaussian blur":
                import torch
                sigma = float(params.get("sigma", 1.2) or 1.2)
                sz = max(3, int(2.0*round(3*sigma)+1))
                x = torch.arange(sz, dtype=t.dtype, device=self.device) - (sz//2)
                g1d = torch.exp(-(x**2)/(2*sigma*sigma))
                g1d = (g1d / g1d.sum()).view(1,1,1,sz)
                rgb = t
                pad = sz//2
                out = rgb
                out = torch.nn.functional.conv2d(out, g1d.expand(3,1,1,sz), padding=(0,pad), groups=1)
                g1dv = g1d.transpose(2,3)
                out = torch.nn.functional.conv2d(out, g1dv.expand(3,1,sz,1), padding=(pad,0), groups=1)
                return self._to_numpy_bgr(out)
            if name == "vignette":
                import torch
                n, c, h, w = t.shape
                yy, xx = torch.meshgrid(torch.arange(h, device=self.device), torch.arange(w, device=self.device), indexing='ij')
                yy = (yy.float() - h/2)/(h/2)
                xx = (xx.float() - w/2)/(w/2)
                r = torch.sqrt(xx*xx + yy*yy)
                strength = float(params.get("strength", 0.5) or 0.5)
                mask = torch.clamp(1.0 - strength*r, 0.0, 1.0).view(1,1,h,w)
                out = t * mask
                return self._to_numpy_bgr(out)
            if name == "upscale x2":
                import torch
                import torch.nn.functional as F
                n, c, h, w = t.shape
                up = F.interpolate(t, scale_factor=2.0, mode='bilinear', align_corners=False)
                # downsample back to original size to preserve a mild SR-like sharpening effect
                back = F.interpolate(up, size=(h, w), mode='bicubic', align_corners=False)
                return self._to_numpy_bgr(back)
            if name == "person detect":
                try:
                    import torchvision
                    import torch
                    import cv2
                    if not hasattr(self, '_detector') or self._detector is None:
                        try:
                            weights = getattr(getattr(torchvision.models.detection, 'FasterRCNN_ResNet50_FPN_Weights', None), 'DEFAULT', None)
                        except Exception:
                            weights = None
                        self._detector = torchvision.models.detection.fasterrcnn_resnet50_fpn(weights=weights).to(self.device).eval()
                    with torch.no_grad():
                        pred = self._detector([t.squeeze(0)])[0]
                    boxes = pred.get('boxes')
                    scores = pred.get('scores')
                    labels = pred.get('labels')
                    res = frame.copy()
                    if boxes is not None and scores is not None and labels is not None:
                        thr = float(params.get('thr', 0.6) or 0.6)
                        for b, s, lab in zip(boxes, scores, labels):
                            try:
                                if float(s.item()) < thr:
                                    continue
                                # COCO label 1 == person
                                if int(lab.item()) != 1:
                                    continue
                                x1,y1,x2,y2 = [int(v) for v in b.to('cpu').numpy().tolist()]
                                cv2.rectangle(res, (x1,y1), (x2,y2), (0,255,0), 2)
                            except Exception:
                                pass
                    return res
                except Exception:
                    return frame
            # fallback passthrough for unknown torch style
            return frame

        # For non-torch styles, reuse OpenCV path so Torch engine can still run them
        from filters import apply_style_to_frame
        return apply_style_to_frame(
            frame,
            style_name,
            overlays=overlays,
            templates=templates,
            params=params or {},
            preview=preview,
        )


def get_engine(name: str, use_vram: bool = False) -> BaseEngine:
    name = (name or "opencv").lower()
    if name == "opencv":
        return OpenCVEngine(use_vram=use_vram)
    if name == "torch":

        return TorchEngine(use_vram=use_vram)
    # default fallback
    return OpenCVEngine()
