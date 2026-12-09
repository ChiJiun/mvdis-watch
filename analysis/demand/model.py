"""名額存活模型、趕上名額的機率、請求分配。純計算，不碰檔案與網路。

資料怎麼來：系統每 d 分鐘掃一次。名額在兩次掃描之間釋出，U 分鐘後第一次被看到（U 在 0~d 均勻分布）。
壽命 T <= U 的名額完全看不到。看到之後，記錄「第 k 次後續掃描發現額滿」。
所以「偵測後第 j 次掃描仍有位」的機率是 A_j / A_0，其中 A_j = (1/d) ∫[jd, (j+1)d] S(t) dt，S 是真正的存活函數。
"""
from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize
from scipy.stats import norm

# Gauss-Legendre 節點，換到 [0, 1]
_X, _W = np.polynomial.legendre.leggauss(64)
_X, _W = (_X + 1) / 2, _W / 2


def window_avg(sf, start, width):
    """S 在 [start, start+width] 的平均值。start 可以是陣列。
    用 t = start + width*u^2 代換，讓節點在左端加密（Weibull 形狀參數 < 1 時 S 在 0 附近很陡）。"""
    start = np.atleast_1d(np.asarray(start, dtype=float))
    t = start[:, None] + width * _X ** 2
    return (sf(t) * (2 * _X * _W)).sum(axis=1)


def catch_prob(sf, d, r):
    """所有釋出的名額中，使用者趕得上的比例：掃描間隔 d，看到後再花 r 分鐘行動。P(T > U + r)。"""
    return float(window_avg(sf, r, d)[0])


def detect_share(sf, d):
    """所有釋出的名額中，掃描間隔 d 看得到的比例（A_0）。"""
    return catch_prob(sf, d, 0.0)


FAMILIES = {
    # 參數都取正值；最佳化時在 log 空間找
    'exponential': (lambda p: (lambda t: np.exp(-np.asarray(t) / p[0])), [60.0]),
    'weibull': (lambda p: (lambda t: np.exp(-(np.asarray(t) / p[1]) ** p[0])), [0.8, 60.0]),
    'lognormal': (lambda p: (lambda t: norm.sf(np.log(np.maximum(t, 1e-12) / p[1]) / p[0])), [1.5, 50.0]),
}


@dataclass
class Fit:
    family: str
    params: list
    sf: object
    loglik: float
    n: int

    @property
    def aic(self):
        return 2 * len(self.params) - 2 * self.loglik


def fit(family, obs, d):
    """obs = [(k, filled)]。filled=True：第 k 次後續掃描發現額滿；False：看到第 k 次仍有位後就沒有資料。"""
    make, x0 = FAMILIES[family]
    ks = np.array([k for k, _ in obs])
    filled = np.array([f for _, f in obs])
    kmax = int(ks.max()) + 1
    cnt_f = np.bincount(ks[filled], minlength=kmax)
    cnt_c = np.bincount(ks[~filled], minlength=kmax)
    js = np.arange(kmax)

    def nll(logp):
        a = window_avg(make(np.exp(logp)), js * d, d)
        if not np.isfinite(a).all() or a[0] <= 0:
            return 1e12
        surv = a / a[0]
        pmf = np.clip(surv[:-1] - surv[1:], 1e-300, None)
        return -(cnt_f[1:] @ np.log(pmf) + cnt_c @ np.log(np.clip(surv, 1e-300, None)))

    res = minimize(nll, np.log(x0), method='Nelder-Mead',
                   options={'xatol': 1e-5, 'fatol': 1e-7, 'maxiter': 4000})
    if not res.success:
        raise RuntimeError(f'{family} 沒有收斂：{res.message}')
    p = [float(v) for v in np.exp(res.x)]
    return Fit(family, p, make(p), -float(res.fun), len(obs))


def model_survival(sf, d, js):
    """模型預測的「偵測後第 j 次掃描仍有位」機率，用來和 Kaplan-Meier 對照。"""
    a0 = detect_share(sf, d)
    return [float(window_avg(sf, j * d, d)[0] / a0) for j in js]


def kaplan_meier(obs):
    """離散 Kaplan-Meier。回傳 {j: 偵測後第 j 次掃描仍有位的比例}，不假設任何分布。"""
    out, s = {0: 1.0}, 1.0
    for j in range(1, max(k for k, _ in obs) + 1):
        at_risk = sum(1 for k, _ in obs if k >= j)
        events = sum(1 for k, f in obs if f and k == j)
        if at_risk:
            s *= 1 - events / at_risk
        out[j] = s
    return out


def allocate(weights, sfs, budget, r, f_min, f_max, step=0.001):
    """把每分鐘 budget 次請求分給各組合，使「趕上的名額數」期望值最大。
    weights = 各組合真正的釋出率；f = 每分鐘掃描次數。每組至少 f_min、至多 f_max。
    P(f) 對 f 是凹函數，所以逐步把額度給邊際效益最高者就是最佳解。"""
    n = len(weights)
    if n * f_min > budget + 1e-9:
        raise ValueError('最低頻率的總和已超過預算')
    cache = {}

    def p(i, f):
        key = (id(sfs[i]), round(f, 6))
        if key not in cache:
            cache[key] = catch_prob(sfs[i], 1 / f, r)
        return cache[key]

    def gain(i, f):
        nxt = min(f + step, f_max)
        if nxt - f < 1e-12:
            return -1.0
        return weights[i] * (p(i, nxt) - p(i, f)) / (nxt - f)

    f = [f_min] * n
    gains = np.array([gain(i, f_min) for i in range(n)])
    left = budget - n * f_min
    while left > 1e-9:
        i = int(gains.argmax())
        if gains[i] <= 0:
            break
        add = min(step, left, f_max - f[i])
        f[i] += add
        left -= add
        gains[i] = gain(i, f[i])
    return f
