#include "domain/config_verifier.hpp"

#include <gtest/gtest.h>

#include <cstdint>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include "domain/hmac_sha256.hpp"

namespace uav_edge::domain {
namespace {

std::vector<std::uint8_t> to_bytes(std::string_view text) {
  return {text.begin(), text.end()};
}

TEST(HmacSha256Test, MatchesNistSha256TestVectors) {
  const auto empty = to_bytes("");
  EXPECT_EQ(to_hex(sha256(empty)),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");

  const auto abc = to_bytes("abc");
  EXPECT_EQ(to_hex(sha256(abc)),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
}

TEST(HmacSha256Test, MatchesRfc4231TestVectors) {
  // RFC 4231 Test Case 1
  const std::vector<std::uint8_t> key1(20, 0x0bU);
  const auto data1 = to_bytes("Hi There");
  EXPECT_EQ(to_hex(hmac_sha256(key1, data1)),
            "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7");

  // RFC 4231 Test Case 2
  const auto key2 = to_bytes("Jefe");
  const auto data2 = to_bytes("what do ya want for nothing?");
  EXPECT_EQ(to_hex(hmac_sha256(key2, data2)),
            "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843");

  // RFC 4231 Test Case 6 (key longer than 64-byte block size)
  const std::vector<std::uint8_t> key6(131, 0xaaU);
  const auto data6 = to_bytes("Test Using Larger Than Block-Size Key - Hash Key First");
  EXPECT_EQ(to_hex(hmac_sha256(key6, data6)),
            "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54");
}

TEST(SignedConfigVerifierTest, AppliesValidSignedConfigAndRecordsPrevious) {
  const auto secret = to_bytes("uav-edge-dev-hmac-secret-key-v1");
  const EdgeRuntimeConfig v1{
      .version = 1,
      .telemetry_hz = 10,
      .max_buffer_frames = 2000,
      .max_buffer_bytes = 4ULL * 1024ULL * 1024ULL,
      .heartbeat_timeout_ms = 2500,
  };
  SignedConfigVerifier verifier(v1, {{"key-1", secret}});

  const EdgeRuntimeConfig v2{
      .version = 2,
      .telemetry_hz = 20,
      .max_buffer_frames = 4000,
      .max_buffer_bytes = 8ULL * 1024ULL * 1024ULL,
      .heartbeat_timeout_ms = 2000,
  };
  const SignedConfigEnvelope env{
      .config = v2,
      .signature = SignedConfigVerifier::sign(v2, secret),
      .key_id = "key-1",
  };

  EdgeRuntimeConfig applied_seen{};
  const auto outcome = verifier.verify_and_apply(env,
                                                 /*now_ms=*/1700000000000LL,
                                                 [&applied_seen](const EdgeRuntimeConfig& cfg) {
                                                   applied_seen = cfg;
                                                   return true;
                                                 });

  EXPECT_TRUE(outcome.applied);
  EXPECT_FALSE(outcome.rolled_back);
  EXPECT_EQ(outcome.active_version, 2U);
  EXPECT_EQ(outcome.evaluated_at_ms, 1700000000000LL);
  EXPECT_EQ(verifier.active_config(), v2);
  EXPECT_EQ(applied_seen, v2);
  ASSERT_TRUE(verifier.previous_config().has_value());
  EXPECT_EQ(*verifier.previous_config(), v1);
  EXPECT_EQ(verifier.last_applied_at_ms(), 1700000000000LL);
}

TEST(SignedConfigVerifierTest, RejectsTamperedSignatureUnknownKeyAndReplayVersion) {
  const auto secret = to_bytes("uav-edge-dev-hmac-secret-key-v1");
  const EdgeRuntimeConfig v2{.version = 2};
  SignedConfigVerifier verifier(v2, {{"key-1", secret}});

  // Tampered payload after signing
  EdgeRuntimeConfig v3{.version = 3, .telemetry_hz = 15};
  auto sig = SignedConfigVerifier::sign(v3, secret);
  v3.telemetry_hz = 25;  // Tamper!

  auto outcome = verifier.verify_and_apply(
      SignedConfigEnvelope{.config = v3, .signature = sig, .key_id = "key-1"}, 1000,
      [](const EdgeRuntimeConfig&) { return true; });
  EXPECT_FALSE(outcome.applied);
  EXPECT_FALSE(outcome.rolled_back);
  EXPECT_EQ(verifier.active_config().version, 2U);

  // Unknown key_id
  outcome = verifier.verify_and_apply(
      SignedConfigEnvelope{.config = v3, .signature = sig, .key_id = "unknown-key"}, 2000,
      [](const EdgeRuntimeConfig&) { return true; });
  EXPECT_FALSE(outcome.applied);

  // Anti-rollback: version <= active (version == 2)
  const EdgeRuntimeConfig replay_v2{.version = 2, .telemetry_hz = 5};
  outcome = verifier.verify_and_apply(
      SignedConfigEnvelope{
          .config = replay_v2,
          .signature = SignedConfigVerifier::sign(replay_v2, secret),
          .key_id = "key-1",
      },
      3000, [](const EdgeRuntimeConfig&) { return true; });
  EXPECT_FALSE(outcome.applied);
  EXPECT_EQ(verifier.active_config().telemetry_hz, 10U);
}

TEST(SignedConfigVerifierTest, RejectsOutOfBoundsFieldsEvenWithValidSignature) {
  const auto secret = to_bytes("uav-edge-dev-hmac-secret-key-v1");
  SignedConfigVerifier verifier(EdgeRuntimeConfig{.version = 1}, {{"key-1", secret}});

  const EdgeRuntimeConfig bad_hz{.version = 2, .telemetry_hz = 100};
  const auto outcome = verifier.verify_and_apply(
      SignedConfigEnvelope{
          .config = bad_hz,
          .signature = SignedConfigVerifier::sign(bad_hz, secret),
          .key_id = "key-1",
      },
      4000, [](const EdgeRuntimeConfig&) { return true; });
  EXPECT_FALSE(outcome.applied);
  EXPECT_FALSE(outcome.rolled_back);
  EXPECT_EQ(verifier.active_config().version, 1U);
}

TEST(SignedConfigVerifierTest, AtomicallyRollsBackWhenApplyFailsOrThrows) {
  const auto secret = to_bytes("uav-edge-dev-hmac-secret-key-v1");
  const EdgeRuntimeConfig v1{.version = 1, .telemetry_hz = 10};
  SignedConfigVerifier verifier(v1, {{"key-1", secret}});

  const EdgeRuntimeConfig v2{.version = 2, .telemetry_hz = 25};
  const SignedConfigEnvelope env{
      .config = v2,
      .signature = SignedConfigVerifier::sign(v2, secret),
      .key_id = "key-1",
  };

  // Case 1: apply callback returns false
  EdgeRuntimeConfig rolled_back_to{};
  auto outcome = verifier.verify_and_apply(
      env, 5000, [](const EdgeRuntimeConfig&) { return false; },
      [&rolled_back_to](const EdgeRuntimeConfig& prev) { rolled_back_to = prev; });
  EXPECT_FALSE(outcome.applied);
  EXPECT_TRUE(outcome.rolled_back);
  EXPECT_EQ(outcome.active_version, 1U);
  EXPECT_EQ(verifier.active_config(), v1);
  EXPECT_EQ(rolled_back_to, v1);

  // Case 2: apply callback throws
  bool rollback_called = false;
  outcome = verifier.verify_and_apply(
      env, 6000,
      [](const EdgeRuntimeConfig&) -> bool {
        throw std::runtime_error("simulated storage failure");
      },
      [&rollback_called](const EdgeRuntimeConfig&) { rollback_called = true; });
  EXPECT_FALSE(outcome.applied);
  EXPECT_TRUE(outcome.rolled_back);
  EXPECT_TRUE(rollback_called);
  EXPECT_EQ(verifier.active_config(), v1);
}

}  // namespace
}  // namespace uav_edge::domain
