#pragma once

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <memory>
#include <mutex>
#include <span>
#include <string>
#include <string_view>
#include <vector>

#include "domain/store_policy.hpp"

struct sqlite3;

namespace uav_edge::storage {

struct PendingFrame {
  std::string session_id;
  std::uint64_t seq_id = 0;
  std::vector<std::uint8_t> payload;
  std::int64_t created_at_ms = 0;
};

// Thread-safe, crash-resilient SQLite WAL store-and-forward queue with RAII handle management
// and bounded oldest-first eviction governed by domain::StorePolicy.
class SqliteWalStore {
 public:
  SqliteWalStore(const std::filesystem::path& db_path,
                 domain::StorePolicyConfig policy_config = {});
  ~SqliteWalStore();

  SqliteWalStore(const SqliteWalStore&) = delete;
  SqliteWalStore& operator=(const SqliteWalStore&) = delete;
  SqliteWalStore(SqliteWalStore&&) = delete;
  SqliteWalStore& operator=(SqliteWalStore&&) = delete;

  // Idempotently enqueues a frame under composite PK (session_id, seq_id).
  // Enforces max_frames and max_bytes by evicting oldest rows first.
  // Returns false only if the incoming payload alone exceeds max_bytes.
  [[nodiscard]] bool enqueue(std::string_view session_id, std::uint64_t seq_id,
                             std::span<const std::uint8_t> payload, std::int64_t created_at_ms);

  // Peeks up to `limit` oldest pending frames belonging to the earliest pending session_id,
  // ordered by seq_id ascending (ensuring clean per-session AckTelemetryUpTo semantics).
  [[nodiscard]] std::vector<PendingFrame> peek_batch(std::size_t limit) const;

  // Deletes all buffered frames for `session_id` with seq_id <= `seq_id`.
  // Returns the number of rows deleted.
  std::size_t ack_up_to(std::string_view session_id, std::uint64_t seq_id);

  // Updates retention limits atomically and evicts excess oldest rows if limits shrank.
  void update_policy(domain::StorePolicyConfig new_config);

  [[nodiscard]] std::uint64_t depth() const;
  [[nodiscard]] std::uint64_t total_bytes() const;
  [[nodiscard]] std::uint64_t evicted_total() const;
  [[nodiscard]] std::string journal_mode() const;

 private:
  struct SqliteDbDeleter {
    void operator()(sqlite3* db) const noexcept;
  };

  void exec_sql(const char* sql) const;
  [[nodiscard]] std::uint64_t query_count_locked() const;
  [[nodiscard]] std::uint64_t query_total_bytes_locked() const;
  [[nodiscard]] std::vector<std::pair<std::int64_t, std::size_t>> fetch_oldest_rowids_locked(
      std::size_t limit) const;
  void delete_rowids_locked(std::span<const std::int64_t> rowids) const;

  mutable std::mutex mutex_;
  std::unique_ptr<sqlite3, SqliteDbDeleter> db_;
  domain::StorePolicy policy_;
};

}  // namespace uav_edge::storage
