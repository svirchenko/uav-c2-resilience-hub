#pragma once

#include <cstddef>
#include <cstdint>
#include <span>

namespace uav_edge::domain {

struct StorePolicyConfig {
  std::size_t max_frames = 2000;
  std::size_t max_bytes = 4ULL * 1024ULL * 1024ULL;  // 4 MiB ceiling
};

struct EvictionPlan {
  // Number of oldest buffered frames that must be evicted before inserting the incoming frame.
  std::size_t frames_to_evict = 0;
  // Total payload bytes freed by those evictions.
  std::size_t bytes_to_evict = 0;
  // True if the incoming frame itself exceeds max_bytes and must be rejected.
  bool incoming_rejected = false;
};

// Pure bounded-storage eviction policy enforcing both max_frames and max_bytes ceilings
// via deterministic oldest-first eviction (drop-oldest prevents companion-computer OOM/disk full).
class StorePolicy {
 public:
  explicit StorePolicy(StorePolicyConfig config = {});

  // Plans oldest-first evictions needed to accept a new frame of incoming_bytes.
  // oldest_frame_sizes must contain sizes of currently stored frames ordered oldest -> newest
  // (at least enough prefix entries to satisfy eviction; passing all stored sizes is always safe).
  [[nodiscard]] EvictionPlan plan_for_insert(
      std::size_t current_frames, std::size_t current_bytes, std::size_t incoming_bytes,
      std::span<const std::size_t> oldest_frame_sizes) const noexcept;

  // Plans oldest-first evictions needed after shrinking limits (e.g. via signed OTA config).
  [[nodiscard]] EvictionPlan plan_for_shrink(
      std::size_t current_frames, std::size_t current_bytes,
      std::span<const std::size_t> oldest_frame_sizes) const noexcept;

  // Updates cumulative counters after storage has executed the eviction.
  void record_eviction(std::size_t evicted_frames, std::size_t evicted_bytes) noexcept;

  // Updates limits atomically (throws std::invalid_argument on invalid limits).
  void update_limits(StorePolicyConfig new_config);

  [[nodiscard]] const StorePolicyConfig& config() const noexcept {
    return config_;
  }
  [[nodiscard]] std::uint64_t evicted_frames_total() const noexcept {
    return evicted_frames_total_;
  }
  [[nodiscard]] std::uint64_t evicted_bytes_total() const noexcept {
    return evicted_bytes_total_;
  }

 private:
  StorePolicyConfig config_;
  std::uint64_t evicted_frames_total_ = 0;
  std::uint64_t evicted_bytes_total_ = 0;
};

}  // namespace uav_edge::domain
