#include <sys/resource.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <iomanip>
#include <iostream>
#include <mutex>
#include <string>
#include <vector>

#include "mavlink/mavlink_tcp_client.hpp"
#include "observability/metrics_server.hpp"
#include "storage/sqlite_wal_store.hpp"

namespace {

double cpu_time_seconds() noexcept {
  rusage usage{};
  if (::getrusage(RUSAGE_SELF, &usage) != 0) {
    return 0.0;
  }
  const double user = static_cast<double>(usage.ru_utime.tv_sec) +
                      (static_cast<double>(usage.ru_utime.tv_usec) / 1e6);
  const double sys = static_cast<double>(usage.ru_stime.tv_sec) +
                     (static_cast<double>(usage.ru_stime.tv_usec) / 1e6);
  return user + sys;
}

double percentile_us(const std::vector<double>& sorted_us, double p) noexcept {
  if (sorted_us.empty()) {
    return 0.0;
  }
  const auto idx =
      static_cast<std::size_t>(std::clamp(p * static_cast<double>(sorted_us.size() - 1U), 0.0,
                                          static_cast<double>(sorted_us.size() - 1U)));
  return sorted_us[idx];
}

}  // namespace

// Reproducible C++20 edge-agent benchmark:
// Connects MavlinkTcpClient to a MAVLink 2 TCP emitter, parses N frames, writes each frame
// durably into SqliteWalStore (WAL on disk), and emits JSON metrics (RSS, CPU, p50/p95/p99).
int main(int argc, char** argv) {
  if (argc < 4) {
    std::cerr << "Usage: edge_bench <host> <port> <target_frames> [db_path]\n";
    return 2;
  }

  const std::string host = argv[1];
  const auto port = static_cast<std::uint16_t>(std::stoi(argv[2]));
  const auto target_frames = static_cast<std::size_t>(std::stoull(argv[3]));
  const std::filesystem::path db_path =
      (argc >= 5) ? std::filesystem::path(argv[4])
                  : (std::filesystem::temp_directory_path() / "uav_edge_bench.db");

  std::error_code ec;
  std::filesystem::remove(db_path, ec);
  std::filesystem::remove(db_path.string() + "-wal", ec);
  std::filesystem::remove(db_path.string() + "-shm", ec);

  uav_edge::storage::SqliteWalStore store(db_path, uav_edge::domain::StorePolicyConfig{
                                                       .max_frames = target_frames + 100U,
                                                       .max_bytes = 32ULL * 1024ULL * 1024ULL,
                                                   });

  std::mutex mu;
  std::condition_variable cv;
  std::vector<double> latencies_us;
  latencies_us.reserve(target_frames);
  std::atomic<std::size_t> count{0};
  std::uint64_t peak_rss = 0;

  const double cpu_start = cpu_time_seconds();
  const auto wall_start = std::chrono::steady_clock::now();

  uav_edge::mavlink::MavlinkClientConfig cfg{
      .host = host,
      .port = port,
      .uav_id = "uav-bench-01",
      .session_id = "bench-cpp20",
      .connect_timeout_ms = 5000,
      .ack_timeout_ms = 2000,
      .mission_timeout_ms = 5000,
      .telemetry_hz = 10,
  };

  uav_edge::mavlink::MavlinkTcpClient client(cfg, [&](const uav_edge::mavlink::TelemetrySample& s) {
    const auto t0 = std::chrono::steady_clock::now();
    // Fixed 96-byte serialized payload mirroring TelemetryFrameProto wire size.
    std::array<std::uint8_t, 96> payload{};
    payload[0] = static_cast<std::uint8_t>(s.seq_id & 0xFFU);
    (void)store.enqueue(s.session_id, s.seq_id, payload, s.timestamp_utc_ms);
    const auto t1 = std::chrono::steady_clock::now();
    const double us = std::chrono::duration<double, std::micro>(t1 - t0).count();

    const std::size_t c = count.fetch_add(1U) + 1U;
    {
      std::lock_guard<std::mutex> lock(mu);
      if (latencies_us.size() < target_frames) {
        latencies_us.push_back(us);
      }
      if (c % 100U == 0U || c == target_frames) {
        peak_rss = std::max(peak_rss, uav_edge::observability::read_process_rss_bytes());
      }
    }
    if (c >= target_frames) {
      cv.notify_all();
    }
  });

  if (!client.connect(/*wait_for_heartbeat=*/true)) {
    std::cerr << "Failed to connect to MAVLink TCP bench server\n";
    return 1;
  }

  {
    std::unique_lock<std::mutex> lock(mu);
    const bool done = cv.wait_for(lock, std::chrono::seconds(30),
                                  [&]() { return count.load() >= target_frames; });
    if (!done) {
      std::cerr << "Benchmark timed out at " << count.load() << "/" << target_frames << " frames\n";
      client.disconnect();
      return 1;
    }
  }

  const auto wall_end = std::chrono::steady_clock::now();
  const double cpu_end = cpu_time_seconds();
  peak_rss = std::max(peak_rss, uav_edge::observability::read_process_rss_bytes());
  client.disconnect();

  const double wall_s = std::chrono::duration<double>(wall_end - wall_start).count();
  const double cpu_s = std::max(0.0, cpu_end - cpu_start);
  const double cpu_pct = wall_s > 0.0 ? (cpu_s / wall_s) * 100.0 : 0.0;

  std::sort(latencies_us.begin(), latencies_us.end());
  const double p50_ms = percentile_us(latencies_us, 0.50) / 1000.0;
  const double p95_ms = percentile_us(latencies_us, 0.95) / 1000.0;
  const double p99_ms = percentile_us(latencies_us, 0.99) / 1000.0;
  const double rss_mib = static_cast<double>(peak_rss) / (1024.0 * 1024.0);
  const double fps = wall_s > 0.0 ? static_cast<double>(target_frames) / wall_s : 0.0;

  std::cout << std::fixed << std::setprecision(3) << "{\"frames\":" << target_frames
            << ",\"wall_s\":" << wall_s << ",\"cpu_s\":" << cpu_s << ",\"cpu_pct\":" << cpu_pct
            << ",\"rss_mib\":" << rss_mib << ",\"p50_ms\":" << p50_ms << ",\"p95_ms\":" << p95_ms
            << ",\"p99_ms\":" << p99_ms << ",\"fps\":" << fps << ",\"stored\":" << store.depth()
            << "}\n";

  std::filesystem::remove(db_path, ec);
  std::filesystem::remove(db_path.string() + "-wal", ec);
  std::filesystem::remove(db_path.string() + "-shm", ec);
  return 0;
}
