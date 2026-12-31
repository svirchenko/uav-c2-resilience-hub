#include "observability/metrics_server.hpp"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <array>
#include <cerrno>
#include <fstream>
#include <sstream>
#include <string_view>
#include <utility>

namespace uav_edge::observability {

namespace {

std::string build_http_response(std::string_view status_line, std::string_view content_type,
                                std::string_view body) {
  std::ostringstream out;
  out << "HTTP/1.1 " << status_line << "\r\n"
      << "Content-Type: " << content_type << "\r\n"
      << "Content-Length: " << body.size() << "\r\n"
      << "Connection: close\r\n"
      << "\r\n"
      << body;
  return out.str();
}

void send_all(int fd, std::string_view data) noexcept {
  std::size_t sent_total = 0;
  while (sent_total < data.size()) {
    const ssize_t n = ::send(fd, data.data() + sent_total, data.size() - sent_total, MSG_NOSIGNAL);
    if (n <= 0) {
      if (n < 0 && errno == EINTR) {
        continue;
      }
      return;
    }
    sent_total += static_cast<std::size_t>(n);
  }
}

}  // namespace

std::uint64_t read_process_rss_bytes() noexcept {
  std::ifstream statm("/proc/self/statm");
  if (!statm.is_open()) {
    return 0;
  }
  std::uint64_t total_pages = 0;
  std::uint64_t resident_pages = 0;
  if (!(statm >> total_pages >> resident_pages)) {
    return 0;
  }
  const long page_size = ::sysconf(_SC_PAGESIZE);
  if (page_size <= 0) {
    return 0;
  }
  return resident_pages * static_cast<std::uint64_t>(page_size);
}

std::string format_prometheus_metrics(const EdgeMetricsSnapshot& snap) {
  std::ostringstream out;
  out << "# HELP edge_store_depth Current number of unacknowledged frames in SQLite WAL store\n"
      << "# TYPE edge_store_depth gauge\n"
      << "edge_store_depth " << snap.store_depth << "\n"
      << "# HELP edge_evicted_total Total frames evicted from edge SQLite store due to capacity\n"
      << "# TYPE edge_evicted_total counter\n"
      << "edge_evicted_total " << snap.evicted_total << "\n"
      << "# HELP edge_replayed_total Total buffered telemetry frames replayed after reconnect\n"
      << "# TYPE edge_replayed_total counter\n"
      << "edge_replayed_total " << snap.replayed_total << "\n"
      << "# HELP edge_mavlink_rx_total Total MAVLink 2 packets parsed from autopilot\n"
      << "# TYPE edge_mavlink_rx_total counter\n"
      << "edge_mavlink_rx_total " << snap.mavlink_rx_total << "\n"
      << "# HELP edge_grpc_reconnects_total Total outbound gRPC uplink reconnection attempts\n"
      << "# TYPE edge_grpc_reconnects_total counter\n"
      << "edge_grpc_reconnects_total " << snap.grpc_reconnects_total << "\n"
      << "# HELP edge_rss_bytes Resident set size of edge-agent process in bytes\n"
      << "# TYPE edge_rss_bytes gauge\n"
      << "edge_rss_bytes " << snap.rss_bytes << "\n"
      << "# HELP edge_uplink_connected Whether outbound gRPC uplink to c2-core is healthy (0/1)\n"
      << "# TYPE edge_uplink_connected gauge\n"
      << "edge_uplink_connected " << (snap.uplink_connected ? 1 : 0) << "\n"
      << "# HELP edge_active_config_version Active signed OTA runtime configuration version\n"
      << "# TYPE edge_active_config_version gauge\n"
      << "edge_active_config_version " << snap.active_config_version << "\n";
  return out.str();
}

std::string format_healthz_json(const EdgeMetricsSnapshot& snap) {
  std::ostringstream out;
  out << "{\"status\":\"ok\""
      << ",\"uplink_connected\":" << (snap.uplink_connected ? "true" : "false")
      << ",\"mavlink_connected\":" << (snap.mavlink_connected ? "true" : "false")
      << ",\"store_depth\":" << snap.store_depth
      << ",\"active_config_version\":" << snap.active_config_version << "}";
  return out.str();
}

MetricsServer::MetricsServer(std::string bind_host, std::uint16_t port, SnapshotProvider provider)
    : bind_host_(std::move(bind_host)), port_(port), provider_(std::move(provider)) {}

MetricsServer::~MetricsServer() {
  stop();
}

bool MetricsServer::start() {
  stop();

  mavlink::UniqueFd fd(::socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0));
  if (!fd.valid()) {
    return false;
  }

  int reuse = 1;
  (void)::setsockopt(fd.get(), SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse));

  sockaddr_in addr{};
  addr.sin_family = AF_INET;
  addr.sin_port = htons(port_);
  if (bind_host_.empty() || bind_host_ == "0.0.0.0") {
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
  } else if (::inet_pton(AF_INET, bind_host_.c_str(), &addr.sin_addr) != 1) {
    return false;
  }

  if (::bind(fd.get(), reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
    return false;
  }
  if (::listen(fd.get(), 16) != 0) {
    return false;
  }

  sockaddr_in bound{};
  socklen_t len = sizeof(bound);
  if (::getsockname(fd.get(), reinterpret_cast<sockaddr*>(&bound), &len) == 0) {
    bound_port_.store(ntohs(bound.sin_port));
  }

  listen_fd_ = std::move(fd);
  running_.store(true);
  server_thread_ = std::jthread([this](std::stop_token st) { serve_loop(std::move(st)); });
  return true;
}

void MetricsServer::stop() noexcept {
  running_.store(false);
  if (server_thread_.joinable()) {
    server_thread_.request_stop();
    if (listen_fd_.valid()) {
      ::shutdown(listen_fd_.get(), SHUT_RDWR);
    }
    server_thread_.join();
  }
  listen_fd_.reset();
  bound_port_.store(0);
}

void MetricsServer::serve_loop(std::stop_token stop_token) {
  while (!stop_token.stop_requested() && running_.load()) {
    pollfd pfd{.fd = listen_fd_.get(), .events = POLLIN, .revents = 0};
    const int rc = ::poll(&pfd, 1, 100);
    if (rc <= 0) {
      continue;
    }

    mavlink::UniqueFd client(::accept4(listen_fd_.get(), nullptr, nullptr, SOCK_CLOEXEC));
    if (!client.valid()) {
      continue;
    }
    handle_client(client.get());
  }
}

void MetricsServer::handle_client(int client_fd) const {
  timeval rcv_tv{};
  rcv_tv.tv_sec = 1;
  rcv_tv.tv_usec = 0;
  (void)::setsockopt(client_fd, SOL_SOCKET, SO_RCVTIMEO, &rcv_tv, sizeof(rcv_tv));

  std::array<char, 1024> req_buf{};
  const ssize_t n = ::recv(client_fd, req_buf.data(), req_buf.size() - 1U, 0);
  if (n <= 0) {
    return;
  }

  const std::string_view req(req_buf.data(), static_cast<std::size_t>(n));
  const EdgeMetricsSnapshot snap = provider_ ? provider_() : EdgeMetricsSnapshot{};

  std::string response;
  if (req.starts_with("GET /metrics")) {
    response = build_http_response("200 OK", "text/plain; version=0.0.4; charset=utf-8",
                                   format_prometheus_metrics(snap));
  } else if (req.starts_with("GET /healthz")) {
    response = build_http_response("200 OK", "application/json", format_healthz_json(snap));
  } else {
    response = build_http_response("404 Not Found", "text/plain", "not found\n");
  }
  send_all(client_fd, response);
}

}  // namespace uav_edge::observability
