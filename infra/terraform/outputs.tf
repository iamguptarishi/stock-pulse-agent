output "cloud_run_service_url" {
  description = "Public URL of the deployed StockPulse Cloud Run service."
  value       = google_cloud_run_v2_service.stock_pulse.uri
}

output "dashboard_url" {
  description = "Interactive StockPulse Portfolio & Comparison Dashboard URL."
  value       = "${google_cloud_run_v2_service.stock_pulse.uri}/dashboard"
}

output "pre_market_scheduler_job" {
  description = "Cloud Scheduler job name for the pre-market summary."
  value       = google_cloud_scheduler_job.pre_market_digest.name
}

output "post_close_scheduler_job" {
  description = "Cloud Scheduler job name for the post-close summary."
  value       = google_cloud_scheduler_job.post_close_digest.name
}
