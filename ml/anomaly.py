"""Anomaly detection: "is something wrong right now?"

Both detectors learn what NORMAL looks like from healthy windows only, then score every window by how
unusual it is. A window is flagged when its score is above a threshold. The threshold is picked on the
training normals: by default the score that only 1% of healthy training windows exceed.

  IsolationForest   (scikit-learn) Builds random trees that split features at random values. Unusual
                    points get isolated in few splits, so a short average path = anomalous. Fast, no
                    tuning of a network, a standard first baseline.
  Autoencoder       (PyTorch) A small neural network squeezes the 130 features through a 16-number
                    bottleneck and tries to rebuild them. Trained only on normal windows, it rebuilds
                    normal well and unusual windows badly; the reconstruction error is the score.

Both see scaled features: each feature is centered and divided by its spread on the training normals,
then clipped to [-10, 10] so one crazy value cannot dominate.
"""
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler

CLIP = 10.0


class Scaled:
    """Shared scaling: fit on training normals, clip extremes."""

    def _fit_scaler(self, X: pd.DataFrame) -> np.ndarray:
        self.columns = list(X.columns)
        self.scaler = StandardScaler().fit(X.to_numpy())
        self.scaler.scale_ = np.where(self.scaler.scale_ < 1e-6, 1.0, self.scaler.scale_)  # constant columns
        return self._transform(X)

    def _transform(self, X: pd.DataFrame) -> np.ndarray:
        return np.clip(self.scaler.transform(X[self.columns].to_numpy()), -CLIP, CLIP)

    def set_threshold(self, normal_scores: np.ndarray, quantile: float) -> None:
        self.threshold = float(np.quantile(normal_scores, quantile))

    def flag(self, X: pd.DataFrame) -> np.ndarray:
        return self.score(X) > self.threshold


class IsolationForestDetector(Scaled):
    name = "Isolation Forest"

    def __init__(self, quantile: float = 0.99, seed: int = 0):
        self.quantile, self.seed = quantile, seed

    def fit(self, X_normal: pd.DataFrame) -> "IsolationForestDetector":
        Z = self._fit_scaler(X_normal)
        self.model = IsolationForest(n_estimators=300, random_state=self.seed, n_jobs=4).fit(Z)
        self.set_threshold(self.score(X_normal), self.quantile)
        return self

    def score(self, X: pd.DataFrame) -> np.ndarray:
        """Higher = more anomalous (sklearn's score_samples is the opposite, so it is negated)."""
        return -self.model.score_samples(self._transform(X))


class AutoencoderDetector(Scaled):
    name = "Autoencoder"

    def __init__(self, quantile: float = 0.99, bottleneck: int = 16, hidden: int = 64, epochs: int = 150,
                 lr: float = 1e-3, seed: int = 0):
        self.quantile, self.bottleneck, self.hidden, self.epochs, self.lr, self.seed = quantile, bottleneck, hidden, epochs, lr, seed

    def _network(self, n: int):
        import torch.nn as nn
        return nn.Sequential(
            nn.Linear(n, self.hidden), nn.ReLU(),
            nn.Linear(self.hidden, self.bottleneck), nn.ReLU(),   # the bottleneck: 16 numbers
            nn.Linear(self.bottleneck, self.hidden), nn.ReLU(),
            nn.Linear(self.hidden, n),                            # rebuild all features
        )

    def fit(self, X_normal: pd.DataFrame) -> "AutoencoderDetector":
        import torch
        import torch.nn as nn
        torch.manual_seed(self.seed)
        Z = torch.tensor(self._fit_scaler(X_normal), dtype=torch.float32)
        self.net = self._network(Z.shape[1])
        opt = torch.optim.Adam(self.net.parameters(), lr=self.lr, weight_decay=1e-5)
        loader = torch.utils.data.DataLoader(torch.utils.data.TensorDataset(Z), batch_size=64, shuffle=True,
                                             generator=torch.Generator().manual_seed(self.seed))
        self.net.train()
        for _ in range(self.epochs):
            for (batch,) in loader:
                opt.zero_grad()
                loss = torch.mean((self.net(batch) - batch) ** 2)
                loss.backward()
                opt.step()
        self.net.eval()
        # Keep only the weights as numpy arrays: scoring is 4 matrix multiplies, so the saved model and the
        # model service do not need PyTorch at all.
        self.layers = [(m.weight.detach().numpy().T.copy(), m.bias.detach().numpy().copy())
                       for m in self.net if isinstance(m, nn.Linear)]
        del self.net
        self.set_threshold(self.score(X_normal), self.quantile)
        return self

    def reconstruct(self, Z: np.ndarray) -> np.ndarray:
        for k, (W, b) in enumerate(self.layers):
            Z = Z @ W + b
            if k < len(self.layers) - 1:
                Z = np.maximum(Z, 0.0)   # ReLU between layers, none on the output
        return Z

    def score(self, X: pd.DataFrame) -> np.ndarray:
        """Mean squared reconstruction error per window. Higher = less like the normal windows."""
        Z = self._transform(X).astype(np.float32)
        return np.mean((self.reconstruct(Z) - Z) ** 2, axis=1)
