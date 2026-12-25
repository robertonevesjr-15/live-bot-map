(function () {
  "use strict";

  const FEED_URL = window.FEED_URL || "";
  const DISPLAY_TZ = window.DISPLAY_TZ || "Asia/Dubai";
  const DISPLAY_TZ_ABBR = window.DISPLAY_TZ_ABBR || "GST";
  const POLL_MS = 60000;
  const STALE_MINUTES = 45;

  const BASE_VB = { x: 0, y: 0, w: 1120, h: 620 };
  const HUB_COORDS = {
    ops:         { x: 310, y: 205 },
    finance:     { x: 785, y: 195 },
    engineering: { x: 920, y: 425 },
    personal:    { x: 260, y: 455 },
    advisory:    { x: 600, y: 460 },
    other:       { x: 555, y: 120 }
  };

  const state = {
    feed: null,
    sig: "",
    clusterFilter: "all",
    search: "",
    sortBy: "activity",
    selectedBotId: null,
    lockedBotId: null,
    vb: Object.assign({}, BASE_VB),
    targetVb: Object.assign({}, BASE_VB),
    animFrame: null,
    botCoords: {}
  };

  function el(id) { return document.getElementById(id); }

  function fmtTime(iso) {
    if (!iso) return "No activity yet";
    try {
      const d = new Date(iso);
      const parts = new Intl.DateTimeFormat("en-GB", {
        timeZone: DISPLAY_TZ,
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false
      }).format(d);
      return parts + " " + DISPLAY_TZ_ABBR;
    } catch (e) {
      return iso;
    }
  }

  function fmtClock(date) {
    try {
      return new Intl.DateTimeFormat("en-GB", {
        timeZone: DISPLAY_TZ,
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false
      }).format(date) + " " + DISPLAY_TZ_ABBR;
    } catch (e) {
      return date.toTimeString().slice(0, 8);
    }
  }

  function relAge(iso) {
    if (!iso) return "never";
    const diffSec = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
    if (diffSec < 60) return diffSec + "s ago";
    const min = Math.floor(diffSec / 60);
    if (min < 60) return min + "m ago";
    const hr = Math.floor(min / 60);
    if (hr < 24) return hr + "h ago";
    const days = Math.floor(hr / 24);
    return days + "d ago";
  }

  function computeSignature(feed) {
    return JSON.stringify({
      c: (feed.clusters || []).map(function (c) { return c.id + ":" + c.name; }),
      b: (feed.bots || []).map(function (b) { return [b.id, b.status, b.last_active, b.doing, b.activity_score, b.events_24h, b.routines, b.cluster]; }),
      p: (feed.projects || []).map(function (p) { return [p.slug, p.bots]; }),
      t: (feed.ticker || []).slice(0, 12).map(function (t) { return [t.at, t.bot_id, t.what]; })
    });
  }

  function updateClockAndBadge() {
    const clockEl = el("clock-pill");
    if (clockEl) clockEl.textContent = fmtClock(new Date());

    const badge = el("live-badge");
    const badgeText = el("live-badge-text");
    if (!badge || !badgeText || !state.feed) return;

    const ageSec = Math.max(0, Math.floor((Date.now() - new Date(state.feed.generated_at).getTime()) / 1000));
    const ageMin = Math.floor(ageSec / 60);
    badge.classList.remove("stale", "error");
    if (ageMin >= STALE_MINUTES) {
      badge.classList.add("stale");
      badgeText.textContent = "STALE · " + relAge(state.feed.generated_at);
    } else {
      badgeText.textContent = "LIVE · " + relAge(state.feed.generated_at);
    }
  }

  function renderStats() {
    if (!state.feed || !state.feed.stats) return;
    const s = state.feed.stats;
    const map = {
      "stat-total": s.total_bots,
      "stat-active": s.active_now,
      "stat-today": s.active_today,
      "stat-idle": s.idle,
      "stat-routines": s.total_routines,
      "stat-events": s.events_24h
    };
    Object.keys(map).forEach(function (k) {
      const node = el(k);
      if (node) node.textContent = String(map[k]);
    });
  }

  function clusterMap() {
    const m = {};
    ((state.feed && state.feed.clusters) || []).forEach(function (c) { m[c.id] = c; });
    return m;
  }

  function handleFilterChange() {
    const page = document.body.dataset.page;
    renderClusterPills();
    if (page === "map") {
      renderMap();
      focusMatchingView();
    } else if (page === "list") {
      renderCards();
    }
  }

  function renderClusterPills() {
    const wrap = el("cluster-pills");
    if (!wrap || !state.feed) return;
    const counts = {};
    state.feed.bots.forEach(function (b) { counts[b.cluster] = (counts[b.cluster] || 0) + 1; });

    wrap.innerHTML = "";
    const allBtn = document.createElement("button");
    allBtn.className = "pill" + (state.clusterFilter === "all" ? " active" : "");
    allBtn.textContent = "All (" + state.feed.bots.length + ")";
    allBtn.onclick = function () { state.clusterFilter = "all"; handleFilterChange(); };
    wrap.appendChild(allBtn);

    state.feed.clusters.forEach(function (c) {
      const cnt = counts[c.id] || 0;
      if (cnt === 0 && c.id === "other") return;
      const btn = document.createElement("button");
      btn.className = "pill" + (state.clusterFilter === c.id ? " active" : "");
      const sw = document.createElement("span");
      sw.className = "swatch";
      sw.style.background = c.color;
      btn.appendChild(sw);
      btn.appendChild(document.createTextNode(c.name + " (" + cnt + ")"));
      btn.onclick = function () {
        state.clusterFilter = state.clusterFilter === c.id ? "all" : c.id;
        handleFilterChange();
      };
      wrap.appendChild(btn);
    });
  }

  function botMatches(b) {
    if (state.clusterFilter !== "all" && b.cluster !== state.clusterFilter) return false;
    if (state.search) {
      const q = state.search.toLowerCase();
      const cmap = clusterMap();
      const cname = ((cmap[b.cluster] && cmap[b.cluster].name) || "").toLowerCase();
      return (
        b.name.toLowerCase().indexOf(q) !== -1 ||
        b.role.toLowerCase().indexOf(q) !== -1 ||
        b.doing.toLowerCase().indexOf(q) !== -1 ||
        cname.indexOf(q) !== -1
      );
    }
    return true;
  }

  function setSvgViewBox(svg, v) {
    svg.setAttribute("viewBox", v.x.toFixed(1) + " " + v.y.toFixed(1) + " " + v.w.toFixed(1) + " " + v.h.toFixed(1));
  }

  function animateViewBox(target) {
    state.targetVb = Object.assign({}, target);
    if (state.animFrame) cancelAnimationFrame(state.animFrame);
    const svg = el("map-svg");
    if (!svg) return;

    function step() {
      const cur = state.vb;
      const tgt = state.targetVb;
      const ease = 0.18;
      cur.x += (tgt.x - cur.x) * ease;
      cur.y += (tgt.y - cur.y) * ease;
      cur.w += (tgt.w - cur.w) * ease;
      cur.h += (tgt.h - cur.h) * ease;
      setSvgViewBox(svg, cur);
      const done =
        Math.abs(tgt.x - cur.x) < 0.6 &&
        Math.abs(tgt.y - cur.y) < 0.6 &&
        Math.abs(tgt.w - cur.w) < 0.6 &&
        Math.abs(tgt.h - cur.h) < 0.6;
      if (!done) {
        state.animFrame = requestAnimationFrame(step);
      } else {
        state.vb = Object.assign({}, tgt);
        setSvgViewBox(svg, tgt);
        state.animFrame = null;
      }
    }
    state.animFrame = requestAnimationFrame(step);
  }

  function focusMatchingView() {
    if (!state.feed) return;
    if (state.clusterFilter === "all" && !state.search) {
      animateViewBox(BASE_VB);
      return;
    }
    const matched = state.feed.bots.filter(botMatches);
    if (matched.length === 0) {
      animateViewBox(BASE_VB);
      return;
    }
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    matched.forEach(function (b) {
      const pt = state.botCoords[b.id];
      if (!pt) return;
      minX = Math.min(minX, pt.x - 110);
      maxX = Math.max(maxX, pt.x + 110);
      minY = Math.min(minY, pt.y - 80);
      maxY = Math.max(maxY, pt.y + 80);
    });
    if (!isFinite(minX)) return;
    const padW = Math.max(420, maxX - minX);
    const padH = Math.max(240, maxY - minY);
    const aspect = BASE_VB.w / BASE_VB.h;
    let w = padW, h = padH;
    if (w / h > aspect) h = w / aspect;
    else w = h * aspect;
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    animateViewBox({
      x: Math.max(-40, Math.min(BASE_VB.w - w + 40, cx - w / 2)),
      y: Math.max(-30, Math.min(BASE_VB.h - h + 30, cy - h / 2)),
      w: Math.min(BASE_VB.w, w),
      h: Math.min(BASE_VB.h, h)
    });
  }

  function showInspector(bot, lock) {
    const box = el("inspector");
    if (!box) return;
    if (!bot) {
      box.classList.remove("visible");
      return;
    }
    if (lock) state.lockedBotId = bot.id;
    state.selectedBotId = bot.id;
    const cmap = clusterMap();
    const c = cmap[bot.cluster] || { name: "Other", color: "#94a3b8" };

    el("ins-name").textContent = bot.name;
    const cTag = el("ins-cluster");
    cTag.textContent = c.name;
    cTag.style.borderLeft = "3px solid " + c.color;
    const sTag = el("ins-status");
    sTag.className = "tag " + bot.status;
    sTag.textContent = bot.doing;
    el("ins-role").textContent = bot.role;
    el("ins-last").textContent = fmtTime(bot.last_active);
    el("ins-rel").textContent = relAge(bot.last_active);
    el("ins-events").textContent = String(bot.events_24h);
    el("ins-routines").textContent = String(bot.routines);
    box.classList.add("visible");
  }

  function svgEl(tag, attrs) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    Object.keys(attrs || {}).forEach(function (k) { node.setAttribute(k, String(attrs[k])); });
    return node;
  }

  function renderMap() {
    const svg = el("map-svg");
    if (!svg || !state.feed) return;
    svg.innerHTML = "";

    const defs = svgEl("defs");
    const filt = svgEl("filter", { id: "glow", x: "-50%", y: "-50%", width: "200%", height: "200%" });
    filt.appendChild(svgEl("feGaussianBlur", { stdDeviation: "4", result: "blur" }));
    const merge = svgEl("feMerge");
    merge.appendChild(svgEl("feMergeNode", { in: "blur" }));
    merge.appendChild(svgEl("feMergeNode", { in: "SourceGraphic" }));
    filt.appendChild(merge);
    defs.appendChild(filt);
    svg.appendChild(defs);

    const gridG = svgEl("g", { opacity: "0.22" });
    for (let gx = 40; gx < BASE_VB.w; gx += 56) {
      for (let gy = 36; gy < BASE_VB.h; gy += 56) {
        gridG.appendChild(svgEl("circle", { cx: gx, cy: gy, r: 1, fill: "#475569" }));
      }
    }
    svg.appendChild(gridG);

    const byCluster = {};
    state.feed.bots.forEach(function (b) {
      if (!byCluster[b.cluster]) byCluster[b.cluster] = [];
      byCluster[b.cluster].push(b);
    });

    state.botCoords = {};

    const activeHubs = state.feed.clusters.filter(function (c) { return (byCluster[c.id] || []).length > 0; });
    const webG = svgEl("g", { opacity: "0.14" });
    for (let i = 0; i < activeHubs.length; i++) {
      const a = HUB_COORDS[activeHubs[i].id] || { x: 560, y: 310 };
      const b = HUB_COORDS[activeHubs[(i + 1) % activeHubs.length].id] || { x: 560, y: 310 };
      webG.appendChild(svgEl("line", {
        x1: a.x, y1: a.y, x2: b.x, y2: b.y,
        stroke: "#64748b", "stroke-width": 1, "stroke-dasharray": "3 8"
      }));
    }
    svg.appendChild(webG);

    activeHubs.forEach(function (cluster) {
      const hub = HUB_COORDS[cluster.id] || { x: 560, y: 310 };
      const bots = byCluster[cluster.id] || [];
      const anyMatch = bots.some(botMatches);

      const hubG = svgEl("g", { class: "hub-group" + (anyMatch ? "" : " dimmed") });
      const orbitR = bots.length === 1 ? 82 : (bots.length >= 4 ? 116 : 98);
      hubG.appendChild(svgEl("circle", {
        cx: hub.x, cy: hub.y, r: orbitR,
        fill: "none", stroke: cluster.color, "stroke-opacity": 0.14,
        "stroke-width": 1.2, "stroke-dasharray": "4 6"
      }));
      hubG.appendChild(svgEl("circle", {
        cx: hub.x, cy: hub.y, r: 34,
        fill: cluster.color, "fill-opacity": 0.08
      }));
      hubG.appendChild(svgEl("circle", {
        cx: hub.x, cy: hub.y, r: 16,
        fill: "#0d1424", stroke: cluster.color, "stroke-width": 2
      }));
      const countTxt = svgEl("text", {
        x: hub.x, y: hub.y + 4,
        "text-anchor": "middle",
        fill: cluster.color,
        "font-size": "11",
        "font-weight": "700",
        "font-family": "var(--mono)"
      });
      countTxt.textContent = String(bots.length);
      hubG.appendChild(countTxt);

      const labelTxt = svgEl("text", {
        x: hub.x, y: hub.y - 29,
        "text-anchor": "middle",
        fill: "#e2e8f0",
        "font-size": "12",
        "font-weight": "650",
        "letter-spacing": "0.02em"
      });
      labelTxt.textContent = cluster.name;
      hubG.appendChild(labelTxt);
      svg.appendChild(hubG);

      const startAngle = bots.length === 1 ? Math.PI / 5 : (bots.length === 2 ? Math.PI / 7 : -Math.PI / 2 + 0.35);
      bots.forEach(function (bot, idx) {
        const angle = startAngle + (idx * 2 * Math.PI) / bots.length;
        const bx = hub.x + Math.cos(angle) * orbitR;
        const by = hub.y + Math.sin(angle) * orbitR;
        state.botCoords[bot.id] = { x: bx, y: by };

        const match = botMatches(bot);
        const nodeG = svgEl("g", { class: "bot-node" + (match ? "" : " dimmed"), "data-bot-id": bot.id });

        const spokeAttrs = {
          x1: hub.x, y1: hub.y, x2: bx, y2: by,
          stroke: bot.status === "idle" ? "#475569" : cluster.color,
          "stroke-opacity": bot.status === "active" ? 0.65 : (bot.status === "recent" ? 0.35 : 0.2),
          "stroke-width": bot.status === "active" ? 1.8 : 1.1
        };
        if (bot.status === "active") spokeAttrs.class = "spoke-active";
        nodeG.appendChild(svgEl("line", spokeAttrs));

        const r = Math.round(12 + (bot.activity_score / 100) * 10);

        if (bot.status === "active") {
          nodeG.appendChild(svgEl("circle", { cx: bx, cy: by, r: r, stroke: cluster.color, class: "bot-pulse" }));
          nodeG.appendChild(svgEl("circle", { cx: bx, cy: by, r: r, stroke: cluster.color, class: "bot-pulse-2" }));
        } else if (bot.status === "recent") {
          nodeG.appendChild(svgEl("circle", { cx: bx, cy: by, r: r + 7, fill: cluster.color, "fill-opacity": 0.14 }));
        }

        const core = svgEl("circle", {
          cx: bx, cy: by, r: r,
          fill: bot.status === "idle" ? "#1e293b" : cluster.color,
          "fill-opacity": bot.status === "active" ? 0.95 : (bot.status === "recent" ? 0.72 : 0.65),
          stroke: bot.status === "idle" ? "#475569" : "#f8fafc",
          "stroke-opacity": bot.status === "idle" ? 0.55 : 0.85,
          "stroke-width": bot.status === "active" ? 2 : 1.3
        });
        if (bot.status !== "idle") core.setAttribute("filter", "url(#glow)");
        nodeG.appendChild(core);

        const lbl = svgEl("text", {
          x: bx, y: by + r + 15,
          "text-anchor": "middle",
          fill: bot.status === "idle" ? "#94a3b8" : "#f1f5f9",
          "font-size": "11.5",
          "font-weight": bot.status === "active" ? "650" : "500"
        });
        lbl.textContent = bot.name;
        nodeG.appendChild(lbl);

        if (bot.status === "active") {
          const sub = svgEl("text", {
            x: bx, y: by + r + 28,
            "text-anchor": "middle",
            fill: "#6ee7b7",
            "font-size": "9.5",
            "font-family": "var(--mono)"
          });
          sub.textContent = bot.doing;
          nodeG.appendChild(sub);
        }

        nodeG.addEventListener("mouseenter", function () {
          if (!state.lockedBotId) showInspector(bot, false);
        });
        nodeG.addEventListener("mouseleave", function () {
          if (!state.lockedBotId) showInspector(null, false);
        });
        nodeG.addEventListener("click", function (ev) {
          ev.stopPropagation();
          showInspector(bot, true);
        });

        svg.appendChild(nodeG);
      });
    });

    svg.onclick = function () {
      state.lockedBotId = null;
      showInspector(null, false);
    };
  }

  function renderTicker() {
    const list = el("ticker-list");
    if (!list || !state.feed) return;
    const cmap = clusterMap();
    const botsById = {};
    state.feed.bots.forEach(function (b) { botsById[b.id] = b; });

    list.innerHTML = "";
    const items = state.feed.ticker || [];
    if (items.length === 0) {
      list.innerHTML = "<div style=\"padding:14px;color:var(--text-dim);font-size:12.5px;\">No recent activity recorded.</div>";
      return;
    }

    items.forEach(function (item) {
      const c = cmap[item.cluster] || { color: "#94a3b8" };
      const row = document.createElement("div");
      row.className = "ticker-item";

      const dot = document.createElement("span");
      dot.className = "ticker-dot";
      dot.style.background = c.color;

      const body = document.createElement("div");
      body.className = "ticker-body";

      const bEl = document.createElement("div");
      bEl.className = "ticker-bot";
      bEl.textContent = item.bot_name;

      const wEl = document.createElement("div");
      wEl.className = "ticker-what";
      wEl.textContent = item.what;

      const tEl = document.createElement("div");
      tEl.className = "ticker-time";
      tEl.textContent = fmtTime(item.at) + " · " + relAge(item.at);

      body.appendChild(bEl);
      body.appendChild(wEl);
      body.appendChild(tEl);
      row.appendChild(dot);
      row.appendChild(body);

      row.onclick = function () {
        const bot = botsById[item.bot_id];
        if (bot) {
          showInspector(bot, true);
          const pt = state.botCoords[bot.id];
          if (pt) {
            animateViewBox({ x: Math.max(0, pt.x - 280), y: Math.max(0, pt.y - 160), w: 560, h: 310 });
          }
        }
      };
      list.appendChild(row);
    });
  }

  function renderCards() {
    const grid = el("cards-grid");
    if (!grid || !state.feed) return;
    const cmap = clusterMap();
    const bots = state.feed.bots.filter(botMatches);

    if (state.sortBy === "activity") {
      bots.sort(function (a, b) { return (b.activity_score - a.activity_score) || a.name.localeCompare(b.name); });
    } else if (state.sortBy === "name") {
      bots.sort(function (a, b) { return a.name.localeCompare(b.name); });
    } else if (state.sortBy === "cluster") {
      bots.sort(function (a, b) { return a.cluster.localeCompare(b.cluster) || a.name.localeCompare(b.name); });
    }

    grid.innerHTML = "";
    if (bots.length === 0) {
      grid.innerHTML = "<div style=\"grid-column:1/-1;padding:30px;text-align:center;color:var(--text-muted);\">No bots match your filter.</div>";
      return;
    }

    bots.forEach(function (bot) {
      const c = cmap[bot.cluster] || { name: "Other", color: "#94a3b8" };
      const card = document.createElement("article");
      card.className = "bot-card";

      const top = document.createElement("div");
      top.className = "bot-card-top";
      const nameDiv = document.createElement("div");
      nameDiv.className = "bot-card-name";
      const dot = document.createElement("span");
      dot.className = "status-dot " + bot.status;
      nameDiv.appendChild(dot);
      nameDiv.appendChild(document.createTextNode(bot.name));

      const statusTag = document.createElement("span");
      statusTag.className = "tag " + bot.status;
      statusTag.textContent = bot.doing;
      top.appendChild(nameDiv);
      top.appendChild(statusTag);

      const clusterWrap = document.createElement("div");
      const cSpan = document.createElement("span");
      cSpan.className = "tag";
      cSpan.style.borderLeft = "3px solid " + c.color;
      cSpan.textContent = c.name;
      clusterWrap.appendChild(cSpan);

      const roleDiv = document.createElement("div");
      roleDiv.className = "bot-card-role";
      roleDiv.textContent = bot.role;

      const foot = document.createElement("div");
      foot.className = "bot-card-foot";
      const leftF = document.createElement("span");
      leftF.textContent = "Last: " + fmtTime(bot.last_active);
      const rightF = document.createElement("span");
      rightF.textContent = bot.events_24h + " ev/24h · " + bot.routines + " routines";
      foot.appendChild(leftF);
      foot.appendChild(rightF);

      card.appendChild(top);
      card.appendChild(clusterWrap);
      card.appendChild(roleDiv);
      card.appendChild(foot);
      grid.appendChild(card);
    });
  }

  function constellationSlots(clusterId, count) {
    var presets = {
      ops: [
        { x: 168, y: 176 },
        { x: 286, y: 104 },
        { x: 412, y: 168 },
        { x: 274, y: 252 }
      ],
      finance: [
        { x: 704, y: 126 },
        { x: 872, y: 198 }
      ],
      engineering: [
        { x: 986, y: 368 }
      ],
      personal: [
        { x: 146, y: 432 },
        { x: 292, y: 516 }
      ],
      advisory: [
        { x: 536, y: 404 },
        { x: 684, y: 512 }
      ],
      other: [
        { x: 500, y: 72 },
        { x: 612, y: 64 },
        { x: 556, y: 128 }
      ]
    };
    var base = presets[clusterId] || presets.other;
    var out = [];
    for (var i = 0; i < count; i++) {
      if (i < base.length) {
        out.push({ x: base[i].x, y: base[i].y });
      } else {
        var anchor = base[base.length - 1];
        var k = i - base.length + 1;
        out.push({
          x: anchor.x + Math.cos(k * 1.7) * (36 + k * 10),
          y: anchor.y + Math.sin(k * 1.7) * (28 + k * 8)
        });
      }
    }
    return out;
  }

  function starPolygon(cx, cy, outer, inner) {
    var pts = [];
    for (var i = 0; i < 8; i++) {
      var ang = -Math.PI / 2 + (i * Math.PI) / 4;
      var rad = i % 2 === 0 ? outer : inner;
      pts.push((cx + Math.cos(ang) * rad).toFixed(1) + "," + (cy + Math.sin(ang) * rad).toFixed(1));
    }
    return pts.join(" ");
  }

  function drawStarfield(svg) {
    var seed = 1337;
    function rnd() {
      seed = (seed * 16807) % 2147483647;
      return (seed - 1) / 2147483646;
    }
    var g = svgEl("g", { class: "starfield", "aria-hidden": "true" });
    for (var i = 0; i < 160; i++) {
      var x = rnd() * 1120;
      var y = rnd() * 640;
      var r = 0.35 + rnd() * 1.35;
      var op = 0.22 + rnd() * 0.7;
      var star = svgEl("circle", {
        cx: x.toFixed(1),
        cy: y.toFixed(1),
        r: r.toFixed(2),
        fill: i % 5 === 0 ? "#bfdbfe" : "#e2e8f0",
        opacity: op.toFixed(2)
      });
      if (i % 11 === 0) star.setAttribute("class", "twinkle");
      g.appendChild(star);
    }
    svg.appendChild(g);
  }

  function renderConstellation() {
    var svg = el("constellation-svg");
    var note = el("constellation-note");
    if (!svg || !state.feed) return;
    svg.innerHTML = "";

    var defs = svgEl("defs");
    var filt = svgEl("filter", { id: "star-glow", x: "-80%", y: "-80%", width: "260%", height: "260%" });
    filt.appendChild(svgEl("feGaussianBlur", { stdDeviation: "3.4", result: "blur" }));
    var merge = svgEl("feMerge");
    merge.appendChild(svgEl("feMergeNode", { in: "blur" }));
    merge.appendChild(svgEl("feMergeNode", { in: "SourceGraphic" }));
    filt.appendChild(merge);
    defs.appendChild(filt);
    svg.appendChild(defs);

    drawStarfield(svg);

    var projects = state.feed.projects || [];
    var botCount = state.feed.bots.length;
    if (note) {
      if (projects.length === 0) {
        note.textContent = "0 published projects — showing all " + botCount + " bots";
        note.hidden = false;
      } else {
        note.textContent = projects.length + (projects.length === 1 ? " published project" : " published projects");
        note.hidden = false;
      }
    }

    var byCluster = {};
    state.feed.bots.forEach(function (b) {
      if (!byCluster[b.cluster]) byCluster[b.cluster] = [];
      byCluster[b.cluster].push(b);
    });

    var positions = {};
    var cmap = clusterMap();
    var linesG = svgEl("g", { class: "constellation-lines" });
    svg.appendChild(linesG);

    state.feed.clusters.forEach(function (cluster) {
      var bots = byCluster[cluster.id] || [];
      if (bots.length === 0) return;
      var slots = constellationSlots(cluster.id, bots.length);
      bots.forEach(function (bot, idx) {
        positions[bot.id] = slots[idx];
      });

      for (var i = 0; i < bots.length - 1; i++) {
        var a = slots[i];
        var b = slots[i + 1];
        linesG.appendChild(svgEl("line", {
          x1: a.x, y1: a.y, x2: b.x, y2: b.y,
          stroke: cluster.color,
          "stroke-opacity": 0.42,
          "stroke-width": 1.15,
          class: "cluster-star-line"
        }));
      }
      if (bots.length >= 3) {
        var first = slots[0];
        var last = slots[bots.length - 1];
        linesG.appendChild(svgEl("line", {
          x1: last.x, y1: last.y, x2: first.x, y2: first.y,
          stroke: cluster.color,
          "stroke-opacity": 0.28,
          "stroke-width": 1,
          class: "cluster-star-line"
        }));
      }

      var cx = 0, cy = 0;
      slots.forEach(function (p) { cx += p.x; cy += p.y; });
      cx /= slots.length;
      cy /= slots.length;
      var label = svgEl("text", {
        x: cx,
        y: Math.min.apply(null, slots.map(function (p) { return p.y; })) - 28,
        "text-anchor": "middle",
        fill: cluster.color,
        "font-size": "12",
        "font-weight": "650",
        "letter-spacing": "0.04em",
        opacity: "0.92"
      });
      label.textContent = cluster.name;
      svg.appendChild(label);
    });

    var botsById = {};
    state.feed.bots.forEach(function (b) { botsById[b.id] = b; });

    if (projects.length > 0) {
      var projG = svgEl("g", { class: "project-links" });
      svg.appendChild(projG);
      projects.forEach(function (proj, pi) {
        var px = 560 + (pi - (projects.length - 1) / 2) * 150;
        var py = 318;
        var linked = (proj.bots || []).filter(function (bid) { return positions[bid]; });
        linked.forEach(function (bid) {
          var pt = positions[bid];
          projG.appendChild(svgEl("line", {
            x1: px, y1: py, x2: pt.x, y2: pt.y,
            stroke: "#fde68a",
            "stroke-opacity": 0.45,
            "stroke-width": 1.1,
            "stroke-dasharray": "4 6",
            class: "project-link"
          }));
        });

        var node = svgEl("g", { class: "project-node", "data-project": proj.slug });
        node.appendChild(svgEl("polygon", {
          points: (px) + "," + (py - 13) + " " + (px + 13) + "," + py + " " + px + "," + (py + 13) + " " + (px - 13) + "," + py,
          fill: "#fbbf24",
          "fill-opacity": 0.9,
          stroke: "#fff7ed",
          "stroke-width": 1.2,
          filter: "url(#star-glow)"
        }));
        var pname = svgEl("text", {
          x: px, y: py + 30,
          "text-anchor": "middle",
          fill: "#fde68a",
          "font-size": "12",
          "font-weight": "650"
        });
        pname.textContent = proj.name;
        node.appendChild(pname);
        if (!proj.bots || proj.bots.length === 0 || linked.length === 0) {
          var emptyLbl = svgEl("text", {
            x: px, y: py + 45,
            "text-anchor": "middle",
            fill: "#94a3b8",
            "font-size": "10.5"
          });
          emptyLbl.textContent = "No bots linked yet";
          node.appendChild(emptyLbl);
        }
        projG.appendChild(node);
      });
    }

    state.feed.bots.forEach(function (bot) {
      var pt = positions[bot.id];
      if (!pt) return;
      var cluster = cmap[bot.cluster] || { name: "Other", color: "#94a3b8" };
      var nodeG = svgEl("g", { class: "bot-node star-node", "data-bot-id": bot.id });
      var outer = Math.round(9 + (bot.activity_score / 100) * 8);
      var inner = Math.max(3.5, outer * 0.42);

      if (bot.status === "active") {
        nodeG.appendChild(svgEl("circle", {
          cx: pt.x, cy: pt.y, r: outer, stroke: cluster.color, class: "bot-pulse"
        }));
        nodeG.appendChild(svgEl("circle", {
          cx: pt.x, cy: pt.y, r: outer, stroke: cluster.color, class: "bot-pulse-2"
        }));
      } else if (bot.status === "recent") {
        nodeG.appendChild(svgEl("circle", {
          cx: pt.x, cy: pt.y, r: outer + 8,
          fill: cluster.color, "fill-opacity": 0.16
        }));
      }

      var star = svgEl("polygon", {
        points: starPolygon(pt.x, pt.y, outer, inner),
        fill: bot.status === "idle" ? "#334155" : cluster.color,
        "fill-opacity": bot.status === "active" ? 0.98 : (bot.status === "recent" ? 0.82 : 0.55),
        stroke: bot.status === "idle" ? "#64748b" : "#f8fafc",
        "stroke-opacity": bot.status === "idle" ? 0.55 : 0.9,
        "stroke-width": bot.status === "active" ? 1.3 : 1
      });
      if (bot.status !== "idle") star.setAttribute("filter", "url(#star-glow)");
      nodeG.appendChild(star);

      nodeG.appendChild(svgEl("circle", {
        cx: pt.x, cy: pt.y, r: Math.max(1.6, inner * 0.45),
        fill: bot.status === "idle" ? "#94a3b8" : "#ffffff",
        "fill-opacity": bot.status === "idle" ? 0.55 : 0.95
      }));

      var labelBelow = pt.y < 500;
      var lbl = svgEl("text", {
        x: labelBelow ? pt.x : pt.x + outer + 10,
        y: labelBelow ? pt.y + outer + 24 : pt.y + 4,
        "text-anchor": labelBelow ? "middle" : "start",
        fill: bot.status === "idle" ? "#94a3b8" : "#f1f5f9",
        "font-size": "11.5",
        "font-weight": bot.status === "active" ? "650" : "500"
      });
      lbl.textContent = bot.name;
      nodeG.appendChild(lbl);

      if (bot.status === "active") {
        var sub = svgEl("text", {
          x: pt.x, y: pt.y + outer + 35,
          "text-anchor": "middle",
          fill: "#6ee7b7",
          "font-size": "9.5",
          "font-family": "var(--mono)"
        });
        sub.textContent = bot.doing;
        nodeG.appendChild(sub);
      }

      nodeG.addEventListener("mouseenter", function () {
        if (!state.lockedBotId) showInspector(bot, false);
      });
      nodeG.addEventListener("mouseleave", function () {
        if (!state.lockedBotId) showInspector(null, false);
      });
      nodeG.addEventListener("click", function (ev) {
        ev.stopPropagation();
        showInspector(bot, true);
      });
      svg.appendChild(nodeG);
    });

    svg.onclick = function () {
      state.lockedBotId = null;
      showInspector(null, false);
    };
  }

  function renderAll() {
    renderStats();
    updateClockAndBadge();
    const page = document.body.dataset.page;
    if (page === "map") {
      renderClusterPills();
      renderMap();
      renderTicker();
    } else if (page === "list") {
      renderClusterPills();
      renderCards();
    } else if (page === "constellation") {
      renderConstellation();
    }
  }

  async function pollFeed() {
    if (!FEED_URL) return;
    try {
      const sep = FEED_URL.indexOf("?") !== -1 ? "&" : "?";
      const resp = await fetch(FEED_URL + sep + "v=" + Date.now(), { cache: "no-store" });
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      const data = await resp.json();
      const sig = computeSignature(data);
      const firstLoad = !state.feed;
      state.feed = data;
      if (firstLoad || sig !== state.sig) {
        state.sig = sig;
        renderAll();
      } else {
        updateClockAndBadge();
      }
    } catch (err) {
      const badge = el("live-badge");
      const badgeText = el("live-badge-text");
      if (badge && badgeText) {
        badge.classList.remove("stale");
        badge.classList.add("error");
        badgeText.textContent = "FEED ERROR";
      }
      console.error("Failed to fetch feed:", err);
    }
  }

  function bindControls() {
    const search = el("search-input");
    if (search) {
      search.addEventListener("input", function () {
        state.search = search.value.trim();
        if (document.body.dataset.page === "map") {
          renderMap();
          focusMatchingView();
        } else if (document.body.dataset.page === "list") {
          renderCards();
        }
      });
    }

    const sortSel = el("sort-select");
    if (sortSel) {
      sortSel.addEventListener("change", function () {
        state.sortBy = sortSel.value;
        renderCards();
      });
    }

    const closeBtn = el("ins-close");
    if (closeBtn) {
      closeBtn.addEventListener("click", function () {
        state.lockedBotId = null;
        showInspector(null, false);
      });
    }

    const zin = el("zoom-in");
    const zout = el("zoom-out");
    const zrst = el("zoom-reset");
    if (zin) zin.onclick = function () {
      const nw = Math.max(380, state.targetVb.w * 0.78);
      const nh = Math.max(210, state.targetVb.h * 0.78);
      animateViewBox({
        x: state.targetVb.x + (state.targetVb.w - nw) / 2,
        y: state.targetVb.y + (state.targetVb.h - nh) / 2,
        w: nw, h: nh
      });
    };
    if (zout) zout.onclick = function () {
      const nw = Math.min(BASE_VB.w, state.targetVb.w * 1.28);
      const nh = Math.min(BASE_VB.h, state.targetVb.h * 1.28);
      animateViewBox({
        x: Math.max(0, Math.min(BASE_VB.w - nw, state.targetVb.x - (nw - state.targetVb.w) / 2)),
        y: Math.max(0, Math.min(BASE_VB.h - nh, state.targetVb.y - (nh - state.targetVb.h) / 2)),
        w: nw, h: nh
      });
    };
    if (zrst) zrst.onclick = function () {
      state.clusterFilter = "all";
      state.search = "";
      if (search) search.value = "";
      renderAll();
      animateViewBox(BASE_VB);
    };
  }

  document.addEventListener("DOMContentLoaded", function () {
    bindControls();
    updateClockAndBadge();
    pollFeed();
    setInterval(pollFeed, POLL_MS);
    setInterval(updateClockAndBadge, 1000);
  });
})();
