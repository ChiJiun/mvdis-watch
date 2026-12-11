# 不需要 AWS 憑證的檢查（issue #17）：所有 provider 都換成 mock，只驗證 Terraform 設定的邏輯。
#
#   cd aws/infra && terraform init -backend=false && terraform test
#
# mock_provider 需要 Terraform 1.7 以上。

mock_provider "aws" {
  mock_data "aws_iam_role" {
    defaults = {
      arn = "arn:aws:iam::123456789012:role/LabRole"
    }
  }

  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
    }
  }

  mock_data "aws_ami" {
    defaults = {
      id = "ami-0123456789abcdef0"
    }
  }

  mock_resource "aws_lb" {
    defaults = {
      dns_name = "mvdis-alb-123.us-east-1.elb.amazonaws.com"
      arn      = "arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/mvdis-alb/0123456789abcdef"
    }
  }

  # 下列資源的 ARN／id 會被其他資源引用，provider 會檢查格式，mock 的隨機字串過不了
  mock_resource "aws_lb_listener" {
    defaults = {
      arn = "arn:aws:elasticloadbalancing:us-east-1:123456789012:listener/app/mvdis-alb/0123456789abcdef/0123456789abcdef"
    }
  }

  mock_resource "aws_lb_target_group" {
    defaults = {
      arn = "arn:aws:elasticloadbalancing:us-east-1:123456789012:targetgroup/mvdis-api-tg/0123456789abcdef"
    }
  }

  mock_resource "aws_launch_template" {
    defaults = {
      id = "lt-0123456789abcdef0"
    }
  }

  mock_resource "aws_sns_topic" {
    defaults = {
      arn = "arn:aws:sns:us-east-1:123456789012:mvdis-topic"
    }
  }

  mock_resource "aws_lambda_function" {
    defaults = {
      arn = "arn:aws:lambda:us-east-1:123456789012:function:mvdis-fn"
    }
  }

  mock_resource "aws_cloudwatch_event_rule" {
    defaults = {
      arn = "arn:aws:events:us-east-1:123456789012:rule/mvdis-rule"
    }
  }

  mock_resource "aws_cloudfront_distribution" {
    defaults = {
      domain_name = "d111111abcdef8.cloudfront.net"
    }
  }
}

mock_provider "random" {}
mock_provider "archive" {}

# terraform test 也會讀根目錄的 terraform.tfvars（例如 Learner Lab 的設定）；
# 這裡把會影響斷言的變數固定成 variables.tf 的預設值，測試結果才不會因為本機的 tfvars 而改變。
# 優先順序：run 內的 variables > 這裡 > terraform.tfvars。
variables {
  admin_cidr                  = "203.0.113.10/32"
  cloudfront_enabled          = true
  manage_s3_buckets           = true
  single_nat_gateway          = false
  max_running_instances       = null
  replay_enabled              = false
  api_min_size                = 2
  api_max_size                = 6
  worker_min_size             = 1
  worker_max_size             = 5
  db_multi_az                 = true
  dispatcher_schedule_enabled = false
  mvdis_live_url              = "https://www.mvdis.gov.tw"
}

# --- cloudfront_enabled ---

run "cloudfront_enabled_default" {
  command = apply

  assert {
    condition     = length(aws_cloudfront_distribution.main) == 1
    error_message = "預設要建立 CloudFront"
  }

  assert {
    condition     = length(aws_vpc_security_group_ingress_rule.alb_http_from_cloudfront) == 1 && length(aws_vpc_security_group_ingress_rule.alb_http_from_internet) == 0
    error_message = "有 CloudFront 時 ALB-SG 只收 CloudFront prefix list"
  }

  assert {
    condition     = aws_lb_listener.http.default_action[0].type == "fixed-response" && length(aws_lb_listener_rule.from_cloudfront) == 1
    error_message = "有 CloudFront 時 listener 預設回 403，只放行帶 X-Origin-Verify 的請求"
  }

  assert {
    condition     = output.cloudfront_url == "https://d111111abcdef8.cloudfront.net"
    error_message = "cloudfront_url 應該是 CloudFront 的 https 網址"
  }
}

run "cloudfront_disabled" {
  command = apply

  variables {
    cloudfront_enabled = false
  }

  assert {
    condition     = length(aws_cloudfront_distribution.main) == 0 && length(aws_lb_listener_rule.from_cloudfront) == 0
    error_message = "cloudfront_enabled = false 時不建 CloudFront 與 X-Origin-Verify rule"
  }

  assert {
    condition     = length(aws_vpc_security_group_ingress_rule.alb_http_from_cloudfront) == 0
    error_message = "沒有 CloudFront 時不該引用 CloudFront prefix list"
  }

  assert {
    condition     = aws_vpc_security_group_ingress_rule.alb_http_from_internet[0].cidr_ipv4 == "0.0.0.0/0" && aws_vpc_security_group_ingress_rule.alb_http_from_internet[0].from_port == 80
    error_message = "沒有 CloudFront 時 ALB-SG 要收 0.0.0.0/0 的 80"
  }

  assert {
    condition     = aws_lb_listener.http.default_action[0].type == "forward"
    error_message = "沒有 CloudFront 時 listener 預設動作要直接轉給 API target group"
  }

  assert {
    condition     = output.cloudfront_url == "http://mvdis-alb-123.us-east-1.elb.amazonaws.com" && output.cloudfront_distribution_id == null
    error_message = "沒有 CloudFront 時 cloudfront_url 輸出 http://<ALB DNS>，distribution id 為 null"
  }
}

# --- max_running_instances ---

run "instance_cap_unset_is_not_checked" {
  command = plan

  variables {
    worker_max_size = 20
  }
}

run "instance_cap_within_limit" {
  command = plan

  variables {
    max_running_instances = 9
    replay_enabled        = true
    api_max_size          = 3
    worker_max_size       = 4
  }
}

run "instance_cap_e3_six_workers" {
  command = plan

  variables {
    max_running_instances = 9
    replay_enabled        = true
    api_min_size          = 1
    api_max_size          = 1
    worker_max_size       = 6
  }
}

run "instance_cap_exceeded_fails_plan" {
  command = plan

  variables {
    max_running_instances = 9
    replay_enabled        = true
    api_max_size          = 3
    worker_max_size       = 6
  }

  expect_failures = [aws_autoscaling_group.worker]
}

# --- single_nat_gateway ---

run "two_nat_gateways_by_default" {
  command = apply

  assert {
    condition     = length(aws_nat_gateway.main) == 2 && length(output.nat_public_ips) == 2
    error_message = "預設每個 AZ 一個 NAT Gateway"
  }

  assert {
    condition     = aws_route.app_nat["a"].nat_gateway_id != aws_route.app_nat["b"].nat_gateway_id
    error_message = "預設每個 AZ 的 app 路由走同 AZ 的 NAT"
  }
}

run "single_nat_gateway" {
  command = apply

  variables {
    single_nat_gateway = true
  }

  assert {
    condition     = keys(aws_nat_gateway.main) == ["a"] && keys(output.nat_public_ips) == ["a"]
    error_message = "single_nat_gateway 時只在 AZ-a 建一個 NAT"
  }

  assert {
    condition     = aws_route.app_nat["a"].nat_gateway_id == aws_nat_gateway.main["a"].id && aws_route.app_nat["b"].nat_gateway_id == aws_nat_gateway.main["a"].id
    error_message = "single_nat_gateway 時兩個 AZ 的 app 路由都走 AZ-a 的 NAT"
  }
}

# --- mvdis_live_url ---

run "mvdis_live_url_default" {
  command = plan

  assert {
    condition     = var.mvdis_live_url == "https://www.mvdis.gov.tw"
    error_message = "mvdis_live_url 預設是官網"
  }
}

run "mvdis_live_url_rejects_path" {
  command = plan

  variables {
    mvdis_live_url = "https://relay.example.com/"
  }

  expect_failures = [var.mvdis_live_url]
}

run "mvdis_live_url_rejects_http" {
  command = plan

  variables {
    mvdis_live_url = "http://relay.example.com"
  }

  expect_failures = [var.mvdis_live_url]
}

# --- manage_s3_buckets ---

run "s3_buckets_managed_by_default" {
  command = apply

  assert {
    condition     = length(aws_s3_bucket.artifacts) == 1 && length(aws_s3_bucket.datalake) == 1
    error_message = "預設由 Terraform 建立兩個 bucket"
  }

  assert {
    condition     = length(data.aws_s3_bucket.artifacts) == 0 && length(data.aws_s3_bucket.datalake) == 0
    error_message = "manage_s3_buckets = true 時不該讀既有 bucket"
  }

  assert {
    condition     = aws_s3_bucket.artifacts[0].bucket == "mvdis-artifacts-123456789012" && aws_s3_bucket.datalake[0].bucket == "mvdis-datalake-123456789012"
    error_message = "bucket 名稱應為 <project>-<用途>-<account_id>"
  }
}

run "s3_buckets_existing" {
  command = apply

  variables {
    manage_s3_buckets = false
  }

  # mock 的 data source 會回傳隨機 id；這裡指定成和真實 AWS 一樣（data.aws_s3_bucket 的 id 就是 bucket 名稱）
  override_data {
    target = data.aws_s3_bucket.artifacts[0]
    values = {
      id     = "mvdis-artifacts-123456789012"
      bucket = "mvdis-artifacts-123456789012"
    }
  }

  override_data {
    target = data.aws_s3_bucket.datalake[0]
    values = {
      id     = "mvdis-datalake-123456789012"
      bucket = "mvdis-datalake-123456789012"
    }
  }

  assert {
    condition     = length(aws_s3_bucket.artifacts) == 0 && length(aws_s3_bucket.datalake) == 0
    error_message = "manage_s3_buckets = false 時不建立 bucket"
  }

  assert {
    condition     = data.aws_s3_bucket.artifacts[0].bucket == "mvdis-artifacts-123456789012" && data.aws_s3_bucket.datalake[0].bucket == "mvdis-datalake-123456789012"
    error_message = "data source 要用和 resource 相同的名稱引用既有 bucket"
  }

  assert {
    condition     = output.artifact_bucket == "mvdis-artifacts-123456789012" && output.datalake_bucket == "mvdis-datalake-123456789012"
    error_message = "output 要指向既有 bucket"
  }

  assert {
    condition     = aws_s3_bucket_public_access_block.this["artifacts"].bucket == "mvdis-artifacts-123456789012" && aws_s3_bucket_lifecycle_configuration.datalake.bucket == "mvdis-datalake-123456789012"
    error_message = "bucket 的附屬設定要套在既有 bucket 上"
  }

  assert {
    condition     = aws_athena_workgroup.mvdis.configuration[0].result_configuration[0].output_location == "s3://mvdis-datalake-123456789012/athena-results/" && aws_glue_catalog_table.events.storage_descriptor[0].location == "s3://mvdis-datalake-123456789012/events/"
    error_message = "Athena／Glue 要指向既有的資料湖 bucket"
  }
}
