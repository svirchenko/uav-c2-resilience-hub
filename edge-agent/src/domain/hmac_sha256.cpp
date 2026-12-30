#include "domain/hmac_sha256.hpp"

#include <algorithm>
#include <bit>
#include <vector>

namespace uav_edge::domain {

namespace {

constexpr std::array<std::uint32_t, 8> kInitHash = {
    0x6a09e667U, 0xbb67ae85U, 0x3c6ef372U, 0xa54ff53aU,
    0x510e527fU, 0x9b05688cU, 0x1f83d9abU, 0x5be0cd19U,
};

constexpr std::array<std::uint32_t, 64> kRoundConstants = {
    0x428a2f98U, 0x71374491U, 0xb5c0fbcfU, 0xe9b5dba5U, 0x3956c25bU, 0x59f111f1U, 0x923f82a4U,
    0xab1c5ed5U, 0xd807aa98U, 0x12835b01U, 0x243185beU, 0x550c7dc3U, 0x72be5d74U, 0x80deb1feU,
    0x9bdc06a7U, 0xc19bf174U, 0xe49b69c1U, 0xefbe4786U, 0x0fc19dc6U, 0x240ca1ccU, 0x2de92c6fU,
    0x4a7484aaU, 0x5cb0a9dcU, 0x76f988daU, 0x983e5152U, 0xa831c66dU, 0xb00327c8U, 0xbf597fc7U,
    0xc6e00bf3U, 0xd5a79147U, 0x06ca6351U, 0x14292967U, 0x27b70a85U, 0x2e1b2138U, 0x4d2c6dfcU,
    0x53380d13U, 0x650a7354U, 0x766a0abbU, 0x81c2c92eU, 0x92722c85U, 0xa2bfe8a1U, 0xa81a664bU,
    0xc24b8b70U, 0xc76c51a3U, 0xd192e819U, 0xd6990624U, 0xf40e3585U, 0x106aa070U, 0x19a4c116U,
    0x1e376c08U, 0x2748774cU, 0x34b0bcb5U, 0x391c0cb3U, 0x4ed8aa4aU, 0x5b9cca4fU, 0x682e6ff3U,
    0x748f82eeU, 0x78a5636fU, 0x84c87814U, 0x8cc70208U, 0x90befffaU, 0xa4506cebU, 0xbef9a3f7U,
    0xc67178f2U,
};

constexpr std::uint32_t read_be32(const std::uint8_t* ptr) noexcept {
  return (static_cast<std::uint32_t>(ptr[0]) << 24U) | (static_cast<std::uint32_t>(ptr[1]) << 16U) |
         (static_cast<std::uint32_t>(ptr[2]) << 8U) | static_cast<std::uint32_t>(ptr[3]);
}

void compress_block(std::array<std::uint32_t, 8>& state, const std::uint8_t* block) noexcept {
  std::array<std::uint32_t, 64> w{};
  for (std::size_t i = 0; i < 16; ++i) {
    w[i] = read_be32(block + (i * 4U));
  }
  for (std::size_t i = 16; i < 64; ++i) {
    const std::uint32_t s0 = std::rotr(w[i - 15], 7) ^ std::rotr(w[i - 15], 18) ^ (w[i - 15] >> 3U);
    const std::uint32_t s1 = std::rotr(w[i - 2], 17) ^ std::rotr(w[i - 2], 19) ^ (w[i - 2] >> 10U);
    w[i] = w[i - 16] + s0 + w[i - 7] + s1;
  }

  std::uint32_t a = state[0];
  std::uint32_t b = state[1];
  std::uint32_t c = state[2];
  std::uint32_t d = state[3];
  std::uint32_t e = state[4];
  std::uint32_t f = state[5];
  std::uint32_t g = state[6];
  std::uint32_t h = state[7];

  for (std::size_t i = 0; i < 64; ++i) {
    const std::uint32_t s1 = std::rotr(e, 6) ^ std::rotr(e, 11) ^ std::rotr(e, 25);
    const std::uint32_t ch = (e & f) ^ ((~e) & g);
    const std::uint32_t temp1 = h + s1 + ch + kRoundConstants[i] + w[i];
    const std::uint32_t s0 = std::rotr(a, 2) ^ std::rotr(a, 13) ^ std::rotr(a, 22);
    const std::uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
    const std::uint32_t temp2 = s0 + maj;

    h = g;
    g = f;
    f = e;
    e = d + temp1;
    d = c;
    c = b;
    b = a;
    a = temp1 + temp2;
  }

  state[0] += a;
  state[1] += b;
  state[2] += c;
  state[3] += d;
  state[4] += e;
  state[5] += f;
  state[6] += g;
  state[7] += h;
}

class Sha256Hasher {
 public:
  void update(std::span<const std::uint8_t> data) noexcept {
    total_bytes_ += static_cast<std::uint64_t>(data.size());
    std::size_t offset = 0;

    if (buffer_len_ > 0) {
      const std::size_t to_copy = std::min(kSha256BlockSize - buffer_len_, data.size());
      std::copy_n(data.begin(), to_copy,
                  buffer_.begin() + static_cast<std::ptrdiff_t>(buffer_len_));
      buffer_len_ += to_copy;
      offset += to_copy;
      if (buffer_len_ == kSha256BlockSize) {
        compress_block(state_, buffer_.data());
        buffer_len_ = 0;
      }
    }

    while (offset + kSha256BlockSize <= data.size()) {
      compress_block(state_, data.data() + offset);
      offset += kSha256BlockSize;
    }

    if (offset < data.size()) {
      const std::size_t rem = data.size() - offset;
      std::copy_n(data.begin() + static_cast<std::ptrdiff_t>(offset), rem, buffer_.begin());
      buffer_len_ = rem;
    }
  }

  [[nodiscard]] Sha256Digest finalize() noexcept {
    const std::uint64_t total_bits = total_bytes_ * 8ULL;

    buffer_[buffer_len_++] = 0x80U;
    if (buffer_len_ > 56U) {
      std::fill(buffer_.begin() + static_cast<std::ptrdiff_t>(buffer_len_), buffer_.end(),
                std::uint8_t{0});
      compress_block(state_, buffer_.data());
      buffer_len_ = 0;
    }
    std::fill(buffer_.begin() + static_cast<std::ptrdiff_t>(buffer_len_), buffer_.begin() + 56,
              std::uint8_t{0});

    for (std::size_t i = 0; i < 8; ++i) {
      const unsigned shift = static_cast<unsigned>((7U - i) * 8U);
      buffer_[56U + i] = static_cast<std::uint8_t>((total_bits >> shift) & 0xFFULL);
    }
    compress_block(state_, buffer_.data());

    Sha256Digest digest{};
    for (std::size_t i = 0; i < 8; ++i) {
      digest[(i * 4U) + 0U] = static_cast<std::uint8_t>((state_[i] >> 24U) & 0xFFU);
      digest[(i * 4U) + 1U] = static_cast<std::uint8_t>((state_[i] >> 16U) & 0xFFU);
      digest[(i * 4U) + 2U] = static_cast<std::uint8_t>((state_[i] >> 8U) & 0xFFU);
      digest[(i * 4U) + 3U] = static_cast<std::uint8_t>(state_[i] & 0xFFU);
    }
    return digest;
  }

 private:
  std::array<std::uint32_t, 8> state_ = kInitHash;
  std::array<std::uint8_t, kSha256BlockSize> buffer_{};
  std::size_t buffer_len_ = 0;
  std::uint64_t total_bytes_ = 0;
};

}  // namespace

Sha256Digest sha256(std::span<const std::uint8_t> data) noexcept {
  Sha256Hasher hasher;
  hasher.update(data);
  return hasher.finalize();
}

Sha256Digest hmac_sha256(std::span<const std::uint8_t> key,
                         std::span<const std::uint8_t> message) noexcept {
  std::array<std::uint8_t, kSha256BlockSize> key_block{};
  if (key.size() > kSha256BlockSize) {
    const Sha256Digest hashed_key = sha256(key);
    std::copy(hashed_key.begin(), hashed_key.end(), key_block.begin());
  } else {
    std::copy(key.begin(), key.end(), key_block.begin());
  }

  std::array<std::uint8_t, kSha256BlockSize> inner_pad{};
  std::array<std::uint8_t, kSha256BlockSize> outer_pad{};
  for (std::size_t i = 0; i < kSha256BlockSize; ++i) {
    inner_pad[i] = static_cast<std::uint8_t>(key_block[i] ^ 0x36U);
    outer_pad[i] = static_cast<std::uint8_t>(key_block[i] ^ 0x5cU);
  }

  Sha256Hasher inner_hasher;
  inner_hasher.update(inner_pad);
  inner_hasher.update(message);
  const Sha256Digest inner_digest = inner_hasher.finalize();

  Sha256Hasher outer_hasher;
  outer_hasher.update(outer_pad);
  outer_hasher.update(inner_digest);
  return outer_hasher.finalize();
}

bool constant_time_equal(const Sha256Digest& lhs, const Sha256Digest& rhs) noexcept {
  std::uint8_t diff = 0;
  for (std::size_t i = 0; i < kSha256DigestSize; ++i) {
    diff = static_cast<std::uint8_t>(diff | static_cast<std::uint8_t>(lhs[i] ^ rhs[i]));
  }
  return diff == 0;
}

std::string to_hex(std::span<const std::uint8_t> bytes) {
  static constexpr std::array<char, 16> kHex = {'0', '1', '2', '3', '4', '5', '6', '7',
                                                '8', '9', 'a', 'b', 'c', 'd', 'e', 'f'};
  std::string out;
  out.reserve(bytes.size() * 2U);
  for (const std::uint8_t b : bytes) {
    out.push_back(kHex[(b >> 4U) & 0x0FU]);
    out.push_back(kHex[b & 0x0FU]);
  }
  return out;
}

}  // namespace uav_edge::domain
