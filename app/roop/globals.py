from settings import Settings
from typing import List

output_path = None
cuda_device_id = 0
keep_models = False  # keep models loaded between batches
autorotate_faces = None
skip_audio = None
video_encoder = None
video_quality = None
max_memory = None
execution_providers: List[str] = ['CUDAExecutionProvider', 'CPUExecutionProvider']
execution_threads = None
log_level = 'debug'
selected_enhancer = None
subsample_size = 256
face_swap_mode = 'DFL XSeg'
blend_ratio = 0.80
distance_threshold = 1
default_det_size = True
det_score_threshold = 0.5

no_face_action = 1

processing = False
draft = False  # videos are read at half their size
tensorrt_wanted = False  # the faster engine, set by the server from the settings at start
tensorrt_precision = "MIXED"  # FP32, FP16 or MIXED, set by the server from the settings

g_current_face_analysis = None
g_desired_face_analysis = None

INPUT_FACESETS = []
TARGET_FACES = []


CFG: Settings = None

