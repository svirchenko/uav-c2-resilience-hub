#include "domain/store_policy.hpp"

#include <stdexcept>

namespace uav_edge::domain {

namespace {

StorePolicyConfig validate_policy(StorePolicyConfig cfg) {
  if (cfg.max_frames == 0) {
    throw std::invalid_argument("StorePolicyConfig.max_frames must be > 0");
  }
  if (cfg.max_bytes == 0) {
    throw std::invalid_argument("StorePolicyConfig.max_bytes must be > 0");
  }
  return cfg;
}

}  // namespace

StorePolicy::StorePolicy(StorePolicyConfig config) : config_(validate_policy(config)) {}

EvictionPlan StorePolicy::plan_for_insert(
    std::size_t current_frames, std::size_t current_bytes, std::size_t incoming_bytes,
    std::span<const std::size_t> oldest_frame_sizes) const noexcept {
  EvictionPlan plan{};
  if (incoming_bytes > config_.max_bytes) {
    plan.incoming_rejected = true;
    return plan;
  }

  std::size_t projected_frames = current_frames + 1;
  std::size_t projected_bytes = current_bytes + incoming_bytes;

  for (const std::size_t oldest_size : oldest_frame_sizes) {
    if (projected_frames <= config_.max_frames && projected_bytes <= config_.max_bytes) {
      break;
    }
    ++plan.frames_to_evict;
    plan.bytes_to_evict += oldest_size;
    if (projected_frames > 0) {
      --projected_frames;
    }
    projected_bytes = (projected_bytes >= oldest_size) ? (projected_bytes - oldest_size) : 0;
  }

  // If caller provided fewer oldest_frame_sizes than needed to fit incoming_bytes, reject safely.
  if (projected_frames > config_.max_frames || projected_bytes > config_.max_bytes) {
    plan.incoming_rejected = true;
  }
  return plan;
}

EvictionPlan StorePolicy::plan_for_shrink(
    std::size_t current_frames, std::size_t current_bytes,
    std::span<const std::size_t> oldest_frame_sizes) const noexcept {
  EvictionPlan plan{};
  std::size_t projected_frames = current_frames;
  std::size_t projected_bytes = current_bytes;

  for (const std::size_t oldest_size : oldest_frame_sizes) {
    if (projected_frames <= config_.max_frames && projected_bytes <= config_.max_bytes) {
      break;
    }
    ++plan.frames_to_evict;
    plan.bytes_to_evict += oldest_size;
    if (projected_frames > 0) {
      --projected_frames;
    }
    projected_bytes = (projected_bytes >= oldest_size) ? (projected_bytes - oldest_size) : 0;
  }
  return plan;
}

void StorePolicy::record_eviction(std::size_t evicted_frames, std::size_t evicted_bytes) noexcept {
  evicted_frames_total_ += static_cast<std::uint64_t>(evicted_frames);
  evicted_bytes_total_ += static_cast<std::uint64_t>(evicted_bytes);
}

void StorePolicy::update_limits(StorePolicyConfig new_config) {
  config_ = validate_policy(new_config);
}

}  // namespace uav_edge::domain
