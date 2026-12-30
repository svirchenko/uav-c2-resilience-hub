#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <span>
#include <string>

namespace uav_edge::domain {

inline constexpr std::size_t kSha256DigestSize = 32;
inline constexpr std::size_t kSha256BlockSize = 64;

using Sha256Digest = std::array<std::uint8_t, kSha256DigestSize>;

// Pure FIPS 180-4 SHA-256 digest with zero external dependencies.
[[nodiscard]] Sha256Digest sha256(std::span<const std::uint8_t> data) noexcept;

// Pure RFC 2104 HMAC-SHA256 authentication tag.
[[nodiscard]] Sha256Digest hmac_sha256(std::span<const std::uint8_t> key,
                                       std::span<const std::uint8_t> message) noexcept;

// Constant-time byte-array equality check (resistant to timing side channels).
[[nodiscard]] bool constant_time_equal(const Sha256Digest& lhs, const Sha256Digest& rhs) noexcept;

// Lowercase hexadecimal encoding for diagnostics and test vectors.
[[nodiscard]] std::string to_hex(std::span<const std::uint8_t> bytes);

}  // namespace uav_edge::domain
