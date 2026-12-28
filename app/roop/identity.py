"""One identity out of several pictures of a person.

Taking the plain average lets one blurry picture, or one picture of somebody
else, pull the new face away from the person. Here a picture counts by how much
it agrees with the others, and by how clear it is.
"""
import numpy as np

UNLIKE = 0.1    # cosine similarity to the others from which a picture counts at all; strangers are near 0.1
STEPS = 6       # the weights stay the same after about four


def shares(embeddings, clear=None):
    """How much each picture counts, 1 in total. `clear` says how clear each one is, 0 to 1."""
    vectors = np.asarray(embeddings, np.float64)
    count = len(vectors)
    vectors = vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-6)
    clear = np.ones(count) if clear is None else np.clip(np.nan_to_num(np.asarray(clear, np.float64)), 0.05, 1)
    weights = clear / clear.sum()
    if count < 2:
        return weights
    for _ in range(STEPS):
        middle = weights @ vectors
        like = vectors @ (middle / max(np.linalg.norm(middle), 1e-6))
        weights = clear * np.clip(like - UNLIKE, 1e-3, 1) ** 3
        weights /= weights.sum()
    return weights


def combine(embeddings, clear=None):
    """(embedding, share of each picture). The embedding is as long as that of one picture:
    an average is shorter, and AlphaFace reads the length too."""
    embeddings = np.asarray(embeddings, np.float64)
    weights = shares(embeddings, clear)
    lengths = np.maximum(np.linalg.norm(embeddings, axis=1), 1e-6)
    middle = weights @ (embeddings / lengths[:, None])
    middle *= (weights @ lengths) / max(np.linalg.norm(middle), 1e-6)
    return middle.astype(np.float32), weights
