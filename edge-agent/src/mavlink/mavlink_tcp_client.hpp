#pragma once

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <functional>
#include <mutex>
#include <optional>
#include <span>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

namespace uav_edge::mavlink {

struct TelemetrySample {
  std::uint64_t seq_id = 0;
  std::string session_id;
  std::int64_t timestamp_utc_ms = 0;
  std::string uav_id;
  double lat = 0.0;
  double lon = 0.0;
  double alt_rel_m = 0.0;
  double groundspeed_ms = 0.0;
  double heading_deg = 0.0;
  double battery_pct = 100.0;
  std::string flight_mode = "UNKNOWN";
  bool armed = false;
  bool replayed = false;
  std::optional<double> rssi_dbm;
  std::optional<double> noise_dbm;
  std::optional<double> measured_rtt_ms;
};

struct Waypoint {
  double lat = 0.0;
  double lon = 0.0;
  double alt_m = 30.0;
  double speed_ms = 10.0;
};

struct CommandResult {
  bool accepted = false;
  std::string detail;
};

struct MavlinkClientConfig {
  std::string host = "sitl";
  std::uint16_t port = 5760;
  std::string uav_id = "uav-alpha-01";
  std::string session_id = "edge-session-1";
  std::uint8_t source_system = 254;
  std::uint8_t source_component = 190;
  std::uint8_t target_system = 1;
  std::uint8_t target_component = 1;
  int connect_timeout_ms = 3000;
  int ack_timeout_ms = 3000;
  int mission_timeout_ms = 10000;
  std::uint16_t telemetry_hz = 10;
};

// Move-only RAII wrapper for POSIX socket file descriptors.
class UniqueFd {
 public:
  UniqueFd() noexcept = default;
  explicit UniqueFd(int fd) noexcept : fd_(fd) {}
  ~UniqueFd() noexcept;

  UniqueFd(const UniqueFd&) = delete;
  UniqueFd& operator=(const UniqueFd&) = delete;

  UniqueFd(UniqueFd&& other) noexcept;
  UniqueFd& operator=(UniqueFd&& other) noexcept;

  void reset(int new_fd = -1) noexcept;
  [[nodiscard]] int get() const noexcept {
    return fd_;
  }
  [[nodiscard]] bool valid() const noexcept {
    return fd_ >= 0;
  }

 private:
  int fd_ = -1;
};

// RAII MAVLink 2 TCP client bridging ArduPilot SITL/Autopilot over TCP.
// Uses a dedicated receive std::jthread to prevent recv contention during command/mission
// handshakes and gates outgoing GCS heartbeats on uplink health so onboard FAILSAFE_RTL fires
// authentically during real RF blackouts.
class MavlinkTcpClient {
 public:
  using TelemetryCallback = std::function<void(const TelemetrySample&)>;

  explicit MavlinkTcpClient(MavlinkClientConfig config, TelemetryCallback on_telemetry = {});
  ~MavlinkTcpClient();

  MavlinkTcpClient(const MavlinkTcpClient&) = delete;
  MavlinkTcpClient& operator=(const MavlinkTcpClient&) = delete;
  MavlinkTcpClient(MavlinkTcpClient&&) = delete;
  MavlinkTcpClient& operator=(MavlinkTcpClient&&) = delete;

  // Opens TCP connection, starts background RX loop, waits for autopilot heartbeat (if
  // wait_for_heartbeat is true), and configures 10Hz data stream + FS_GCS_ENABLE=1.
  [[nodiscard]] bool connect(bool wait_for_heartbeat = true);

  // Stops RX loop and closes socket cleanly.
  void disconnect() noexcept;

  [[nodiscard]] bool is_connected() const noexcept {
    return connected_.load();
  }

  // Forwards GCS heartbeat (and 1Hz TIMESYNC probe) to ArduPilot ONLY while uplink_healthy is true.
  // Returns true if transmitted, false if gated or disconnected.
  [[nodiscard]] bool send_gcs_heartbeat(bool uplink_healthy);

  [[nodiscard]] bool request_data_stream(std::uint16_t rate_hz);
  [[nodiscard]] CommandResult arm();
  [[nodiscard]] CommandResult takeoff(double alt_m);
  [[nodiscard]] CommandResult upload_mission(std::span<const Waypoint> waypoints,
                                             bool auto_start = true);
  [[nodiscard]] CommandResult return_to_launch();

  [[nodiscard]] std::uint64_t mavlink_rx_total() const noexcept {
    return mavlink_rx_total_.load();
  }
  [[nodiscard]] std::uint64_t telemetry_frames_emitted() const noexcept {
    return seq_id_.load();
  }
  [[nodiscard]] std::uint8_t target_system() const noexcept {
    return target_system_.load();
  }
  [[nodiscard]] std::uint8_t target_component() const noexcept {
    return target_component_.load();
  }

 private:
  struct MissionRequestItem {
    bool is_int = true;
    std::uint16_t seq = 0;
  };

  void rx_loop(std::stop_token stop_token);
  void handle_rx_bytes(std::span<const std::uint8_t> bytes);
  [[nodiscard]] bool send_raw_locked(std::span<const std::uint8_t> bytes);
  [[nodiscard]] bool send_frame(std::span<const std::uint8_t> bytes);
  [[nodiscard]] CommandResult send_command_long_and_wait_ack(std::uint16_t command_id,
                                                             float p1 = 0.0F, float p2 = 0.0F,
                                                             float p3 = 0.0F, float p4 = 0.0F,
                                                             float p5 = 0.0F, float p6 = 0.0F,
                                                             float p7 = 0.0F);
  [[nodiscard]] CommandResult set_copter_mode(std::uint32_t custom_mode, const char* mode_name);
  void send_param_set_fs_gcs_enable();

  MavlinkClientConfig config_;
  TelemetryCallback on_telemetry_;

  mutable std::mutex write_mutex_;
  UniqueFd sock_;
  std::atomic<bool> connected_{false};
  std::jthread rx_thread_;

  std::atomic<std::uint8_t> target_system_;
  std::atomic<std::uint8_t> target_component_;
  std::atomic<std::uint64_t> seq_id_{0};
  std::atomic<std::uint64_t> mavlink_rx_total_{0};
  std::atomic<std::int64_t> last_timesync_ns_{0};

  // Telemetry & handshake synchronization state
  mutable std::mutex state_mutex_;
  std::condition_variable heartbeat_cv_;
  std::condition_variable armed_cv_;
  std::condition_variable ack_cv_;
  std::condition_variable mission_cv_;

  bool autopilot_discovered_ = false;
  double lat_ = 0.0;
  double lon_ = 0.0;
  double alt_rel_m_ = 0.0;
  double groundspeed_ms_ = 0.0;
  double heading_deg_ = 0.0;
  double battery_pct_ = 100.0;
  std::string flight_mode_ = "UNKNOWN";
  bool armed_ = false;
  std::optional<double> rssi_dbm_;
  std::optional<double> noise_dbm_;
  std::optional<double> measured_rtt_ms_;

  std::unordered_map<std::uint16_t, std::uint8_t> cmd_acks_;
  std::deque<MissionRequestItem> mission_requests_;
  bool mission_ack_received_ = false;
  std::uint8_t mission_ack_type_ = 0;
};

}  // namespace uav_edge::mavlink
