"""Plain L2 logistic regression on standardized features. Small data, no dependencies,
weights a person can read: each one is the change in log-odds per standard deviation."""
from __future__ import annotations

import math


def _sigmoid(z: float) -> float:
    return 1 / (1 + math.exp(-z)) if z >= 0 else math.exp(z) / (1 + math.exp(z))


class Logistic:
    def __init__(self, l2: float = 1.0, steps: int = 3000, lr: float = 0.1):
        self.l2, self.steps, self.lr = l2, steps, lr
        self.names: list[str] = []
        self.mean: list[float] = []
        self.std: list[float] = []
        self.w: list[float] = []
        self.b = 0.0

    def _scale(self, x: dict[str, float]) -> list[float]:
        return [(x.get(n, 0.0) - m) / s for n, m, s in zip(self.names, self.mean, self.std)]

    def fit(self, xs: list[dict[str, float]], ys: list[int]) -> "Logistic":
        self.names = sorted(xs[0])
        n = len(xs)
        cols = [[x.get(k, 0.0) for x in xs] for k in self.names]
        self.mean = [sum(c) / n for c in cols]
        self.std = [math.sqrt(sum((v - m) ** 2 for v in c) / n) or 1.0 for c, m in zip(cols, self.mean)]
        rows = [self._scale(x) for x in xs]
        self.w = [0.0] * len(self.names)
        prior = min(max(sum(ys) / n, 1e-3), 1 - 1e-3)
        self.b = math.log(prior / (1 - prior))
        for _ in range(self.steps):        # full-batch gradient descent: deterministic
            gw = [0.0] * len(self.w)
            gb = 0.0
            for r, y in zip(rows, ys):
                err = _sigmoid(self.b + sum(w * v for w, v in zip(self.w, r))) - y
                gb += err
                for j, v in enumerate(r):
                    gw[j] += err * v
            self.b -= self.lr * gb / n
            self.w = [w - self.lr * (g / n + self.l2 * w / n) for w, g in zip(self.w, gw)]
        return self

    def predict(self, x: dict[str, float]) -> float:
        return _sigmoid(self.b + sum(w * v for w, v in zip(self.w, self._scale(x))))

    def weights(self) -> list[dict]:
        """Largest effect first: positive raises the risk of a bad outcome."""
        return sorted(({"feature": n, "weight": round(w, 4)} for n, w in zip(self.names, self.w)),
                      key=lambda d: -abs(d["weight"]))
