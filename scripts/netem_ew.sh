#!/usr/bin/env bash
# Kernel-level EW network fault injection on rf_link_net between edge-agent and c2-core.
# Uses Linux `tc netem` when sch_netem is available; falls back to `iptables` DROP for
# blackout drills on kernels compiled without CONFIG_NET_SCH_NETEM (e.g. WSL2 5.10).
#
# Usage:
#   bash scripts/netem_ew.sh degrade <loss_pct> <delay_ms> [jitter_ms]
#   bash scripts/netem_ew.sh blackout [duration_s]
#   bash scripts/netem_ew.sh clear
#   bash scripts/netem_ew.sh status
set -euo pipefail

COMPOSE_FILES=(-f docker-compose.yml -f docker-compose.edge.yml)
EDGE_SERVICE="${EDGE_SERVICE:-edge-agent}"
C2_HOST="${C2_HOST:-c2-core}"
EW_CHAIN="UAV_EW_BLACKOUT"

validate_uint() {
  local name="$1"
  local value="$2"
  if [[ ! "${value}" =~ ^[0-9]+$ ]]; then
    echo "[netem_ew] ERROR: ${name} must be a non-negative integer, got '${value}'" >&2
    exit 1
  fi
}

validate_number() {
  local name="$1"
  local value="$2"
  if [[ ! "${value}" =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
    echo "[netem_ew] ERROR: ${name} must be a non-negative number, got '${value}'" >&2
    exit 1
  fi
}

validate_host() {
  local value="$1"
  if [[ ! "${value}" =~ ^[A-Za-z0-9._-]+$ ]]; then
    echo "[netem_ew] ERROR: C2_HOST contains invalid characters: '${value}'" >&2
    exit 1
  fi
}

edge_exec() {
  docker compose "${COMPOSE_FILES[@]}" exec -T -u 0 "${EDGE_SERVICE}" sh -e -c "$1"
}

detect_rf_target() {
  validate_host "${C2_HOST}"
  edge_exec "
    C2_IP=\$(getent hosts '${C2_HOST}' | awk '{print \$1; exit}')
    if [ -z \"\${C2_IP}\" ]; then
      echo 'ERROR: Could not resolve ${C2_HOST}' >&2
      exit 1
    fi
    RF_DEV=\$(ip route get \"\${C2_IP}\" | awk '{for (i=1; i<=NF; i++) if (\$i==\"dev\") {print \$(i+1); exit}}')
    if [ -z \"\${RF_DEV}\" ]; then
      echo 'ERROR: Could not determine network device for ${C2_HOST}' >&2
      exit 1
    fi
    echo \"\${RF_DEV} \${C2_IP}\"
  "
}

clear_faults() {
  local info rf_dev
  info="$(detect_rf_target)"
  rf_dev="$(echo "${info}" | awk '{print $1}')"
  edge_exec "
    tc qdisc del dev '${rf_dev}' root 2>/dev/null || true
    iptables -D OUTPUT -j ${EW_CHAIN} 2>/dev/null || true
    iptables -D INPUT -j ${EW_CHAIN} 2>/dev/null || true
    iptables -F ${EW_CHAIN} 2>/dev/null || true
    iptables -X ${EW_CHAIN} 2>/dev/null || true
  "
  echo "[netem_ew] Cleared all EW faults on ${EDGE_SERVICE}:${rf_dev}"
}

apply_degrade() {
  local loss="${1:?loss_pct required (e.g. 20)}"
  local delay="${2:?delay_ms required (e.g. 150)}"
  local jitter="${3:-25}"
  validate_number "loss_pct" "${loss}"
  validate_uint "delay_ms" "${delay}"
  validate_uint "jitter_ms" "${jitter}"
  local info rf_dev
  info="$(detect_rf_target)"
  rf_dev="$(echo "${info}" | awk '{print $1}')"

  echo "[netem_ew] Injecting tc netem on ${EDGE_SERVICE}:${rf_dev} (loss=${loss}%, delay=${delay}ms +/-${jitter}ms)..."
  if edge_exec "tc qdisc replace dev '${rf_dev}' root netem loss ${loss}% delay ${delay}ms ${jitter}ms"; then
    echo "[netem_ew] Active tc netem profile applied on ${rf_dev} (airframe_net untouched)."
  else
    echo "[netem_ew] ERROR: kernel lacks CONFIG_NET_SCH_NETEM (typical on WSL2 5.10)." >&2
    echo "[netem_ew] Use 'blackout <duration_s>' for iptables-backed blackout on WSL2, or run on native Linux." >&2
    exit 1
  fi
}

apply_blackout() {
  local duration="${1:-15}"
  validate_number "duration_s" "${duration}"
  local info rf_dev c2_ip mode
  info="$(detect_rf_target)"
  rf_dev="$(echo "${info}" | awk '{print $1}')"
  c2_ip="$(echo "${info}" | awk '{print $2}')"

  echo "[netem_ew] Starting ${duration}s RF blackout on ${EDGE_SERVICE}:${rf_dev} -> ${C2_HOST} (${c2_ip})..."
  if edge_exec "tc qdisc replace dev '${rf_dev}' root netem loss 100%" 2>/dev/null; then
    mode="tc-netem"
  else
    echo "[netem_ew] sch_netem unavailable; falling back to kernel iptables DROP on ${rf_dev} (${c2_ip})..."
    edge_exec "
      iptables -N ${EW_CHAIN} 2>/dev/null || iptables -F ${EW_CHAIN}
      iptables -A ${EW_CHAIN} -d '${c2_ip}' -j DROP
      iptables -A ${EW_CHAIN} -s '${c2_ip}' -j DROP
      iptables -C OUTPUT -j ${EW_CHAIN} 2>/dev/null || iptables -I OUTPUT 1 -j ${EW_CHAIN}
      iptables -C INPUT -j ${EW_CHAIN} 2>/dev/null || iptables -I INPUT 1 -j ${EW_CHAIN}
    "
    mode="iptables-fallback"
  fi

  trap 'clear_faults' EXIT INT TERM
  echo "[netem_ew] Blackout active (${mode}) for ${duration}s; airframe_net SITL link remains live..."
  sleep "${duration}"
  trap - EXIT INT TERM
  clear_faults
  echo "[netem_ew] RF link restored after ${duration}s blackout."
}

show_status() {
  local info rf_dev c2_ip
  info="$(detect_rf_target)"
  rf_dev="$(echo "${info}" | awk '{print $1}')"
  c2_ip="$(echo "${info}" | awk '{print $2}')"
  echo "[netem_ew] rf_link_net interface: ${rf_dev} (target ${C2_HOST}=${c2_ip})"
  edge_exec "
    echo '--- tc qdisc ---'
    tc qdisc show dev '${rf_dev}'
    echo '--- iptables (${EW_CHAIN}) ---'
    iptables -L ${EW_CHAIN} -n -v 2>/dev/null || echo '(no active iptables blackout chain)'
  "
}

CMD="${1:-help}"
shift || true

case "${CMD}" in
  degrade)
    apply_degrade "$@"
    ;;
  blackout)
    apply_blackout "$@"
    ;;
  clear)
    clear_faults
    ;;
  status)
    show_status
    ;;
  *)
    cat <<'USAGE'
Usage: bash scripts/netem_ew.sh <command> [args]

Commands:
  degrade <loss_pct> <delay_ms> [jitter_ms]  Inject tc netem loss/delay on rf_link_net
  blackout [duration_s]                      100% RF blackout for N seconds (default 15s)
  clear                                      Remove all tc netem and iptables EW rules
  status                                     Show rf_link_net interface and active rules
USAGE
    exit 1
    ;;
esac
