#include "domain/config_verifier.hpp"

#include <exception>
#include <stdexcept>
#include <utility>

namespace uav_edge::domain {

namespace {

constexpr std::uint32_t kMinTelemetryHz = 1;
constexpr std::uint32_t kMaxTelemetryHz = 50;
constexpr std::uint64_t kMinBufferFrames = 10;
constexpr std::uint64_t kMaxBufferFrames = 100000;
constexpr std::uint64_t kMinBufferBytes = 1024ULL;
constexpr std::uint64_t kMaxBufferBytes = 256ULL * 1024ULL * 1024ULL;
constexpr std::uint32_t kMinHeartbeatTimeoutMs = 500;
constexpr std::uint32_t kMaxHeartbeatTimeoutMs = 30000;

void write_be32(std::array<std::uint8_t, 28>& dst, std::size_t offset, std::uint32_t val) noexcept {
  dst[offset + 0U] = static_cast<std::uint8_t>((val >> 24U) & 0xFFU);
  dst[offset + 1U] = static_cast<std::uint8_t>((val >> 16U) & 0xFFU);
  dst[offset + 2U] = static_cast<std::uint8_t>((val >> 8U) & 0xFFU);
  dst[offset + 3U] = static_cast<std::uint8_t>(val & 0xFFU);
}

void write_be64(std::array<std::uint8_t, 28>& dst, std::size_t offset, std::uint64_t val) noexcept {
  for (std::size_t i = 0; i < 8; ++i) {
    const unsigned shift = static_cast<unsigned>((7U - i) * 8U);
    dst[offset + i] = static_cast<std::uint8_t>((val >> shift) & 0xFFULL);
  }
}

}  // namespace

SignedConfigVerifier::SignedConfigVerifier(EdgeRuntimeConfig initial_config, KeyMap trusted_keys)
    : active_(initial_config), trusted_keys_(std::move(trusted_keys)) {
  if (const auto err = validate_fields(active_); err.has_value()) {
    throw std::invalid_argument("Invalid initial EdgeRuntimeConfig: " + *err);
  }
}

std::array<std::uint8_t, 28> SignedConfigVerifier::canonical_bytes(
    const EdgeRuntimeConfig& config) noexcept {
  std::array<std::uint8_t, 28> buf{};
  write_be32(buf, 0U, config.version);
  write_be32(buf, 4U, config.telemetry_hz);
  write_be64(buf, 8U, config.max_buffer_frames);
  write_be64(buf, 16U, config.max_buffer_bytes);
  write_be32(buf, 24U, config.heartbeat_timeout_ms);
  return buf;
}

Sha256Digest SignedConfigVerifier::sign(const EdgeRuntimeConfig& config,
                                        std::span<const std::uint8_t> secret_key) noexcept {
  const auto payload = canonical_bytes(config);
  return hmac_sha256(secret_key, payload);
}

std::optional<std::string> SignedConfigVerifier::validate_fields(const EdgeRuntimeConfig& config) {
  if (config.version == 0) {
    return "version must be >= 1";
  }
  if (config.telemetry_hz < kMinTelemetryHz || config.telemetry_hz > kMaxTelemetryHz) {
    return "telemetry_hz must be in [1, 50]";
  }
  if (config.max_buffer_frames < kMinBufferFrames || config.max_buffer_frames > kMaxBufferFrames) {
    return "max_buffer_frames must be in [10, 100000]";
  }
  if (config.max_buffer_bytes < kMinBufferBytes || config.max_buffer_bytes > kMaxBufferBytes) {
    return "max_buffer_bytes must be in [1024, 268435456]";
  }
  if (config.heartbeat_timeout_ms < kMinHeartbeatTimeoutMs ||
      config.heartbeat_timeout_ms > kMaxHeartbeatTimeoutMs) {
    return "heartbeat_timeout_ms must be in [500, 30000]";
  }
  return std::nullopt;
}

ConfigApplyOutcome SignedConfigVerifier::verify_and_apply(const SignedConfigEnvelope& envelope,
                                                          std::int64_t now_ms,
                                                          const ApplyCallback& apply_fn,
                                                          const RollbackCallback& rollback_fn) {
  const auto key_it = trusted_keys_.find(envelope.key_id);
  if (key_it == trusted_keys_.end() || key_it->second.empty()) {
    return ConfigApplyOutcome{
        .applied = false,
        .rolled_back = false,
        .active_version = active_.version,
        .detail = "Unknown or empty signing key_id: " + envelope.key_id,
        .evaluated_at_ms = now_ms,
    };
  }

  const Sha256Digest expected = sign(envelope.config, key_it->second);
  if (!constant_time_equal(expected, envelope.signature)) {
    return ConfigApplyOutcome{
        .applied = false,
        .rolled_back = false,
        .active_version = active_.version,
        .detail = "HMAC-SHA256 signature verification failed",
        .evaluated_at_ms = now_ms,
    };
  }

  if (envelope.config.version <= active_.version) {
    return ConfigApplyOutcome{
        .applied = false,
        .rolled_back = false,
        .active_version = active_.version,
        .detail = "Rejected non-monotonic config version (anti-rollback protection)",
        .evaluated_at_ms = now_ms,
    };
  }

  if (const auto err = validate_fields(envelope.config); err.has_value()) {
    return ConfigApplyOutcome{
        .applied = false,
        .rolled_back = false,
        .active_version = active_.version,
        .detail = "Config field validation failed: " + *err,
        .evaluated_at_ms = now_ms,
    };
  }

  const EdgeRuntimeConfig snapshot = active_;
  bool apply_ok = false;
  std::string failure_reason = "Apply callback returned false";
  try {
    apply_ok = apply_fn ? apply_fn(envelope.config) : true;
  } catch (const std::exception& exc) {
    apply_ok = false;
    failure_reason = std::string("Apply callback threw exception: ") + exc.what();
  } catch (...) {
    apply_ok = false;
    failure_reason = "Apply callback threw unknown exception";
  }

  if (!apply_ok) {
    active_ = snapshot;
    if (rollback_fn) {
      rollback_fn(active_);
    }
    return ConfigApplyOutcome{
        .applied = false,
        .rolled_back = true,
        .active_version = active_.version,
        .detail = failure_reason + "; atomically rolled back to version " +
                  std::to_string(active_.version),
        .evaluated_at_ms = now_ms,
    };
  }

  previous_ = snapshot;
  active_ = envelope.config;
  last_applied_at_ms_ = now_ms;
  return ConfigApplyOutcome{
      .applied = true,
      .rolled_back = false,
      .active_version = active_.version,
      .detail = "Applied signed config version " + std::to_string(active_.version),
      .evaluated_at_ms = now_ms,
  };
}

}  // namespace uav_edge::domain
