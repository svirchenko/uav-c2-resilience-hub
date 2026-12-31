#include "mavlink/mavlink_tcp_client.hpp"

#include <ardupilotmega/mavlink.h>
#include <arpa/inet.h>
#include <gtest/gtest.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <array>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <mutex>
#include <thread>
#include <vector>

namespace uav_edge::mavlink {
namespace {

class MockSitlTcpServer {
 public:
  MockSitlTcpServer() {
    listen_fd_.reset(::socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0));
    EXPECT_TRUE(listen_fd_.valid());

    int reuse = 1;
    (void)::setsockopt(listen_fd_.get(), SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse));

    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = 0;  // Ephemeral port
    EXPECT_EQ(::bind(listen_fd_.get(), reinterpret_cast<sockaddr*>(&addr), sizeof(addr)), 0);
    EXPECT_EQ(::listen(listen_fd_.get(), 2), 0);

    sockaddr_in bound{};
    socklen_t len = sizeof(bound);
    EXPECT_EQ(::getsockname(listen_fd_.get(), reinterpret_cast<sockaddr*>(&bound), &len), 0);
    port_ = ntohs(bound.sin_port);

    thread_ = std::jthread([this](std::stop_token st) { run(std::move(st)); });
  }

  ~MockSitlTcpServer() {
    thread_.request_stop();
    if (listen_fd_.valid()) {
      ::shutdown(listen_fd_.get(), SHUT_RDWR);
    }
    if (thread_.joinable()) {
      thread_.join();
    }
  }

  [[nodiscard]] std::uint16_t port() const noexcept {
    return port_;
  }
  [[nodiscard]] int gcs_heartbeats_received() const noexcept {
    return gcs_hb_count_.load();
  }
  [[nodiscard]] int mission_items_received() const noexcept {
    return mission_items_count_.load();
  }
  void set_reject_next_command(bool reject) noexcept {
    reject_next_cmd_.store(reject);
  }

  void send_telemetry_burst(bool armed, std::uint32_t copter_mode) {
    std::lock_guard<std::mutex> lock(client_mu_);
    if (!client_fd_.valid()) {
      return;
    }

    // 1. Echoed GCS heartbeat (must be ignored by client)
    mavlink_message_t gcs_echo{};
    mavlink_msg_heartbeat_pack(255, 190, &gcs_echo, MAV_TYPE_GCS, MAV_AUTOPILOT_INVALID, 0, 0,
                               MAV_STATE_ACTIVE);
    send_msg_locked(gcs_echo);

    // 2. Real autopilot heartbeat
    mavlink_message_t hb{};
    const std::uint8_t base_mode = static_cast<std::uint8_t>(
        MAV_MODE_FLAG_CUSTOM_MODE_ENABLED | (armed ? MAV_MODE_FLAG_SAFETY_ARMED : 0));
    mavlink_msg_heartbeat_pack(1, 1, &hb, MAV_TYPE_QUADROTOR, MAV_AUTOPILOT_ARDUPILOTMEGA,
                               base_mode, copter_mode, MAV_STATE_ACTIVE);
    send_msg_locked(hb);

    // 3. SYS_STATUS (battery 88%)
    mavlink_message_t sys{};
    mavlink_msg_sys_status_pack(1, 1, &sys, 0, 0, 0, 0, 12000, 100, 88, 0, 0, 0, 0, 0, 0, 0, 0, 0);
    send_msg_locked(sys);

    // 4. VFR_HUD (groundspeed 12.5 m/s, heading 90 deg)
    mavlink_message_t vfr{};
    mavlink_msg_vfr_hud_pack(1, 1, &vfr, 12.5F, 12.5F, 90, 50, 30.0F, 0.0F);
    send_msg_locked(vfr);

    // 5. RADIO_STATUS (rssi=190 -> -27.0 dBm, noise=38 -> -107.0 dBm)
    mavlink_message_t radio{};
    mavlink_msg_radio_status_pack(1, 1, &radio, 190, 190, 100, 38, 38, 0, 0);
    send_msg_locked(radio);

    // 6. GLOBAL_POSITION_INT (50.4501, 30.5234, alt_rel=30.5m)
    mavlink_message_t pos{};
    mavlink_msg_global_position_int_pack(1, 1, &pos, 1000, 504501000, 305234000, 130500, 30500, 0,
                                         0, 0, 9000);
    send_msg_locked(pos);
  }

 private:
  void send_msg_locked(const mavlink_message_t& msg) {
    if (!client_fd_.valid()) {
      return;
    }
    std::array<std::uint8_t, MAVLINK_MAX_PACKET_LEN> buf{};
    const std::uint16_t len = mavlink_msg_to_send_buffer(buf.data(), &msg);
    (void)::send(client_fd_.get(), buf.data(), len, MSG_NOSIGNAL);
  }

  void run(std::stop_token stop_token) {
    while (!stop_token.stop_requested()) {
      pollfd lpfd{.fd = listen_fd_.get(), .events = POLLIN, .revents = 0};
      if (::poll(&lpfd, 1, 50) <= 0) {
        continue;
      }

      UniqueFd accepted(::accept(listen_fd_.get(), nullptr, nullptr));
      if (!accepted.valid()) {
        continue;
      }

      {
        std::lock_guard<std::mutex> lock(client_mu_);
        client_fd_ = std::move(accepted);
        mavlink_message_t hb{};
        mavlink_msg_heartbeat_pack(1, 1, &hb, MAV_TYPE_QUADROTOR, MAV_AUTOPILOT_ARDUPILOTMEGA,
                                   MAV_MODE_FLAG_CUSTOM_MODE_ENABLED, COPTER_MODE_GUIDED,
                                   MAV_STATE_ACTIVE);
        send_msg_locked(hb);
      }

      mavlink_message_t msg{};
      mavlink_status_t status{};
      std::uint16_t expected_mission_count = 0;
      std::uint16_t next_mission_seq = 0;
      std::array<std::uint8_t, 2048> buf{};

      while (!stop_token.stop_requested()) {
        int fd = -1;
        {
          std::lock_guard<std::mutex> lock(client_mu_);
          fd = client_fd_.get();
        }
        if (fd < 0) {
          break;
        }
        pollfd cpfd{.fd = fd, .events = POLLIN, .revents = 0};
        const int prc = ::poll(&cpfd, 1, 50);
        if (prc <= 0) {
          continue;
        }
        const ssize_t n = ::recv(fd, buf.data(), buf.size(), 0);
        if (n <= 0) {
          break;
        }

        for (ssize_t i = 0; i < n; ++i) {
          if (mavlink_parse_char(MAVLINK_COMM_1, buf[static_cast<std::size_t>(i)], &msg, &status) ==
              0) {
            continue;
          }
          const auto src_sysid = static_cast<std::uint8_t>(msg.sysid);
          const auto src_compid = static_cast<std::uint8_t>(msg.compid);
          std::lock_guard<std::mutex> lock(client_mu_);
          if (msg.msgid == MAVLINK_MSG_ID_HEARTBEAT) {
            mavlink_heartbeat_t hb{};
            mavlink_msg_heartbeat_decode(&msg, &hb);
            if (hb.type == MAV_TYPE_GCS) {
              gcs_hb_count_.fetch_add(1);
            }
          } else if (msg.msgid == MAVLINK_MSG_ID_COMMAND_LONG) {
            mavlink_command_long_t cmd{};
            mavlink_msg_command_long_decode(&msg, &cmd);
            const std::uint8_t res =
                reject_next_cmd_.exchange(false) ? MAV_RESULT_DENIED : MAV_RESULT_ACCEPTED;
            mavlink_message_t ack{};
            mavlink_msg_command_ack_pack(1, 1, &ack, cmd.command, res, 0, 0, src_sysid, src_compid);
            send_msg_locked(ack);

            if (cmd.command == MAV_CMD_COMPONENT_ARM_DISARM && res == MAV_RESULT_ACCEPTED) {
              mavlink_message_t armed_hb{};
              mavlink_msg_heartbeat_pack(
                  1, 1, &armed_hb, MAV_TYPE_QUADROTOR, MAV_AUTOPILOT_ARDUPILOTMEGA,
                  MAV_MODE_FLAG_CUSTOM_MODE_ENABLED | MAV_MODE_FLAG_SAFETY_ARMED,
                  COPTER_MODE_GUIDED, MAV_STATE_ACTIVE);
              send_msg_locked(armed_hb);
            }
          } else if (msg.msgid == MAVLINK_MSG_ID_MISSION_COUNT) {
            mavlink_mission_count_t mc{};
            mavlink_msg_mission_count_decode(&msg, &mc);
            expected_mission_count = mc.count;
            next_mission_seq = 0;
            mission_items_count_.store(0);
            if (expected_mission_count > 0) {
              mavlink_message_t req{};
              mavlink_msg_mission_request_int_pack(1, 1, &req, src_sysid, src_compid, 0,
                                                   MAV_MISSION_TYPE_MISSION);
              send_msg_locked(req);
            }
          } else if (msg.msgid == MAVLINK_MSG_ID_MISSION_ITEM_INT) {
            mavlink_mission_item_int_t item{};
            mavlink_msg_mission_item_int_decode(&msg, &item);
            if (item.seq == next_mission_seq) {
              mission_items_count_.fetch_add(1);
              ++next_mission_seq;
              if (next_mission_seq < expected_mission_count) {
                mavlink_message_t req{};
                mavlink_msg_mission_request_int_pack(1, 1, &req, src_sysid, src_compid,
                                                     next_mission_seq, MAV_MISSION_TYPE_MISSION);
                send_msg_locked(req);
              } else {
                mavlink_message_t mack{};
                mavlink_msg_mission_ack_pack(1, 1, &mack, src_sysid, src_compid,
                                             MAV_MISSION_ACCEPTED, MAV_MISSION_TYPE_MISSION, 0);
                send_msg_locked(mack);
              }
            }
          }
        }
      }

      std::lock_guard<std::mutex> lock(client_mu_);
      client_fd_.reset();
    }
  }

  UniqueFd listen_fd_;
  std::uint16_t port_ = 0;
  std::mutex client_mu_;
  UniqueFd client_fd_;
  std::atomic<int> gcs_hb_count_{0};
  std::atomic<int> mission_items_count_{0};
  std::atomic<bool> reject_next_cmd_{false};
  std::jthread thread_;
};

TEST(MavlinkTcpClientTest, ParsesTelemetryGatesHeartbeatsAndExecutesCommandsAndMission) {
  MockSitlTcpServer server;

  std::mutex sample_mu;
  std::condition_variable sample_cv;
  std::vector<TelemetrySample> samples;

  MavlinkClientConfig cfg{
      .host = "127.0.0.1",
      .port = server.port(),
      .uav_id = "uav-alpha-01",
      .session_id = "test-sess-01",
      .connect_timeout_ms = 2000,
      .ack_timeout_ms = 2000,
      .mission_timeout_ms = 5000,
  };

  MavlinkTcpClient client(cfg, [&](const TelemetrySample& s) {
    {
      std::lock_guard<std::mutex> lock(sample_mu);
      samples.push_back(s);
    }
    sample_cv.notify_all();
  });

  ASSERT_TRUE(client.connect(/*wait_for_heartbeat=*/true));
  EXPECT_TRUE(client.is_connected());
  EXPECT_EQ(client.target_system(), 1U);

  // Verify full telemetry parsing (and GCS heartbeat echo filtering).
  server.send_telemetry_burst(/*armed=*/true, COPTER_MODE_GUIDED);
  {
    std::unique_lock<std::mutex> lock(sample_mu);
    ASSERT_TRUE(
        sample_cv.wait_for(lock, std::chrono::seconds(2), [&]() { return !samples.empty(); }));
    const auto& s = samples.front();
    EXPECT_EQ(s.seq_id, 1U);
    EXPECT_EQ(s.session_id, "test-sess-01");
    EXPECT_EQ(s.uav_id, "uav-alpha-01");
    EXPECT_NEAR(s.lat, 50.4501, 1e-6);
    EXPECT_NEAR(s.lon, 30.5234, 1e-6);
    EXPECT_NEAR(s.alt_rel_m, 30.5, 1e-2);
    EXPECT_NEAR(s.groundspeed_ms, 12.5, 1e-2);
    EXPECT_NEAR(s.heading_deg, 90.0, 1e-1);
    EXPECT_NEAR(s.battery_pct, 88.0, 1e-1);
    EXPECT_EQ(s.flight_mode, "GUIDED");
    EXPECT_TRUE(s.armed);
    ASSERT_TRUE(s.rssi_dbm.has_value());
    EXPECT_NEAR(*s.rssi_dbm, -27.0, 0.2);
    ASSERT_TRUE(s.noise_dbm.has_value());
    EXPECT_NEAR(*s.noise_dbm, -107.0, 0.2);
  }

  // Heartbeat gating: false MUST NOT send GCS heartbeat; true MUST send it.
  EXPECT_FALSE(client.send_gcs_heartbeat(/*uplink_healthy=*/false));
  std::this_thread::sleep_for(std::chrono::milliseconds(80));
  EXPECT_EQ(server.gcs_heartbeats_received(), 0);

  EXPECT_TRUE(client.send_gcs_heartbeat(/*uplink_healthy=*/true));
  for (int i = 0; i < 20 && server.gcs_heartbeats_received() == 0; ++i) {
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
  }
  EXPECT_EQ(server.gcs_heartbeats_received(), 1);

  // Takeoff (arms + sets GUIDED + sends NAV_TAKEOFF)
  const auto takeoff_res = client.takeoff(30.0);
  EXPECT_TRUE(takeoff_res.accepted) << takeoff_res.detail;

  // Upload 3-waypoint mission (ArduPilot receives Home + 3 WPs = 4 items) + AUTO + MISSION_START
  const std::vector<Waypoint> wps = {
      {.lat = 50.4510, .lon = 30.5240, .alt_m = 35.0, .speed_ms = 10.0},
      {.lat = 50.4520, .lon = 30.5250, .alt_m = 40.0, .speed_ms = 10.0},
      {.lat = 50.4530, .lon = 30.5230, .alt_m = 30.0, .speed_ms = 10.0},
  };
  const auto mission_res = client.upload_mission(wps, /*auto_start=*/true);
  EXPECT_TRUE(mission_res.accepted) << mission_res.detail;
  EXPECT_EQ(server.mission_items_received(), 4);

  // Return-to-launch accepted
  const auto rtl_res = client.return_to_launch();
  EXPECT_TRUE(rtl_res.accepted) << rtl_res.detail;

  // Rejected command propagates accepted=false
  server.set_reject_next_command(true);
  const auto denied_res = client.return_to_launch();
  EXPECT_FALSE(denied_res.accepted);

  client.disconnect();
  EXPECT_FALSE(client.is_connected());
}

}  // namespace
}  // namespace uav_edge::mavlink
