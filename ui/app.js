(() => {
  const DEFAULT_CENTER = [50.4501, 30.5234];
  const map = L.map("map").setView(DEFAULT_CENTER, 15);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: "&copy; OpenStreetMap contributors",
  }).addTo(map);

  function buildUavIcon(headingDeg, armed) {
    const stroke = armed ? "#22c55e" : "#38bdf8";
    const fill = armed ? "#16a34a" : "#0ea5e9";
    return L.divIcon({
      className: "uav-svg-marker",
      iconSize: [40, 40],
      iconAnchor: [20, 20],
      html: `
        <div style="width:40px;height:40px;display:flex;align-items:center;justify-content:center;transform:rotate(${headingDeg}deg);transition:transform 0.15s linear;filter:drop-shadow(0 2px 4px rgba(0,0,0,0.85));">
          <svg viewBox="0 0 64 64" width="38" height="38" xmlns="http://www.w3.org/2000/svg">
            <circle cx="14" cy="14" r="9" fill="rgba(15,23,42,0.75)" stroke="${stroke}" stroke-width="3"/>
            <circle cx="50" cy="14" r="9" fill="rgba(15,23,42,0.75)" stroke="${stroke}" stroke-width="3"/>
            <circle cx="14" cy="50" r="9" fill="rgba(15,23,42,0.75)" stroke="${stroke}" stroke-width="3"/>
            <circle cx="50" cy="50" r="9" fill="rgba(15,23,42,0.75)" stroke="${stroke}" stroke-width="3"/>
            <line x1="18" y1="18" x2="46" y2="46" stroke="${stroke}" stroke-width="4" stroke-linecap="round"/>
            <line x1="46" y1="18" x2="18" y2="46" stroke="${stroke}" stroke-width="4" stroke-linecap="round"/>
            <circle cx="32" cy="32" r="9" fill="${fill}" stroke="#0f172a" stroke-width="2.5"/>
            <polygon points="32,6 25,22 39,22" fill="#facc15" stroke="#0f172a" stroke-width="2"/>
          </svg>
        </div>`,
    });
  }

  const uavMarker = L.marker(DEFAULT_CENTER, {
    icon: buildUavIcon(0, false),
    zIndexOffset: 1000,
  }).addTo(map).bindTooltip("UAV", { permanent: true, direction: "right", offset: [18, 0] });

  const drMarker = L.circleMarker(DEFAULT_CENTER, {
    radius: 7,
    color: "#f97316",
    fillColor: "#fb923c",
    fillOpacity: 0.5,
    dashArray: "4,4",
  });
  const drCepCircle = L.circle(DEFAULT_CENTER, {
    radius: 10,
    color: "#f97316",
    fillColor: "#fb923c",
    fillOpacity: 0.14,
    weight: 1.5,
    dashArray: "4,6",
  });
  const drLine = L.polyline([], { color: "#f97316", weight: 2, dashArray: "6,6" });
  const trackLine = L.polyline([], { color: "#38bdf8", weight: 2.5, opacity: 0.85 }).addTo(map);
  const missionLine = L.polyline([], { color: "#22c55e", weight: 2, dashArray: "4,6" }).addTo(map);

  const waypoints = [];
  const wpMarkers = [];
  let mapCentered = false;

  const $ = (id) => document.getElementById(id);

  function setFeedback(msg) {
    $("cmd-feedback").textContent = msg;
  }

  function addIncidentLine(item) {
    const ul = $("incident-log");
    const li = document.createElement("li");
    const st = item.to_state || "";
    if (st === "LINK_LOST" || st === "FAILSAFE_RTL") li.className = "sev-red";
    else if (st === "DEGRADED") li.className = "sev-amber";
    else if (st === "CONNECTED" || st === "RECOVERED") li.className = "sev-green";
    const ts = (item.occurred_at || "").slice(11, 19);
    li.textContent = `[${ts}] ${item.from_state} → ${st}: ${item.reason}`;
    ul.prepend(li);
    while (ul.children.length > 30) ul.removeChild(ul.lastChild);
  }

  function renderSnapshot(snap) {
    if (!snap) return;
    $("adapter-pill").textContent = `adapter: ${snap.adapter_mode}`;

    const badge = $("link-badge");
    badge.textContent = snap.link_state;
    badge.className = `badge state-${snap.link_state.toLowerCase()}`;

    $("m-age").textContent = snap.heartbeat_age_s !== null ? `${snap.heartbeat_age_s.toFixed(1)} s` : "-- s";
    $("m-loss").textContent = `${snap.rolling_loss_pct.toFixed(1)}%`;
    $("m-buf").textContent = `${snap.edge_buffer_depth} frames`;
    $("m-replayed").textContent = `${snap.total_replayed_frames}`;

    const t = snap.last_telemetry;
    if (t) {
      $("m-mode").textContent = t.flight_mode;
      $("m-armed").textContent = t.armed ? "ARMED" : "DISARMED";
      $("m-alt").textContent = `${t.alt_rel_m.toFixed(1)} m`;
      $("m-speed").textContent = `${t.groundspeed_ms.toFixed(1)} m/s`;
      $("m-hdg").textContent = `${t.heading_deg.toFixed(0)}°`;
      $("m-bat").textContent = `${t.battery_pct.toFixed(1)}%`;

      const pos = [t.lat, t.lon];
      uavMarker.setLatLng(pos);
      uavMarker.setIcon(buildUavIcon(t.heading_deg || 0, Boolean(t.armed)));
      uavMarker.setTooltipContent(`${snap.uav_id || "UAV"} • ${t.alt_rel_m.toFixed(0)}m`);
      const pts = trackLine.getLatLngs();
      const prev = pts.length ? pts[pts.length - 1] : null;
      if (!prev || prev.lat !== t.lat || prev.lng !== t.lon) {
        trackLine.addLatLng(pos);
        if (trackLine.getLatLngs().length > 600) {
          trackLine.setLatLngs(trackLine.getLatLngs().slice(-600));
        }
      }
      if (!mapCentered) {
        map.setView(pos, 16);
        mapCentered = true;
      }

      if (snap.dead_reckoning) {
        const drPos = [snap.dead_reckoning.lat, snap.dead_reckoning.lon];
        drMarker.setLatLng(drPos).addTo(map);
        drLine.setLatLngs([pos, drPos]).addTo(map);
        const cep = snap.dead_reckoning.cep_radius_m || 10;
        drCepCircle.setLatLng(drPos).setRadius(cep).addTo(map);
      } else {
        if (map.hasLayer(drMarker)) map.removeLayer(drMarker);
        if (map.hasLayer(drLine)) map.removeLayer(drLine);
        if (map.hasLayer(drCepCircle)) map.removeLayer(drCepCircle);
      }
    }
  }

  map.on("click", (e) => {
    const wp = { lat: Number(e.latlng.lat.toFixed(6)), lon: Number(e.latlng.lng.toFixed(6)), alt_m: 30, speed_ms: 12 };
    waypoints.push(wp);
    const m = L.marker([wp.lat, wp.lon]).addTo(map).bindTooltip(`WP ${waypoints.length}`, { permanent: true });
    wpMarkers.push(m);
    missionLine.setLatLngs(waypoints.map((w) => [w.lat, w.lon]));
    $("wp-count").textContent = String(waypoints.length);
  });

  async function postJson(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    return res.json();
  }

  $("btn-takeoff").addEventListener("click", async () => {
    const r = await postJson("/api/v1/uav/takeoff", { alt_m: 30 });
    setFeedback(`${r.accepted ? "OK" : "BLOCKED"}: ${r.detail}`);
  });

  $("btn-mission").addEventListener("click", async () => {
    if (!waypoints.length) {
      setFeedback("Click on the map to add at least 1 waypoint first.");
      return;
    }
    const r = await postJson("/api/v1/uav/mission", { waypoints, auto_start: true });
    setFeedback(`${r.accepted ? "OK" : "BLOCKED"}: ${r.detail}`);
  });

  $("btn-rtl").addEventListener("click", async () => {
    const r = await postJson("/api/v1/uav/rtl");
    setFeedback(`${r.accepted ? "OK" : "BLOCKED"}: ${r.detail}`);
  });

  $("btn-clear-wp").addEventListener("click", () => {
    waypoints.length = 0;
    wpMarkers.forEach((m) => map.removeLayer(m));
    wpMarkers.length = 0;
    missionLine.setLatLngs([]);
    $("wp-count").textContent = "0";
    setFeedback("Cleared mission waypoints.");
  });

  $("btn-blackout").addEventListener("click", async () => {
    await postJson("/api/v1/ew/blackout", { duration_s: 15 });
    setFeedback("EW: 15s full radio blackout active (expect LINK_LOST -> FAILSAFE_RTL -> RECOVERED).");
  });

  $("btn-degrade").addEventListener("click", async () => {
    await postJson("/api/v1/ew/fault-profile", { packet_loss_pct: 30, latency_ms: 500, jitter_ms: 150 });
    setFeedback("EW: 30% packet loss + 500ms latency active.");
  });

  $("btn-clear-ew").addEventListener("click", async () => {
    await postJson("/api/v1/ew/clear");
    setFeedback("EW impairments cleared.");
  });

  async function loadInitialIncidents() {
    const res = await fetch("/api/v1/incidents?limit=15");
    const data = await res.json();
    (data.incidents || []).reverse().forEach(addIncidentLine);
  }

  function connectWs() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/telemetry`);
    ws.onopen = () => $("ws-dot").classList.add("online");
    ws.onclose = () => {
      $("ws-dot").classList.remove("online");
      setTimeout(connectWs, 1500);
    };
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.snapshot) renderSnapshot(msg.snapshot);
      if (msg.type === "link_transition" && msg.transition) {
        addIncidentLine(msg.transition);
      }
      if (msg.replayed_this_tick && msg.replayed_this_tick > 0) {
        setFeedback(`Reconciled ${msg.replayed_this_tick} buffered telemetry frames after EW recovery.`);
      }
    };
  }

  loadInitialIncidents();
  connectWs();
})();
