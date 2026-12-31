#include "storage/sqlite_wal_store.hpp"

#include <gtest/gtest.h>

#include <cstdint>
#include <filesystem>
#include <string>
#include <vector>

namespace uav_edge::storage {
namespace {

class TempDbDir {
 public:
  explicit TempDbDir(std::string_view suffix)
      : dir_(std::filesystem::temp_directory_path() /
             ("uav_edge_store_test_" + std::string(suffix))) {
    std::filesystem::remove_all(dir_);
    std::filesystem::create_directories(dir_);
  }

  ~TempDbDir() {
    std::error_code ec;
    std::filesystem::remove_all(dir_, ec);
  }

  [[nodiscard]] std::filesystem::path db_path() const {
    return dir_ / "edge_store.db";
  }

 private:
  std::filesystem::path dir_;
};

std::vector<std::uint8_t> make_payload(std::size_t size, std::uint8_t fill) {
  return std::vector<std::uint8_t>(size, fill);
}

TEST(SqliteWalStoreTest, CrashResilience500FramesZeroLossZeroDuplicates) {
  TempDbDir tmp("crash_500");
  const auto db_file = tmp.db_path();

  // Phase 1: Write 500 frames and destroy the store (simulating power-cycle / crash).
  {
    SqliteWalStore store(db_file,
                         domain::StorePolicyConfig{.max_frames = 2000, .max_bytes = 4U << 20U});
    EXPECT_EQ(store.journal_mode(), "wal");

    for (std::uint64_t seq = 1; seq <= 500; ++seq) {
      const auto payload = make_payload(64, static_cast<std::uint8_t>(seq & 0xFFU));
      ASSERT_TRUE(store.enqueue("sess-alpha", seq, payload, static_cast<std::int64_t>(1000 + seq)));
    }
    EXPECT_EQ(store.depth(), 500U);
    EXPECT_EQ(store.evicted_total(), 0U);
  }

  // Phase 2: Reopen database from disk — verify 0 loss, 0 duplicates, ordered drain & ack_up_to.
  {
    SqliteWalStore reopened(db_file,
                            domain::StorePolicyConfig{.max_frames = 2000, .max_bytes = 4U << 20U});
    EXPECT_EQ(reopened.depth(), 500U);
    EXPECT_EQ(reopened.total_bytes(), 500U * 64U);

    // Re-inserting overlapping (session_id, seq_id) must remain idempotent (0 duplicates).
    for (std::uint64_t seq = 1; seq <= 50; ++seq) {
      const auto payload = make_payload(64, 0xAAU);
      ASSERT_TRUE(reopened.enqueue("sess-alpha", seq, payload, 999999));
    }
    EXPECT_EQ(reopened.depth(), 500U);

    // Drain in batches of 100 and ack_up_to after each batch.
    std::uint64_t expected_seq = 1;
    while (reopened.depth() > 0) {
      const auto batch = reopened.peek_batch(100);
      ASSERT_FALSE(batch.empty());
      for (const auto& frame : batch) {
        EXPECT_EQ(frame.session_id, "sess-alpha");
        EXPECT_EQ(frame.seq_id, expected_seq);
        ASSERT_EQ(frame.payload.size(), 64U);
        EXPECT_EQ(frame.payload[0], static_cast<std::uint8_t>(expected_seq & 0xFFU));
        ++expected_seq;
      }
      const std::size_t deleted = reopened.ack_up_to("sess-alpha", batch.back().seq_id);
      EXPECT_EQ(deleted, batch.size());
    }

    EXPECT_EQ(expected_seq, 501U);
    EXPECT_EQ(reopened.depth(), 0U);
    EXPECT_EQ(reopened.total_bytes(), 0U);
  }
}

TEST(SqliteWalStoreTest, EnforcesBoundedEvictionAndTracksEvictedTotal) {
  TempDbDir tmp("eviction");
  SqliteWalStore store(tmp.db_path(), domain::StorePolicyConfig{.max_frames = 3, .max_bytes = 256});

  const auto p100 = make_payload(100, 0x01U);
  ASSERT_TRUE(store.enqueue("s1", 1, p100, 100));
  ASSERT_TRUE(store.enqueue("s1", 2, p100, 200));
  EXPECT_EQ(store.depth(), 2U);
  EXPECT_EQ(store.evicted_total(), 0U);

  // Inserting 3rd 100-byte frame exceeds max_bytes (300 > 256) -> evicts seq=1.
  ASSERT_TRUE(store.enqueue("s1", 3, p100, 300));
  EXPECT_EQ(store.depth(), 2U);
  EXPECT_EQ(store.evicted_total(), 1U);

  const auto remaining = store.peek_batch(10);
  ASSERT_EQ(remaining.size(), 2U);
  EXPECT_EQ(remaining[0].seq_id, 2U);
  EXPECT_EQ(remaining[1].seq_id, 3U);

  // Oversized frame (> max_bytes) is rejected safely without evicting existing data.
  const auto oversized = make_payload(300, 0xFFU);
  EXPECT_FALSE(store.enqueue("s1", 4, oversized, 400));
  EXPECT_EQ(store.depth(), 2U);
  EXPECT_EQ(store.evicted_total(), 1U);
}

TEST(SqliteWalStoreTest, IsolatesSessionsDuringDrainAndAck) {
  TempDbDir tmp("multi_session");
  SqliteWalStore store(tmp.db_path());

  const auto p = make_payload(32, 0x42U);
  ASSERT_TRUE(store.enqueue("sess-old", 1, p, 100));
  ASSERT_TRUE(store.enqueue("sess-old", 2, p, 200));
  ASSERT_TRUE(store.enqueue("sess-new", 1, p, 300));

  const auto batch1 = store.peek_batch(10);
  ASSERT_EQ(batch1.size(), 2U);
  EXPECT_EQ(batch1[0].session_id, "sess-old");
  EXPECT_EQ(batch1[1].session_id, "sess-old");

  EXPECT_EQ(store.ack_up_to("sess-old", 2), 2U);
  EXPECT_EQ(store.depth(), 1U);

  const auto batch2 = store.peek_batch(10);
  ASSERT_EQ(batch2.size(), 1U);
  EXPECT_EQ(batch2[0].session_id, "sess-new");
  EXPECT_EQ(batch2[0].seq_id, 1U);
}

TEST(SqliteWalStoreTest, UpdatePolicyShrinksExistingBuffer) {
  TempDbDir tmp("shrink");
  SqliteWalStore store(tmp.db_path(),
                       domain::StorePolicyConfig{.max_frames = 10, .max_bytes = 4096});

  const auto p = make_payload(64, 0x11U);
  for (std::uint64_t seq = 1; seq <= 6; ++seq) {
    ASSERT_TRUE(store.enqueue("s1", seq, p, static_cast<std::int64_t>(seq * 10)));
  }
  EXPECT_EQ(store.depth(), 6U);

  store.update_policy(domain::StorePolicyConfig{.max_frames = 2, .max_bytes = 4096});
  EXPECT_EQ(store.depth(), 2U);
  EXPECT_EQ(store.evicted_total(), 4U);

  const auto remaining = store.peek_batch(10);
  ASSERT_EQ(remaining.size(), 2U);
  EXPECT_EQ(remaining[0].seq_id, 5U);
  EXPECT_EQ(remaining[1].seq_id, 6U);
}

}  // namespace
}  // namespace uav_edge::storage
