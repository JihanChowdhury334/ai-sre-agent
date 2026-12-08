"""Train/test splits by EPISODE, never by window.

Windows from one episode overlap by half and share the same fault, traffic shape and restart. If some windows
of an episode were in training and others in test, the model would be tested on near-copies of what it
trained on, and the score would be too good. So every window of an episode goes to the same side.

The split is stratified by what was injected in the episode, so every fault type appears on both sides.
It uses meta_episode_fault only to decide sides; it is never a model input.
"""
import numpy as np
import pandas as pd


def episode_split(w: pd.DataFrame, test_frac: float = 0.3, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """Boolean masks (train, test) over the rows of w."""
    eps = w.groupby("meta_episode")["meta_episode_fault"].first()
    rng = np.random.default_rng(seed)
    test_eps = []
    for _, group in eps.groupby(eps):
        ids = group.index.to_numpy().copy()
        rng.shuffle(ids)
        test_eps += list(ids[: max(1, round(len(ids) * test_frac))])
    test = w["meta_episode"].isin(test_eps).to_numpy()
    return ~test, test


def leave_fault_out(w: pd.DataFrame, fault: str) -> tuple[np.ndarray, np.ndarray]:
    """Train on every episode WITHOUT this fault type; test on the episodes that have it.

    Used to see what the classifier does with a kind of incident it has never seen (Step 5).
    """
    test = (w["meta_episode_fault"] == fault).to_numpy()
    return ~test, test
