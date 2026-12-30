#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <string>
#include <thread>

#include "mavlink/mavlink_tcp_client.hpp"

namespace uav_edge::observability {

struct EdgeMetricsSnapshot {
  std::uint64_t store_depth = 0;
  std::uint64_t evicted_total = 0;
  std::uint64_t replayed_total = 0;
  std::uint64_t mavlink_rx_total = 0;
  std::uint64_t grpc_reconnects_total = 0;
  std::uint64_t rss_bytes = 0;
  std::uint32_t active_config_version = 1;
  bool uplink_connected = false;
  bool mavlink_connected = false;
};

// Reads current process Resident Set Size (RSS) in bytes from /proc/self/statm on Linux.
[[nodiscard]] std::uint64_t read_process_rss_bytes() noexcept;

// Formats an EdgeMetricsSnapshot in Prometheus text exposition format (0.0.4).
[[nodiscard]] std::string format_prometheus_metrics(const EdgeMetricsSnapshot& snap);

// Formats a JSON /healthz response payload.
[[nodiscard]] std::string format_healthz_json(const EdgeMetricsSnapshot& snap);

// Lightweight, zero-dependency POSIX HTTP/1.1 server exposing /healthz and /metrics (:9101).
class MetricsServer {
 public:
  using SnapshotProvider = std::function<EdgeMetricsSnapshot()>;

  MetricsServer(std::string bind_host, std::uint16_t port, SnapshotProvider provider);
  ~MetricsServer();

  MetricsServer(const MetricsServer&) = delete;
  MetricsServer& operator=(const MetricsServer&) = delete;
  MetricsServer(MetricsServer&&) = delete;
  MetricsServer& operator=(MetricsServer&&) = delete;

  [[nodiscard]] bool start();
  void stop() noexcept;

  [[nodiscard]] bool is_running() const noexcept {
    return running_.load();
  }
  [[nodiscard]] std::uint16_t bound_port() const noexcept {
    return bound_port_.load();
  }

 private:
  void serve_loop(std::stop_token stop_token);
  void handle_client(int client_fd) const;

  std::string bind_host_;
  std::uint16_t port_;
  SnapshotProvider provider_;

  mavlink::UniqueFd listen_fd_;
  std::atomic<bool> running_{false};
  std::atomic<std::uint16_t> bound_port_{0};
  std::jthread server_thread_;
};

}  // namespace uav_edge::observability
