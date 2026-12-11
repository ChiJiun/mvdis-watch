# S3：artifact bucket（各服務的 release）與資料湖 bucket（raw/、events/、athena-results/）。
# bucket 名稱帶 account id 確保全域唯一；force_destroy 讓 terraform destroy 能整個拆掉。
#
# manage_s3_buckets = false（Learner Lab）：Lab 的 SCP 拒絕 s3:GetBucketObjectLockConfiguration，
# aws_s3_bucket resource 建好後讀不回來。這時 bucket 要先用 aws s3 mb 手動建立，這裡改用 data source 引用；
# terraform destroy 不會刪除它們。其他資源一律透過 local.artifact_bucket／local.datalake_bucket 引用 bucket。

locals {
  artifact_bucket_name = "${var.project}-artifacts-${local.account_id}"
  datalake_bucket_name = "${var.project}-datalake-${local.account_id}"

  artifact_bucket = var.manage_s3_buckets ? aws_s3_bucket.artifacts[0].id : data.aws_s3_bucket.artifacts[0].id
  datalake_bucket = var.manage_s3_buckets ? aws_s3_bucket.datalake[0].id : data.aws_s3_bucket.datalake[0].id
}

resource "aws_s3_bucket" "artifacts" {
  count = var.manage_s3_buckets ? 1 : 0

  bucket        = local.artifact_bucket_name
  force_destroy = true
}

resource "aws_s3_bucket" "datalake" {
  count = var.manage_s3_buckets ? 1 : 0

  bucket        = local.datalake_bucket_name
  force_destroy = true
}

data "aws_s3_bucket" "artifacts" {
  count  = var.manage_s3_buckets ? 0 : 1
  bucket = local.artifact_bucket_name
}

data "aws_s3_bucket" "datalake" {
  count  = var.manage_s3_buckets ? 0 : 1
  bucket = local.datalake_bucket_name
}

# 加上 count 之前已部署的 bucket 搬到 [0]，manage_s3_buckets = true 時不會刪掉重建。
# 注意：既有部署要改成 false 時，先 terraform state rm 這兩個 bucket，否則 plan 會刪除它們（force_destroy 連物件一起刪）。
moved {
  from = aws_s3_bucket.artifacts
  to   = aws_s3_bucket.artifacts[0]
}

moved {
  from = aws_s3_bucket.datalake
  to   = aws_s3_bucket.datalake[0]
}

resource "aws_s3_bucket_public_access_block" "this" {
  for_each = {
    artifacts = local.artifact_bucket
    datalake  = local.datalake_bucket
  }

  bucket                  = each.value
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  for_each = {
    artifacts = local.artifact_bucket
    datalake  = local.datalake_bucket
  }

  bucket = each.value

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "datalake" {
  bucket = local.datalake_bucket

  rule {
    id     = "expire-athena-results"
    status = "Enabled"

    filter {
      prefix = "athena-results/"
    }

    expiration {
      days = 7
    }
  }
}

# 上傳已打包的 EC2 服務：s3://<artifact_bucket>/releases/<name>.mjs（契約第 2 節）
resource "aws_s3_object" "release" {
  for_each = local.ec2_artifacts_built

  bucket       = local.artifact_bucket
  key          = "releases/${each.key}.mjs"
  source       = each.value
  etag         = filemd5(each.value)
  content_type = "text/javascript"
}

# ---------------------------------------------------------------------------
# Glue Data Catalog + Athena：查 s3://<datalake>/events/dt=YYYY-MM-DD/*.jsonl（dt 為台灣時間的日期，契約 §5）
# 用 partition projection，不必跑 crawler 或 MSCK REPAIR 就能依 dt 分區查詢。
# ---------------------------------------------------------------------------

resource "aws_glue_catalog_database" "mvdis" {
  name = "${var.project}_datalake"
}

resource "aws_glue_catalog_table" "events" {
  name          = "events"
  database_name = aws_glue_catalog_database.mvdis.name
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    EXTERNAL               = "TRUE"
    classification         = "json"
    "projection.enabled"   = "true"
    "projection.dt.type"   = "date"
    "projection.dt.format" = "yyyy-MM-dd"
    # dt 是台灣時間（UTC+8）的日期，而 NOW 以 UTC 計算：台灣 00:00–08:00 時當天分區會比 NOW 多一天，所以上限放寬到 NOW+1DAYS
    "projection.dt.range"         = "2026-01-01,NOW+1DAYS"
    "projection.dt.interval"      = "1"
    "projection.dt.interval.unit" = "DAYS"
    "storage.location.template"   = "s3://${local.datalake_bucket}/events/dt=$${dt}/"
  }

  partition_keys {
    name = "dt"
    type = "string"
  }

  storage_descriptor {
    location      = "s3://${local.datalake_bucket}/events/"
    input_format  = "org.apache.hadoop.mapred.TextInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    ser_de_info {
      serialization_library = "org.openx.data.jsonserde.JsonSerDe"
      parameters = {
        "case.insensitive"      = "TRUE"
        "ignore.malformed.json" = "TRUE"
      }
    }

    # 欄位對應 aws/shared/contracts.ts 的 SlotEvent（Glue 欄位名一律小寫，JSON SerDe 不分大小寫比對）
    columns {
      name = "licensetype"
      type = "string"
    }
    columns {
      name = "dmvno"
      type = "string"
    }
    columns {
      name = "examdate"
      type = "string"
    }
    columns {
      name = "seckey"
      type = "string"
    }
    columns {
      name = "kind"
      type = "string"
    }
    columns {
      name = "oldquota"
      type = "int"
    }
    columns {
      name = "newquota"
      type = "int"
    }
    columns {
      name    = "at"
      type    = "bigint"
      comment = "epoch ms"
    }
    columns {
      name = "taskid"
      type = "string"
    }
    columns {
      name = "runid"
      type = "string"
    }
  }
}

resource "aws_athena_workgroup" "mvdis" {
  name          = var.project
  force_destroy = true

  configuration {
    enforce_workgroup_configuration = true

    result_configuration {
      output_location = "s3://${local.datalake_bucket}/athena-results/"
    }
  }
}
