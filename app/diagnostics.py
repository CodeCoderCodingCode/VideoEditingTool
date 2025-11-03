def system_summary(engine_name: str, use_vram: bool):
    try:
        import platform, sys
        import cv2
        # Torch details
        try:
            import torch
            cuda = torch.cuda.is_available()
            dev_name = ''
            try:
                if cuda:
                    dev_name = torch.cuda.get_device_name(0)
            except Exception:
                dev_name = ''
            torch_info = f"torch {getattr(torch,'__version__','n/a')} cuda={'Y' if cuda else 'N'}{(' '+dev_name) if dev_name else ''}"
            # torchvision check
            try:
                import torchvision
                torch_info += f" tv {getattr(torchvision,'__version__','n/a')}"
            except Exception:
                pass
        except Exception:
            torch_info = "torch n/a"
        # OpenCV
        try:
            cvv = getattr(cv2, '__version__', 'n/a')
            cvcuda = 'Y' if (hasattr(cv2,'cuda') and cv2.cuda.getCudaEnabledDeviceCount()>0) else 'N'
            cv_info = f"cv {cvv} cuda={cvcuda}"
        except Exception:
            cv_info = "cv n/a"
        # psutil metrics if available
        extra = ''
        try:
            import psutil, os
            cpu = psutil.cpu_percent(interval=0.0)
            mem = psutil.virtual_memory().percent
            cores = os.cpu_count()
            extra = f" | CPU {cpu:.0f}% MEM {mem:.0f}% CORES {cores}"
        except Exception:
            pass
        res = f"System: {engine_name} | VRAM={'ON' if use_vram else 'OFF'} | {torch_info} | {cv_info}{extra}"
        return res
    except Exception as e:
        return f"System info error: {e}"
