"""E3 效能：依序把 worker ASG 釘在 1/2/4/6 台，各掃一輪 360 組 replay 任務，算耗時、speedup 與偵測延遲。

    # 乾跑：不連 AWS，只印出每一階會做什麼
    python e3_performance/run_scaling.py --dry-run

    # 實跑（在 bastion 上）
    python e3_performance/run_scaling.py --tf-outputs outputs.json --workers 1,2,4,6

每一階 n：
  1. worker ASG 設為 min=max=desired=n，等 InService 剛好 n 台，再等 --settle 秒讓 worker 程式起來
  2. 清空 replay schema（replay.slot／slot_event／scan_log），Replay 重設（同一個 seed、不擾動），
     灌一輪「暖身」360 組，讓 replay.slot 和 Replay 初始狀態一致
  3. Replay 再重設成同一個 seed（狀態和暖身時相同），開啟 clock 擾動：每 --tick-ms 隨機釋位 --flips-per-tick 個場次
  4. 灌量測輪 360×--repeat 則（runId = <prefix>-n<n>），等 public.scan_task_log（target=replay）全部完成
  5. 耗時 = 最後 finished_at − 最早 enqueued_at；偵測延遲 = Replay 釋位時間 → worker 寫入 replay.slot_event(released) 的時間
結束後把 ASG 還原成原本的 min/max/desired。

台數上限：腳本直接改 ASG 的 min/max，會繞過 Terraform 的 worker_max_size／max_running_instances 檢查。
所以開跑前先檢查「worker 以外的 instance＋最大的 n」不超過 --max-running-instances（預設 9，Learner Lab；
0 = 不檢查）。實跑時 worker 以外的台數 = 帳號內 pending／running 的 EC2 中不屬於 worker ASG 的台數（以 instance ID 比對）；
乾跑不連 AWS，用 --assume-other-instances（預設 3 = Bastion＋API 1 台＋Replay）估算。

注意：量測期間請暫停 dispatcher 的 EventBridge 規則（README 有指令），否則每分鐘 14 則排程任務會和量測任務搶 worker。
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import settings  # noqa: E402
from common.analysis import detection_latency, last_scan_start_by_combo, speedup_table, summarize_run  # noqa: E402
from common.db import reset_replay_db  # noqa: E402（psycopg 在 connect 內才 import）
from common.results import write_result  # noqa: E402
from common.tasks import build_tasks, load_combos, new_run_id, send_tasks  # noqa: E402


def parse_workers(s: str) -> List[int]:
    ns = [int(x) for x in s.split(",") if x.strip()]
    if not ns or any(n < 1 for n in ns):
        raise argparse.ArgumentTypeError("--workers 必須是正整數清單，例如 1,2,4,6")
    return ns


def suggest_workers(room: int) -> List[int]:
    """在最多 room 台 worker 的名額內，建議一組遞增、不重複的台數（1,2,4 再加上 room）。"""
    return [n for n in (1, 2, 4) if n < room] + [room] if room >= 1 else []


def instance_cap_error(workers: List[int], others: int, cap: int) -> Optional[str]:
    """worker 以外 others 台＋最大的 n 超過 cap 時回傳錯誤訊息；cap <= 0 表示不檢查。"""
    if cap <= 0:
        return None
    peak = max(workers)
    if others + peak <= cap:
        return None
    room = cap - others
    head = f"同時執行的 EC2 會到 {others} + {peak} = {others + peak} 台，超過上限 {cap} 台（worker 以外 {others} 台）。"
    if room >= 1:
        fit = f"照目前的台數，worker 最多 {room} 台，可用 --workers {','.join(map(str, suggest_workers(room)))}"
    else:
        fit = "照目前的台數已經沒有名額給 worker，先關掉其他 instance"
    return (head + fit + "；Learner Lab 若 API 還不是 1 台，先照 terraform.tfvars.learnerlab.example 固定成 1 台，"
            "名額會多出來（Bastion＋API 1＋Replay＋6 台 worker = 9）。一般帳號可加 --max-running-instances 0 關掉檢查")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    names = ("queue_url", "worker_asg", "replay_url", "db_host", "db_port", "db_name", "db_secret_arn")
    settings.add_arguments(p, *names)
    p.add_argument("--workers", type=parse_workers, default=[1, 2, 4, 6],
                   help="依序測的 worker 台數（預設 1,2,4,6：Learner Lab 約 9 台上限）")
    p.add_argument("--seed", type=int, default=20261116)
    p.add_argument("--replay-delay-ms", type=int, default=500, help="Replay 回應延遲（模擬官網）")
    p.add_argument("--replay-jitter-ms", type=int, default=250)
    p.add_argument("--tick-ms", type=int, default=1000, help="量測輪的 clock 擾動間隔；0 = 不量偵測延遲")
    p.add_argument("--flips-per-tick", type=int, default=2)
    p.add_argument("--no-warmup", action="store_true", help="跳過暖身輪（偵測延遲會失真，只量耗時時可用）")
    p.add_argument("--repeat", type=int, default=1, help="量測輪每組掃幾次（1 = 360 則；n=8 時一輪只有幾秒，量 speedup 建議 10）")
    p.add_argument("--keep-replay-db", action="store_true", help="不要在每一階暖身前清空 replay schema")
    p.add_argument("--settle", type=float, default=60, help="InService 之後再等幾秒讓 worker 程式起來")
    p.add_argument("--round-timeout", type=float, default=3600)
    p.add_argument("--prefix", help="runId 前綴，預設 e3-<時間>")
    p.add_argument("--force", action="store_true", help="佇列不是空的也照跑")
    p.add_argument("--max-running-instances", type=int, default=9,
                   help="帳號同時執行的 EC2 上限（Learner Lab 約 9）；0 = 不檢查")
    p.add_argument("--assume-other-instances", type=int, default=3,
                   help="乾跑時假設 worker 以外有幾台（Bastion＋API＋Replay）；實跑時改成實際查詢")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)

    if a.repeat < 1:
        raise SystemExit("--repeat 必須 >= 1")
    cfg = settings.resolve(a, *names)
    combos = load_combos()
    measure_count = len(combos) * a.repeat
    prefix = a.prefix or new_run_id("e3")

    print(f"E3 前綴 {prefix}，台數 {a.workers}")
    for n in a.workers:
        print(f"  n={n}: ASG {cfg['worker_asg'] or '<WORKER_ASG_NAME>'} → {n} 台；"
              f"{'' if a.keep_replay_db else '清空 replay schema；'}{'暖身 360 組；' if not a.no_warmup else ''}量測 {measure_count} 則（runId={prefix}-n{n}），"
              f"Replay 延遲 {a.replay_delay_ms}±{a.replay_jitter_ms} ms，clock 擾動 {a.flips_per_tick}/{a.tick_ms}ms")
    if a.dry_run:
        err = instance_cap_error(a.workers, a.assume_other_instances, a.max_running_instances)
        if err:
            raise SystemExit(f"[dry-run] {err}")
        reset_replay_db(cfg, dry_run=True, skip=a.keep_replay_db)
        send_tasks(cfg["queue_url"] or "", build_tasks(f"{prefix}-n{a.workers[0]}", measure_count, combos), dry_run=True)
        write_result("e3", f"dry-run-{prefix}", {"dryRun": True, "prefix": prefix, "workers": a.workers})
        return 0

    settings.require(cfg, "queue_url", "worker_asg", "replay_url")
    from common import replay_admin
    from common.asg import asg_snapshot, other_instance_count, queue_depth, running_instance_ids, restore_capacity, set_fixed_capacity, wait_in_service
    from common.awsclients import client
    from common.db import connect, fetch_released, fetch_run_rows, truncate_replay_tables, wait_run_finished

    asg, sqs = client("autoscaling"), client("sqs")
    original = asg_snapshot(asg, cfg["worker_asg"])
    if a.max_running_instances > 0:
        others = other_instance_count(running_instance_ids(client("ec2")), original)
        err = instance_cap_error(a.workers, others, a.max_running_instances)
        if err:
            raise SystemExit(err)
        print(f"台數檢查：worker 以外 {others} 台＋最多 {max(a.workers)} 台 worker ≤ {a.max_running_instances}")
    q = queue_depth(sqs, cfg["queue_url"])
    if (q["visible"] or q["inFlight"]) and not a.force:
        raise SystemExit(f"佇列不是空的（{q}），量測會失真；清空後再跑，或加 --force")
    conn = connect(cfg)
    rounds: List[Dict[str, Any]] = []
    base_cfg = {"seed": a.seed, "flipProb": 0, "delayMs": a.replay_delay_ms, "jitterMs": a.replay_jitter_ms}

    try:
        for n in a.workers:
            print(f"\n== n={n} ==")
            set_fixed_capacity(asg, cfg["worker_asg"], n)
            if not wait_in_service(asg, cfg["worker_asg"], n):
                raise SystemExit(f"ASG 沒有在時限內到達 {n} 台")
            time.sleep(a.settle)

            if not a.keep_replay_db:
                truncate_replay_tables(conn)
                print("  已清空 replay.slot／replay.slot_event／replay.scan_log")
            if not a.no_warmup:
                replay_admin.reset(cfg["replay_url"], **base_cfg, tickMs=0)
                warm = f"{prefix}-n{n}-warm"
                send_tasks(cfg["queue_url"], build_tasks(warm, len(combos), combos), dry_run=False, sqs_client=sqs)
                if not wait_run_finished(conn, warm, len(combos), timeout_s=a.round_timeout):
                    raise SystemExit(f"暖身輪 {warm} 逾時")

            replay_admin.reset(cfg["replay_url"], **base_cfg, tickMs=a.tick_ms, flipsPerTick=a.flips_per_tick)
            run_id = f"{prefix}-n{n}"
            send = send_tasks(cfg["queue_url"], build_tasks(run_id, measure_count, combos), dry_run=False, sqs_client=sqs)
            ok = wait_run_finished(conn, run_id, measure_count, timeout_s=a.round_timeout)
            if not ok:
                # 不進下一階：沒做完的任務會混進下一階拉長耗時，下一階的 TRUNCATE 也可能卡在 worker 的鎖上
                # （SystemExit 會經過 finally 還原 ASG 與 Replay）
                raise SystemExit(f"量測輪 {run_id} 在 {a.round_timeout:.0f}s 內沒有全部完成，停止 E3；先確認佇列清空再重跑")
            run_rows = fetch_run_rows(conn, run_id)
            summary = summarize_run(run_rows, combos, measure_count)
            rnd: Dict[str, Any] = {"workers": n, "runId": run_id, "finished": ok, "send": send, "scanTaskLog": summary}
            if a.tick_ms > 0 and not a.no_warmup:
                # released 與 filled 都要：filled 用來判斷「被偵測前就翻回額滿」的釋位
                flips = [f for f in replay_admin.events(cfg["replay_url"], kind=None) if f["cause"] == "clock"]
                rnd["detection"] = detection_latency(
                    flips,
                    fetch_released(conn, run_id),
                    window_end_ms=summary["lastFinishedAt"],
                    last_scan_start_ms=last_scan_start_by_combo(run_rows),
                )
            d = summary["durationMs"]
            rnd["estimatedDetectionLatencyMs"] = {"worst": d, "mean": d / 2 if d else None}
            print(f"  n={n}: 耗時 {d} ms，漏掃 {summary['missingCombos']}，偵測 {rnd.get('detection')}")
            rounds.append(rnd)
    finally:
        # 兩項還原各自 try：ASG 還原失敗也要關掉 Replay 的 clock 擾動
        try:
            restore_capacity(asg, original)
            print(f"已還原 ASG {original['name']}：min={original['min']} max={original['max']} desired={original['desired']}")
        except Exception as e:  # noqa: BLE001
            print(f"!! 還原 ASG 失敗（{type(e).__name__}: {e}），請手動執行：")
            print(f"   aws autoscaling update-auto-scaling-group --auto-scaling-group-name {original['name']} "
                  f"--min-size {original['min']} --max-size {original['max']} --desired-capacity {original['desired']}")
        try:
            replay_admin.reset(cfg["replay_url"], **base_cfg, tickMs=0)
        except Exception as e:  # noqa: BLE001
            print(f"還原 Replay 失敗：{e}")

    table = speedup_table({r["workers"]: r["scanTaskLog"]["durationMs"] for r in rounds if r["scanTaskLog"]["durationMs"]})
    for row in table:
        print(f"  {row['workers']} 台：{row['durationMs'] / 1000:.1f}s，speedup {row['speedup']:.2f}（理想 {row['idealSpeedup']:.0f}），效率 {row['efficiency']:.0%}")
    write_result("e3", prefix, {"dryRun": False, "prefix": prefix, "config": {k: v for k, v in vars(a).items()}, "rounds": rounds, "speedup": table})
    return 0


if __name__ == "__main__":
    sys.exit(main())
