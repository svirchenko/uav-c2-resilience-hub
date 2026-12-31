#include "observability/metrics_server.hpp"

#include <arpa/inet.h>
#include <gtest/gtest.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include <array>
#include <string>
#include <string_view>

namespace uav_edge::observability {
namespace {

std::string http_get(std::uint16_t port, std::string_view path) {
  mavlink::UniqueFd fd(::socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0));
  EXPECT_TRUE(fd.valid());

  sockaddr_in addr{};
  addr.sin_family = AF_INET;
  addr.sin_port = htons(port);
  EXPECT_EQ(::inet_pton(AF_INET, "127.0.0.1", &addr.sin_addr), 1);
  EXPECT_EQ(::connect(fd.get(), reinterpret_cast<sockaddr*>(&addr), sizeof(addr)), 0);

  const std::string req =
      "GET " + std::string(path) + " HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n";
  EXPECT_EQ(::send(fd.get(), req.data(), req.size(), MSG_NOSIGNAL),
            static_cast<ssize_t>(req.size()));

  std::string resp;
  std::array<char, 1024> buf{};
  while (true) {
    const ssize_t n = ::recv(fd.get(), buf.data(), buf.size(), 0);
    if (n <= 0) {
      break;
    }
    resp.append(buf.data(), static_cast<std::size_t>(n));
  }
  return resp;
}

TEST(MetricsServerTest, ServesHealthzPrometheusMetricsAnd404) {
  const EdgeMetricsSnapshot snap{
      .store_depth = 42,
      .evicted_total = 3,
      .replayed_total = 150,
      .mavlink_rx_total = 9876,
      .grpc_reconnects_total = 2,
      .rss_bytes = read_process_rss_bytes(),
      .active_config_version = 4,
      .uplink_connected = true,
      .mavlink_connected = true,
  };
  EXPECT_GT(snap.rss_bytes, 0U);

  MetricsServer server("127.0.0.1", 0, [&snap]() { return snap; });
  ASSERT_TRUE(server.start());
  ASSERT_GT(server.bound_port(), 0U);

  const std::string metrics = http_get(server.bound_port(), "/metrics");
  EXPECT_NE(metrics.find("HTTP/1.1 200 OK"), std::string::npos);
  EXPECT_NE(metrics.find("edge_store_depth 42"), std::string::npos);
  EXPECT_NE(metrics.find("edge_evicted_total 3"), std::string::npos);
  EXPECT_NE(metrics.find("edge_replayed_total 150"), std::string::npos);
  EXPECT_NE(metrics.find("edge_mavlink_rx_total 9876"), std::string::npos);
  EXPECT_NE(metrics.find("edge_grpc_reconnects_total 2"), std::string::npos);
  EXPECT_NE(metrics.find("edge_rss_bytes "), std::string::npos);
  EXPECT_NE(metrics.find("edge_active_config_version 4"), std::string::npos);

  const std::string healthz = http_get(server.bound_port(), "/healthz");
  EXPECT_NE(healthz.find("HTTP/1.1 200 OK"), std::string::npos);
  EXPECT_NE(healthz.find("\"status\":\"ok\""), std::string::npos);
  EXPECT_NE(healthz.find("\"uplink_connected\":true"), std::string::npos);

  const std::string missing = http_get(server.bound_port(), "/unknown");
  EXPECT_NE(missing.find("HTTP/1.1 404 Not Found"), std::string::npos);

  server.stop();
  EXPECT_FALSE(server.is_running());
}

}  // namespace
}  // namespace uav_edge::observability
