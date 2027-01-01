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
    'inswapper_128.onnx': 'https://huggingface.co/countfloyd/deepfake/resolve/ee7d0fe0c284700192ff11e14ecdab5b40185204/inswapper_128.onnx',
    'alphaface_256.onnx': ASSETS + 'models-3.9.0/alphaface_256.onnx',
    'GPEN-BFR-256.onnx': ASSETS + 'models-3.0.0/gpen_bfr_256.onnx',
    'GPEN-BFR-512.onnx': 'https://huggingface.co/countfloyd/deepfake/resolve/ee7d0fe0c284700192ff11e14ecdab5b40185204/GPEN-BFR-512.onnx',
    'GPEN-BFR-1024.onnx': ASSETS + 'models-3.0.0/gpen_bfr_1024.onnx',
    'GFPGANv1.4.onnx': 'https://huggingface.co/countfloyd/deepfake/resolve/ee7d0fe0c284700192ff11e14ecdab5b40185204/GFPGANv1.4.onnx',
    'CodeFormer/CodeFormerv0.1.onnx': 'https://huggingface.co/countfloyd/deepfake/resolve/ee7d0fe0c284700192ff11e14ecdab5b40185204/CodeFormerv0.1.onnx',
    'restoreformer_plus_plus.onnx': 'https://huggingface.co/countfloyd/deepfake/resolve/ee7d0fe0c284700192ff11e14ecdab5b40185204/restoreformer_plus_plus.onnx',
    'DMDNet.pth': 'https://github.com/csxmli2016/DMDNet/releases/download/v1/DMDNet.pth',
    'xseg.onnx': 'https://huggingface.co/countfloyd/deepfake/resolve/ee7d0fe0c284700192ff11e14ecdab5b40185204/xseg.onnx',
    'xseg_2.onnx': ASSETS + 'models-3.1.0/xseg_2.onnx',
    # The 351 MB CLIP base model is kept in the user's cache. This is only the extra file in models/CLIP.
    'CLIP/rd64-uni-refined.pth': 'https://huggingface.co/countfloyd/deepfake/resolve/'
                                '00b6100e5ca1ada078c97785965ef5b1c40e3e9d/rd64-uni-refined.pth',
    # Matches the pinned ViT-B/16 URL and SHA-256 used by app/clip/clip.py.
    'ViT-B-16.pt': 'https://openaipublic.azureedge.net/clip/models/'
                   '5806e77cd80f8b59890b7e101eabd078d9fb84e6937f9e85e4ecb61988df416f/ViT-B-16.pt',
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
    'ViT-B-16.pt': 351,
}

# Not every page that answers instead of a file says that something is wrong.
SHA256 = {
    'buffalo_l.zip': '80ffe37d8a5940d59a7384c201a2a38d4741f2f3c51eef46ebb28218a7b0ca2f',
    'hrffa.onnx': 'a81fa38e0faeea8bfc623728d730cd26ce6f3381eb59bf2261e8121f0e936f16',
    'hyperswap_1a_256.onnx': 'c0e98a8a03a238f461ed3d2570e426b49f46745ee400854a60dceeb70c246add',
    'hyperswap_1b_256.onnx': '5124031789c42f71b9558fb71954ef7aedb6da7ed9fac79293e23c61a792a73e',
    'hyperswap_1c_256.onnx': '5528c2d76fe9986c99d829278987ef9f3a630cb606db7628d02b57b330f406a5',
    'alphaface_256.onnx': 'efcca3ffa1c28b75a007f689b39f7d4716c02810e7fa72d892e175f0b058a2e2',
    'GPEN-BFR-256.onnx': 'bad8bf0426873828df2dbf4e3b3d9ababba9da7965b8b72426569486f7ae5c25',
    'GPEN-BFR-1024.onnx': 'bcd31aa52110a2005efc96abbab4546d57e42482648f08715b552423d96b381b',
    'xseg_2.onnx': 'cd9a0879eaf43841d765472cf1f8c330dbf9dcb03da0eace93e95f3bcc399042',
    'DMDNet.pth': '70daeb4b1fd10f241043b587d892a941f2651d7322db02f06ff64b166537f65c',
    'CLIP/rd64-uni-refined.pth': 'a4956f9a7978a75630b08c9d6ec075b7c51cf43b4751b686e3a011d4012ddc9d',
    'ViT-B-16.pt': '5806e77cd80f8b59890b7e101eabd078d9fb84e6937f9e85e4ecb61988df416f',
    'scrfd_34g_gnkps.onnx': 'aa19f0e7f4d120d4cf990086639ab74a0136adceaebd232e0dc4745e0cfd4257',
    'inswapper_128.onnx': 'e4a3f08c753cb72d04e10aa0f7dbe3deebbf39567d4ead6dce08e98aa49e16af',
    'GPEN-BFR-512.onnx': '0960f836488735444d508b588e44fb5dfd19c68fde9163ad7878aa24d1d5115e',
    'GFPGANv1.4.onnx': '5060d6c8d84851bbb8da630bea59b56414b49923a2b9304fb08f72d4c98f0aeb',
    'CodeFormer/CodeFormerv0.1.onnx': '9aa48fc4b21224d85784c9a58885201284ec8e590b988126db2c07495b421d36',
    'restoreformer_plus_plus.onnx': 'f4db5a89902b6a2d452446f5721245a6f7185f699b6aec7b77285adb4d504337',
    'xseg.onnx': '0b57328efcb839d85973164b617ceee9dfe6cfcb2c82e8a033bba9f4f09b27e5',
}


def path_for(file, folder=None):
    """Resolve a known model filename without allowing it to leave the model folder."""
    if file not in URLS:
        raise KeyError(f'Unknown model file: {file}')
    root = os.path.abspath(folder or os.environ.get("RECAST_MODELS_DIR") or MODELS_DIR)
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
    digest = hashlib.sha256()
    with open(path, 'rb') as model:
        for chunk in iter(lambda: model.read(4 * 1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest() == SHA256[file]
