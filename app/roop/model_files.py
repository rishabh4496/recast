"""The download URLs and sizes for files kept under app/models."""
import hashlib
import os

from roop.downloads import conditional_download

ASSETS = 'https://github.com/facefusion/facefusion-assets/releases/download/'
MODELS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'models'))

URLS = {
    'buffalo_l.zip': 'https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip',
    'hrffa.onnx': ASSETS + 'models-3.9.0/hrffa.onnx',
    # The link names one fixed version of the file.
    'scrfd_34g_gnkps.onnx': 'https://huggingface.co/RuteNL/SCRFD-face-detection-ONNX/resolve/'
                            '3d9a1b3bc9f8a50635817929118fb9184f5bc30b/34g_gnkps.onnx',
    'hyperswap_1a_256.onnx': ASSETS + 'models-3.3.0/hyperswap_1a_256.onnx',
    'hyperswap_1b_256.onnx': ASSETS + 'models-3.3.0/hyperswap_1b_256.onnx',
    'hyperswap_1c_256.onnx': ASSETS + 'models-3.3.0/hyperswap_1c_256.onnx',
    'inswapper_128.onnx': 'https://huggingface.co/countfloyd/deepfake/resolve/main/inswapper_128.onnx',
    'alphaface_256.onnx': ASSETS + 'models-3.9.0/alphaface_256.onnx',
    'GPEN-BFR-256.onnx': ASSETS + 'models-3.0.0/gpen_bfr_256.onnx',
    'GPEN-BFR-512.onnx': 'https://huggingface.co/countfloyd/deepfake/resolve/main/GPEN-BFR-512.onnx',
    'GPEN-BFR-1024.onnx': ASSETS + 'models-3.0.0/gpen_bfr_1024.onnx',
    'GFPGANv1.4.onnx': 'https://huggingface.co/countfloyd/deepfake/resolve/main/GFPGANv1.4.onnx',
    'CodeFormer/CodeFormerv0.1.onnx': 'https://huggingface.co/countfloyd/deepfake/resolve/main/CodeFormerv0.1.onnx',
    'restoreformer_plus_plus.onnx': 'https://huggingface.co/countfloyd/deepfake/resolve/main/restoreformer_plus_plus.onnx',
    'DMDNet.pth': 'https://github.com/csxmli2016/DMDNet/releases/download/v1/DMDNet.pth',
    'xseg.onnx': 'https://huggingface.co/countfloyd/deepfake/resolve/main/xseg.onnx',
    'xseg_2.onnx': ASSETS + 'models-3.1.0/xseg_2.onnx',
    # The 351 MB CLIP base model is kept in the user's cache. This is only the extra file in models/CLIP.
    'CLIP/rd64-uni-refined.pth': 'https://huggingface.co/countfloyd/deepfake/resolve/main/rd64-uni-refined.pth',
}

SIZES_MB = {
    'buffalo_l.zip': 275,
    'hrffa.onnx': 34,
    'scrfd_34g_gnkps.onnx': 38,
    'hyperswap_1a_256.onnx': 384,
    'hyperswap_1b_256.onnx': 384,
    'hyperswap_1c_256.onnx': 384,
    'inswapper_128.onnx': 529,
    'alphaface_256.onnx': 530,
    'GPEN-BFR-256.onnx': 72,
    'GPEN-BFR-512.onnx': 271,
    'GPEN-BFR-1024.onnx': 272,
    'GFPGANv1.4.onnx': 324,
    'CodeFormer/CodeFormerv0.1.onnx': 359,
    'restoreformer_plus_plus.onnx': 281,
    'DMDNet.pth': 576,
    'xseg.onnx': 67,
    'xseg_2.onnx': 67,
    'CLIP/rd64-uni-refined.pth': 5,
}

# Not every page that answers instead of a file says that something is wrong.
SHA256 = {
    'scrfd_34g_gnkps.onnx': 'aa19f0e7f4d120d4cf990086639ab74a0136adceaebd232e0dc4745e0cfd4257',
}


def path_for(file, folder=None):
    """Resolve a known model filename without allowing it to leave the model folder."""
    if file not in URLS:
        raise KeyError(f'Unknown model file: {file}')
    root = os.path.abspath(folder or MODELS_DIR)
    path = os.path.abspath(os.path.join(root, file))
    if os.path.commonpath((root, path)) != root:
        raise ValueError('Model files must stay inside the models folder')
    return path


def fetch(*files, folder=None, urls=None):
    """Download known model files into app/models, or a supplied test folder."""
    overrides = urls or {}
    for file in files:
        destination = path_for(file, folder)
        url = overrides.get(file, URLS[file])
        if os.path.isfile(destination) and not _is_right(file, destination):
            os.remove(destination)
        conditional_download(os.path.dirname(destination), [url], [os.path.basename(destination)])
        if not _is_right(file, destination):
            os.remove(destination)
            raise IOError(f'The download of {file} is not the right file.')


def _is_right(file, path):
    if file not in SHA256:
        return True
    with open(path, 'rb') as model:
        return hashlib.sha256(model.read()).hexdigest() == SHA256[file]
