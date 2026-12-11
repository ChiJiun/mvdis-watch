# aws/infra — Terraform

用一個 `terraform apply` 在 AWS Academy Learner Lab 建出整套 mvdis-watch AWS 架構，`terraform destroy` 全部拆掉。
介面（佇列名稱、環境變數、產物路徑）以 [`../CONTRACTS.md`](../CONTRACTS.md) 為準。

## 架構對照

| 檔案 | 內容 |
|---|---|
| `network.tf` | VPC 10.0.0.0/16、雙 AZ 的 public／app／data subnet、每 AZ 一個 NAT Gateway（`single_nat_gateway` 時只有一個）、S3 Gateway Endpoint |
| `security_groups.tf` | 鏈式 SG：ALB ← CloudFront prefix list（`cloudfront_enabled = false` 時改收 0.0.0.0/0）、API ← ALB、RDS ← API／Worker／Bastion、Replay ← Worker／Bastion、22 只收 Bastion（Bastion 兼實驗主機） |
| `compute.tf` | worker ASG（SQS 積壓 target tracking）、API ASG（CPU target tracking）、Bastion、Replay（可選）；`max_running_instances` 台數檢查 |
| `templates/user_data.sh.tftpl` | 裝 nodejs22、從 S3 抓 `releases/<name>.mjs`、systemd 執行、CloudWatch agent 收 log |
| `edge.tf` | ALB（只放行帶 `X-Origin-Verify` 的請求）＋ CloudFront（遵守 origin 的 Cache-Control）；`cloudfront_enabled = false` 時不建 CloudFront，ALB 全部轉給 API |
| `messaging.tf` | SQS `mvdis-scan`（保留 1 小時）＋`mvdis-scan-dlq`、SNS `mvdis-events`、alarm topic |
| `lambda.tf` | `mvdis-dispatcher`（EventBridge 每分鐘）、`mvdis-notifier`（SNS filter `target=live`）、`mvdis-janitor`（每日台灣 04:00，VPC 內、Worker-SG） |
| `database.tf` | RDS PostgreSQL 16 Multi-AZ、Secrets Manager（DB 帳密、Discord webhook 空殼） |
| `storage.tf` | artifact bucket、資料湖 bucket（`manage_s3_buckets = false` 時改引用既有 bucket）、Glue `events` 表（dt partition projection）、Athena workgroup |
| `monitoring.tf` | alarm：DLQ 有訊息、RDS CPU、worker ScanErrors |
| `outputs.tf` | 使用者入口（`cloudfront_url`）、ALB DNS、Bastion IP、NAT public IP、佇列 URL、RDS endpoint… |
| `tests/learner_lab.tftest.hcl` | `terraform test`：用 mock provider 檢查 CloudFront 開關、台數上限、NAT、`mvdis_live_url`（不需要 AWS 憑證） |

Learner Lab 不能建 IAM role／policy，這裡**沒有任何 `aws_iam_role`**：EC2 用 `LabInstanceProfile`，Lambda 用 `LabRole`（data source 取 ARN）。

## 1. 準備

### 安裝 Terraform（≥ 1.6）

```bash
winget install Hashicorp.Terraform
```

或用 Docker（不必安裝）：

```bash
docker run --rm -it -v "$PWD:/work" -w /work/aws/infra -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN -e AWS_REGION=us-east-1 hashicorp/terraform:1.9 plan
```

### 取得 Learner Lab 臨時憑證

1. 進 AWS Academy → Learner Lab → **Start Lab**，等左上角燈號變綠。
2. 按 **AWS Details** → **AWS CLI: Show**，複製三行 `aws_access_key_id`／`aws_secret_access_key`／`aws_session_token`。
3. 貼到 `~/.aws/credentials` 的 `[default]`（或設成環境變數 `AWS_ACCESS_KEY_ID`、`AWS_SECRET_ACCESS_KEY`、`AWS_SESSION_TOKEN`）。
4. 同一頁下載 **PEM**（`labsuser.pem`），這是 key pair `vockey` 的私鑰，SSH 進 Bastion 用。

憑證大約 **4 小時**過期，過期後重做第 2–3 步。Session 結束時 EC2 會被停掉、RDS 也可能停，下次 Start Lab 後跑一次 `terraform apply` 讓狀態對齊（Bastion IP 會變）。

### 先打包各服務（可選，但沒打包就只有骨架）

Terraform 會自動找下列檔案（契約第 2 節），**有就部署、沒有就跳過**：

| 產物 | 沒打包時 |
|---|---|
| `aws/app/dist/dispatcher.zip` | Lambda 用佔位程式，EventBridge 排程自動停用 |
| `aws/app/dist/notifier.zip` | Lambda 用佔位程式（收到事件會報錯） |
| `aws/app/dist/janitor.zip` | Lambda 用佔位程式，每日排程自動停用 |
| `aws/app/dist/worker.mjs`、`aws/api/dist/api.mjs`、`aws/replay/dist/replay.mjs` | 不上傳；instance 上的 systemd 每 10 秒重試下載，直到檔案出現在 `s3://<artifact_bucket>/releases/` |

打包完再跑一次 `terraform apply`：Lambda 會換成新程式碼；EC2 產物內容改變時 launch template 出新版本，ASG 依 `instance_refresh` 滾動替換 instance。

## 2. 部署

```bash
cd aws/infra
cp terraform.tfvars.example terraform.tfvars   # 填 admin_cidr（你的 IP/32）
# 在 Learner Lab 部署改用：cp terraform.tfvars.learnerlab.example terraform.tfvars
terraform init
terraform plan
terraform apply
```

全新建立約 15–25 分鐘（RDS Multi-AZ 與 CloudFront 最久）。

### 在 Learner Lab 部署

`terraform.tfvars.learnerlab.example` 是配合 Learner Lab 限制的設定（issue #17），每一項都有註解說明原因：

- `db_multi_az = false`：Learner Lab 的 RDS 不支援 Multi-AZ，E2 不做 RDS 主備切換（`fault_inject.py` 加 `--no-rds`）。
- `max_running_instances = 9`、`api_max_size = 3`、`worker_max_size = 4`：同時最多約 9 台 EC2。Bastion 1 + API 3 + worker 4 + Replay 1 = 9，超過上限時 `terraform plan` 直接失敗。
  跑 E3 6 台 worker 時改成 `api_min_size = api_max_size = 1`、`worker_max_size = 6`（1 + 1 + 6 + 1 = 9），跑完改回來。
- `replay_enabled = true`、`worker_min_size = 2`：E3 要用 Replay 站；E2 要兩個 AZ 各有 worker。
- `dispatcher_schedule_enabled = false`：避免和 Oracle VM 的單機版一起打官網、超過每分鐘 14 則。
- `manage_s3_buckets = false`：Lab 的 SCP 拒絕 `s3:GetBucketObjectLockConfiguration`，Terraform 建好 bucket 後讀不回來（apply 失敗）。改成由你手動建立，Terraform 只用 data source 引用：
  - **部署前**先建這兩個 bucket：
    ```bash
    ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
    aws s3 mb "s3://mvdis-artifacts-${ACCOUNT_ID}" --region us-east-1
    aws s3 mb "s3://mvdis-datalake-${ACCOUNT_ID}" --region us-east-1
    ```
    名稱是 `<project>-artifacts-<account_id>`、`<project>-datalake-<account_id>`（`project` 預設 `mvdis`）；沒先建好的話 `terraform plan` 會因為找不到 bucket 而失敗。
  - **`terraform destroy` 不會刪除這兩個 bucket**，用完要另外刪（`--force` 會連裡面的物件一起刪，原始資料要保留的話先 `aws s3 sync` 下來）：
    ```bash
    aws s3 rb "s3://mvdis-artifacts-${ACCOUNT_ID}" --force
    aws s3 rb "s3://mvdis-datalake-${ACCOUNT_ID}" --force
    ```
  - 已經用 `true` apply 過（bucket 在 state 裡）再改成 `false` 時，先 `terraform state rm aws_s3_bucket.artifacts aws_s3_bucket.datalake`（加了 count 之後的位址是 `aws_s3_bucket.artifacts[0]`、`aws_s3_bucket.datalake[0]`），否則 plan 會把它們刪掉。
- **CloudFront 不能建時**設 `cloudfront_enabled = false`：不建 CloudFront，ALB listener 預設動作直接轉給 API、ALB-SG 改收 0.0.0.0/0 的 80。**沒有 HTTPS、也沒有邊緣快取**。`terraform output cloudfront_url` 這時是 `http://<ALB DNS>`，`aws/experiments` 的腳本不用改。之後再改回 `true` 會重新建立 CloudFront。
- **us-east-1 連不到官網時**把 `mvdis_live_url` 改指 live 轉發器（見 [`../deploy/single-host/README.md`](../deploy/single-host/README.md)），轉發器的 `ALLOWED_IPS` 要加上 `terraform output nat_public_ips` 列出的 IP。

Learner Lab 的 NAT Gateway、ALB、RDS 在 session 結束後仍會計費，用完記得 `terraform destroy`。想再省一點可設 `single_nat_gateway = true`（只建 AZ-a 一個 NAT）；代價是 AZ-a 故障時 AZ-b 也連不出去，**跑 E2 前要改回 `false`**。

### 部署後要手動做的事

1. **Discord webhook**：Terraform 只建空殼 secret，值要自己填：
   ```bash
   aws secretsmanager put-secret-value --secret-id "$(terraform output -raw discord_secret_arn)" --secret-string '{"webhookUrl":"https://discord.com/api/webhooks/..."}'
   ```
2. **資料庫 migration**：RDS-SG 收 Bastion-SG 的 5432（`security_groups.tf` 的 `rds_from_bastion`），直接經 Bastion 轉 tunnel。本機埠用 `15432`，避開本機 `docker compose` 的 Postgres（5432）：
   ```bash
   ssh -i labsuser.pem -L 15432:<rds_endpoint>:5432 ec2-user@<bastion_public_ip>
   ```
   另開終端機，用 `aws secretsmanager get-secret-value --secret-id <db_secret_arn>` 取得密碼，`DATABASE_URL=postgres://mvdis:<密碼>@localhost:15432/mvdis` 跑 `aws/app` 的 `npm run migrate`。
3. **alarm 通知**（可選）：設了 `alarm_email` 的話，到信箱點 SNS 的確認信。

### 驗證

```bash
curl "$(terraform output -raw cloudfront_url)/healthz"
aws sqs get-queue-attributes --queue-url "$(terraform output -raw scan_queue_url)" --attribute-names ApproximateNumberOfMessages
```

instance 的 log 在 CloudWatch Logs `/mvdis/worker`、`/mvdis/api`、`/mvdis/replay`；Lambda 在 `/aws/lambda/mvdis-*`。

Athena：workgroup 選 `mvdis`，例如
```sql
SELECT kind, count(*) FROM mvdis_datalake.events WHERE dt >= '2026-11-01' GROUP BY kind;
```
`dt` 是**台灣時間**的日期（契約 §5）。

## 3. 實驗相關

- **實驗主機就是 Bastion**：E1 的佇列端、E2、E3 的腳本（`aws/experiments/`）在 Bastion 上執行。Bastion-SG 被允許連 RDS 5432（`rds_from_bastion`：清 replay schema、讀 `scan_task_log` 量測結果）與 Replay 站 8080（`replay_from_bastion`：`/healthz`、`/admin/*`）。worker 不能當跳板，因為 E2／E3 會把它關掉；Bastion 不屬於任何 ASG，實驗不會動到它。Bastion 本身仍然只收 `admin_cidr` 的 22。
  ```bash
  ssh -i labsuser.pem ec2-user@<bastion_public_ip>
  ```
  Bastion 預設 `t3.micro`（1 GiB 記憶體）。在上面 `pip install` 實驗相依套件或出圖時若記憶體不足，把 `bastion_instance_type` 改成 `t3.small` 再 apply。
- **E2 高可用**：用 `aws/experiments/e2_ha/fault_inject.py` 執行，它**只終止 worker ASG 與 API ASG 在 AZ-a 的 instance**，並觸發 RDS 強制主備切換（`aws rds reboot-db-instance --db-instance-identifier "$(terraform output -raw rds_identifier)" --force-failover`）。Learner Lab 的 RDS 不是 Multi-AZ，加 `--no-rds` 跳過主備切換，只量應用層的 AZ 故障；`single_nat_gateway = true` 時先改回 `false`。
  > Bastion 與 Replay 雖然也在 AZ-a，但都不屬於 ASG，**不會被關，也不要手動關**：關掉 Bastion 會中斷實驗腳本本身；關掉 Replay 會讓所有 replay 任務失敗，量到的會是「外部網站掛掉」而不是 AZ 故障。若要手動操作，也只停這兩個 ASG 的 instance（`terraform output private_subnet_ids` 可對照哪個 subnet 屬於 AZ-a）。
- **E3 speedup**：`terraform.tfvars` 設 `replay_enabled = true` 後 apply：建立 Replay 站，worker 的環境變數多一個 `REPLAY_BASE_URL=http://10.0.10.200:8080`（launch template 變更會滾動替換 worker）。`MVDIS_LIVE_URL` 由變數 `mvdis_live_url` 決定，預設官網，us-east-1 連不到官網時可改指 live 轉發器；replay 任務只會打 `REPLAY_BASE_URL`（契約 §4.2），`REPLAY_BASE_URL` 不能指向轉發器。固定台數時先暫停擴縮，避免 target tracking 干擾：
  ```bash
  aws autoscaling suspend-processes --auto-scaling-group-name mvdis-worker-asg --scaling-processes AlarmNotification
  aws autoscaling set-desired-capacity --auto-scaling-group-name mvdis-worker-asg --desired-capacity 4
  ```
  `desired_capacity` 在 Terraform 裡設為 `ignore_changes`，之後 apply 不會蓋回去。
- dispatcher 一律只送 live 任務（每分鐘 ≤ 14 則），replay 任務由實驗腳本直接灌佇列。`dispatcher_schedule_enabled` 預設 `false`：每分鐘 14 則是**所有部署加總**的上限（Oracle VM 的單機版也在打官網），確定只有這一份部署在送 live 任務時才設成 `true`。

> ⚠️ Learner Lab 同時執行的 instance 約以 9 台為上限（請以 Lab 的 Readme 為準）。設 `max_running_instances = 9` 後，Bastion 1 + `api_max_size` + `worker_max_size` + Replay（開啟時 1）超過 9 時 `terraform plan` 會直接失敗，不會等到 ASG 擴容才撞到上限。E3 要跑 6 台 worker 時，先把 `api_min_size`、`api_max_size` 都改成 1 再把 `worker_max_size` 改成 6。

## 4. 不需要 AWS 憑證的檢查

```bash
terraform fmt -check -recursive
terraform init -backend=false
terraform validate
terraform test     # tests/learner_lab.tftest.hcl，用 mock provider，需要 Terraform 1.7 以上
```

## 5. 拆除

```bash
terraform destroy
```

`mvdis-janitor` 在 VPC 內，AWS 釋放 Lambda 的網路介面（ENI）要一段時間，destroy 時 Worker-SG 與 app subnet 可能卡 10–20 分鐘才刪掉，屬正常現象。

S3 bucket 設了 `force_destroy`、Secrets Manager 的 `recovery_window_in_days = 0`、RDS `skip_final_snapshot`，所以 destroy 後可以立刻用同樣名稱重建。**RDS 的資料會一起消失**（契約第 10 節：DB 不是唯一來源，原始資料在 S3 也會被刪，需要的話先 `aws s3 sync` 下來）。

`manage_s3_buckets = false`（Learner Lab）時，兩個 S3 bucket 不歸 Terraform 管理，destroy **不會**刪除它們，要另外 `aws s3 rb --force`（見上面「在 Learner Lab 部署」）。

## 6. 主要變數

| 變數 | 預設 | 說明 |
|---|---|---|
| `admin_cidr` | （必填） | SSH 來源，不能是 0.0.0.0/0 |
| `key_name` | `vockey` | EC2 key pair |
| `cloudfront_enabled` | `true` | 是否建 CloudFront；`false` 時 ALB 直接對外 HTTP 80，`cloudfront_url` 輸出 `http://<ALB DNS>` |
| `db_multi_az` | `true` | RDS Multi-AZ（Learner Lab 要設 `false`） |
| `worker_min_size`／`worker_max_size` | 1／5 | worker ASG |
| `max_running_instances` | `null` | 同時執行的 EC2 上限；有值時兩個 ASG 擴到最大仍超過就讓 plan 失敗（Learner Lab 設 9） |
| `worker_backlog_per_instance_target` | 50 | 每台 worker 的目標積壓訊息數 |
| `api_min_size`／`api_max_size` | 2／6 | API ASG |
| `replay_enabled` | `false` | 是否建 Replay 站；開啟時 worker 才有 `REPLAY_BASE_URL` |
| `hot_per_tick`、`cold_per_tick` | 11、3 | dispatcher；hot+cold ≤ 14（plan 時檢查） |
| `dispatcher_schedule_enabled` | `false` | dispatcher 每分鐘排程開關；確定只有這一份部署在送 live 任務時才開 |
| `mvdis_live_url` | `https://www.mvdis.gov.tw` | worker 的 `MVDIS_LIVE_URL`；連不到官網時改指 live 轉發器 |
| `single_nat_gateway` | `false` | 只建一個 NAT Gateway 省錢；E2 時要 `false` |
| `manage_s3_buckets` | `true` | 由 Terraform 建立 S3 bucket；Learner Lab 設 `false`，改為手動 `aws s3 mb` 建立、data source 引用 |
| `janitor_schedule_enabled` | `true` | janitor 每日排程開關 |

完整清單見 `variables.tf`。
