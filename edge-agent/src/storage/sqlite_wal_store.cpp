#include "storage/sqlite_wal_store.hpp"

#include <sqlite3.h>

#include <algorithm>
#include <limits>
#include <stdexcept>
#include <utility>

namespace uav_edge::storage {

namespace {

struct SqliteStmtDeleter {
  void operator()(sqlite3_stmt* stmt) const noexcept {
    if (stmt != nullptr) {
      sqlite3_finalize(stmt);
    }
  }
};

using UniqueStmt = std::unique_ptr<sqlite3_stmt, SqliteStmtDeleter>;

UniqueStmt prepare_stmt(sqlite3* db, const char* sql) {
  sqlite3_stmt* raw_stmt = nullptr;
  const int rc = sqlite3_prepare_v2(db, sql, -1, &raw_stmt, nullptr);
  if (rc != SQLITE_OK) {
    throw std::runtime_error(std::string("sqlite3_prepare_v2 failed: ") + sqlite3_errmsg(db));
  }
  return UniqueStmt(raw_stmt);
}

class ScopedTransaction {
 public:
  explicit ScopedTransaction(sqlite3* db) : db_(db) {
    char* err_msg = nullptr;
    const int rc = sqlite3_exec(db_, "BEGIN IMMEDIATE;", nullptr, nullptr, &err_msg);
    if (rc != SQLITE_OK) {
      const std::string detail = (err_msg != nullptr) ? err_msg : sqlite3_errmsg(db_);
      sqlite3_free(err_msg);
      throw std::runtime_error("BEGIN IMMEDIATE failed: " + detail);
    }
  }

  ~ScopedTransaction() {
    if (!committed_ && db_ != nullptr) {
      sqlite3_exec(db_, "ROLLBACK;", nullptr, nullptr, nullptr);
    }
  }

  ScopedTransaction(const ScopedTransaction&) = delete;
  ScopedTransaction& operator=(const ScopedTransaction&) = delete;

  void commit() {
    char* err_msg = nullptr;
    const int rc = sqlite3_exec(db_, "COMMIT;", nullptr, nullptr, &err_msg);
    if (rc != SQLITE_OK) {
      const std::string detail = (err_msg != nullptr) ? err_msg : sqlite3_errmsg(db_);
      sqlite3_free(err_msg);
      throw std::runtime_error("COMMIT failed: " + detail);
    }
    committed_ = true;
  }

 private:
  sqlite3* db_ = nullptr;
  bool committed_ = false;
};

sqlite3_int64 to_sqlite_int64(std::uint64_t val) {
  if (val > static_cast<std::uint64_t>(std::numeric_limits<sqlite3_int64>::max())) {
    throw std::overflow_error("uint64 value exceeds sqlite3_int64 range");
  }
  return static_cast<sqlite3_int64>(val);
}

}  // namespace

void SqliteWalStore::SqliteDbDeleter::operator()(sqlite3* db) const noexcept {
  if (db != nullptr) {
    sqlite3_close_v2(db);
  }
}

SqliteWalStore::SqliteWalStore(const std::filesystem::path& db_path,
                               domain::StorePolicyConfig policy_config)
    : policy_(policy_config) {
  if (db_path != ":memory:" && db_path.has_parent_path()) {
    std::filesystem::create_directories(db_path.parent_path());
  }

  sqlite3* raw_db = nullptr;
  const int rc =
      sqlite3_open_v2(db_path.string().c_str(), &raw_db,
                      SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_FULLMUTEX, nullptr);
  db_.reset(raw_db);
  if (rc != SQLITE_OK) {
    const std::string msg = (db_ != nullptr) ? sqlite3_errmsg(db_.get()) : "sqlite3_open_v2 failed";
    throw std::runtime_error("Failed to open SQLite WAL store: " + msg);
  }

  exec_sql("PRAGMA journal_mode=WAL;");
  exec_sql("PRAGMA synchronous=NORMAL;");
  exec_sql("PRAGMA busy_timeout=5000;");
  exec_sql(
      "CREATE TABLE IF NOT EXISTS pending_frames ("
      "  session_id TEXT NOT NULL,"
      "  seq_id INTEGER NOT NULL,"
      "  payload BLOB NOT NULL,"
      "  created_at_ms INTEGER NOT NULL,"
      "  PRIMARY KEY (session_id, seq_id)"
      ");"
      "CREATE INDEX IF NOT EXISTS idx_pending_frames_order "
      "  ON pending_frames (created_at_ms ASC, session_id ASC, seq_id ASC);");
}

SqliteWalStore::~SqliteWalStore() = default;

void SqliteWalStore::exec_sql(const char* sql) const {
  char* err_msg = nullptr;
  const int rc = sqlite3_exec(db_.get(), sql, nullptr, nullptr, &err_msg);
  if (rc != SQLITE_OK) {
    const std::string detail = (err_msg != nullptr) ? err_msg : sqlite3_errmsg(db_.get());
    sqlite3_free(err_msg);
    throw std::runtime_error("SQLite exec failed: " + detail);
  }
}

std::uint64_t SqliteWalStore::query_count_locked() const {
  const UniqueStmt stmt = prepare_stmt(db_.get(), "SELECT COUNT(*) FROM pending_frames;");
  if (sqlite3_step(stmt.get()) != SQLITE_ROW) {
    throw std::runtime_error("Failed to query pending_frames count");
  }
  const sqlite3_int64 count = sqlite3_column_int64(stmt.get(), 0);
  return count > 0 ? static_cast<std::uint64_t>(count) : 0ULL;
}

std::uint64_t SqliteWalStore::query_total_bytes_locked() const {
  const UniqueStmt stmt =
      prepare_stmt(db_.get(), "SELECT COALESCE(SUM(LENGTH(payload)), 0) FROM pending_frames;");
  if (sqlite3_step(stmt.get()) != SQLITE_ROW) {
    throw std::runtime_error("Failed to query pending_frames byte size");
  }
  const sqlite3_int64 bytes = sqlite3_column_int64(stmt.get(), 0);
  return bytes > 0 ? static_cast<std::uint64_t>(bytes) : 0ULL;
}

std::vector<std::pair<std::int64_t, std::size_t>> SqliteWalStore::fetch_oldest_rowids_locked(
    std::size_t limit) const {
  const UniqueStmt stmt = prepare_stmt(db_.get(),
                                       "SELECT rowid, LENGTH(payload) FROM pending_frames "
                                       "ORDER BY created_at_ms ASC, rowid ASC LIMIT ?;");
  sqlite3_bind_int64(stmt.get(), 1, static_cast<sqlite3_int64>(limit));

  std::vector<std::pair<std::int64_t, std::size_t>> rows;
  while (true) {
    const int rc = sqlite3_step(stmt.get());
    if (rc == SQLITE_ROW) {
      const std::int64_t rowid = sqlite3_column_int64(stmt.get(), 0);
      const sqlite3_int64 len = sqlite3_column_int64(stmt.get(), 1);
      rows.emplace_back(rowid, len > 0 ? static_cast<std::size_t>(len) : 0U);
    } else if (rc == SQLITE_DONE) {
      break;
    } else {
      throw std::runtime_error(std::string("Failed fetching oldest rowids: ") +
                               sqlite3_errmsg(db_.get()));
    }
  }
  return rows;
}

void SqliteWalStore::delete_rowids_locked(std::span<const std::int64_t> rowids) const {
  if (rowids.empty()) {
    return;
  }
  const UniqueStmt stmt = prepare_stmt(db_.get(), "DELETE FROM pending_frames WHERE rowid = ?;");
  for (const std::int64_t rowid : rowids) {
    sqlite3_reset(stmt.get());
    sqlite3_clear_bindings(stmt.get());
    sqlite3_bind_int64(stmt.get(), 1, rowid);
    if (sqlite3_step(stmt.get()) != SQLITE_DONE) {
      throw std::runtime_error(std::string("Failed deleting evicted rowid: ") +
                               sqlite3_errmsg(db_.get()));
    }
  }
}

bool SqliteWalStore::enqueue(std::string_view session_id, std::uint64_t seq_id,
                             std::span<const std::uint8_t> payload, std::int64_t created_at_ms) {
  std::lock_guard<std::mutex> lock(mutex_);

  if (payload.size() > policy_.config().max_bytes) {
    return false;
  }

  ScopedTransaction tx(db_.get());

  // Idempotency fast-path: skip eviction/insert if (session_id, seq_id) already exists.
  {
    const UniqueStmt exists_stmt = prepare_stmt(
        db_.get(), "SELECT 1 FROM pending_frames WHERE session_id = ? AND seq_id = ? LIMIT 1;");
    sqlite3_bind_text(exists_stmt.get(), 1, session_id.data(), static_cast<int>(session_id.size()),
                      SQLITE_TRANSIENT);
    sqlite3_bind_int64(exists_stmt.get(), 2, to_sqlite_int64(seq_id));
    const int rc = sqlite3_step(exists_stmt.get());
    if (rc == SQLITE_ROW) {
      tx.commit();
      return true;
    }
    if (rc != SQLITE_DONE) {
      throw std::runtime_error(std::string("Failed duplicate check: ") + sqlite3_errmsg(db_.get()));
    }
  }

  const auto current_frames = static_cast<std::size_t>(query_count_locked());
  const auto current_bytes = static_cast<std::size_t>(query_total_bytes_locked());

  const bool needs_eviction = (current_frames + 1U > policy_.config().max_frames) ||
                              (current_bytes + payload.size() > policy_.config().max_bytes);

  if (needs_eviction) {
    const auto oldest = fetch_oldest_rowids_locked(current_frames);
    std::vector<std::size_t> oldest_sizes;
    oldest_sizes.reserve(oldest.size());
    for (const auto& [rowid, size] : oldest) {
      (void)rowid;
      oldest_sizes.push_back(size);
    }

    const domain::EvictionPlan plan =
        policy_.plan_for_insert(current_frames, current_bytes, payload.size(), oldest_sizes);
    if (plan.incoming_rejected) {
      return false;
    }

    if (plan.frames_to_evict > 0) {
      std::vector<std::int64_t> to_delete;
      to_delete.reserve(plan.frames_to_evict);
      for (std::size_t i = 0; i < plan.frames_to_evict; ++i) {
        to_delete.push_back(oldest[i].first);
      }
      delete_rowids_locked(to_delete);
      policy_.record_eviction(plan.frames_to_evict, plan.bytes_to_evict);
    }
  }

  const UniqueStmt ins_stmt = prepare_stmt(
      db_.get(),
      "INSERT OR IGNORE INTO pending_frames (session_id, seq_id, payload, created_at_ms) "
      "VALUES (?, ?, ?, ?);");
  sqlite3_bind_text(ins_stmt.get(), 1, session_id.data(), static_cast<int>(session_id.size()),
                    SQLITE_TRANSIENT);
  sqlite3_bind_int64(ins_stmt.get(), 2, to_sqlite_int64(seq_id));
  if (payload.empty()) {
    sqlite3_bind_zeroblob(ins_stmt.get(), 3, 0);
  } else {
    sqlite3_bind_blob(ins_stmt.get(), 3, payload.data(), static_cast<int>(payload.size()),
                      SQLITE_TRANSIENT);
  }
  sqlite3_bind_int64(ins_stmt.get(), 4, created_at_ms);

  if (sqlite3_step(ins_stmt.get()) != SQLITE_DONE) {
    throw std::runtime_error(std::string("Failed to insert pending frame: ") +
                             sqlite3_errmsg(db_.get()));
  }

  tx.commit();
  return true;
}

std::vector<PendingFrame> SqliteWalStore::peek_batch(std::size_t limit) const {
  std::lock_guard<std::mutex> lock(mutex_);
  if (limit == 0) {
    return {};
  }

  // Pick the earliest pending session_id so all returned frames belong to one session.
  std::string target_session;
  {
    const UniqueStmt sess_stmt = prepare_stmt(db_.get(),
                                              "SELECT session_id FROM pending_frames "
                                              "ORDER BY created_at_ms ASC, rowid ASC LIMIT 1;");
    const int rc = sqlite3_step(sess_stmt.get());
    if (rc == SQLITE_DONE) {
      return {};
    }
    if (rc != SQLITE_ROW) {
      throw std::runtime_error(std::string("Failed querying earliest session: ") +
                               sqlite3_errmsg(db_.get()));
    }
    const auto* text = reinterpret_cast<const char*>(sqlite3_column_text(sess_stmt.get(), 0));
    const int text_len = sqlite3_column_bytes(sess_stmt.get(), 0);
    target_session.assign(text != nullptr ? text : "", static_cast<std::size_t>(text_len));
  }

  const UniqueStmt stmt =
      prepare_stmt(db_.get(),
                   "SELECT session_id, seq_id, payload, created_at_ms FROM pending_frames "
                   "WHERE session_id = ? ORDER BY seq_id ASC LIMIT ?;");
  sqlite3_bind_text(stmt.get(), 1, target_session.data(), static_cast<int>(target_session.size()),
                    SQLITE_TRANSIENT);
  sqlite3_bind_int64(stmt.get(), 2, static_cast<sqlite3_int64>(limit));

  std::vector<PendingFrame> batch;
  batch.reserve(std::min<std::size_t>(limit, 256U));

  while (true) {
    const int rc = sqlite3_step(stmt.get());
    if (rc == SQLITE_ROW) {
      PendingFrame frame;
      const auto* sess_ptr = reinterpret_cast<const char*>(sqlite3_column_text(stmt.get(), 0));
      const int sess_len = sqlite3_column_bytes(stmt.get(), 0);
      frame.session_id.assign(sess_ptr != nullptr ? sess_ptr : "",
                              static_cast<std::size_t>(sess_len));
      frame.seq_id = static_cast<std::uint64_t>(sqlite3_column_int64(stmt.get(), 1));

      const auto* blob_ptr = static_cast<const std::uint8_t*>(sqlite3_column_blob(stmt.get(), 2));
      const int blob_len = sqlite3_column_bytes(stmt.get(), 2);
      if (blob_ptr != nullptr && blob_len > 0) {
        frame.payload.assign(blob_ptr, blob_ptr + blob_len);
      }

      frame.created_at_ms = sqlite3_column_int64(stmt.get(), 3);
      batch.push_back(std::move(frame));
    } else if (rc == SQLITE_DONE) {
      break;
    } else {
      throw std::runtime_error(std::string("Failed peeking telemetry batch: ") +
                               sqlite3_errmsg(db_.get()));
    }
  }
  return batch;
}

std::size_t SqliteWalStore::ack_up_to(std::string_view session_id, std::uint64_t seq_id) {
  std::lock_guard<std::mutex> lock(mutex_);
  ScopedTransaction tx(db_.get());

  const UniqueStmt stmt =
      prepare_stmt(db_.get(), "DELETE FROM pending_frames WHERE session_id = ? AND seq_id <= ?;");
  sqlite3_bind_text(stmt.get(), 1, session_id.data(), static_cast<int>(session_id.size()),
                    SQLITE_TRANSIENT);
  sqlite3_bind_int64(stmt.get(), 2, to_sqlite_int64(seq_id));

  if (sqlite3_step(stmt.get()) != SQLITE_DONE) {
    throw std::runtime_error(std::string("Failed ack_up_to delete: ") + sqlite3_errmsg(db_.get()));
  }

  const int deleted = sqlite3_changes(db_.get());
  tx.commit();
  return deleted > 0 ? static_cast<std::size_t>(deleted) : 0U;
}

void SqliteWalStore::update_policy(domain::StorePolicyConfig new_config) {
  std::lock_guard<std::mutex> lock(mutex_);
  policy_.update_limits(new_config);

  ScopedTransaction tx(db_.get());
  const auto current_frames = static_cast<std::size_t>(query_count_locked());
  const auto current_bytes = static_cast<std::size_t>(query_total_bytes_locked());
  if (current_frames <= policy_.config().max_frames &&
      current_bytes <= policy_.config().max_bytes) {
    tx.commit();
    return;
  }

  const auto oldest = fetch_oldest_rowids_locked(current_frames);
  std::vector<std::size_t> oldest_sizes;
  oldest_sizes.reserve(oldest.size());
  for (const auto& [rowid, size] : oldest) {
    (void)rowid;
    oldest_sizes.push_back(size);
  }

  const domain::EvictionPlan plan =
      policy_.plan_for_shrink(current_frames, current_bytes, oldest_sizes);
  if (plan.frames_to_evict > 0) {
    std::vector<std::int64_t> to_delete;
    to_delete.reserve(plan.frames_to_evict);
    for (std::size_t i = 0; i < plan.frames_to_evict; ++i) {
      to_delete.push_back(oldest[i].first);
    }
    delete_rowids_locked(to_delete);
    policy_.record_eviction(plan.frames_to_evict, plan.bytes_to_evict);
  }
  tx.commit();
}

std::uint64_t SqliteWalStore::depth() const {
  std::lock_guard<std::mutex> lock(mutex_);
  return query_count_locked();
}

std::uint64_t SqliteWalStore::total_bytes() const {
  std::lock_guard<std::mutex> lock(mutex_);
  return query_total_bytes_locked();
}

std::uint64_t SqliteWalStore::evicted_total() const {
  std::lock_guard<std::mutex> lock(mutex_);
  return policy_.evicted_frames_total();
}

std::string SqliteWalStore::journal_mode() const {
  std::lock_guard<std::mutex> lock(mutex_);
  const UniqueStmt stmt = prepare_stmt(db_.get(), "PRAGMA journal_mode;");
  if (sqlite3_step(stmt.get()) != SQLITE_ROW) {
    return "";
  }
  const auto* mode = reinterpret_cast<const char*>(sqlite3_column_text(stmt.get(), 0));
  return mode != nullptr ? std::string(mode) : "";
}

}  // namespace uav_edge::storage
