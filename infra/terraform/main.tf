terraform {
  required_version = ">= 1.6.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

locals {
  required_apis = [
    "run.googleapis.com",
    "firestore.googleapis.com",
    "secretmanager.googleapis.com",
    "cloudscheduler.googleapis.com",
    "dlp.googleapis.com",
    "cloudtrace.googleapis.com",
    "aiplatform.googleapis.com",
  ]

  secret_ids = [
    "STOCK_PULSE_GOOGLE_API_KEY",
    "STOCK_PULSE_SMTP_USERNAME",
    "STOCK_PULSE_SMTP_PASSWORD",
    "STOCK_PULSE_DIGEST_WEBHOOK_URL",
    "STOCK_PULSE_SCHEDULER_AUTH_TOKEN",
  ]
}

resource "google_project_service" "enabled_apis" {
  for_each           = toset(local.required_apis)
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

resource "google_secret_manager_secret" "secrets" {
  for_each  = toset(local.secret_ids)
  project   = var.project_id
  secret_id = each.value

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_firestore_database" "default" {
  project     = var.project_id
  name        = "(default)"
  location_id = var.region
  type        = "FIRESTORE_NATIVE"

  depends_on = [google_project_service.enabled_apis]
}

resource "google_cloud_run_v2_service" "stock_pulse" {
  name     = var.service_name
  location = var.region
  project  = var.project_id

  template {
    service_account = google_service_account.stock_pulse_runtime.email
    scaling {
      min_instance_count = 0
      max_instance_count = 3
    }

    containers {
      image = var.container_image

      env {
        name  = "APP_ENV"
        value = "gcp"
      }
      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "GCP_REGION"
        value = var.region
      }
      env {
        name  = "MARKET_DATA_MODE"
        value = "live"
      }
      env {
        name = "GOOGLE_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.secrets["STOCK_PULSE_GOOGLE_API_KEY"].secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "STOCK_PULSE_SCHEDULER_AUTH_TOKEN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.secrets["STOCK_PULSE_SCHEDULER_AUTH_TOKEN"].secret_id
            version = "latest"
          }
        }
      }
    }
  }

  depends_on = [
    google_project_service.enabled_apis,
    google_project_iam_member.runtime_permissions,
  ]
}

resource "google_cloud_scheduler_job" "pre_market_digest" {
  name        = "${var.service_name}-pre-market-digest"
  description = "Triggers StockPulse pre-market portfolio summary on US market weekdays."
  region      = var.region
  project     = var.project_id
  schedule    = var.pre_market_cron
  time_zone   = var.market_timezone

  http_target {
    http_method = "POST"
    uri         = "${google_cloud_run_v2_service.stock_pulse.uri}/jobs/daily-digest"
    headers = {
      "Content-Type" = "application/json"
    }
    body = base64encode(jsonencode({
      user_id     = var.default_user_id
      digest_type = "pre_market"
    }))
    oidc_token {
      service_account_email = google_service_account.stock_pulse_scheduler.email
    }
  }

  depends_on = [google_cloud_run_v2_service.stock_pulse]
}

resource "google_cloud_scheduler_job" "post_close_digest" {
  name        = "${var.service_name}-post-close-digest"
  description = "Triggers StockPulse post-close portfolio summary on US market weekdays."
  region      = var.region
  project     = var.project_id
  schedule    = var.post_close_cron
  time_zone   = var.market_timezone

  http_target {
    http_method = "POST"
    uri         = "${google_cloud_run_v2_service.stock_pulse.uri}/jobs/daily-digest"
    headers = {
      "Content-Type" = "application/json"
    }
    body = base64encode(jsonencode({
      user_id     = var.default_user_id
      digest_type = "post_close"
    }))
    oidc_token {
      service_account_email = google_service_account.stock_pulse_scheduler.email
    }
  }

  depends_on = [google_cloud_run_v2_service.stock_pulse]
}
