#pragma once

#include <array>
#include <cstdint>
#include <functional>
#include <optional>
#include <span>
#include <string>
#include <unordered_map>
#include <vector>

#include "domain/hmac_sha256.hpp"

namespace uav_edge::domain {

// Runtime-tunable companion-agent config matching uav_edge.v1.SignedConfigPayload.
struct EdgeRuntimeConfig {
  std::uint32_t version = 1;
  std::uint32_t telemetry_hz = 10;
  std::uint64_t max_buffer_frames = 2000;
  std::uint64_t max_buffer_bytes = 4ULL * 1024ULL * 1024ULL;
  std::uint32_t heartbeat_timeout_ms = 2500;

  [[nodiscard]] bool operator==(const EdgeRuntimeConfig&) const noexcept = default;
};

struct SignedConfigEnvelope {
  EdgeRuntimeConfig config{};
  Sha256Digest signature{};
  std::string key_id;
};

struct ConfigApplyOutcome {
  bool applied = false;
  bool rolled_back = false;
  std::uint32_t active_version = 0;
  std::string detail;
  std::int64_t evaluated_at_ms = 0;
};

// Deterministic OTA config verifier supporting HMAC-SHA256 verification,
// schema & monotonic anti-rollback validation, and atomic rollback on apply failure.
class SignedConfigVerifier {
 public:
  using KeyMap = std::unordered_map<std::string, std::vector<std::uint8_t>>;
  using ApplyCallback = std::function<bool(const EdgeRuntimeConfig&)>;
  using RollbackCallback = std::function<void(const EdgeRuntimeConfig&)>;

  SignedConfigVerifier(EdgeRuntimeConfig initial_config, KeyMap trusted_keys);

  // Deterministic big-endian canonical encoding shared between C++20 edge-agent and Python c2-core.
  // Layout (28 bytes): version(u32) | telemetry_hz(u32) | max_buffer_frames(u64)
  //                    | max_buffer_bytes(u64) | heartbeat_timeout_ms(u32)
  [[nodiscard]] static std::array<std::uint8_t, 28> canonical_bytes(
      const EdgeRuntimeConfig& config) noexcept;

  // Computes HMAC-SHA256 signature over canonical_bytes(config).
  [[nodiscard]] static Sha256Digest sign(const EdgeRuntimeConfig& config,
                                         std::span<const std::uint8_t> secret_key) noexcept;

  // Validates field ranges independently of signature/version. Returns error message if invalid.
  [[nodiscard]] static std::optional<std::string> validate_fields(const EdgeRuntimeConfig& config);

  // Verifies key_id, HMAC-SHA256 signature, monotonic version, and field bounds, then invokes
  // apply_fn. If apply_fn returns false or throws, atomically rolls back to the previous config.
  [[nodiscard]] ConfigApplyOutcome verify_and_apply(const SignedConfigEnvelope& envelope,
                                                    std::int64_t now_ms,
                                                    const ApplyCallback& apply_fn,
                                                    const RollbackCallback& rollback_fn = {});

  [[nodiscard]] const EdgeRuntimeConfig& active_config() const noexcept {
    return active_;
  }
  [[nodiscard]] std::optional<EdgeRuntimeConfig> previous_config() const noexcept {
    return previous_;
  }
  [[nodiscard]] std::int64_t last_applied_at_ms() const noexcept {
    return last_applied_at_ms_;
  }

 private:
  EdgeRuntimeConfig active_;
  std::optional<EdgeRuntimeConfig> previous_;
  KeyMap trusted_keys_;
  std::int64_t last_applied_at_ms_ = 0;
};

}  // namespace uav_edge::domain
