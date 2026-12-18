variable "project_id" {
  description = "Google Cloud Project ID where StockPulse resources will be provisioned."
  type        = string
}

variable "region" {
  description = "GCP region for Cloud Run, Firestore, and Cloud Scheduler."
  type        = string
  default     = "us-central1"
}

variable "service_name" {
  description = "Cloud Run service name."
  type        = string
  default     = "stock-pulse-agent"
}

variable "container_image" {
  description = "Artifact Registry container image URI for StockPulse."
  type        = string
}

variable "market_timezone" {
  description = "IANA timezone for pre-market and post-close Cloud Scheduler jobs."
  type        = string
  default     = "America/New_York"
}

variable "pre_market_cron" {
  description = "Cron schedule for pre-market portfolio summary (default 8:30 AM ET Mon-Fri)."
  type        = string
  default     = "30 8 * * 1-5"
}

variable "post_close_cron" {
  description = "Cron schedule for post-close portfolio summary (default 4:15 PM ET Mon-Fri)."
  type        = string
  default     = "15 16 * * 1-5"
}

variable "default_user_id" {
  description = "Default portfolio user ID targeted by scheduled digest jobs."
  type        = string
  default     = "demo_investor"
}
