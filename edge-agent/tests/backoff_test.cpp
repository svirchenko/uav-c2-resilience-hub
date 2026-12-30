#include "domain/backoff.hpp"

#include <gtest/gtest.h>

#include <stdexcept>
#include <vector>

namespace uav_edge::domain {
namespace {

TEST(ExponentialBackoffTest, ZeroJitterMatchesExactGeometricProgressionAndCap) {
  ExponentialBackoff backoff(
      BackoffConfig{
          .initial_delay_ms = 500,
          .max_delay_ms = 4000,
          .multiplier = 2.0,
          .jitter_ratio = 0.0,
      },
      /*seed=*/42);

  EXPECT_TRUE(backoff.is_ready(0));
  EXPECT_EQ(backoff.remaining_ms(0), 0);

  EXPECT_EQ(backoff.schedule_retry(1000), 500);
  EXPECT_EQ(backoff.attempt_count(), 1U);
  EXPECT_EQ(backoff.next_retry_at_ms(), 1500);
  EXPECT_FALSE(backoff.is_ready(1499));
  EXPECT_EQ(backoff.remaining_ms(1499), 1);
  EXPECT_TRUE(backoff.is_ready(1500));
  EXPECT_EQ(backoff.remaining_ms(1500), 0);

  EXPECT_EQ(backoff.schedule_retry(1500), 1000);
  EXPECT_EQ(backoff.schedule_retry(2500), 2000);
  EXPECT_EQ(backoff.schedule_retry(4500), 4000);
  EXPECT_EQ(backoff.schedule_retry(8500), 4000);  // Capped at max_delay_ms
  EXPECT_EQ(backoff.attempt_count(), 5U);
}

TEST(ExponentialBackoffTest, BoundedJitterStaysWithinConfiguredWindowAndIsDeterministic) {
  const BackoffConfig cfg{
      .initial_delay_ms = 1000,
      .max_delay_ms = 8000,
      .multiplier = 2.0,
      .jitter_ratio = 0.25,
  };

  ExponentialBackoff a(cfg, /*seed=*/1337);
  ExponentialBackoff b(cfg, /*seed=*/1337);

  std::vector<std::int64_t> seq_a;
  std::vector<std::int64_t> seq_b;
  std::int64_t now = 10000;
  for (int i = 0; i < 6; ++i) {
    const std::int64_t da = a.schedule_retry(now);
    const std::int64_t db = b.schedule_retry(now);
    seq_a.push_back(da);
    seq_b.push_back(db);
    EXPECT_GE(da, 1);
    EXPECT_LE(da, cfg.max_delay_ms);
    now += da;
  }

  EXPECT_EQ(seq_a, seq_b);
  // First attempt base is 1000ms with +/-25% jitter -> [750, 1250].
  EXPECT_GE(seq_a[0], 750);
  EXPECT_LE(seq_a[0], 1250);
  // Second attempt base is 2000ms with +/-25% jitter -> [1500, 2500].
  EXPECT_GE(seq_a[1], 1500);
  EXPECT_LE(seq_a[1], 2500);
}

TEST(ExponentialBackoffTest, ResetRestoresInitialDelayAndReadiness) {
  ExponentialBackoff backoff(BackoffConfig{
      .initial_delay_ms = 500,
      .max_delay_ms = 10000,
      .multiplier = 2.0,
      .jitter_ratio = 0.0,
  });

  EXPECT_EQ(backoff.schedule_retry(100), 500);
  EXPECT_EQ(backoff.schedule_retry(600), 1000);
  EXPECT_FALSE(backoff.is_ready(700));

  backoff.reset();
  EXPECT_EQ(backoff.attempt_count(), 0U);
  EXPECT_TRUE(backoff.is_ready(700));
  EXPECT_EQ(backoff.remaining_ms(700), 0);
  EXPECT_EQ(backoff.schedule_retry(700), 500);
}

TEST(ExponentialBackoffTest, RejectsInvalidConfig) {
  EXPECT_THROW(ExponentialBackoff(BackoffConfig{.initial_delay_ms = 0}), std::invalid_argument);
  EXPECT_THROW(ExponentialBackoff(BackoffConfig{.initial_delay_ms = 1000, .max_delay_ms = 500}),
               std::invalid_argument);
  EXPECT_THROW(ExponentialBackoff(BackoffConfig{.multiplier = 0.5}), std::invalid_argument);
  EXPECT_THROW(ExponentialBackoff(BackoffConfig{.jitter_ratio = 1.5}), std::invalid_argument);
}

}  // namespace
}  // namespace uav_edge::domain
