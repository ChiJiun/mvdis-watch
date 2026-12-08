"""用已知答案的模擬資料檢查估計方法。執行：python -m unittest test_model -v"""
import unittest
import numpy as np
import model as M


class ModelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rng = np.random.default_rng(1)
        cls.shape, cls.scale, cls.d = 0.7, 60.0, 10.0
        T = cls.scale * rng.weibull(cls.shape, 400_000)
        U = rng.uniform(0, cls.d, T.size)          # 釋出到第一次被掃到的時間
        seen = T > U                               # 掃到前就消失的，資料裡看不到
        cls.T = T
        cls.k = np.ceil((T[seen] - U[seen]) / cls.d).astype(int)  # 第幾次後續掃描發現額滿
        cls.seen_share = seen.mean()

    def test_fit_recovers_truth_despite_missing_short_ones(self):
        obs = [(int(k), True) for k in self.k[:20000]]
        fit = M.fit('weibull', obs, self.d)
        self.assertAlmostEqual(fit.params[0], self.shape, delta=0.05)
        self.assertAlmostEqual(fit.params[1], self.scale, delta=5)
        self.assertAlmostEqual(M.detect_share(fit.sf, self.d), self.seen_share, delta=0.01)

    def test_catch_probability_matches_monte_carlo(self):
        sf = lambda t: np.exp(-(np.asarray(t) / self.scale) ** self.shape)
        rng = np.random.default_rng(2)
        for d, r in [(1, 5), (10, 5), (60, 15)]:
            mc = (self.T > rng.uniform(0, d, self.T.size) + r).mean()
            self.assertAlmostEqual(M.catch_prob(sf, d, r), mc, delta=0.005)

    def test_kaplan_meier_handles_censoring(self):
        # 4 筆：第 1、2 次發現額滿各 1 筆；1 筆看到第 1 次仍有位後失去追蹤；1 筆第 2 次額滿
        km = M.kaplan_meier([(1, True), (2, True), (1, False), (2, True)])
        self.assertAlmostEqual(km[1], 0.75)
        self.assertAlmostEqual(km[2], 0.0)

    def test_allocation_respects_budget_and_floor(self):
        sf = lambda t: np.exp(-np.asarray(t) / 40.0)
        f = M.allocate([100, 10, 0, 0], [sf] * 4, budget=1.0, r=5, f_min=1 / 60, f_max=1.0)
        self.assertLessEqual(sum(f), 1.0 + 1e-9)
        self.assertTrue(all(x >= 1 / 60 - 1e-12 for x in f))
        self.assertGreater(f[0], f[1])
        self.assertAlmostEqual(f[2], 1 / 60)


if __name__ == '__main__':
    unittest.main()
