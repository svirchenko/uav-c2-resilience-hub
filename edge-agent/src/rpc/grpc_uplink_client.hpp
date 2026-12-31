#pragma once

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "domain/backoff.hpp"
#include "domain/config_verifier.hpp"
#include "mavlink/mavlink_tcp_client.hpp"
#include "storage/sqlite_wal_store.hpp"

namespace uav_edge::rpc {

struct GrpcUplinkConfig {
  std::string target = "c2-core:50051";
  std::string uav_id = "uav-alpha-01";
  std::string session_id = "edge-session-1";
  std::string tls_ca_path;
  std::string tls_cert_path;
  std::string tls_key_path;
  bool allow_insecure_dev = false;
  std::uint32_t heartbeat_timeout_ms = 2500;
  std::size_t replay_batch_size = 50;
  std::uint64_t backoff_seed = 0xC2ED6E01ULL;
};

struct CommandHandlers {
  std::function<mavlink::CommandResult()> on_arm;
  std::function<mavlink::CommandResult(double alt_m)> on_takeoff;
  std::function<mavlink::CommandResult(std::span<const mavlink::Waypoint>, bool auto_start)>
      on_upload_mission;
  std::function<mavlink::CommandResult()> on_rtl;
  std::function<domain::ConfigApplyOutcome(const domain::SignedConfigEnvelope&)> on_signed_config;
  std::function<void()> on_gcs_heartbeat;
  std::function<std::uint64_t()> read_rss_bytes;
  std::function<std::uint32_t()> read_active_config_version;
};

// Outbound gRPC/Protobuf bi-directional stream client with mTLS, application-level
// GcsHeartbeat watchdog, bounded exponential backoff, and SQLite WAL store-and-forward replay.
class GrpcUplinkClient {
 public:
  GrpcUplinkClient(GrpcUplinkConfig config, storage::SqliteWalStore& store,
                   CommandHandlers handlers);
  ~GrpcUplinkClient();

  GrpcUplinkClient(const GrpcUplinkClient&) = delete;
  GrpcUplinkClient& operator=(const GrpcUplinkClient&) = delete;
  GrpcUplinkClient(GrpcUplinkClient&&) = delete;
  GrpcUplinkClient& operator=(GrpcUplinkClient&&) = delete;

  void start();
  void stop() noexcept;

  // Persists telemetry frame into SQLite WAL store and wakes the uplink sender.
  // Returns true if durably enqueued.
  [[nodiscard]] bool enqueue_telemetry(const mavlink::TelemetrySample& sample);

  // Updates runtime heartbeat watchdog timeout (e.g. from signed OTA config).
  void set_heartbeat_timeout_ms(std::uint32_t timeout_ms) noexcept {
    heartbeat_timeout_ms_.store(timeout_ms);
  }

  [[nodiscard]] bool is_healthy() const noexcept {
    return uplink_healthy_.load();
  }
  [[nodiscard]] std::uint64_t replayed_total() const noexcept {
    return replayed_total_.load();
  }
  [[nodiscard]] std::uint64_t reconnects_total() const noexcept {
    return reconnects_total_.load();
  }

 private:
  void run_loop(std::stop_token stop_token);
  void run_session(std::stop_token stop_token);

  GrpcUplinkConfig config_;
  storage::SqliteWalStore& store_;
  CommandHandlers handlers_;

  std::atomic<bool> running_{false};
  std::atomic<bool> uplink_healthy_{false};
  std::atomic<std::uint32_t> heartbeat_timeout_ms_;
  std::atomic<std::uint64_t> replayed_total_{0};
  std::atomic<std::uint64_t> reconnects_total_{0};
  std::atomic<std::int64_t> last_gcs_hb_ms_{0};

  mutable std::mutex wake_mu_;
  std::condition_variable wake_cv_;
  std::jthread worker_thread_;
};

}  // namespace uav_edge::rpc
