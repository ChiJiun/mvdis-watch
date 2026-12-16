# E4 成本

比較三種執行模型的**每千次掃描成本**與**月成本**。純計算，不連 AWS。

```bash
python e4_cost/cost_model.py --name e4-proposed                  # 提案架構（預設 --platform production）
python e4_cost/cost_model.py --platform learner-lab --name e4-learnerlab   # Learner Lab 實際部署（2 個 NAT）
python e4_cost/cost_model.py --from-e3 results/e3/<prefix>.json  # 用 E3 實測的單次掃描時間
python e4_cost/cost_model.py --scenarios 14,36,360 --lambda-memory-mb 512 --worker-instance-type t3.small
```

## 平台配置（`--platform`）

| 配置 | 和預設的差別 | 平台固定成本（月，2026-12-14 價格） |
|---|---|---|
| `production`（預設） | 正式設計：RDS Multi-AZ、2 個 NAT、API 2 台 | $150.71 |
| `learner-lab` | RDS 單一 AZ（Learner Lab 不能 Multi-AZ，issue #17），其餘相同（Learner Lab 實際部署） | $135.27 |
| `learner-lab --nat-gateways 1` | 再加上 `single_nat_gateway = true`（僅供估算，實際未採用） | $98.77 |

兩種配置的平台固定成本每次都會一起印出來對照。報告建議兩者並列：`production` 是設計上的成本，
`learner-lab` 是實驗實際跑的環境。`--nat-gateways 1` 可估 `single_nat_gateway = true` 省下的 NAT 時數與 EIP（E2 時不能這樣設）。
`--rds-single-az` 是 `--platform learner-lab` 的舊別名，仍可使用，但不能和 `--platform` 同時給。

敏感度分析（以提案架構為基準，一次只改一個假設）：

```bash
python e4_cost/cost_model.py --lambda-memory-mb 512       --name e4-sens-lambda512   # Lambda 記憶體加倍
python e4_cost/cost_model.py --worker-instance-type t3.small --name e4-sens-t3small  # worker 改 t3.small
python e4_cost/cost_model.py --html-kb 93                 --name e4-sens-nogzip      # 官網若不壓縮（NAT 流量上限）
```

## 三種模型

| 模型 | 運算成本怎麼算 |
|---|---|
| Cloudflare Workers（原型） | 每分鐘一次 cron。實測 CPU 最壞 6.45 ms／次（每次 14 組），每組 CPU 依此線性外推。CPU ≤ 10 ms、subrequest ≤ 50、請求 ≤ 10 萬／天 → 免費方案 $0；否則付費方案 $5／月＋超量 |
| EC2 ASG worker | 台數 = max(2, ⌈每秒掃描數 ÷ (WORKER_CONCURRENCY ÷ 單次掃描秒數 × 目標使用率 0.6)⌉)，乘 t3 時薪 × 730 小時＋EBS |
| Lambda worker | 每則訊息一次 invocation，計費時間 = 單次掃描牆鐘時間＋攤提冷啟動，× 記憶體（預設 256 MB）× GB-秒單價＋請求費；另加 SQS 事件來源的長輪詢 |

兩種 AWS 模型另外都要付、且和掃描次數成正比的：SQS 請求（EC2 每次掃描 3 次 API：Send＋Receive＋Delete；
Lambda 每次 2 次：Send＋Delete，Receive 由事件來源的長輪詢負責，另列 `sqsPolling`，不重複計算）、
NAT Gateway 資料處理（每次 14 KB 的 gzip 官網頁面，見下方假設）、S3（gzip 原始頁面＋PUT）、CloudWatch Logs（每次掃描約 1 KB 的 log，假設值）。

**平台固定成本**（兩種 AWS 模型相同，單獨列出）：RDS db.t3.micro（gp3 儲存；`production` 為 Multi-AZ）、NAT Gateway（預設 2 個）、ALB、API ASG 2 台、
公有 IPv4 位址（每個 NAT 一個 EIP＋ALB 每個 AZ 一個，2 個 NAT 時共 4 個，每個 $0.005／小時，約 $15／月，和 NAT 時數同一量級）、
Secrets Manager（2 個 secret）、CloudFront（取決於公開 API 的流量，預設 0，有估計時改 `DEFAULTS` 的 `cloudfrontRequestsPerMonth`／`cloudfrontGbPerMonth`）。
bastion 只在實驗時開，不列入。

## 情境

| 每分鐘掃描組數 | 意義 |
|---|---|
| 14 | 目前對官網的禮貌上限（live） |
| 36 | 360 組每 10 分鐘一輪（原型的偵測延遲） |
| 360 | 360 組每分鐘一輪：系統能力上限，只能對 Replay 站做。NAT 流量照「對外抓取」計算，代表若官網允許時的成本 |

## 輸出

終端機印出對照表，`results/e4/<name>.json` 有每個模型的成本分項（`scanning`、`platformFixed`），出圖腳本畫成 `e4_cost.png`。

## 價格與假設

- `prices.json` 是 us-east-1 隨需牌價，**2026-12-14 已逐項對照官方價格資料校正**（AWS Price List 與 AWS 定價頁的公開 JSON、
  Cloudflare Workers 價目與限制頁），來源寫在 `_sources`。校正結果：AWS 各項都和原本的數字相同；
  Cloudflare 付費方案的 subrequest 上限從 1,000 改成 10,000（不影響三個情境的結果）；RDS 儲存的鍵改成 gp3（infra 用 gp3，單價和 gp2 相同）。
  報告引用時寫上 `asOf` 的日期；之後若重新校正，記得一併更新 `asOf` 與 `_sources`。
- 不含免費方案額度（Learner Lab 帳單也不適用一般帳號的免費額度）。
- 單次掃描時間預設 800 ms 是假設值；跑完 E3 後用 `--from-e3`（取最大台數那一輪的服務時間 p50）。
- Cloudflare 的「CPU 最壞 6.45 ms」解讀為**每次 cron 呼叫（14 組）**的 CPU 時間；如果原始量測其實是每組，
  把 `DEFAULTS['cfScansPerInvocationMeasured']` 改成 1。報告引用時要附上這個數字的出處（原型的量測紀錄）。
- NAT 流量用每頁 14 KB：2026-12-14 實測官網回 `Content-Encoding: gzip`（NAT 依實際傳輸位元組計費）。
  fixture 未壓縮 68–93 KB，gzip 後 12.5–13.5 KB，取最大值進位成 14 KB。要估官網不壓縮時的上限，加 `--html-kb 93`。
- CloudWatch Logs 的儲存以 14 天計（`logRetentionMonths = 14/30`），和 `infra/variables.tf` 的 `log_retention_days` 預設一致。
- Cloudflare 模型沒有算 D1 的讀寫額度（原型已把每次 cron 的 D1 查詢壓在 50 次以內），也沒有 S3／NAT（原型不存原始頁面），
  所以「每千次成本」的對照不是完全同功能，報告要說明 AWS 版多了資料湖與高可用。
