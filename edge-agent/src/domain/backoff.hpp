#pragma once

#include <cstdint>
#include <random>

namespace uav_edge::domain {

struct BackoffConfig {
  std::int64_t initial_delay_ms = 500;
  std::int64_t max_delay_ms = 15000;
  double multiplier = 2.0;
  // Bounded symmetric jitter fraction in [0.0, 1.0].
  // Example: 0.25 applies jitter in [0.75 * base, 1.25 * base], clamped to [1, max_delay_ms].
  double jitter_ratio = 0.25;
};

// Pure, deterministic, clock-injected exponential backoff with bounded jitter.
// Zero wall-clock reads: callers always pass explicit monotonic timestamps in milliseconds.
class ExponentialBackoff {
 public:
  explicit ExponentialBackoff(BackoffConfig config = {}, std::uint64_t seed = 0x5EED1234ULL);

  // Computes next retry delay, records next_retry_at_ms = now_ms + delay, and increments attempt.
  [[nodiscard]] std::int64_t schedule_retry(std::int64_t now_ms);

  // Returns true if no retry is pending or now_ms has reached the scheduled retry timestamp.
  [[nodiscard]] bool is_ready(std::int64_t now_ms) const noexcept;

  // Remaining milliseconds until the next retry (0 if ready).
  [[nodiscard]] std::int64_t remaining_ms(std::int64_t now_ms) const noexcept;

  // Resets attempt counter and pending retry timestamp upon successful reconnection.
  void reset() noexcept;

  [[nodiscard]] std::uint32_t attempt_count() const noexcept {
    return attempt_;
  }
  [[nodiscard]] std::int64_t next_retry_at_ms() const noexcept {
    return next_retry_at_ms_;
  }
  [[nodiscard]] const BackoffConfig& config() const noexcept {
    return config_;
  }

 private:
  BackoffConfig config_;
  std::mt19937_64 rng_;
  std::uint32_t attempt_ = 0;
  std::int64_t next_retry_at_ms_ = 0;
  bool has_pending_retry_ = false;
};

}  // namespace uav_edge::domain
