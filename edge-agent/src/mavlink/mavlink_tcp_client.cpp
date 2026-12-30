#include "mavlink/mavlink_tcp_client.hpp"

#include <ardupilotmega/mavlink.h>
#include <arpa/inet.h>
#include <fcntl.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstring>
#include <utility>

namespace uav_edge::mavlink {

namespace {

std::int64_t now_utc_ms() noexcept {
  return std::chrono::duration_cast<std::chrono::milliseconds>(
             std::chrono::system_clock::now().time_since_epoch())
      .count();
}

std::int64_t now_steady_ns() noexcept {
  return std::chrono::duration_cast<std::chrono::nanoseconds>(
             std::chrono::steady_clock::now().time_since_epoch())
      .count();
}

double round_to(double value, double factor) noexcept {
  return std::round(value * factor) / factor;
}

std::string copter_mode_to_string(std::uint32_t custom_mode) {
  switch (custom_mode) {
    case COPTER_MODE_STABILIZE:
      return "STABILIZE";
    case COPTER_MODE_ACRO:
      return "ACRO";
    case COPTER_MODE_ALT_HOLD:
      return "ALT_HOLD";
    case COPTER_MODE_AUTO:
      return "AUTO";
    case COPTER_MODE_GUIDED:
      return "GUIDED";
    case COPTER_MODE_LOITER:
      return "LOITER";
    case COPTER_MODE_RTL:
      return "RTL";
    case COPTER_MODE_CIRCLE:
      return "CIRCLE";
    case COPTER_MODE_LAND:
      return "LAND";
    case COPTER_MODE_DRIFT:
      return "DRIFT";
    case COPTER_MODE_SPORT:
      return "SPORT";
    case COPTER_MODE_POSHOLD:
      return "POSHOLD";
    case COPTER_MODE_BRAKE:
      return "BRAKE";
    case COPTER_MODE_SMART_RTL:
      return "SMART_RTL";
    default:
      return "MODE_" + std::to_string(custom_mode);
  }
}

struct AddrInfoDeleter {
  void operator()(addrinfo* info) const noexcept {
    if (info != nullptr) {
      ::freeaddrinfo(info);
    }
  }
};

using UniqueAddrInfo = std::unique_ptr<addrinfo, AddrInfoDeleter>;

UniqueFd connect_tcp_with_timeout(const std::string& host, std::uint16_t port, int timeout_ms) {
  addrinfo hints{};
  hints.ai_family = AF_UNSPEC;
  hints.ai_socktype = SOCK_STREAM;

  addrinfo* raw_result = nullptr;
  const std::string port_str = std::to_string(port);
  if (::getaddrinfo(host.c_str(), port_str.c_str(), &hints, &raw_result) != 0) {
    return UniqueFd{};
  }
  const UniqueAddrInfo res(raw_result);

  for (const addrinfo* p = res.get(); p != nullptr; p = p->ai_next) {
    UniqueFd fd(
        ::socket(p->ai_family, p->ai_socktype | SOCK_NONBLOCK | SOCK_CLOEXEC, p->ai_protocol));
    if (!fd.valid()) {
      continue;
    }

    int nodelay = 1;
    (void)::setsockopt(fd.get(), IPPROTO_TCP, TCP_NODELAY, &nodelay, sizeof(nodelay));

    const int rc = ::connect(fd.get(), p->ai_addr, p->ai_addrlen);
    if (rc == 0) {
      const int flags = ::fcntl(fd.get(), F_GETFL, 0);
      if (flags >= 0) {
        (void)::fcntl(fd.get(), F_SETFL, flags & ~O_NONBLOCK);
      }
      return fd;
    }

    if (errno == EINPROGRESS) {
      pollfd pfd{};
      pfd.fd = fd.get();
      pfd.events = POLLOUT;
      const int poll_rc = ::poll(&pfd, 1, timeout_ms);
      if (poll_rc > 0 && ((pfd.revents & POLLOUT) != 0)) {
        int so_error = 0;
        socklen_t len = sizeof(so_error);
        if (::getsockopt(fd.get(), SOL_SOCKET, SO_ERROR, &so_error, &len) == 0 && so_error == 0) {
          const int flags = ::fcntl(fd.get(), F_GETFL, 0);
          if (flags >= 0) {
            (void)::fcntl(fd.get(), F_SETFL, flags & ~O_NONBLOCK);
          }
          timeval snd_tv{};
          snd_tv.tv_sec = std::max(1, timeout_ms / 1000);
          snd_tv.tv_usec = 0;
          (void)::setsockopt(fd.get(), SOL_SOCKET, SO_SNDTIMEO, &snd_tv, sizeof(snd_tv));
          return fd;
        }
      }
    }
  }
  return UniqueFd{};
}

std::vector<std::uint8_t> serialize_mavlink_msg(const mavlink_message_t& msg) {
  std::array<std::uint8_t, MAVLINK_MAX_PACKET_LEN> buf{};
  const std::uint16_t len = mavlink_msg_to_send_buffer(buf.data(), &msg);
  return {buf.begin(), buf.begin() + len};
}

}  // namespace

UniqueFd::~UniqueFd() noexcept {
  reset();
}

UniqueFd::UniqueFd(UniqueFd&& other) noexcept : fd_(other.fd_) {
  other.fd_ = -1;
}

UniqueFd& UniqueFd::operator=(UniqueFd&& other) noexcept {
  if (this != &other) {
    reset(other.fd_);
    other.fd_ = -1;
  }
  return *this;
}

void UniqueFd::reset(int new_fd) noexcept {
  if (fd_ >= 0) {
    ::close(fd_);
  }
  fd_ = new_fd;
}

MavlinkTcpClient::MavlinkTcpClient(MavlinkClientConfig config, TelemetryCallback on_telemetry)
    : config_(std::move(config)),
      on_telemetry_(std::move(on_telemetry)),
      target_system_(config_.target_system),
      target_component_(config_.target_component) {}

MavlinkTcpClient::~MavlinkTcpClient() {
  disconnect();
}

bool MavlinkTcpClient::connect(bool wait_for_heartbeat) {
  disconnect();

  UniqueFd fd = connect_tcp_with_timeout(config_.host, config_.port, config_.connect_timeout_ms);
  if (!fd.valid()) {
    return false;
  }

  {
    std::lock_guard<std::mutex> lock(state_mutex_);
    autopilot_discovered_ = false;
    cmd_acks_.clear();
    mission_requests_.clear();
    mission_ack_received_ = false;
  }

  {
    std::lock_guard<std::mutex> lock(write_mutex_);
    sock_ = std::move(fd);
    connected_.store(true);
  }

  rx_thread_ = std::jthread([this](std::stop_token st) { rx_loop(std::move(st)); });

  if (wait_for_heartbeat) {
    std::unique_lock<std::mutex> lock(state_mutex_);
    const bool got_hb =
        heartbeat_cv_.wait_for(lock, std::chrono::milliseconds(config_.connect_timeout_ms),
                               [this]() { return autopilot_discovered_ || !connected_.load(); });
    if (!got_hb || !autopilot_discovered_) {
      lock.unlock();
      disconnect();
      return false;
    }
  }

  (void)request_data_stream(config_.telemetry_hz);
  send_param_set_fs_gcs_enable();
  return true;
}

void MavlinkTcpClient::disconnect() noexcept {
  connected_.store(false);
  if (rx_thread_.joinable()) {
    rx_thread_.request_stop();
    {
      std::lock_guard<std::mutex> lock(write_mutex_);
      if (sock_.valid()) {
        ::shutdown(sock_.get(), SHUT_RDWR);
      }
    }
    rx_thread_.join();
  }
  {
    std::lock_guard<std::mutex> lock(write_mutex_);
    sock_.reset();
  }
  heartbeat_cv_.notify_all();
  armed_cv_.notify_all();
  ack_cv_.notify_all();
  mission_cv_.notify_all();
}

void MavlinkTcpClient::rx_loop(std::stop_token stop_token) {
  std::array<std::uint8_t, 4096> rx_buf{};

  while (!stop_token.stop_requested() && connected_.load()) {
    int fd_snapshot = -1;
    {
      std::lock_guard<std::mutex> lock(write_mutex_);
      fd_snapshot = sock_.get();
    }
    if (fd_snapshot < 0) {
      break;
    }

    pollfd pfd{};
    pfd.fd = fd_snapshot;
    pfd.events = POLLIN;
    const int poll_rc = ::poll(&pfd, 1, 100);
    if (poll_rc < 0) {
      if (errno == EINTR) {
        continue;
      }
      break;
    }
    if (poll_rc == 0) {
      continue;
    }
    if ((pfd.revents & (POLLERR | POLLHUP | POLLNVAL)) != 0 && (pfd.revents & POLLIN) == 0) {
      break;
    }

    const ssize_t n = ::recv(fd_snapshot, rx_buf.data(), rx_buf.size(), 0);
    if (n <= 0) {
      if (n < 0 && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)) {
        continue;
      }
      break;
    }

    handle_rx_bytes(std::span<const std::uint8_t>(rx_buf.data(), static_cast<std::size_t>(n)));
  }

  connected_.store(false);
  heartbeat_cv_.notify_all();
  armed_cv_.notify_all();
  ack_cv_.notify_all();
  mission_cv_.notify_all();
}

void MavlinkTcpClient::handle_rx_bytes(std::span<const std::uint8_t> bytes) {
  mavlink_message_t msg{};
  mavlink_status_t status{};

  for (const std::uint8_t byte : bytes) {
    if (mavlink_parse_char(MAVLINK_COMM_0, byte, &msg, &status) == 0) {
      continue;
    }

    mavlink_rx_total_.fetch_add(1U);

    switch (msg.msgid) {
      case MAVLINK_MSG_ID_HEARTBEAT: {
        mavlink_heartbeat_t hb{};
        mavlink_msg_heartbeat_decode(&msg, &hb);
        if (hb.type == MAV_TYPE_GCS) {
          break;
        }
        bool notify_hb = false;
        bool notify_armed = false;
        {
          std::lock_guard<std::mutex> lock(state_mutex_);
          const auto src_sysid = static_cast<std::uint8_t>(msg.sysid);
          const auto src_compid = static_cast<std::uint8_t>(msg.compid);
          if (!autopilot_discovered_) {
            target_system_.store(src_sysid);
            target_component_.store(src_compid);
            autopilot_discovered_ = true;
            notify_hb = true;
          }
          if (src_sysid != target_system_.load()) {
            break;
          }
          armed_ = (hb.base_mode & MAV_MODE_FLAG_SAFETY_ARMED) != 0;
          notify_armed = armed_;
          flight_mode_ = copter_mode_to_string(hb.custom_mode);
        }
        if (notify_hb) {
          heartbeat_cv_.notify_all();
        }
        if (notify_armed) {
          armed_cv_.notify_all();
        }
        break;
      }

      case MAVLINK_MSG_ID_COMMAND_ACK: {
        mavlink_command_ack_t ack{};
        mavlink_msg_command_ack_decode(&msg, &ack);
        {
          std::lock_guard<std::mutex> lock(state_mutex_);
          cmd_acks_[ack.command] = ack.result;
        }
        ack_cv_.notify_all();
        break;
      }

      case MAVLINK_MSG_ID_MISSION_REQUEST: {
        mavlink_mission_request_t req{};
        mavlink_msg_mission_request_decode(&msg, &req);
        {
          std::lock_guard<std::mutex> lock(state_mutex_);
          mission_requests_.push_back(MissionRequestItem{.is_int = false, .seq = req.seq});
        }
        mission_cv_.notify_all();
        break;
      }

      case MAVLINK_MSG_ID_MISSION_REQUEST_INT: {
        mavlink_mission_request_int_t req{};
        mavlink_msg_mission_request_int_decode(&msg, &req);
        {
          std::lock_guard<std::mutex> lock(state_mutex_);
          mission_requests_.push_back(MissionRequestItem{.is_int = true, .seq = req.seq});
        }
        mission_cv_.notify_all();
        break;
      }

      case MAVLINK_MSG_ID_MISSION_ACK: {
        mavlink_mission_ack_t ack{};
        mavlink_msg_mission_ack_decode(&msg, &ack);
        {
          std::lock_guard<std::mutex> lock(state_mutex_);
          mission_ack_type_ = ack.type;
          mission_ack_received_ = true;
        }
        mission_cv_.notify_all();
        break;
      }

      case MAVLINK_MSG_ID_TIMESYNC: {
        mavlink_timesync_t ts{};
        mavlink_msg_timesync_decode(&msg, &ts);
        if (ts.tc1 != 0 && ts.ts1 > 0) {
          const std::int64_t rtt_ns = now_steady_ns() - ts.ts1;
          if (rtt_ns >= 0 && rtt_ns < 10'000'000'000LL) {
            std::lock_guard<std::mutex> lock(state_mutex_);
            measured_rtt_ms_ = round_to(static_cast<double>(rtt_ns) / 1'000'000.0, 100.0);
          }
        }
        break;
      }

      case MAVLINK_MSG_ID_RADIO_STATUS: {
        mavlink_radio_status_t radio{};
        mavlink_msg_radio_status_decode(&msg, &radio);
        std::lock_guard<std::mutex> lock(state_mutex_);
        if (radio.rssi < 255U) {
          rssi_dbm_ = round_to((static_cast<double>(radio.rssi) / 1.9) - 127.0, 10.0);
        }
        if (radio.noise < 255U) {
          noise_dbm_ = round_to((static_cast<double>(radio.noise) / 1.9) - 127.0, 10.0);
        }
        break;
      }

      case MAVLINK_MSG_ID_SYS_STATUS: {
        mavlink_sys_status_t sys{};
        mavlink_msg_sys_status_decode(&msg, &sys);
        if (sys.battery_remaining >= 0) {
          std::lock_guard<std::mutex> lock(state_mutex_);
          battery_pct_ = static_cast<double>(sys.battery_remaining);
        }
        break;
      }

      case MAVLINK_MSG_ID_VFR_HUD: {
        mavlink_vfr_hud_t vfr{};
        mavlink_msg_vfr_hud_decode(&msg, &vfr);
        std::lock_guard<std::mutex> lock(state_mutex_);
        groundspeed_ms_ = std::max(0.0, static_cast<double>(vfr.groundspeed));
        heading_deg_ = std::fmod(std::fmod(static_cast<double>(vfr.heading), 360.0) + 360.0, 360.0);
        break;
      }

      case MAVLINK_MSG_ID_GLOBAL_POSITION_INT: {
        mavlink_global_position_int_t pos{};
        mavlink_msg_global_position_int_decode(&msg, &pos);

        TelemetrySample sample;
        {
          std::lock_guard<std::mutex> lock(state_mutex_);
          lat_ = static_cast<double>(pos.lat) / 1e7;
          lon_ = static_cast<double>(pos.lon) / 1e7;
          alt_rel_m_ = std::max(-50.0, static_cast<double>(pos.relative_alt) / 1000.0);

          sample.seq_id = seq_id_.fetch_add(1U) + 1U;
          sample.session_id = config_.session_id;
          sample.timestamp_utc_ms = now_utc_ms();
          sample.uav_id = config_.uav_id;
          sample.lat = round_to(lat_, 1'000'000.0);
          sample.lon = round_to(lon_, 1'000'000.0);
          sample.alt_rel_m = round_to(alt_rel_m_, 100.0);
          sample.groundspeed_ms = round_to(groundspeed_ms_, 100.0);
          sample.heading_deg = round_to(heading_deg_, 10.0);
          sample.battery_pct = round_to(battery_pct_, 10.0);
          sample.flight_mode = flight_mode_;
          sample.armed = armed_;
          sample.replayed = false;
          sample.rssi_dbm = rssi_dbm_;
          sample.noise_dbm = noise_dbm_;
          sample.measured_rtt_ms = measured_rtt_ms_;
        }

        if (on_telemetry_) {
          on_telemetry_(sample);
        }
        break;
      }

      default:
        break;
    }
  }
}

bool MavlinkTcpClient::send_raw_locked(std::span<const std::uint8_t> bytes) {
  if (!sock_.valid() || !connected_.load()) {
    return false;
  }
  std::size_t total_sent = 0;
  while (total_sent < bytes.size()) {
    const ssize_t sent =
        ::send(sock_.get(), bytes.data() + total_sent, bytes.size() - total_sent, MSG_NOSIGNAL);
    if (sent <= 0) {
      if (sent < 0 && errno == EINTR) {
        continue;
      }
      return false;
    }
    total_sent += static_cast<std::size_t>(sent);
  }
  return true;
}

bool MavlinkTcpClient::send_frame(std::span<const std::uint8_t> bytes) {
  std::lock_guard<std::mutex> lock(write_mutex_);
  return send_raw_locked(bytes);
}

bool MavlinkTcpClient::send_gcs_heartbeat(bool uplink_healthy) {
  if (!uplink_healthy || !connected_.load()) {
    return false;
  }

  mavlink_message_t hb_msg{};
  mavlink_msg_heartbeat_pack(config_.source_system, config_.source_component, &hb_msg, MAV_TYPE_GCS,
                             MAV_AUTOPILOT_INVALID, 0, 0, MAV_STATE_ACTIVE);
  const auto hb_bytes = serialize_mavlink_msg(hb_msg);

  std::lock_guard<std::mutex> lock(write_mutex_);
  if (!send_raw_locked(hb_bytes)) {
    return false;
  }

  const std::int64_t now_ns = now_steady_ns();
  const std::int64_t prev_ns = last_timesync_ns_.load();
  if (now_ns - prev_ns >= 1'000'000'000LL) {
    last_timesync_ns_.store(now_ns);
    mavlink_message_t ts_msg{};
    mavlink_msg_timesync_pack(config_.source_system, config_.source_component, &ts_msg, 0, now_ns,
                              target_system_.load(), target_component_.load());
    const auto ts_bytes = serialize_mavlink_msg(ts_msg);
    (void)send_raw_locked(ts_bytes);
  }
  return true;
}

bool MavlinkTcpClient::request_data_stream(std::uint16_t rate_hz) {
  mavlink_message_t msg{};
  mavlink_msg_request_data_stream_pack(config_.source_system, config_.source_component, &msg,
                                       target_system_.load(), target_component_.load(),
                                       MAV_DATA_STREAM_ALL, rate_hz, 1);
  return send_frame(serialize_mavlink_msg(msg));
}

void MavlinkTcpClient::send_param_set_fs_gcs_enable() {
  std::array<char, 16> param_id{};
  constexpr std::string_view kParam = "FS_GCS_ENABLE";
  std::copy(kParam.begin(), kParam.end(), param_id.begin());

  mavlink_message_t msg{};
  mavlink_msg_param_set_pack(config_.source_system, config_.source_component, &msg,
                             target_system_.load(), target_component_.load(), param_id.data(), 1.0F,
                             MAV_PARAM_TYPE_INT8);
  (void)send_frame(serialize_mavlink_msg(msg));
}

CommandResult MavlinkTcpClient::send_command_long_and_wait_ack(std::uint16_t command_id, float p1,
                                                               float p2, float p3, float p4,
                                                               float p5, float p6, float p7) {
  if (!connected_.load()) {
    return CommandResult{.accepted = false, .detail = "MAVLink TCP client is disconnected"};
  }

  {
    std::lock_guard<std::mutex> lock(state_mutex_);
    cmd_acks_.erase(command_id);
  }

  mavlink_message_t msg{};
  mavlink_msg_command_long_pack(config_.source_system, config_.source_component, &msg,
                                target_system_.load(), target_component_.load(), command_id, 0, p1,
                                p2, p3, p4, p5, p6, p7);

  if (!send_frame(serialize_mavlink_msg(msg))) {
    return CommandResult{.accepted = false, .detail = "Failed writing MAVLink COMMAND_LONG"};
  }

  std::unique_lock<std::mutex> lock(state_mutex_);
  const bool got_ack = ack_cv_.wait_for(
      lock, std::chrono::milliseconds(config_.ack_timeout_ms),
      [this, command_id]() { return cmd_acks_.contains(command_id) || !connected_.load(); });

  if (!got_ack || !cmd_acks_.contains(command_id)) {
    return CommandResult{
        .accepted = false,
        .detail = "Timed out waiting for COMMAND_ACK for cmd=" + std::to_string(command_id),
    };
  }

  const std::uint8_t result = cmd_acks_[command_id];
  cmd_acks_.erase(command_id);
  if (result == MAV_RESULT_ACCEPTED || result == MAV_RESULT_IN_PROGRESS) {
    return CommandResult{
        .accepted = true,
        .detail = "COMMAND_ACK accepted (cmd=" + std::to_string(command_id) + ")",
    };
  }

  return CommandResult{
      .accepted = false,
      .detail = "MAVLink command " + std::to_string(command_id) +
                " rejected (result=" + std::to_string(result) + ")",
  };
}

CommandResult MavlinkTcpClient::set_copter_mode(std::uint32_t custom_mode, const char* mode_name) {
  auto res = send_command_long_and_wait_ack(MAV_CMD_DO_SET_MODE,
                                            static_cast<float>(MAV_MODE_FLAG_CUSTOM_MODE_ENABLED),
                                            static_cast<float>(custom_mode));
  if (res.accepted) {
    res.detail = std::string("Flight mode set to ") + mode_name;
  }
  return res;
}

CommandResult MavlinkTcpClient::arm() {
  const auto mode_res = set_copter_mode(COPTER_MODE_GUIDED, "GUIDED");
  if (!mode_res.accepted) {
    return mode_res;
  }
  return send_command_long_and_wait_ack(MAV_CMD_COMPONENT_ARM_DISARM, 1.0F);
}

CommandResult MavlinkTcpClient::takeoff(double alt_m) {
  const auto arm_res = arm();
  if (!arm_res.accepted) {
    return arm_res;
  }

  {
    std::unique_lock<std::mutex> lock(state_mutex_);
    if (!armed_) {
      armed_cv_.wait_for(lock, std::chrono::milliseconds(1500),
                         [this]() { return armed_ || !connected_.load(); });
    }
  }

  return send_command_long_and_wait_ack(MAV_CMD_NAV_TAKEOFF, 0.0F, 0.0F, 0.0F, 0.0F, 0.0F, 0.0F,
                                        static_cast<float>(alt_m));
}

CommandResult MavlinkTcpClient::upload_mission(std::span<const Waypoint> waypoints,
                                               bool auto_start) {
  if (!connected_.load()) {
    return CommandResult{.accepted = false, .detail = "MAVLink TCP client is disconnected"};
  }
  if (waypoints.empty()) {
    return CommandResult{.accepted = false, .detail = "Mission waypoint list is empty"};
  }

  // ArduPilot Copter expects seq=0 to be Home; executable waypoints start at seq=1.
  std::vector<Waypoint> items;
  items.reserve(waypoints.size() + 1U);
  {
    std::lock_guard<std::mutex> lock(state_mutex_);
    const double home_lat = (lat_ != 0.0) ? lat_ : waypoints[0].lat;
    const double home_lon = (lon_ != 0.0) ? lon_ : waypoints[0].lon;
    items.push_back(Waypoint{.lat = home_lat, .lon = home_lon, .alt_m = 0.0, .speed_ms = 0.0});
    mission_requests_.clear();
    mission_ack_received_ = false;
    mission_ack_type_ = 0;
  }
  for (const auto& wp : waypoints) {
    items.push_back(wp);
  }

  {
    mavlink_message_t count_msg{};
    mavlink_msg_mission_count_pack(config_.source_system, config_.source_component, &count_msg,
                                   target_system_.load(), target_component_.load(),
                                   static_cast<std::uint16_t>(items.size()),
                                   MAV_MISSION_TYPE_MISSION, 0);
    if (!send_frame(serialize_mavlink_msg(count_msg))) {
      return CommandResult{.accepted = false, .detail = "Failed sending MISSION_COUNT"};
    }
  }

  const auto deadline =
      std::chrono::steady_clock::now() + std::chrono::milliseconds(config_.mission_timeout_ms);

  while (true) {
    MissionRequestItem req{};
    bool has_req = false;
    {
      std::unique_lock<std::mutex> lock(state_mutex_);
      mission_cv_.wait_until(lock, deadline, [this]() {
        return mission_ack_received_ || !mission_requests_.empty() || !connected_.load();
      });

      if (mission_ack_received_) {
        if (mission_ack_type_ != MAV_MISSION_ACCEPTED) {
          return CommandResult{
              .accepted = false,
              .detail = "ArduPilot rejected mission upload (MISSION_ACK=" +
                        std::to_string(mission_ack_type_) + ")",
          };
        }
        break;
      }

      if (!connected_.load()) {
        return CommandResult{.accepted = false, .detail = "Disconnected during mission upload"};
      }

      if (mission_requests_.empty()) {
        return CommandResult{
            .accepted = false,
            .detail = "Timed out waiting for ArduPilot MISSION_ACK",
        };
      }

      req = mission_requests_.front();
      mission_requests_.pop_front();
      has_req = true;
    }

    if (has_req && req.seq < items.size()) {
      const Waypoint& wp = items[req.seq];
      mavlink_message_t item_msg{};
      if (req.is_int) {
        mavlink_msg_mission_item_int_pack(
            config_.source_system, config_.source_component, &item_msg, target_system_.load(),
            target_component_.load(), req.seq, MAV_FRAME_GLOBAL_RELATIVE_ALT_INT,
            MAV_CMD_NAV_WAYPOINT, 0, 1, 0.0F, 0.0F, 0.0F, 0.0F,
            static_cast<std::int32_t>(std::llround(wp.lat * 1e7)),
            static_cast<std::int32_t>(std::llround(wp.lon * 1e7)), static_cast<float>(wp.alt_m),
            MAV_MISSION_TYPE_MISSION);
      } else {
        mavlink_msg_mission_item_pack(
            config_.source_system, config_.source_component, &item_msg, target_system_.load(),
            target_component_.load(), req.seq, MAV_FRAME_GLOBAL_RELATIVE_ALT, MAV_CMD_NAV_WAYPOINT,
            0, 1, 0.0F, 0.0F, 0.0F, 0.0F, static_cast<float>(wp.lat), static_cast<float>(wp.lon),
            static_cast<float>(wp.alt_m), MAV_MISSION_TYPE_MISSION);
      }
      if (!send_frame(serialize_mavlink_msg(item_msg))) {
        return CommandResult{.accepted = false, .detail = "Failed sending MISSION_ITEM"};
      }
    }
  }

  if (auto_start) {
    const auto mode_res = set_copter_mode(COPTER_MODE_AUTO, "AUTO");
    if (!mode_res.accepted) {
      return mode_res;
    }
    const auto start_res = send_command_long_and_wait_ack(MAV_CMD_MISSION_START, 1.0F,
                                                          static_cast<float>(waypoints.size()));
    if (!start_res.accepted) {
      return start_res;
    }
  }

  return CommandResult{
      .accepted = true,
      .detail = "Uploaded " + std::to_string(waypoints.size()) + " waypoints (MISSION_ACK=0)",
  };
}

CommandResult MavlinkTcpClient::return_to_launch() {
  return set_copter_mode(COPTER_MODE_RTL, "RTL");
}

}  // namespace uav_edge::mavlink
