#include "rpc/grpc_uplink_client.hpp"

#include <grpcpp/grpcpp.h>

#include <algorithm>
#include <chrono>
#include <fstream>
#include <iostream>
#include <memory>
#include <queue>
#include <sstream>
#include <stdexcept>
#include <utility>

#include "uav_edge/v1/edge_link.grpc.pb.h"

namespace uav_edge::rpc {

namespace {

std::int64_t now_utc_ms() noexcept {
  return std::chrono::duration_cast<std::chrono::milliseconds>(
             std::chrono::system_clock::now().time_since_epoch())
      .count();
}

std::int64_t now_steady_ms() noexcept {
  return std::chrono::duration_cast<std::chrono::milliseconds>(
             std::chrono::steady_clock::now().time_since_epoch())
      .count();
}

std::string read_file_text(const std::string& path) {
  std::ifstream in(path, std::ios::binary);
  if (!in.is_open()) {
    throw std::runtime_error("Failed to open TLS credential file: " + path);
  }
  std::ostringstream ss;
  ss << in.rdbuf();
  return ss.str();
}

std::shared_ptr<grpc::ChannelCredentials> make_credentials(const GrpcUplinkConfig& cfg) {
  if (cfg.allow_insecure_dev) {
    return grpc::InsecureChannelCredentials();
  }
  if (cfg.tls_ca_path.empty() || cfg.tls_cert_path.empty() || cfg.tls_key_path.empty()) {
    throw std::invalid_argument(
        "mTLS credentials (tls_ca_path, tls_cert_path, tls_key_path) are required unless "
        "allow_insecure_dev=true");
  }
  grpc::SslCredentialsOptions ssl_opts;
  ssl_opts.pem_root_certs = read_file_text(cfg.tls_ca_path);
  ssl_opts.pem_cert_chain = read_file_text(cfg.tls_cert_path);
  ssl_opts.pem_private_key = read_file_text(cfg.tls_key_path);
  return grpc::SslCredentials(ssl_opts);
}

uav_edge::v1::TelemetryFrameProto sample_to_proto(const mavlink::TelemetrySample& s) {
  uav_edge::v1::TelemetryFrameProto proto;
  proto.set_seq_id(s.seq_id);
  proto.set_session_id(s.session_id);
  proto.set_timestamp_utc_ms(s.timestamp_utc_ms);
  proto.set_uav_id(s.uav_id);
  proto.set_lat(s.lat);
  proto.set_lon(s.lon);
  proto.set_alt_rel_m(s.alt_rel_m);
  proto.set_groundspeed_ms(s.groundspeed_ms);
  proto.set_heading_deg(s.heading_deg);
  proto.set_battery_pct(s.battery_pct);
  proto.set_flight_mode(s.flight_mode);
  proto.set_armed(s.armed);
  proto.set_replayed(s.replayed);
  if (s.rssi_dbm.has_value()) {
    proto.set_rssi_dbm(*s.rssi_dbm);
  }
  if (s.noise_dbm.has_value()) {
    proto.set_noise_dbm(*s.noise_dbm);
  }
  if (s.measured_rtt_ms.has_value()) {
    proto.set_measured_rtt_ms(*s.measured_rtt_ms);
  }
  return proto;
}

}  // namespace

GrpcUplinkClient::GrpcUplinkClient(GrpcUplinkConfig config, storage::SqliteWalStore& store,
                                   CommandHandlers handlers)
    : config_(std::move(config)),
      store_(store),
      handlers_(std::move(handlers)),
      heartbeat_timeout_ms_(config_.heartbeat_timeout_ms) {}

GrpcUplinkClient::~GrpcUplinkClient() {
  stop();
}

void GrpcUplinkClient::start() {
  if (running_.exchange(true)) {
    return;
  }
  worker_thread_ = std::jthread([this](std::stop_token st) { run_loop(std::move(st)); });
}

void GrpcUplinkClient::stop() noexcept {
  running_.store(false);
  uplink_healthy_.store(false);
  wake_cv_.notify_all();
  if (worker_thread_.joinable()) {
    worker_thread_.request_stop();
    worker_thread_.join();
  }
}

bool GrpcUplinkClient::enqueue_telemetry(const mavlink::TelemetrySample& sample) {
  const auto proto = sample_to_proto(sample);
  std::string serialized;
  if (!proto.SerializeToString(&serialized)) {
    return false;
  }
  const auto bytes = std::span<const std::uint8_t>(
      reinterpret_cast<const std::uint8_t*>(serialized.data()), serialized.size());
  const bool ok = store_.enqueue(sample.session_id, sample.seq_id, bytes, sample.timestamp_utc_ms);
  if (ok) {
    wake_cv_.notify_all();
  }
  return ok;
}

void GrpcUplinkClient::run_loop(std::stop_token stop_token) {
  domain::ExponentialBackoff backoff(
      domain::BackoffConfig{
          .initial_delay_ms = 500,
          .max_delay_ms = 10000,
          .multiplier = 2.0,
          .jitter_ratio = 0.2,
      },
      config_.backoff_seed);

  bool first_attempt = true;
  while (!stop_token.stop_requested() && running_.load()) {
    if (!first_attempt) {
      reconnects_total_.fetch_add(1U);
    }
    first_attempt = false;

    const std::int64_t session_start = now_steady_ms();
    try {
      run_session(stop_token);
    } catch (const std::exception& exc) {
      std::cerr << "[edge-agent][grpc] Session error: " << exc.what() << "\n";
    }
    uplink_healthy_.store(false);

    if (stop_token.stop_requested() || !running_.load()) {
      break;
    }

    // Reset backoff if the previous session stayed alive long enough to be considered healthy.
    if (now_steady_ms() - session_start >= 3000) {
      backoff.reset();
    }

    const std::int64_t delay_ms = backoff.schedule_retry(now_steady_ms());
    std::unique_lock<std::mutex> lock(wake_mu_);
    wake_cv_.wait_for(lock, std::chrono::milliseconds(delay_ms), [this, &stop_token]() {
      return stop_token.stop_requested() || !running_.load();
    });
  }
}

void GrpcUplinkClient::run_session(std::stop_token stop_token) {
  grpc::ChannelArguments args;
  args.SetInt(GRPC_ARG_KEEPALIVE_TIME_MS, 2000);
  args.SetInt(GRPC_ARG_KEEPALIVE_TIMEOUT_MS, 1000);
  args.SetInt(GRPC_ARG_KEEPALIVE_PERMIT_WITHOUT_CALLS, 1);
  args.SetInt(GRPC_ARG_HTTP2_MAX_PINGS_WITHOUT_DATA, 0);

  auto channel = grpc::CreateCustomChannel(config_.target, make_credentials(config_), args);
  const auto connect_deadline = std::chrono::system_clock::now() + std::chrono::seconds(3);
  if (!channel->WaitForConnected(connect_deadline)) {
    return;
  }

  auto stub = uav_edge::v1::EdgeLinkService::NewStub(channel);
  grpc::ClientContext context;
  auto stream = stub->LinkSession(&context);
  if (!stream) {
    return;
  }

  std::atomic<bool> session_alive{true};
  std::mutex write_mu;
  std::mutex ack_mu;
  std::condition_variable ack_cv;
  std::string last_acked_session;
  std::uint64_t last_acked_seq = 0;

  // Determine whether we have an offline backlog to replay on reconnect.
  const std::uint64_t initial_backlog = store_.depth();
  std::atomic<bool> draining_replay{initial_backlog > 0};

  last_gcs_hb_ms_.store(now_steady_ms());
  uplink_healthy_.store(true);

  auto write_event = [&](const uav_edge::v1::EdgeEvent& ev) -> bool {
    std::lock_guard<std::mutex> lock(write_mu);
    if (!session_alive.load()) {
      return false;
    }
    return stream->Write(ev);
  };

  auto emit_health = [&]() {
    uav_edge::v1::EdgeEvent ev;
    auto* health = ev.mutable_agent_health();
    health->set_uav_id(config_.uav_id);
    health->set_session_id(config_.session_id);
    health->set_store_depth(store_.depth());
    health->set_evicted_total(store_.evicted_total());
    health->set_replayed_total(replayed_total_.load());
    health->set_rss_bytes(handlers_.read_rss_bytes ? handlers_.read_rss_bytes() : 0U);
    health->set_active_config_version(
        handlers_.read_active_config_version ? handlers_.read_active_config_version() : 1U);
    health->set_timestamp_utc_ms(now_utc_ms());
    (void)write_event(ev);
  };

  // Reader thread handles incoming C2Command messages (heartbeats, ACKs, flight commands, OTA).
  std::jthread reader([&](std::stop_token) {
    uav_edge::v1::C2Command cmd;
    while (session_alive.load() && stream->Read(&cmd)) {
      switch (cmd.payload_case()) {
        case uav_edge::v1::C2Command::kGcsHeartbeat: {
          last_gcs_hb_ms_.store(now_steady_ms());
          uplink_healthy_.store(true);
          if (handlers_.on_gcs_heartbeat) {
            handlers_.on_gcs_heartbeat();
          }
          break;
        }

        case uav_edge::v1::C2Command::kAckTelemetryUpTo: {
          const auto& ack = cmd.ack_telemetry_up_to();
          const std::size_t removed = store_.ack_up_to(ack.session_id(), ack.seq_id());
          if (draining_replay.load() && removed > 0) {
            replayed_total_.fetch_add(static_cast<std::uint64_t>(removed));
          }
          {
            std::lock_guard<std::mutex> lock(ack_mu);
            last_acked_session = ack.session_id();
            last_acked_seq = ack.seq_id();
          }
          ack_cv.notify_all();
          wake_cv_.notify_all();
          break;
        }

        case uav_edge::v1::C2Command::kArm: {
          const auto res = handlers_.on_arm
                               ? handlers_.on_arm()
                               : mavlink::CommandResult{.accepted = false, .detail = "No handler"};
          uav_edge::v1::EdgeEvent ev;
          auto* ack = ev.mutable_command_ack();
          ack->set_command_id(cmd.command_id());
          ack->set_accepted(res.accepted);
          ack->set_detail(res.detail);
          ack->set_timestamp_utc_ms(now_utc_ms());
          (void)write_event(ev);
          break;
        }

        case uav_edge::v1::C2Command::kTakeoff: {
          const auto res = handlers_.on_takeoff
                               ? handlers_.on_takeoff(cmd.takeoff().alt_m())
                               : mavlink::CommandResult{.accepted = false, .detail = "No handler"};
          uav_edge::v1::EdgeEvent ev;
          auto* ack = ev.mutable_command_ack();
          ack->set_command_id(cmd.command_id());
          ack->set_accepted(res.accepted);
          ack->set_detail(res.detail);
          ack->set_timestamp_utc_ms(now_utc_ms());
          (void)write_event(ev);
          break;
        }

        case uav_edge::v1::C2Command::kUploadMission: {
          std::vector<mavlink::Waypoint> wps;
          wps.reserve(static_cast<std::size_t>(cmd.upload_mission().waypoints_size()));
          for (const auto& wp : cmd.upload_mission().waypoints()) {
            wps.push_back(mavlink::Waypoint{
                .lat = wp.lat(),
                .lon = wp.lon(),
                .alt_m = wp.alt_m(),
                .speed_ms = wp.speed_ms(),
            });
          }
          const auto res = handlers_.on_upload_mission
                               ? handlers_.on_upload_mission(wps, cmd.upload_mission().auto_start())
                               : mavlink::CommandResult{.accepted = false, .detail = "No handler"};
          uav_edge::v1::EdgeEvent ev;
          auto* ack = ev.mutable_command_ack();
          ack->set_command_id(cmd.command_id());
          ack->set_accepted(res.accepted);
          ack->set_detail(res.detail);
          ack->set_timestamp_utc_ms(now_utc_ms());
          (void)write_event(ev);
          break;
        }

        case uav_edge::v1::C2Command::kReturnToLaunch: {
          const auto res = handlers_.on_rtl
                               ? handlers_.on_rtl()
                               : mavlink::CommandResult{.accepted = false, .detail = "No handler"};
          uav_edge::v1::EdgeEvent ev;
          auto* ack = ev.mutable_command_ack();
          ack->set_command_id(cmd.command_id());
          ack->set_accepted(res.accepted);
          ack->set_detail(res.detail);
          ack->set_timestamp_utc_ms(now_utc_ms());
          (void)write_event(ev);
          break;
        }

        case uav_edge::v1::C2Command::kApplySignedConfig: {
          const auto& cfg_cmd = cmd.apply_signed_config();
          domain::SignedConfigEnvelope env{};
          env.key_id = cfg_cmd.key_id();
          env.config.version = cfg_cmd.config().version();
          env.config.telemetry_hz = cfg_cmd.config().telemetry_hz();
          env.config.max_buffer_frames = cfg_cmd.config().max_buffer_frames();
          env.config.max_buffer_bytes = cfg_cmd.config().max_buffer_bytes();
          env.config.heartbeat_timeout_ms = cfg_cmd.config().heartbeat_timeout_ms();
          if (cfg_cmd.signature().size() == domain::kSha256DigestSize) {
            std::copy_n(reinterpret_cast<const std::uint8_t*>(cfg_cmd.signature().data()),
                        domain::kSha256DigestSize, env.signature.begin());
          }
          const auto outcome = handlers_.on_signed_config
                                   ? handlers_.on_signed_config(env)
                                   : domain::ConfigApplyOutcome{
                                         .applied = false,
                                         .rolled_back = false,
                                         .active_version = 1,
                                         .detail = "No signed config handler registered",
                                         .evaluated_at_ms = now_utc_ms(),
                                     };
          uav_edge::v1::EdgeEvent ev;
          auto* res = ev.mutable_config_apply_result();
          res->set_command_id(cmd.command_id());
          res->set_version(outcome.active_version);
          res->set_applied(outcome.applied);
          res->set_rolled_back(outcome.rolled_back);
          res->set_detail(outcome.detail);
          res->set_timestamp_utc_ms(outcome.evaluated_at_ms);
          (void)write_event(ev);
          break;
        }

        default:
          break;
      }
    }
    session_alive.store(false);
    uplink_healthy_.store(false);
    ack_cv.notify_all();
    wake_cv_.notify_all();
  });

  // Send initial health heartbeat immediately upon stream open.
  emit_health();
  std::int64_t last_health_emit_ms = now_steady_ms();

  // Track last sent cursor so live frames are never re-sent while awaiting ACK.
  std::string sent_session;
  std::uint64_t sent_seq = 0;

  while (!stop_token.stop_requested() && running_.load() && session_alive.load()) {
    const std::int64_t now_ms = now_steady_ms();
    const std::int64_t hb_age = now_ms - last_gcs_hb_ms_.load();
    if (hb_age > static_cast<std::int64_t>(heartbeat_timeout_ms_.load())) {
      uplink_healthy_.store(false);
      session_alive.store(false);
      context.TryCancel();
      break;
    }

    if (now_ms - last_health_emit_ms >= 1000) {
      emit_health();
      last_health_emit_ms = now_ms;
    }

    const auto pending = store_.peek_batch(config_.replay_batch_size);
    if (pending.empty()) {
      draining_replay.store(false);
      std::unique_lock<std::mutex> lock(wake_mu_);
      wake_cv_.wait_for(lock, std::chrono::milliseconds(50), [&]() {
        return stop_token.stop_requested() || !running_.load() || !session_alive.load() ||
               store_.depth() > 0;
      });
      continue;
    }

    // Filter out already in-flight frames from the same session.
    uav_edge::v1::EdgeEvent ev;
    auto* batch = ev.mutable_telemetry_batch();
    const bool mark_replayed = draining_replay.load();
    std::string batch_session = pending.front().session_id;
    std::uint64_t batch_max_seq = 0;

    for (const auto& row : pending) {
      if (row.session_id == sent_session && row.seq_id <= sent_seq) {
        continue;
      }
      uav_edge::v1::TelemetryFrameProto frame;
      if (!frame.ParseFromArray(row.payload.data(), static_cast<int>(row.payload.size()))) {
        continue;
      }
      if (mark_replayed) {
        frame.set_replayed(true);
      }
      batch_max_seq = std::max(batch_max_seq, row.seq_id);
      *batch->add_frames() = std::move(frame);
    }

    if (batch->frames_size() == 0) {
      // All peeked frames are already in flight awaiting AckTelemetryUpTo.
      std::unique_lock<std::mutex> lock(ack_mu);
      ack_cv.wait_for(lock, std::chrono::milliseconds(50), [&]() {
        return !session_alive.load() ||
               (last_acked_session == sent_session && last_acked_seq >= sent_seq);
      });
      continue;
    }

    if (!write_event(ev)) {
      session_alive.store(false);
      break;
    }

    sent_session = batch_session;
    sent_seq = batch_max_seq;

    // During replay drain, wait for durable AckTelemetryUpTo per batch for strict flow control.
    if (mark_replayed) {
      std::unique_lock<std::mutex> lock(ack_mu);
      const bool acked =
          ack_cv.wait_for(lock, std::chrono::milliseconds(heartbeat_timeout_ms_.load()), [&]() {
            return !session_alive.load() || stop_token.stop_requested() || !running_.load() ||
                   (last_acked_session == batch_session && last_acked_seq >= batch_max_seq);
          });
      if (!acked || !session_alive.load()) {
        uplink_healthy_.store(false);
        session_alive.store(false);
        context.TryCancel();
        break;
      }
      if (store_.depth() == 0) {
        draining_replay.store(false);
      }
    }
  }

  session_alive.store(false);
  uplink_healthy_.store(false);
  context.TryCancel();
  {
    std::lock_guard<std::mutex> lock(write_mu);
    (void)stream->WritesDone();
  }
  if (reader.joinable()) {
    reader.join();
  }
  (void)stream->Finish();
}

}  // namespace uav_edge::rpc
