"""E4 成本：比較三種執行模型的每千次掃描成本與月成本。

    python e4_cost/cost_model.py                         用預設假設算（純計算，不連 AWS）
    python e4_cost/cost_model.py --from-e3 results/e3/<prefix>.json   用 E3 實測的單次掃描耗時
    python e4_cost/cost_model.py --scenarios 14,36,360 --lambda-memory-mb 256

三種模型：
  A. Cloudflare Workers（原型）：每分鐘一次 cron，每次掃 N 組。實測 CPU 最壞 6.45 ms／次（14 組）、每分鐘 14 組。
  B. EC2 ASG worker：t3 instance 跑 worker，每台 WORKER_CONCURRENCY 個並行掃描；為了跨 AZ 高可用至少 2 台。
  C. Lambda worker：SQS 觸發，每則訊息一次 invocation，計費時間＝單次掃描的牆鐘時間（等官網回應也算錢）。

情境（--scenarios，單位：每分鐘掃描組數）：
  14  = 目前對官網的禮貌上限（live）
  36  = 360 組每 10 分鐘一輪（原型的偵測延遲）
  360 = 360 組每分鐘一輪（只能對 Replay 站做，代表系統能力上限）

輸出兩種成本：
  - scanning：只算「掃描」本身的邊際成本（worker 運算、SQS、NAT 流量、S3 寫入、CloudWatch Logs）→ 每千次掃描成本
  - platform：加上兩種 AWS 模型都要付的固定成本（RDS、NAT Gateway、ALB、API ASG 2 台、
    公有 IPv4 位址、Secrets Manager、CloudFront）

平台配置（--platform）：
  production   正式設計：RDS Multi-AZ、每個 AZ 一個 NAT（預設）
  learner-lab  實驗實際部署（aws/infra/terraform.tfvars.learnerlab.example）：RDS 單一 AZ，其餘相同
  兩種配置的平台固定成本會一起印出來對照；--nat-gateways 1 可估 single_nat_gateway 的省法。
  --rds-single-az 等同 --platform learner-lab（舊指令相容）。
  Learner Lab 實際部署（單 AZ RDS、1 個 NAT）：--platform learner-lab --nat-gateways 1
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.results import write_result  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
MIN_PER_MONTH = 60 * 730  # 和 hoursPerMonth=730 一致

DEFAULTS = {
    # 單次掃描的牆鐘時間（含等官網回應、寫 DB、寫 S3）；E3 實測後用 --from-e3 覆寫
    "scanWallMs": 800.0,
    # 原型在 Cloudflare 實測：一次 cron（14 組）CPU 最壞 6.45 ms
    "cfCpuMsPerInvocationWorst": 6.45,
    "cfScansPerInvocationMeasured": 14,
    # 走 NAT Gateway 的官網頁面大小。NAT 依實際傳輸位元組計費。2026-12-14 實測官網回 Content-Encoding: gzip；
    # fixture 未壓縮 68–93 KB，gzip 後 12.5–13.5 KB（available.html 93 KB → 13.5 KB），取最大值進位成 14 KB
    "htmlKbPerScan": 14.0,
    "rawKbPerScanGz": 15.0,  # 存 S3 的 gzip 原始頁面
    "workerConcurrency": 5,  # 契約 WORKER_CONCURRENCY 預設
    "workerInstanceType": "t3.micro",
    "workerTargetUtilization": 0.6,  # 留 40% 餘裕給尖峰與重送
    "workerMinInstances": 2,  # 跨 2 個 AZ
    "lambdaMemoryMb": 256,
    "lambdaInitMsAmortized": 20.0,  # 冷啟動攤提到每次 invocation
    "sqsRequestsPerScan": 3.0,  # EC2：Send + Receive + Delete
    # Lambda：Receive 由事件來源的 poller 做，已算在 lambdaPollRequestsPerMonth，每次掃描只剩 Send + Delete
    "lambdaSqsRequestsPerScan": 2.0,
    "lambdaPollRequestsPerMonth": 650000,  # SQS 事件來源的長輪詢（約 5 個 poller × 每 20 秒一次）
    "logKbPerScan": 1.0,  # worker 每次掃描寫的 log／EMF 指標（假設值）
    # 和 infra/variables.tf 的 log_retention_days 預設 14 天一致（穩態下平均只存 14 天份的 log）
    "logRetentionMonths": 14 / 30,
    "apiInstances": 2,
    "apiInstanceType": "t3.micro",
    "rdsStorageGb": 20,  # infra/database.tf：gp3
    # 提案架構是 Multi-AZ；Learner Lab 不支援 Multi-AZ（terraform.tfvars.learnerlab.example 的 db_multi_az = false）
    "rdsMultiAz": True,
    # 提案架構每個 AZ 一個；Learner Lab 可設 single_nat_gateway = true 只建 1 個
    "natGateways": 2,
    "albLcu": 1.0,
    # 公有 IPv4 = 每個 NAT 一個 EIP＋ALB 每個 AZ 一個（bastion 只在實驗時開，不算）
    "albPublicIpv4": 2,
    "secrets": 2,  # DB 帳密、Discord webhook
    # CloudFront 的量取決於公開 API 的使用量，不是掃描量；預設 0，有流量估計時再填
    "cloudfrontRequestsPerMonth": 0,
    "cloudfrontGbPerMonth": 0.0,
}

# 平台配置只覆寫和 DEFAULTS 不同的假設
PLATFORMS: Dict[str, Dict[str, Any]] = {
    "production": {"rdsMultiAz": True},
    # Learner Lab 的 RDS 不能 Multi-AZ（issue #17）；NAT 仍是 2 個（E2 需要），API 2 台
    "learner-lab": {"rdsMultiAz": False},
}


def load_prices(path: str) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def scans_per_month(per_min: float) -> float:
    return per_min * MIN_PER_MONTH


def shared_scan_costs(P: Dict[str, Any], a: Dict[str, Any], scans: float, sqs_per_scan: float) -> Dict[str, float]:
    """EC2 與 Lambda 都要付、和掃描次數成正比的部分。"""
    nat_gb = scans * a["htmlKbPerScan"] / 1024 / 1024
    s3_gb_added = scans * a["rawKbPerScanGz"] / 1024 / 1024
    log_gb = scans * a["logKbPerScan"] / 1024 / 1024
    cw = P["cloudwatchLogs"]
    return {
        "sqs": scans * sqs_per_scan / 1e6 * P["sqs"]["perMillionRequests"],
        "cloudwatchLogs": log_gb * (cw["perGbIngested"] + a["logRetentionMonths"] * cw["perGbMonthStored"]),
        "natData": nat_gb * P["natGateway"]["perGbProcessed"],
        # 只算當月新增資料一個月的儲存（保守低估長期累積），加上 PUT
        "s3": s3_gb_added * P["s3"]["perGbMonth"] + scans / 1000 * P["s3"]["perThousandPut"],
    }


def public_ipv4_count(a: Dict[str, Any]) -> int:
    return a["natGateways"] + a["albPublicIpv4"]


def platform_fixed(P: Dict[str, Any], a: Dict[str, Any]) -> Dict[str, float]:
    h = P["hoursPerMonth"]
    rds = P["rds"]
    if a["rdsMultiAz"]:
        rds_cost = rds["db.t3.micro.multiAz"] * h + a["rdsStorageGb"] * rds["gp3PerGbMonthMultiAz"]
    else:
        rds_cost = rds["db.t3.micro.singleAz"] * h + a["rdsStorageGb"] * rds["gp3PerGbMonthSingleAz"]
    return {
        "rds": rds_cost,
        "natHours": a["natGateways"] * P["natGateway"]["perHour"] * h,
        "alb": (P["alb"]["perHour"] + a["albLcu"] * P["alb"]["perLcuHour"]) * h,
        "apiAsg": a["apiInstances"] * (P["ec2"][a["apiInstanceType"]] * h + P["ec2"]["ebsGbPerInstance"] * P["ec2"]["ebsGp3PerGbMonth"]),
        "publicIpv4": public_ipv4_count(a) * P["publicIpv4"]["perHour"] * h,
        "secretsManager": a["secrets"] * P["secretsManager"]["perSecretMonth"],
        "cloudfront": a["cloudfrontRequestsPerMonth"] / 1e4 * P["cloudfront"]["perTenThousandHttpsRequests"]
        + a["cloudfrontGbPerMonth"] * P["cloudfront"]["perGbTransferOut"],
    }


def ec2_model(P: Dict[str, Any], a: Dict[str, Any], per_min: float) -> Dict[str, Any]:
    scans = scans_per_month(per_min)
    per_instance_per_sec = a["workerConcurrency"] / (a["scanWallMs"] / 1000.0)
    need = (per_min / 60.0) / (per_instance_per_sec * a["workerTargetUtilization"])
    n = max(a["workerMinInstances"], math.ceil(need))
    h = P["hoursPerMonth"]
    compute = n * (P["ec2"][a["workerInstanceType"]] * h + P["ec2"]["ebsGbPerInstance"] * P["ec2"]["ebsGp3PerGbMonth"])
    parts = {"workerCompute": compute, **shared_scan_costs(P, a, scans, a["sqsRequestsPerScan"])}
    return {"model": "ec2-asg", "instances": n, "instancesNeededRaw": need, "scansPerMonth": scans, "scanning": parts}


def lambda_model(P: Dict[str, Any], a: Dict[str, Any], per_min: float) -> Dict[str, Any]:
    scans = scans_per_month(per_min)
    billed_s = (a["scanWallMs"] + a["lambdaInitMsAmortized"]) / 1000.0
    gb_s = scans * billed_s * a["lambdaMemoryMb"] / 1024
    compute = gb_s * P["lambda"]["perGbSecond"] + scans / 1e6 * P["lambda"]["perMillionRequests"]
    polling = a["lambdaPollRequestsPerMonth"] / 1e6 * P["sqs"]["perMillionRequests"]
    parts = {"workerCompute": compute, "sqsPolling": polling, **shared_scan_costs(P, a, scans, a["lambdaSqsRequestsPerScan"])}
    concurrency = (per_min / 60.0) * billed_s
    return {"model": "lambda", "gbSeconds": gb_s, "avgConcurrency": concurrency, "scansPerMonth": scans, "scanning": parts}


def cloudflare_model(P: Dict[str, Any], a: Dict[str, Any], per_min: float) -> Dict[str, Any]:
    """一分鐘一次 cron、一次掃 per_min 組。CPU 依實測（每組 CPU = 6.45 ms / 14）線性外推。"""
    cf = P["cloudflare"]
    scans = scans_per_month(per_min)
    invocations = MIN_PER_MONTH  # 每分鐘一次 cron
    cpu_per_scan = a["cfCpuMsPerInvocationWorst"] / a["cfScansPerInvocationMeasured"]
    cpu_per_inv = cpu_per_scan * per_min
    fits_free = (
        cpu_per_inv <= cf["free"]["cpuMsPerInvocation"]
        and per_min <= cf["free"]["subrequestsPerInvocation"]
        and invocations / 30 <= cf["free"]["requestsPerDay"]
    )
    if fits_free:
        cost, plan = 0.0, "free"
    else:
        paid = cf["paid"]
        cpu_total = cpu_per_inv * invocations
        over_req = max(0.0, invocations - paid["includedRequestsPerMonth"]) / 1e6 * paid["perMillionRequests"]
        over_cpu = max(0.0, cpu_total - paid["includedCpuMsPerMonth"]) / 1e6 * paid["perMillionCpuMs"]
        cost, plan = paid["monthly"] + over_req + over_cpu, "paid"
    feasible = per_min <= (cf["free"]["subrequestsPerInvocation"] if fits_free else cf["paid"]["subrequestsPerInvocation"])
    return {
        "model": "cloudflare",
        "plan": plan,
        "feasible": feasible,
        "cpuMsPerInvocation": cpu_per_inv,
        "scansPerMonth": scans,
        "scanning": {"workers": cost},
        "note": "D1 讀寫額度未納入；原型已把每次 cron 的 D1 查詢壓在 50 次以內",
    }


def finalize(r: Dict[str, Any], fixed: Dict[str, float]) -> Dict[str, Any]:
    scanning = sum(r["scanning"].values())
    r["scanningMonthly"] = scanning
    r["per1000Scans"] = scanning / (r["scansPerMonth"] / 1000.0)
    if r["model"] == "cloudflare":
        r["platformMonthly"] = scanning
    else:
        r["platformFixed"] = fixed
        r["platformMonthly"] = scanning + sum(fixed.values())
    r["per1000ScansWithPlatform"] = r["platformMonthly"] / (r["scansPerMonth"] / 1000.0)
    return r


def run(P: Dict[str, Any], a: Dict[str, Any], scenarios: List[float]) -> List[Dict[str, Any]]:
    fixed = platform_fixed(P, a)
    out = []
    for s in scenarios:
        for fn in (cloudflare_model, ec2_model, lambda_model):
            r = finalize(fn(P, a, s), fixed)
            r["scansPerMinute"] = s
            out.append(r)
    return out


def assumptions_from_e3(path: str) -> Dict[str, Any]:
    """取 E3 最大台數那一輪的單次掃描服務時間 p50（started→finished）當 scanWallMs。"""
    with open(path, encoding="utf-8") as f:
        e3 = json.load(f)
    rounds = [r for r in e3.get("rounds", []) if r.get("scanTaskLog", {}).get("serviceMs", {}).get("p50")]
    if not rounds:
        raise SystemExit(f"{path} 裡沒有可用的 serviceMs.p50")
    r = max(rounds, key=lambda x: x["workers"])
    return {"scanWallMs": float(r["scanTaskLog"]["serviceMs"]["p50"]), "_fromE3": {"file": path, "workers": r["workers"]}}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--prices", default=os.path.join(HERE, "prices.json"))
    p.add_argument("--scenarios", default="14,36,360", help="每分鐘掃描組數，逗號分隔")
    p.add_argument("--from-e3", help="用 E3 結果檔的實測單次掃描耗時")
    p.add_argument("--scan-wall-ms", type=float)
    p.add_argument("--lambda-memory-mb", type=int)
    p.add_argument("--worker-instance-type")
    p.add_argument("--html-kb", type=float, help="每次掃描經 NAT 下載的頁面大小 KB（預設 93＝未壓縮上限；官網若回 gzip 約 15）")
    p.add_argument("--platform", choices=sorted(PLATFORMS), default="production",
                   help="平台配置：production（RDS Multi-AZ，預設）或 learner-lab（RDS 單一 AZ）")
    p.add_argument("--rds-single-az", action="store_true", help="等同 --platform learner-lab（舊指令相容）")
    p.add_argument("--nat-gateways", type=int, help="NAT Gateway 數量（預設 2；Learner Lab 的 single_nat_gateway 為 1）")
    p.add_argument("--name", default="e4-cost")
    p.add_argument("--dry-run", action="store_true", help="E4 是純計算，這個旗標只在結果裡標記 dryRun")
    a = p.parse_args(argv)
    if a.rds_single_az:
        if a.platform != "production":
            p.error("--rds-single-az 不能和 --platform 一起用")
        a.platform = "learner-lab"

    P = load_prices(a.prices)
    assume = dict(DEFAULTS, **PLATFORMS[a.platform])
    if a.nat_gateways is not None:
        if a.nat_gateways < 0:
            raise SystemExit("--nat-gateways 必須 >= 0")
        assume["natGateways"] = a.nat_gateways
    if a.from_e3:
        assume.update(assumptions_from_e3(a.from_e3))
    if a.scan_wall_ms:
        assume["scanWallMs"] = a.scan_wall_ms
    if a.lambda_memory_mb:
        assume["lambdaMemoryMb"] = a.lambda_memory_mb
    if a.worker_instance_type:
        if a.worker_instance_type not in P["ec2"]:
            raise SystemExit(f"prices.json 沒有 {a.worker_instance_type} 的價格")
        assume["workerInstanceType"] = a.worker_instance_type
    if a.html_kb:
        assume["htmlKbPerScan"] = a.html_kb
    # 由 NAT 數推導，只記在結果檔供對照；計算一律用 public_ipv4_count()
    assume["publicIpv4Count"] = public_ipv4_count(assume)
    scenarios = [float(x) for x in a.scenarios.split(",") if x.strip()]
    rows = run(P, assume, scenarios)

    print(f"價格基準：{P['asOf']}；單次掃描 {assume['scanWallMs']:.0f} ms；平台配置 {a.platform}")
    print(
        f"平台：RDS {'Multi-AZ' if assume['rdsMultiAz'] else 'Single-AZ'}、NAT Gateway {assume['natGateways']} 個、"
        f"公有 IPv4 {public_ipv4_count(assume)} 個"
    )
    print(f"{'每分鐘':>6} {'模型':<11} {'掃描月成本':>10} {'每千次':>10} {'含平台月成本':>12} {'含平台每千次':>12}  備註")
    for r in rows:
        extra = ""
        if r["model"] == "ec2-asg":
            extra = f"{r['instances']} 台 {assume['workerInstanceType']}"
        elif r["model"] == "lambda":
            extra = f"平均並行 {r['avgConcurrency']:.1f}"
        else:
            extra = f"{r['plan']} 方案" + ("" if r["feasible"] else "（超出 subrequest 上限，不可行）")
        print(
            f"{r['scansPerMinute']:>6.0f} {r['model']:<11} ${r['scanningMonthly']:>9.2f} ${r['per1000Scans']:>9.4f}"
            f" ${r['platformMonthly']:>11.2f} ${r['per1000ScansWithPlatform']:>11.4f}  {extra}"
        )
    print("平台固定成本（月）：")
    for name in sorted(PLATFORMS):
        f = platform_fixed(P, dict(assume, **PLATFORMS[name]))
        mark = "  ← 上表使用" if name == a.platform else ""
        print(f"  {name:<12} ${sum(f.values()):>8.2f}  " + "、".join(f"{k} ${v:.2f}" for k, v in f.items() if v) + mark)
    write_result("e4", a.name, {"dryRun": a.dry_run, "pricesAsOf": P["asOf"], "platform": a.platform,
                                "assumptions": assume, "rows": rows})
    return 0


if __name__ == "__main__":
    sys.exit(main())
