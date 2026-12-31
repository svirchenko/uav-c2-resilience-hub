#include "domain/backoff.hpp"

#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace uav_edge::domain {

namespace {

BackoffConfig validate_config(BackoffConfig cfg) {
  if (cfg.initial_delay_ms <= 0) {
    throw std::invalid_argument("BackoffConfig.initial_delay_ms must be > 0");
  }
  if (cfg.max_delay_ms < cfg.initial_delay_ms) {
    throw std::invalid_argument("BackoffConfig.max_delay_ms must be >= initial_delay_ms");
  }
  if (!std::isfinite(cfg.multiplier) || cfg.multiplier < 1.0) {
    throw std::invalid_argument("BackoffConfig.multiplier must be finite and >= 1.0");
  }
  if (!std::isfinite(cfg.jitter_ratio) || cfg.jitter_ratio < 0.0 || cfg.jitter_ratio > 1.0) {
    throw std::invalid_argument("BackoffConfig.jitter_ratio must be in [0.0, 1.0]");
  }
  return cfg;
}

}  // namespace

ExponentialBackoff::ExponentialBackoff(BackoffConfig config, std::uint64_t seed)
    : config_(validate_config(config)), rng_(seed) {}

std::int64_t ExponentialBackoff::schedule_retry(std::int64_t now_ms) {
  const double exponent = static_cast<double>(attempt_);
  const double scaled =
      static_cast<double>(config_.initial_delay_ms) * std::pow(config_.multiplier, exponent);
  const double capped_base = std::min(scaled, static_cast<double>(config_.max_delay_ms));

  double jittered = capped_base;
  if (config_.jitter_ratio > 0.0) {
    std::uniform_real_distribution<double> dist(-config_.jitter_ratio, config_.jitter_ratio);
    jittered = capped_base * (1.0 + dist(rng_));
  }

  const auto min_bound = std::int64_t{1};
  const auto rounded = static_cast<std::int64_t>(std::llround(jittered));
  const std::int64_t delay_ms = std::clamp(rounded, min_bound, config_.max_delay_ms);

  ++attempt_;
  next_retry_at_ms_ = now_ms + delay_ms;
  has_pending_retry_ = true;
  return delay_ms;
}

bool ExponentialBackoff::is_ready(std::int64_t now_ms) const noexcept {
  if (!has_pending_retry_) {
    return true;
  }
  return now_ms >= next_retry_at_ms_;
}

std::int64_t ExponentialBackoff::remaining_ms(std::int64_t now_ms) const noexcept {
  if (!has_pending_retry_ || now_ms >= next_retry_at_ms_) {
    return 0;
  }
  return next_retry_at_ms_ - now_ms;
}

void ExponentialBackoff::reset() noexcept {
  attempt_ = 0;
  next_retry_at_ms_ = 0;
  has_pending_retry_ = false;
}

}  // namespace uav_edge::domain
