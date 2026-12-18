resource "google_service_account" "stock_pulse_runtime" {
  account_id   = "stock-pulse-runtime"
  display_name = "StockPulse Cloud Run Runtime Service Account"
  project      = var.project_id
}

resource "google_service_account" "stock_pulse_scheduler" {
  account_id   = "stock-pulse-scheduler"
  display_name = "StockPulse Cloud Scheduler Invoker Service Account"
  project      = var.project_id
}

locals {
  runtime_roles = [
    "roles/datastore.user",
    "roles/secretmanager.secretAccessor",
    "roles/dlp.user",
    "roles/cloudtrace.agent",
    "roles/logging.logWriter",
    "roles/aiplatform.user",
  ]
}

resource "google_project_iam_member" "runtime_permissions" {
  for_each = toset(local.runtime_roles)
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.stock_pulse_runtime.email}"
}

resource "google_cloud_run_v2_service_iam_member" "scheduler_invoker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.stock_pulse.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.stock_pulse_scheduler.email}"
}
