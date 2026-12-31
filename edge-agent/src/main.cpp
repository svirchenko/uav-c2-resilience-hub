#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdint>
#include <cstdlib>
#include <iostream>
#include <mutex>
#include <random>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include "domain/config_verifier.hpp"
#include "mavlink/mavlink_tcp_client.hpp"
#include "observability/metrics_server.hpp"
#include "rpc/grpc_uplink_client.hpp"
#include "storage/sqlite_wal_store.hpp"

namespace {

std::atomic<bool> g_shutdown_requested{false};

void handle_signal(int) noexcept {
  g_shutdown_requested.store(true);
}

std::string get_env_str(const char* key, const std::string& fallback) {
  const char* val = std::getenv(key);
  return (val != nullptr && *val != '\0') ? std::string(val) : fallback;
}

std::uint64_t get_env_u64(const char* key, std::uint64_t fallback) {
  const char* val = std::getenv(key);
  if (val == nullptr || *val == '\0') {
    return fallback;
  }
  try {
    return std::stoull(val);
  } catch (...) {
    return fallback;
  }
}

bool get_env_bool(const char* key, bool fallback) {
  const char* val = std::getenv(key);
  if (val == nullptr || *val == '\0') {
    return fallback;
  }
  const std::string s(val);
  return s == "1" || s == "true" || s == "TRUE" || s == "yes";
}

std::string generate_session_id() {
  std::random_device rd;
  std::mt19937_64 gen(rd());
  std::uniform_int_distribution<std::uint64_t> dist;
  std::ostringstream out;
  out << "edge-" << std::hex << (dist(gen) & 0xFFFFFFFFFFFFULL);
  return out.str();
}

}  // namespace

int main() {
  std::signal(SIGINT, handle_signal);
  std::signal(SIGTERM, handle_signal);

  const std::string uav_id = get_env_str("EDGE_UAV_ID", "uav-alpha-01");
  const std::string session_id = get_env_str("EDGE_SESSION_ID", generate_session_id());
  const std::string mav_host = get_env_str("EDGE_MAVLINK_HOST", "sitl");
  const auto mav_port = static_cast<std::uint16_t>(get_env_u64("EDGE_MAVLINK_PORT", 5760));
  const std::string grpc_target = get_env_str("EDGE_GRPC_TARGET", "c2-core:50051");
  const std::string db_path = get_env_str("EDGE_DB_PATH", "/var/lib/edge-agent/pending.db");
  const std::string metrics_host = get_env_str("EDGE_METRICS_HOST", "0.0.0.0");
  const auto metrics_port = static_cast<std::uint16_t>(get_env_u64("EDGE_METRICS_PORT", 9101));
  const std::string tls_ca = get_env_str("EDGE_TLS_CA", "");
  const std::string tls_cert = get_env_str("EDGE_TLS_CERT", "");
  const std::string tls_key = get_env_str("EDGE_TLS_KEY", "");
  const bool allow_insecure = get_env_bool("EDGE_GRPC_INSECURE", false);
  const auto hb_timeout_ms =
      static_cast<std::uint32_t>(get_env_u64("EDGE_HEARTBEAT_TIMEOUT_MS", 2500));
  const auto max_frames = static_cast<std::size_t>(get_env_u64("EDGE_MAX_BUFFER_FRAMES", 2000));
  const auto max_bytes =
      static_cast<std::size_t>(get_env_u64("EDGE_MAX_BUFFER_BYTES", 4ULL * 1024ULL * 1024ULL));
  const std::string ota_key_id = get_env_str("EDGE_OTA_KEY_ID", "dev-key-1");
  const std::string ota_hmac_key =
      get_env_str("EDGE_OTA_HMAC_KEY", "uav-edge-dev-hmac-secret-key-v1");

  std::cout << "[edge-agent] Starting C++20 Companion Agent (uav_id=" << uav_id
            << ", session_id=" << session_id << ", mavlink=" << mav_host << ":" << mav_port
            << ", grpc=" << grpc_target << ", insecure=" << (allow_insecure ? "true" : "false")
            << ")\n";

  uav_edge::storage::SqliteWalStore store(db_path, uav_edge::domain::StorePolicyConfig{
                                                       .max_frames = max_frames,
                                                       .max_bytes = max_bytes,
                                                   });

  uav_edge::domain::EdgeRuntimeConfig initial_cfg{
      .version = 1,
      .telemetry_hz = 10,
      .max_buffer_frames = max_frames,
      .max_buffer_bytes = max_bytes,
      .heartbeat_timeout_ms = hb_timeout_ms,
  };
  uav_edge::domain::SignedConfigVerifier::KeyMap keyring{
      {ota_key_id, std::vector<std::uint8_t>(ota_hmac_key.begin(), ota_hmac_key.end())},
  };
  std::mutex cfg_mu;
  uav_edge::domain::SignedConfigVerifier config_verifier(initial_cfg, std::move(keyring));

  uav_edge::rpc::GrpcUplinkClient* uplink_ptr = nullptr;

  uav_edge::mavlink::MavlinkClientConfig mav_cfg{
      .host = mav_host,
      .port = mav_port,
      .uav_id = uav_id,
      .session_id = session_id,
      .connect_timeout_ms = 3000,
      .ack_timeout_ms = 3000,
      .mission_timeout_ms = 10000,
      .telemetry_hz = 10,
  };

  uav_edge::mavlink::MavlinkTcpClient mavlink(
      mav_cfg, [&](const uav_edge::mavlink::TelemetrySample& sample) {
        if (uplink_ptr != nullptr) {
          (void)uplink_ptr->enqueue_telemetry(sample);
        }
      });

  uav_edge::rpc::CommandHandlers handlers{
      .on_arm = [&]() { return mavlink.arm(); },
      .on_takeoff = [&](double alt_m) { return mavlink.takeoff(alt_m); },
      .on_upload_mission = [&](std::span<const uav_edge::mavlink::Waypoint> wps,
                               bool auto_start) { return mavlink.upload_mission(wps, auto_start); },
      .on_rtl = [&]() { return mavlink.return_to_launch(); },
      .on_signed_config =
          [&](const uav_edge::domain::SignedConfigEnvelope& env) {
            std::lock_guard<std::mutex> lock(cfg_mu);
            const auto now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                                    std::chrono::system_clock::now().time_since_epoch())
                                    .count();
            return config_verifier.verify_and_apply(
                env, now_ms, [&](const uav_edge::domain::EdgeRuntimeConfig& cfg) {
                  store.update_policy(uav_edge::domain::StorePolicyConfig{
                      .max_frames = static_cast<std::size_t>(cfg.max_buffer_frames),
                      .max_bytes = static_cast<std::size_t>(cfg.max_buffer_bytes),
                  });
                  if (uplink_ptr != nullptr) {
                    uplink_ptr->set_heartbeat_timeout_ms(cfg.heartbeat_timeout_ms);
                  }
                  if (mavlink.is_connected()) {
                    (void)mavlink.request_data_stream(static_cast<std::uint16_t>(cfg.telemetry_hz));
                  }
                  return true;
                });
          },
      .on_gcs_heartbeat = [&]() { (void)mavlink.send_gcs_heartbeat(true); },
      .read_rss_bytes = []() { return uav_edge::observability::read_process_rss_bytes(); },
      .read_active_config_version =
          [&]() {
            std::lock_guard<std::mutex> lock(cfg_mu);
            return config_verifier.active_config().version;
          },
  };

  uav_edge::rpc::GrpcUplinkConfig uplink_cfg{
      .target = grpc_target,
      .uav_id = uav_id,
      .session_id = session_id,
      .tls_ca_path = tls_ca,
      .tls_cert_path = tls_cert,
      .tls_key_path = tls_key,
      .allow_insecure_dev = allow_insecure,
      .heartbeat_timeout_ms = hb_timeout_ms,
  };
  uav_edge::rpc::GrpcUplinkClient uplink(uplink_cfg, store, std::move(handlers));
  uplink_ptr = &uplink;

  uav_edge::observability::MetricsServer metrics_server(metrics_host, metrics_port, [&]() {
    std::uint32_t cfg_ver = 1;
    {
      std::lock_guard<std::mutex> lock(cfg_mu);
      cfg_ver = config_verifier.active_config().version;
    }
    return uav_edge::observability::EdgeMetricsSnapshot{
        .store_depth = store.depth(),
        .evicted_total = store.evicted_total(),
        .replayed_total = uplink.replayed_total(),
        .mavlink_rx_total = mavlink.mavlink_rx_total(),
        .grpc_reconnects_total = uplink.reconnects_total(),
        .rss_bytes = uav_edge::observability::read_process_rss_bytes(),
        .active_config_version = cfg_ver,
        .uplink_connected = uplink.is_healthy(),
        .mavlink_connected = mavlink.is_connected(),
    };
  });

  if (!metrics_server.start()) {
    std::cerr << "[edge-agent] Failed to bind metrics server on " << metrics_host << ":"
              << metrics_port << "\n";
    return 1;
  }

  uplink.start();

  // Supervision loop: keep MAVLink connected to SITL and gate GCS heartbeats on uplink health.
  while (!g_shutdown_requested.load()) {
    if (!mavlink.is_connected()) {
      if (mavlink.connect(/*wait_for_heartbeat=*/true)) {
        std::cout << "[edge-agent] Connected to MAVLink autopilot sysid="
                  << static_cast<int>(mavlink.target_system()) << "\n";
      }
    } else {
      // Forward GCS heartbeat ONLY while gRPC uplink to c2-core is healthy.
      (void)mavlink.send_gcs_heartbeat(uplink.is_healthy());
    }

    for (int i = 0; i < 10 && !g_shutdown_requested.load(); ++i) {
      std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
  }

  std::cout << "[edge-agent] Shutting down cleanly...\n";
  uplink.stop();
  mavlink.disconnect();
  metrics_server.stop();
  return 0;
}
