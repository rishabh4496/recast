#!/usr/bin/env python3

import os
import sys
import shutil

# Keep math libraries from creating a CPU-sized worker pool before the pipeline
# starts its own workers. setdefault preserves explicit user tuning.
for _thread_env in ('OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
    os.environ.setdefault(_thread_env, '1')
os.environ.setdefault('KMP_BLOCKTIME', '0')
os.environ.setdefault('OMP_WAIT_POLICY', 'PASSIVE')

import warnings
from typing import List
import platform
import threading
import torch

try:
    torch.set_num_threads(1)
except RuntimeError:
    pass  # PyTorch has already started parallel work.
try:
    torch.set_num_interop_threads(1)
except RuntimeError:
    pass  # PyTorch only allows this before its first parallel operation.

try:
    import tensorrt  # registers TensorRT DLL paths on Windows so onnxruntime can find them
except ImportError:
    pass

import onnxruntime as ort
available_providers = ort.get_available_providers()
print("Available ONNX providers at startup:", available_providers)  # Debug

import pathlib

from time import time
from roop.utilities import print_cuda_info
import roop.globals
import roop.utilities as util
import roop.util_ffmpeg as ffmpeg
from roop.ProcessEntry import ProcessEntry
from roop.ProcessMgr import ProcessMgr, _gpu_turn
from roop.ProcessOptions import ProcessOptions
from roop.parts import Parts
from roop.capturer import get_video_frame_total

util.configure_cpu_threads()


process_mgr = None
_preview_process_mgr = None   # dedicated instance for live_swap — never shared with batch
# Guards _preview_process_mgr against a race between live_swap() (called from a
# worker thread of the server) and release_resources()
# (called the instant a batch run starts, e.g. clicking Start). Without this, a
# preview callback that's already past its "is it None?" check can still have the
# global nulled out from under it before its next use, raising
# "AttributeError: 'NoneType' object has no attribute 'process_frame'".
_preview_lock = threading.Lock()


if 'ROCMExecutionProvider' in roop.globals.execution_providers:
    del torch

warnings.filterwarnings('ignore', category=FutureWarning, module='insightface')
warnings.filterwarnings('ignore', category=UserWarning, module='torchvision')


def encode_execution_providers(execution_providers: List[str]) -> List[str]:
    return [execution_provider.replace('ExecutionProvider', '').lower() for execution_provider in execution_providers]


def decode_execution_providers(execution_providers: List[str]) -> List[str]:
    import onnxruntime
    list_providers = [provider for provider, encoded_execution_provider in zip(onnxruntime.get_available_providers(), encode_execution_providers(onnxruntime.get_available_providers()))
            if any(execution_provider in encoded_execution_provider for execution_provider in execution_providers)]
    
    try:
        for i in range(len(list_providers)):
            if list_providers[i] == 'CUDAExecutionProvider':
                list_providers[i] = ('CUDAExecutionProvider', {'device_id': roop.globals.cuda_device_id})
                torch.cuda.set_device(roop.globals.cuda_device_id)
            elif list_providers[i] == 'TensorrtExecutionProvider':
                trt_cache = str(pathlib.Path(__file__).parent.parent / 'models' / 'trt_cache')
                os.makedirs(trt_cache, exist_ok=True)
                list_providers[i] = ('TensorrtExecutionProvider', {
                    'device_id': roop.globals.cuda_device_id,
                    'trt_engine_cache_enable': True,
                    'trt_engine_cache_path': trt_cache,
                })
    except:
        pass

    return list_providers
    
# Force GPU if available
# roop.globals.execution_providers = decode_execution_providers(['cuda'])
# print("Forced execution providers:", roop.globals.execution_providers)  # Debug

def suggest_max_memory() -> int:
    if platform.system().lower() == 'darwin':
        return 4
    return 16


def suggest_execution_providers() -> List[str]:
    import onnxruntime
    return encode_execution_providers(onnxruntime.get_available_providers())


def suggest_execution_threads() -> int:
    if 'DmlExecutionProvider' in roop.globals.execution_providers:
        return 1
    if 'ROCMExecutionProvider' in roop.globals.execution_providers:
        return 1
    return 8


def limit_resources() -> None:
    # limit memory usage
    if roop.globals.max_memory:
        memory = roop.globals.max_memory * 1024 ** 3
        if platform.system().lower() == 'darwin':
            memory = roop.globals.max_memory * 1024 ** 6
        if platform.system().lower() == 'windows':
            import ctypes
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            kernel32.SetProcessWorkingSetSize(-1, ctypes.c_size_t(memory), ctypes.c_size_t(memory))
        else:
            import resource
            resource.setrlimit(resource.RLIMIT_DATA, (memory, memory))



def release_resources() -> None:
    import gc
    from roop.face_util import release_face_analyser
    global process_mgr, _preview_process_mgr

    release_face_analyser()
    if process_mgr is not None:
        process_mgr.release_resources()
        process_mgr = None
    with _preview_lock:
        if _preview_process_mgr is not None:
            _preview_process_mgr.release_resources()
            _preview_process_mgr = None

    gc.collect()
    if torch is not None:
        try:
            if torch.cuda.is_available():
                with torch.cuda.device(roop.globals.cuda_device_id):
                    torch.cuda.empty_cache()
                    torch.cuda.ipc_collect()
        except Exception:
            pass


def _hand_over(old, progress):
    """A new ProcessMgr that starts with the models the old one has already loaded."""
    new = ProcessMgr(progress)
    if old is not None:
        new.processors, old.processors = old.processors, []
        old.release_resources()
    return new


def _start_manager(progress) -> None:
    """Get process_mgr ready for a batch. With keep_models it takes over the preview's models."""
    global process_mgr, _preview_process_mgr

    if not roop.globals.keep_models:
        release_resources()
        process_mgr = ProcessMgr(progress)
        return
    with _preview_lock:
        if process_mgr is None:
            process_mgr, _preview_process_mgr = _preview_process_mgr, None
        process_mgr = _hand_over(process_mgr, progress)


def _finish_manager() -> None:
    """The other way round: the preview goes on with the models of the batch."""
    global process_mgr, _preview_process_mgr

    if not roop.globals.keep_models:
        release_resources()
        return
    with _preview_lock:
        if process_mgr is not None:
            _preview_process_mgr, process_mgr = _hand_over(process_mgr, None), None


def pre_check() -> bool:
    if sys.version_info < (3, 9):
        update_status('Python version is not supported - please upgrade to 3.9 or higher.')
        return False

    util.ensure_bundled_ffmpeg_on_path()
    
    # Only what the default settings need. Every other model is downloaded
    # when it is used for the first time, see roop/processors/.
    from roop.processors.Enhance_GPEN import FILES
    from roop.processors.FaceSwapInsightFace import fetch
    from roop.processors.Mask_XSegZero import fetch as fetch_masks
    from roop import model_files
    import zipfile

    model_folder = util.resolve_relative_path('../models')
    buffalo = os.path.join(model_folder, 'buffalo_l')
    required = ('det_10g.onnx', 'w600k_r50.onnx', '2d106det.onnx', '1k3d68.onnx')
    if not all(os.path.isfile(os.path.join(buffalo, file)) for file in required):
        model_files.fetch('buffalo_l.zip')
        packed = os.path.join(model_folder, 'buffalo_l.zip')
        try:
            os.makedirs(buffalo, exist_ok=True)
            buffalo_root = os.path.realpath(buffalo)
            with zipfile.ZipFile(packed) as archive:
                for info in archive.infolist():
                    leaf = os.path.basename(info.filename.replace("\\", "/"))
                    if info.is_dir() or not leaf.lower().endswith('.onnx'):
                        continue
                    target = os.path.realpath(os.path.join(buffalo_root, leaf))
                    if os.path.dirname(target) != buffalo_root:
                        raise IOError('The buffalo_l model archive contains an unsafe path.')
                    with archive.open(info) as src, open(target, 'wb') as dst:
                        while chunk := src.read(1024 * 1024):
                            dst.write(chunk)
        finally:
            os.remove(packed)   # of no use any more, and a broken one must not be tried again
        if not all(os.path.isfile(os.path.join(buffalo, file)) for file in required):
            raise IOError('The buffalo_l model archive is incomplete.')
    fetch('hyperswap_zero')
    fetch_masks()
    model_files.fetch(FILES[256][0], FILES[1024][0], 'hrffa.onnx')
    try:
        model_files.fetch('scrfd_34g_gnkps.onnx')
    except Exception as exc:  # no internet right after an update, for example
        update_status(f'The better face finder could not be downloaded, the present one goes on working: {exc}')

    print_cuda_info()  # Debug CUDA during pre-check


    if not shutil.which('ffmpeg'):
       update_status('ffmpeg is not installed.')
    return True

def update_status(message: str) -> None:
    print(message)




GPEN_MODELS = {'GPEN': '512', 'GPEN 256': '256', 'GPEN 1024': '1024', 'GPEN Zero': 'zero'}


def get_processing_plugins(masking_engine, swap_model='inswapper'):
    """Build the processor dict for ProcessOptions."""
    processors = {"faceswap": {"model": swap_model}}
    if masking_engine is not None:
        processors.update({masking_engine: {}})
    
    if roop.globals.selected_enhancer == 'GFPGAN':
        processors.update({"gfpgan": {}})
    elif roop.globals.selected_enhancer == 'Codeformer':
        processors.update({"codeformer": {}})
    elif roop.globals.selected_enhancer == 'DMDNet':
        processors.update({"dmdnet": {}})
    elif roop.globals.selected_enhancer in GPEN_MODELS:
        processors.update({"gpen": {"model": GPEN_MODELS[roop.globals.selected_enhancer]}})
    elif roop.globals.selected_enhancer == 'Restoreformer++':
        processors.update({"restoreformer++": {}})
    return processors


def live_swap(frame, options, paints=(), number=0, stage_timings=None, cancelled=None):
    global _preview_process_mgr

    if frame is None:
        return frame

    with _preview_lock:
        with _gpu_turn():
            if _preview_process_mgr is None:
                _preview_process_mgr = ProcessMgr(None)

            _preview_process_mgr.initialize(roop.globals.INPUT_FACESETS, roop.globals.TARGET_FACES, options)
            _preview_process_mgr._preview_stage_timings = stage_timings
            _preview_process_mgr._preview_cancelled = cancelled
            try:
                newframe = _preview_process_mgr.process_frame(frame, paints=paints, number=number)
            finally:
                _preview_process_mgr._preview_stage_timings = None
                _preview_process_mgr._preview_cancelled = None
    if newframe is None:
        return frame
    return newframe


def batch_process_regular(files:list[ProcessEntry], masking_engine:str, new_clip_text:str, restore_original_mouth, num_swap_steps, progress, selected_index = 0, use_3d_recon=False,
                          use_source_bank=False, use_frontalization=False,
                          frontalization_threshold=25.0, swap_model='inswapper',
                          inner_mouth_blend=0.0, expression_strength=0.0,
                          expression_preset=None, steady_video=False, match_light=0.0) -> None:
    limit_resources()
    _start_manager(progress)
    if selected_index < 0 or len(roop.globals.INPUT_FACESETS) <= selected_index:
        selected_index = 0
    options = ProcessOptions(get_processing_plugins(masking_engine, swap_model=swap_model),
                              roop.globals.distance_threshold, roop.globals.blend_ratio,
                              roop.globals.face_swap_mode, selected_index, new_clip_text, num_swap_steps,
                              roop.globals.subsample_size, restore_original_mouth,
                              use_3d_recon=use_3d_recon,
                              use_source_bank=use_source_bank,
                              use_frontalization=use_frontalization,
                              frontalization_threshold=frontalization_threshold,
                              swap_model=swap_model,
                              inner_mouth_blend=inner_mouth_blend,
                              expression_strength=expression_strength,
                              expression_preset=expression_preset,
                              steady_video=steady_video, match_light=match_light)
    options.splice_mode = getattr(options, "splice_mode", getattr(roop.globals, "splice_mode", "auto"))
    process_mgr.initialize(roop.globals.INPUT_FACESETS, roop.globals.TARGET_FACES, options)

    batch_process(files)


def batch_process(files:list[ProcessEntry]) -> None:
    util.disable_windows_eco_qos()
    roop.globals.processing = True

    # limit threads for some providers
    max_threads = suggest_execution_threads()
    if max_threads == 1:
        roop.globals.execution_threads = 1

    imagefiles:list[ProcessEntry] = []
    videofiles:list[ProcessEntry] = []
           
    update_status('Sorting videos/images')


    for index, f in enumerate(files):
        fullname = f.filename
        if util.is_video(fullname) or util.has_extension(fullname, ['gif']) or util.is_animated_webp(fullname):
            destination = util.get_destfilename_from_path(fullname, roop.globals.output_path, f'__temp.{roop.globals.CFG.output_video_format}')
            f.finalname = destination
            videofiles.append(f)

        elif util.has_image_extension(fullname):
            destination = util.get_destfilename_from_path(fullname, roop.globals.output_path, f'.{roop.globals.CFG.output_image_format}')
            destination = util.replace_template(destination, index=index)
            pathlib.Path(os.path.dirname(destination)).mkdir(parents=True, exist_ok=True)
            f.finalname = destination
            imagefiles.append(f)



    if(len(imagefiles) > 0):
        update_status('Processing image(s)')
        origimages = []
        fakeimages = []
        for f in imagefiles:
            origimages.append(f.filename)
            fakeimages.append(f.finalname)

        process_mgr.run_batch(origimages, fakeimages, roop.globals.execution_threads, {f.filename: f.paints for f in imagefiles})
        origimages.clear()
        fakeimages.clear()

    if(len(videofiles) > 0):
        process_mgr.frames_before = len(imagefiles)
        for index,v in enumerate(videofiles):
            if not roop.globals.processing:
                end_processing('Processing stopped!')
                return
            parts = Parts(roop.globals.output_path, pathlib.Path(v.filename).stem)
            if parts.done:      # by an earlier run of this job
                process_mgr.frames_before += v.endframe - v.startframe
                continue
            fps = v.fps if v.fps > 0 else util.detect_fps(v.filename)
            if v.endframe == 0:
                v.endframe = get_video_frame_total(v.filename)

            update_status(f'Creating {os.path.basename(v.finalname)} with {fps} FPS...')

            start_processing = time()
            if util.has_extension(v.filename, ['gif']) or util.is_animated_webp(v.filename):
                skip_audio = True
            else:
                skip_audio = roop.globals.skip_audio
            process_mgr.run_batch_inmem(v.filename, v.finalname, v.startframe, v.endframe, fps,roop.globals.execution_threads, skip_audio, v.paints)
            # The server stage callback consumes the same report for job history;
            # keep it available to other Stage 4 callers as well.
            roop.globals.last_splice_report = getattr(process_mgr, "last_splice_report", None)
            roop.globals.last_stage_decode_counts = dict(getattr(process_mgr, "stage_decode_counts", {}))
            roop.globals.last_scan_stats = list(getattr(process_mgr, "scanned", ()))

            if not roop.globals.processing:
                end_processing('Processing stopped!')
                return
            
            video_file_name = v.finalname
            if os.path.isfile(video_file_name):
                destination = ''
                if util.has_extension(v.filename, ['gif']) or util.is_animated_webp(v.filename):
                    gifname = util.get_destfilename_from_path(v.filename, roop.globals.output_path, '.gif')
                    destination = util.replace_template(gifname, index=index)
                    pathlib.Path(os.path.dirname(destination)).mkdir(parents=True, exist_ok=True)

                    update_status('Creating final GIF')
                    # Pass fps explicitly so the GIF matches the original source
                    # timing — avoids a lossy re-detect from the intermediate MP4.
                    # An older GIF of the same name must not pass for a new one and cost the finished MP4.
                    if ffmpeg.create_gif_from_video(video_file_name, destination, target_fps=fps,
                                                    preserve_timing=True) and os.path.isfile(destination):
                        os.remove(video_file_name)
                    else:
                        update_status('The GIF could not be made. The video was kept.')
                        destination = ''
                else:
                    skip_audio = roop.globals.skip_audio
                    destination = util.replace_template(video_file_name, index=index)
                    pathlib.Path(os.path.dirname(destination)).mkdir(parents=True, exist_ok=True)

                    if not skip_audio:
                        ok = ffmpeg.restore_audio(video_file_name, v.filename, process_mgr.sound_spans, destination)
                        if ok and os.path.isfile(destination):
                            os.remove(video_file_name)
                        else:
                            update_status('The sound could not be restored, saving the video without it.')
                            os.replace(video_file_name, destination)
                    else:
                        shutil.move(video_file_name, destination)
                    temp_splice = video_file_name + ".splice.json"
                    if os.path.isfile(temp_splice) and destination and os.path.isfile(destination):
                        os.replace(temp_splice, destination + ".splice.json")

                if os.path.isfile(destination):
                    server_job = os.path.isfile(os.path.join(roop.globals.output_path, "job.json"))
                    Parts(roop.globals.output_path, pathlib.Path(v.filename).stem).finish(cleanup=not server_job)
            else:
                update_status(f'Failed processing {os.path.basename(v.finalname)}!')
            process_mgr.frames_before += v.endframe - v.startframe
            elapsed_time = max(time() - start_processing, 1e-6)
            average_fps = (v.endframe - v.startframe) / elapsed_time
            update_status(f'\nProcessing {os.path.basename(destination)} took {elapsed_time:.2f} secs, {average_fps:.2f} frames/s')
            import gc
            gc.collect()
            try:
                if torch.cuda.is_available():
                    with torch.cuda.device(roop.globals.cuda_device_id):
                        torch.cuda.empty_cache()
            except Exception:
                pass
    end_processing('Finished')


def end_processing(msg:str):
    update_status(msg)
    _finish_manager()
