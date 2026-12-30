#include "domain/store_policy.hpp"

#include <gtest/gtest.h>

#include <array>
#include <stdexcept>
#include <vector>

namespace uav_edge::domain {
namespace {

TEST(StorePolicyTest, NoEvictionWhenWithinFrameAndByteCeilings) {
  StorePolicy policy(StorePolicyConfig{.max_frames = 5, .max_bytes = 1000});
  const std::array<std::size_t, 2> oldest = {200, 200};

  const EvictionPlan plan = policy.plan_for_insert(
      /*current_frames=*/2, /*current_bytes=*/400, /*incoming_bytes=*/250, oldest);
  EXPECT_FALSE(plan.incoming_rejected);
  EXPECT_EQ(plan.frames_to_evict, 0U);
  EXPECT_EQ(plan.bytes_to_evict, 0U);
}

TEST(StorePolicyTest, EvictsOldestWhenFrameCeilingReached) {
  StorePolicy policy(StorePolicyConfig{.max_frames = 3, .max_bytes = 10000});
  const std::array<std::size_t, 3> oldest = {120, 150, 180};

  const EvictionPlan plan = policy.plan_for_insert(
      /*current_frames=*/3, /*current_bytes=*/450, /*incoming_bytes=*/100, oldest);
  EXPECT_FALSE(plan.incoming_rejected);
  EXPECT_EQ(plan.frames_to_evict, 1U);
  EXPECT_EQ(plan.bytes_to_evict, 120U);

  policy.record_eviction(plan.frames_to_evict, plan.bytes_to_evict);
  EXPECT_EQ(policy.evicted_frames_total(), 1U);
  EXPECT_EQ(policy.evicted_bytes_total(), 120U);
}

TEST(StorePolicyTest, EvictsMultipleOldestFramesToSatisfyByteCeiling) {
  StorePolicy policy(StorePolicyConfig{.max_frames = 10, .max_bytes = 500});
  const std::array<std::size_t, 4> oldest = {100, 120, 130, 100};

  // Current = 450 bytes; incoming = 250 bytes -> projected = 700 > 500.
  // Evicting 100 -> 600 (>500); evicting 120 -> 480 (<=500).
  const EvictionPlan plan = policy.plan_for_insert(
      /*current_frames=*/4, /*current_bytes=*/450, /*incoming_bytes=*/250, oldest);
  EXPECT_FALSE(plan.incoming_rejected);
  EXPECT_EQ(plan.frames_to_evict, 2U);
  EXPECT_EQ(plan.bytes_to_evict, 220U);
}

TEST(StorePolicyTest, RejectsOversizedIncomingFrame) {
  StorePolicy policy(StorePolicyConfig{.max_frames = 10, .max_bytes = 256});
  const std::array<std::size_t, 1> oldest = {64};

  const EvictionPlan plan = policy.plan_for_insert(
      /*current_frames=*/1, /*current_bytes=*/64, /*incoming_bytes=*/300, oldest);
  EXPECT_TRUE(plan.incoming_rejected);
  EXPECT_EQ(plan.frames_to_evict, 0U);
}

TEST(StorePolicyTest, ShrinkPlanAfterOtaConfigUpdate) {
  StorePolicy policy(StorePolicyConfig{.max_frames = 5, .max_bytes = 1000});
  policy.update_limits(StorePolicyConfig{.max_frames = 2, .max_bytes = 300});

  const std::vector<std::size_t> oldest = {120, 120, 120, 120};
  const EvictionPlan plan = policy.plan_for_shrink(
      /*current_frames=*/4, /*current_bytes=*/480, oldest);
  EXPECT_FALSE(plan.incoming_rejected);
  EXPECT_EQ(plan.frames_to_evict, 2U);
  EXPECT_EQ(plan.bytes_to_evict, 240U);
}

TEST(StorePolicyTest, RejectsZeroLimits) {
  EXPECT_THROW(StorePolicy(StorePolicyConfig{.max_frames = 0, .max_bytes = 100}),
               std::invalid_argument);
  EXPECT_THROW(StorePolicy(StorePolicyConfig{.max_frames = 10, .max_bytes = 0}),
               std::invalid_argument);
}

}  // namespace
}  // namespace uav_edge::domain
