/* UrjaSense dashboard controller: routing, live stream, and the eight pages. */
(function () {
  "use strict";
  var $ = U.$, esc = U.esc;
  var S = {
    meta: null, summary: null, last: null, page: null, buffer: [], alerts: [], unread: 0, cache: {},
    anRange: "30d", opt: { tasks: null, comfort: 0.5, limit: 5 }, optData: null, billMonth: null,
    wi: { ac_delta: 0, shift: 0, standby_cut: 0, solar_kwp: 3, bldc: false, tod: true }, wiBasis: null,
    breakdownToday: null, faultTimers: {}, hwSeries: {},
  };
  var CAT_IDS = ["cooling", "heating", "kitchen", "lighting", "electronics", "laundry", "ev"];

  /* ------------------------------------------------------------------ data */
  function load(path, ttl) {
    var c = S.cache[path], now = Date.now();
    if (c && now - c.t < (ttl == null ? 60000 : ttl)) return Promise.resolve(c.data);
    return API.get(path).then(function (d) { S.cache[path] = { t: now, data: d }; return d; });
  }
  function forget(prefix) { Object.keys(S.cache).forEach(function (k) { if (k.indexOf(prefix) === 0) delete S.cache[k]; }); }
  function fail(where) {
    return function (e) { console.error(where, e); toast({ severity: "warning", title: "Could not load " + where, message: e.message || String(e) }); };
  }
  function appName(id) {
    var a = (S.meta.appliances || []).find(function (x) { return x.id === id; });
    return a ? a.name : id;
  }

  /* ------------------------------------------------------------------ shell */
  function icons(root) {
    (root || document).querySelectorAll("[data-icon]").forEach(function (n) {
      n.outerHTML = window.icon(n.getAttribute("data-icon"));
    });
  }
  var PAGES = {};
  function route() {
    var p = (location.hash || "#overview").slice(1);
    if (!PAGES[p]) p = "overview";
    activate(p);
  }
  function activate(p) {
    S.page = p;
    document.querySelectorAll(".page").forEach(function (s) { s.classList.toggle("active", s.id === "page-" + p); });
    document.querySelectorAll(".nav-btn").forEach(function (b) {
      if (b.getAttribute("data-page") === p) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
    });
    var sec = $("page-" + p);
    U.setText("page-title", sec.getAttribute("data-title").replace("&amp;", "&"));
    U.setText("page-sub", sec.getAttribute("data-sub"));
    $("side").classList.remove("open");
    if (p === "faults") { S.unread = 0; badge(); }
    PAGES[p]();
    requestAnimationFrame(function () { Charts.renderDirty(); Charts.resize(); });
    window.scrollTo(0, 0);
  }
  function badge() {
    var b = $("nav-badge");
    b.hidden = S.unread <= 0;
    b.textContent = S.unread > 9 ? "9+" : String(S.unread);
  }
  function setTheme(t) {
    document.documentElement.setAttribute("data-theme", t);
    try { localStorage.setItem("urja-theme", t); } catch (e) { /* storage blocked */ }
    $("theme-btn").innerHTML = window.icon(t === "dark" ? "sun" : "moon");
    $("theme-btn").setAttribute("aria-label", t === "dark" ? "Switch to light theme" : "Switch to dark theme");
    Charts.retheme();
    if (S.last) EnergyFlow.update(S.last);
  }
  function clock() {
    var d = new Date(Date.now() + (new Date().getTimezoneOffset() + 330) * 60000);
    var p = function (n) { return (n < 10 ? "0" : "") + n; };
    U.setText("clock", p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds()));
  }
  function toast(a) {
    var box = $("toasts");
    var el = document.createElement("div");
    el.className = "toast";
    el.innerHTML = U.sevChip(a.severity || "info") +
      '<button class="icon-btn" style="width:26px;height:26px" aria-label="Dismiss">' + window.icon("x") + "</button>" +
      '<div class="alert-title"></div><div class="alert-msg"></div>';
    el.querySelector(".alert-title").textContent = a.title || "";
    el.querySelector(".alert-msg").textContent = a.message || "";
    el.querySelector("button").onclick = function () { el.remove(); };
    box.insertBefore(el, box.firstChild);
    while (box.children.length > 4) box.lastChild.remove();
    setTimeout(function () { el.remove(); }, a.severity === "critical" ? 15000 : 9000);
  }

  function alertItem(a, withAck) {
    return '<div class="alert-item' + (a.acknowledged ? " acked" : "") + '">' + U.sevChip(a.severity) +
      '<div class="alert-title">' + esc(a.title) + '</div><div class="alert-time">' + esc(U.dateTime(a.ts)) + "</div>" +
      '<div class="alert-msg">' + esc(a.message) +
      (withAck && !a.acknowledged ? ' <button class="ghost" style="height:24px;margin-left:6px" data-ack="' + a.id + '">Mark read</button>' : "") +
      "</div></div>";
  }
  function renderAlertLists() {
    var empty = '<div class="empty">No alerts yet. Inject a fault from the fault lab to see one arrive.</div>';
    U.setHTML("ov-alerts", S.alerts.length ? S.alerts.slice(0, 6).map(function (a) { return alertItem(a, false); }).join("") : empty);
    U.setHTML("fa-alerts", S.alerts.length ? S.alerts.slice(0, 40).map(function (a) { return alertItem(a, true); }).join("") : empty);
  }

  /* ------------------------------------------------------------------ live stream */
  var live = {
    status: function (st) {
      var dot = $("conn-dot");
      dot.className = "dot " + (st === "live" || st === "demo" ? "on" : "wait");
      U.setText("conn-text", st === "live" ? "Live" : st === "demo" ? "Live (demo)" : "Reconnecting");
    },
    hello: function (m) {
      S.buffer = (m.buffer || []).slice(-300);
      S.alerts = (m.alerts || []).slice();
      renderAlertLists();
      liveChart();
      if (m.last) live.tick(m.last);
    },
    tick: function (s) {
      S.last = s;
      S.buffer.push({ ts: s.ts, load_w: s.load_w, solar_w: s.solar_w, import_w: s.import_w, voltage: s.voltage });
      if (S.buffer.length > 300) S.buffer.shift();
      U.setText("chip-temp-v", s.temp_c.toFixed(0) + " °C");
      var tod = { solar: "Solar hours", peak: "Peak hours", normal: "Normal hours" }[s.tod];
      U.setText("chip-tod-v", U.inr(s.price, 2) + "/kWh");
      U.setText("chip-tod-p", tod);
      $("chip-tod").className = "chip" + (s.tod === "solar" ? " tod-solar" : s.tod === "peak" ? " tod-peak" : "");
      if (S.page === "overview") overviewTick(s);
      if (S.page === "devices") hardwareTick(s);
      if (S.page === "faults") faultButtons(s.faults || []);
    },
    alert: function (a) {
      S.alerts.unshift(a);
      if (S.alerts.length > 100) S.alerts.pop();
      renderAlertLists();
      toast(a);
      if (S.page !== "faults") { S.unread++; badge(); }
    },
  };

  /* ================================================================== OVERVIEW */
  function buildAppRows() {
    var html = S.meta.appliances.map(function (a) {
      return '<div class="app-row" id="app-' + a.id + '">' +
        '<div class="app-icon">' + window.icon(a.icon) + "</div>" +
        '<div style="min-width:0"><div class="app-name">' + esc(a.name) + '</div><div class="app-room">' + esc(a.room) +
        ' <span class="app-state" id="app-st-' + a.id + '">Off</span></div></div>' +
        '<div class="app-bar-wrap"><div class="app-bar"><i id="app-bar-' + a.id + '"></i></div></div>' +
        '<div class="app-w num" id="app-w-' + a.id + '">--</div>' +
        '<div class="app-kwh num" id="app-k-' + a.id + '">--</div></div>';
    }).join("");
    U.setHTML("ov-apps", html);
  }

  function overviewTick(s) {
    var kw = s.load_w / 1000;
    U.setText("ov-kw", kw.toFixed(2));
    var h = parseInt(s.ts.slice(11, 13), 10);
    if (S.summary && S.summary.typical_kw_by_hour) {
      var typ = S.summary.typical_kw_by_hour[h];
      if (typ > 0.05) {
        var d = (kw - typ) / typ;
        U.setText("ov-delta", Math.abs(d) < 0.05 ? "About usual for " + s.ts.slice(11, 13) + ":00 (" + typ.toFixed(2) + " kW)" :
          Math.round(Math.abs(d) * 100) + "% " + (d > 0 ? "more" : "less") + " than usual for " + s.ts.slice(11, 13) + ":00 (" + typ.toFixed(2) + " kW)");
      }
    }
    var lim = S.meta.site.sanctioned_load_kw * 1000, pct = s.import_w / lim;
    var fill = $("ov-meter-fill");
    fill.style.width = Math.min(100, pct * 100).toFixed(1) + "%";
    fill.className = "meter-fill" + (pct > 0.85 ? " crit" : pct > 0.6 ? " warn" : "");
    U.setText("ov-meter-pct", "Grid import " + Math.round(pct * 100) + "% of sanctioned load");
    U.setText("ov-meter-limit", S.meta.site.sanctioned_load_kw + " kW sanctioned");
    EnergyFlow.update(s);
    liveChartUpdate();

    var t = s.today;
    $("ov-today-kwh").innerHTML = t.load_kwh.toFixed(1) + "<small>kWh</small>";
    if (S.summary) {
      var y = S.summary.yesterday_same_time.load_kwh;
      if (y > 0) {
        var dd = (t.load_kwh - y) / y;
        $("ov-today-kwh-sub").innerHTML = '<span class="' + (dd > 0 ? "up-bad" : "down-good") + '">' +
          Math.round(Math.abs(dd) * 100) + "% " + (dd > 0 ? "more" : "less") + "</span> than yesterday by now";
      }
    }
    U.setText("ov-today-cost", U.inr(t.cost));
    U.setText("ov-today-cost-sub", "Grid now " + U.inr(s.price, 2) + " per kWh, " +
      ({ solar: "solar hours", peak: "peak hours", normal: "normal hours" }[s.tod]));
    $("ov-solar").innerHTML = t.solar_kwh.toFixed(1) + "<small>kWh</small>";
    var selfUse = t.solar_kwh > 0 ? (t.solar_kwh - t.export_kwh) / t.solar_kwh : 0;
    U.setText("ov-solar-sub", t.solar_kwh > 0.05 ? Math.round(selfUse * 100) + "% used at home, the rest exported" : "No solar yet today");
    $("ov-co2").innerHTML = t.co2_kg.toFixed(1) + "<small>kg CO₂</small>";
    U.setText("ov-co2-sub", "Solar avoided " + (t.solar_kwh * S.meta.emission_factor).toFixed(1) + " kg");

    S.meta.appliances.forEach(function (a) {
      var v = s.apps[a.id];
      if (!v) return;
      var row = $("app-" + a.id);
      row.classList.toggle("on", !!v[1]);
      U.setText("app-st-" + a.id, v[1] ? "On" : (v[0] > 0.5 ? "Standby" : "Off"));
      $("app-w-" + a.id).innerHTML = v[0] >= 1000 ? (v[0] / 1000).toFixed(2) + " <small>kW</small>" : Math.round(v[0]) + " <small>W</small>";
      $("app-bar-" + a.id).style.width = Math.min(100, v[0] / Math.max(a.rated_w, 1) * 100).toFixed(1) + "%";
    });
    var on = S.meta.appliances.filter(function (a) { return s.apps[a.id] && s.apps[a.id][1]; }).length;
    U.setText("ov-apps-cap", on + " of " + S.meta.appliances.length + " running now");

    U.setText("pq-v", s.voltage.toFixed(1) + " V");
    pin("pq-v", s.voltage, 196, 264, S.meta.alert_rules.voltage_warn_low, S.meta.alert_rules.voltage_warn_high);
    U.setText("pq-a", s.current.toFixed(1) + " A");
    U.setText("pq-a-sub", "About " + Math.round(S.meta.site.sanctioned_load_kw * 1000 / 230) + " A at sanctioned load");
    U.setText("pq-pf", s.pf.toFixed(2));
    U.setText("pq-pf-sub", s.pf >= 0.9 ? "Good (0.9 or above)" : s.pf >= 0.8 ? "Fair - inductive loads running" : "Poor");
    U.setText("pq-hz", s.frequency.toFixed(2) + " Hz");
    pin("pq-hz", s.frequency, 49.7, 50.3, 49.9, 50.05);
  }
  function pin(id, v, lo, hi, okLo, okHi) {
    var ok = $(id + "-ok"), p = $(id + "-pin");
    ok.style.left = ((okLo - lo) / (hi - lo) * 100) + "%";
    ok.style.width = ((okHi - okLo) / (hi - lo) * 100) + "%";
    p.style.left = Math.max(0, Math.min(100, (v - lo) / (hi - lo) * 100)) + "%";
  }

  function liveChart() {
    Charts.set("ch-live", function (t) {
      return {
        animation: false, grid: Charts.grid({ top: 30, left: 4, right: 8, bottom: 2 }),
        legend: Charts.legend(t, { data: ["Home load", "Solar"] }),
        tooltip: Charts.tooltip(t, Charts.axisFormatter(t, function (v) { return v.toFixed(2) + " kW"; },
          function (p) { return U.hhmm(fmtDate(new Date(p.value[0]))); })),
        xAxis: Charts.timeAxis(t, { minInterval: 60000, axisLabel: { color: t.ink2, fontSize: 12, hideOverlap: true,
          formatter: function (v) { var d = new Date(v); return d.getSeconds() === 0 ? U.hhmm(fmtDate(d)) : ""; } } }),
        yAxis: Charts.valAxis(t, { name: "kW", min: 0 }),
        series: [
          Charts.line("Home load", liveData("load_w"), t.s[0], { areaStyle: Charts.area(t.s[0], 0.12) }),
          Charts.line("Solar", liveData("solar_w"), t.s[1]),
        ],
      };
    });
  }
  function liveData(key) {
    return S.buffer.map(function (b) { return [U.parseTs(b.ts).getTime(), Math.round(b[key]) / 1000]; });
  }
  function liveChartUpdate() {
    Charts.patch("ch-live", { series: [{ data: liveData("load_w") }, { data: liveData("solar_w") }] });
  }
  function fmtDate(d) {
    var p = function (n) { return (n < 10 ? "0" : "") + n; };
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
  }

  function refreshSummary() {
    return load("/api/summary", 30000).then(function (s) {
      S.summary = s;
      U.setText("ov-bill", U.inr(s.month.bill_to_date));
      U.setText("ov-bill-sub", "Heading for " + U.inr(s.month.projected_bill) + " by month end");
      return s;
    });
  }

  PAGES.overview = function () {
    refreshSummary().catch(fail("summary"));
    liveChart();
    Promise.all([load("/api/series?range=24h", 60000), load("/api/forecast", 120000).catch(function () { return null; })])
      .then(function (r) { todayChart(r[0], r[1]); }).catch(fail("today's profile"));
    load("/api/breakdown?range=today", 60000).then(function (b) {
      S.breakdownToday = b;
      b.appliances.forEach(function (a) { U.setText("app-k-" + a.id, a.kwh.toFixed(2) + " kWh"); });
      todayRank(b);
    }).catch(fail("today's breakdown"));
    if (S.last) overviewTick(S.last);
  };

  function todayChart(series, fc) {
    var day = (S.last ? S.last.ts : series.end).slice(0, 10);
    var measured = new Array(24).fill(null), counts = new Array(24).fill(0), forecast = new Array(24).fill(null);
    series.labels.forEach(function (ts, i) {
      if (ts.slice(0, 10) !== day) return;
      var h = parseInt(ts.slice(11, 13), 10);
      measured[h] = (measured[h] || 0) + series.load[i];
      counts[h]++;
    });
    var nowH = S.last ? parseInt(S.last.ts.slice(11, 13), 10) : 23;
    for (var h = 0; h < 24; h++) if (counts[h] < 4 || h >= nowH) measured[h] = h < nowH && counts[h] ? measured[h] : null;
    if (fc && fc.ready) fc.hours.forEach(function (ts, i) { if (ts.slice(0, 10) === day) forecast[parseInt(ts.slice(11, 13), 10)] = fc.p50[i]; });
    for (h = 0; h < 24; h++) if (measured[h] != null) forecast[h] = null;
    var labels = Array.from({ length: 24 }, function (_, i) { return (i < 10 ? "0" : "") + i + ":00"; });
    Charts.set("ch-today", function (t) {
      return {
        grid: Charts.grid(), legend: Charts.legend(t, { itemHeight: 10, itemWidth: 10 }),
        tooltip: Charts.tooltip(t, Charts.axisFormatter(t, function (v) { return v.toFixed(2) + " kWh"; }), { axisPointer: { type: "shadow" } }),
        xAxis: Charts.catAxis(t, labels), yAxis: Charts.valAxis(t, { name: "kWh" }),
        series: [Charts.bar("Measured", measured.map(r2), t.s[0], { stack: "h" }),
          Charts.bar("AI forecast", forecast.map(r2), Charts.hexA(t.s[0], 0.38), { stack: "h" })],
        _table: { columns: ["Hour", "Measured kWh", "Forecast kWh"], rows: labels.map(function (l, i) { return [l, fmtN(measured[i]), fmtN(forecast[i])]; }) },
      };
    });
  }
  function r2(v) { return v == null ? null : Math.round(v * 100) / 100; }
  function fmtN(v, d) { return v == null ? "" : Number(v).toFixed(d == null ? 2 : d); }

  function todayRank(b) {
    var top = b.appliances.filter(function (a) { return a.kwh > 0.01; }).slice(0, 8);
    U.setText("ov-rank-cap", "kWh by appliance since midnight, " + b.total_kwh.toFixed(1) + " kWh in total");
    Charts.set("ch-today-rank", function (t) { return rankOption(t, top, function (a) { return a.kwh.toFixed(2) + " kWh"; }); });
  }
  function rankOption(t, items, labelFn, extraCols) {
    var rev = items.slice().reverse();
    return {
      grid: Charts.grid({ top: 4, right: 90 }),
      tooltip: Charts.tooltip(t, function (p) {
        var a = rev[p[0].dataIndex];
        return Charts.rows(t, a.name, [{ color: t.s[0], name: Math.round(a.share * 1000) / 10 + "% of total", value: labelFn(a) }]);
      }, { axisPointer: { type: "shadow" } }),
      xAxis: Charts.valAxis(t, { show: false }), yAxis: Charts.catAxis(t, rev.map(function (a) { return a.name; }), { axisLine: { show: false } }),
      series: [Charts.bar("Energy", rev.map(function (a) { return a.kwh; }), t.s[0], {
        itemStyle: { color: t.s[0], borderRadius: [0, 4, 4, 0] }, barMaxWidth: 16,
        label: { show: true, position: "right", color: t.ink2, fontSize: 12, fontFamily: Charts.FONT, formatter: function (p) { return labelFn(rev[p.dataIndex]); } },
      })],
      _table: { columns: ["Appliance", "kWh", "Share"].concat(extraCols ? extraCols.cols : []), rows: items.map(function (a) {
        return [a.name, a.kwh.toFixed(2), (a.share * 100).toFixed(1) + "%"].concat(extraCols ? extraCols.fn(a) : []);
      }) },
    };
  }

  /* ================================================================== ANALYTICS */
  PAGES.analytics = function () {
    var r = S.anRange;
    document.querySelectorAll("#an-range button").forEach(function (b) { b.setAttribute("aria-pressed", String(b.getAttribute("data-range") === r)); });
    var days = r === "7d" ? 7 : r === "30d" ? 30 : 365;
    U.setText("an-range-note", r === "7d" ? "Hourly detail" : r === "30d" ? "Daily totals" : "Monthly totals");
    Promise.all([load("/api/categories?range=" + r), load("/api/series?range=" + r)]).then(function (x) {
      catChart(x[0], r); tempChart(x[1], r);
    }).catch(fail("consumption"));
    load("/api/stats?days=" + days).then(function (s) { anFigures(s, r); }).catch(fail("key figures"));
    load("/api/breakdown?range=" + r).then(function (b) {
      U.setText("an-rank-cap", "kWh and approximate cost per appliance, " + b.total_kwh.toFixed(0) + " kWh in total at about " + U.inr(b.cost_per_kwh, 2) + " per kWh");
      Charts.set("ch-rank", function (t) {
        return rankOption(t, b.appliances, function (a) { return a.kwh.toFixed(a.kwh < 10 ? 1 : 0) + " kWh (" + U.inr(a.cost) + ")"; },
          { cols: ["Cost (Rs)", "Hours on"], fn: function (a) { return [Math.round(a.cost), a.hours_on]; } });
      });
    }).catch(fail("appliance ranking"));
    load("/api/heatmap?days=30", 300000).then(heatChart).catch(fail("heatmap"));
    load("/api/profiles?days=60", 600000).then(profileChart).catch(fail("profiles"));
  };
  function axisLabelsFor(labels, r) {
    return labels.map(function (l) { return r === "12m" ? U.monthLabel(l) : r === "30d" ? U.dayLabel(l) : U.dayLabel(l) + " " + l.slice(11, 16); });
  }
  function catChart(c, r) {
    var labels = axisLabelsFor(c.labels, r);
    var names = c.categories.map(function (x) { return x.label; });
    var matrix = c.categories.map(function (x) { return x.values.map(function (v) { return Math.round(v * 100) / 100; }); });
    Charts.set("ch-cat", function (t) {
      var colors = CAT_IDS.map(function (_, i) { return t.s[i]; });
      var series = r === "7d" ? names.map(function (nm, i) {
        return Charts.line(nm, matrix[i], colors[i], { stack: "total", areaStyle: { color: Charts.hexA(colors[i], 0.55) }, lineStyle: { width: 1, color: colors[i] } });
      }) : Charts.stacked(t, names, matrix, colors);
      return {
        grid: Charts.grid({ top: 66 }), legend: Charts.legend(t, { itemHeight: 10, itemWidth: 10, left: 40, right: 0 }),
        tooltip: Charts.tooltip(t, function (ps) {
          var tot = ps.reduce(function (s, p) { return s + (typeof p.value === "object" ? p.value.value : p.value || 0); }, 0);
          var items = ps.filter(function (p) { var v = typeof p.value === "object" ? p.value.value : p.value; return v > 0.005; }).reverse().map(function (p) {
            var v = typeof p.value === "object" ? p.value.value : p.value;
            return { color: p.color, name: p.seriesName, value: v.toFixed(v < 10 ? 2 : 1) + " kWh" };
          });
          return Charts.rows(t, ps[0].axisValueLabel + " - " + tot.toFixed(1) + " kWh", items);
        }, { axisPointer: { type: r === "7d" ? "line" : "shadow" } }),
        xAxis: Charts.catAxis(t, labels, { boundaryGap: r !== "7d" }), yAxis: Charts.valAxis(t, { name: "kWh" }),
        series: series,
        _table: { columns: ["Period"].concat(names), rows: labels.map(function (l, i) { return [l].concat(matrix.map(function (m) { return m[i].toFixed(2); })); }) },
      };
    });
  }
  function tempChart(s, r) {
    var labels = axisLabelsFor(s.labels, r);
    Charts.set("ch-temp", function (t) {
      return {
        grid: Charts.grid({ top: 30 }),
        tooltip: Charts.tooltip(t, Charts.axisFormatter(t, function (v) { return v.toFixed(1) + " °C"; })),
        xAxis: Charts.catAxis(t, labels, { boundaryGap: r !== "7d" }), yAxis: Charts.valAxis(t, { name: "°C", scale: true, splitNumber: 3 }),
        series: [Charts.line("Average temperature", s.temp, t.s[0])],
        _table: { columns: ["Period", "Average °C", "Max °C"], rows: labels.map(function (l, i) { return [l, s.temp[i], s.temp_max[i]]; }) },
      };
    });
  }
  function anFigures(s, r) {
    U.setText("an-figs-cap", r === "7d" ? "Last 7 days" : r === "30d" ? "Last 30 days" : "Last 12 months");
    var rows = [
      ["Highest 15-min demand", s.peak_kw.toFixed(2) + " kW"], ["When", U.dateTime(s.peak_ts)],
      ["Average per day", s.daily_kwh.toFixed(1) + " kWh"], ["Night base load", (s.base_load_kw * 1000).toFixed(0) + " W"],
      ["Load factor", U.pct(s.load_factor, 1)], ["Solar generated", U.num(s.solar_kwh, 0) + " kWh"],
      ["Solar used at home", U.pct(s.self_consumption)], ["Voltage range", s.voltage_min + " to " + s.voltage_max + " V"],
      ["Average power factor", s.pf_mean.toFixed(2)],
    ];
    U.setHTML("an-figs", rows.map(function (x) { return "<dt>" + esc(x[0]) + "</dt><dd>" + esc(x[1]) + "</dd>"; }).join(""));
  }
  function heatChart(h) {
    var days = h.days.map(U.dayLabel), hours = h.hours.map(function (x) { return (x < 10 ? "0" : "") + x; });
    Charts.set("ch-heat", function (t) {
      return {
        grid: { left: 52, right: 12, top: 8, bottom: 56 },
        tooltip: { trigger: "item", backgroundColor: t.raised, borderColor: t.line2, textStyle: { color: t.ink, fontFamily: Charts.FONT },
          formatter: function (p) { return Charts.rows(t, days[p.value[1]] + ", " + hours[p.value[0]] + ":00", [{ color: t.s[0], name: "used", value: p.value[2].toFixed(2) + " kWh" }]); } },
        xAxis: Charts.catAxis(t, hours, { axisLabel: { color: t.ink2, fontSize: 11, interval: 2 } }),
        yAxis: Charts.catAxis(t, days, { axisLabel: { color: t.ink2, fontSize: 11, interval: 2 }, axisLine: { show: false } }),
        visualMap: { min: 0, max: Math.max(0.5, h.max), calculable: false, orient: "horizontal", left: "center", bottom: 4,
          itemWidth: 12, itemHeight: 160, text: ["more kWh", "less"], textStyle: { color: t.ink2, fontFamily: Charts.FONT, fontSize: 12 }, inRange: { color: t.ramp } },
        series: [{ type: "heatmap", data: h.cells, itemStyle: { borderColor: t.surface, borderWidth: 1 }, emphasis: { itemStyle: { borderColor: t.ink, borderWidth: 1 } } }],
      };
    });
  }
  function profileChart(p) {
    var labels = p.hours.map(function (x) { return (x < 10 ? "0" : "") + x + ":00"; });
    Charts.set("ch-profile", function (t) {
      return {
        grid: Charts.grid(), legend: Charts.legend(t),
        tooltip: Charts.tooltip(t, Charts.axisFormatter(t, function (v) { return v.toFixed(2) + " kWh"; })),
        xAxis: Charts.catAxis(t, labels, { boundaryGap: false }), yAxis: Charts.valAxis(t, { name: "kWh" }),
        series: [Charts.line("Weekdays", p.weekday, t.s[0]), Charts.line("Solar", p.solar, t.s[1]),
          Charts.line("Weekends", p.weekend, t.s[2])],
        _table: { columns: ["Hour", "Weekday kWh", "Weekend kWh", "Solar kWh"], rows: labels.map(function (l, i) { return [l, p.weekday[i], p.weekend[i], p.solar[i]]; }) },
      };
    });
  }

  /* ================================================================== FORECAST */
  PAGES.forecast = function () {
    Promise.all([load("/api/forecast", 60000), load("/api/model", 60000), refreshSummary()]).then(function (x) {
      var fc = x[0], m = x[1], s = x[2];
      if (!fc.ready || !m.ready) {
        U.setText("fc-next24", "Training");
        U.setText("fc-next24-sub", "Models train in the background after start-up (about 30 s). This page refreshes itself.");
        setTimeout(function () { forget("/api/forecast"); forget("/api/model"); if (S.page === "forecast") PAGES.forecast(); }, 5000);
        return;
      }
      forecastFigures(fc, m, s); forecastChart(fc); board(m); maeChart(m); importanceChart(m); modelInfo(m);
    }).catch(fail("forecast"));
  };
  function forecastFigures(fc, m, s) {
    $("fc-next24").innerHTML = fc.next24_kwh.toFixed(1) + "<small>kWh</small>";
    var dm = m.info.daily_mae_kwh;
    U.setText("fc-next24-sub", dm ? "Typical daily error in testing: ±" + dm.toFixed(1) + " kWh" : "");
    U.setText("fc-peak", U.hhmm(fc.next24_peak_hour));
    U.setText("fc-peak-sub", fc.next24_peak_kwh.toFixed(2) + " kWh expected, " + (fc.next24_peak_hour.slice(0, 10) === (S.last ? S.last.ts : fc.issued).slice(0, 10) ? "today" : "tomorrow"));
    U.setText("fc-bill", U.inr(s.month.projected_bill));
    U.setText("fc-bill-sub", s.month.label + ", " + s.month.projected_import_kwh.toFixed(0) + " grid units expected");
    U.setText("fc-model", m.info.selected_model);
    U.setText("fc-model-sub", Math.round(m.info.improvement_vs_naive * 100) + "% lower error than last week's pattern");
  }
  function forecastChart(fc) {
    var act = fc.actual, labels = [], measured = [], p50 = [], lo = [], band = [];
    act.hours.forEach(function (h, i) {
      if (!act.complete[i] || fc.hours.indexOf(h) >= 0) return;
      labels.push(h); measured.push(act.kwh[i]); p50.push(null); lo.push(null); band.push(null);
    });
    var nowIdx = labels.length;
    fc.hours.forEach(function (h, i) {
      labels.push(h); measured.push(null); p50.push(fc.p50[i]); lo.push(fc.p10[i]); band.push(Math.round((fc.p90[i] - fc.p10[i]) * 1000) / 1000);
    });
    if (nowIdx > 0) { p50[nowIdx - 1] = measured[nowIdx - 1]; }
    var xl = labels.map(function (h) { return h.slice(11, 13) === "00" ? U.dayLabel(h) : h.slice(11, 16); });
    Charts.set("ch-forecast", function (t) {
      return {
        grid: Charts.grid({ top: 40 }), legend: Charts.legend(t, { data: ["Measured", "Forecast", "80% interval"] }),
        tooltip: Charts.tooltip(t, function (ps) {
          var i = ps[0].dataIndex, items = [];
          if (measured[i] != null) items.push({ color: t.s[0], name: "measured", value: measured[i].toFixed(2) + " kWh" });
          if (lo[i] != null) {
            items.push({ color: t.s[1], name: "forecast", value: p50[i].toFixed(2) + " kWh" });
            items.push({ color: Charts.hexA(t.s[1], 0.4), name: "80% interval", value: lo[i].toFixed(2) + " to " + (lo[i] + band[i]).toFixed(2) });
          }
          return Charts.rows(t, U.dateTime(labels[i]), items);
        }),
        xAxis: Charts.catAxis(t, xl, { boundaryGap: false, axisLabel: { color: t.ink2, fontSize: 12, interval: 5 } }),
        yAxis: Charts.valAxis(t, { name: "kWh", min: 0 }),
        series: [
          Charts.line("_lo", lo, "transparent", { stack: "band", lineStyle: { opacity: 0 }, silent: true }),
          Charts.line("80% interval", band, Charts.hexA(t.s[1], 0.4), { stack: "band", lineStyle: { opacity: 0 }, areaStyle: { color: Charts.hexA(t.s[1], 0.16) }, silent: true }),
          Charts.line("Measured", measured, t.s[0]),
          Charts.line("Forecast", p50, t.s[1], { markLine: nowIdx > 0 ? { symbol: "none", silent: true, label: { formatter: "Now", color: t.ink2, fontFamily: Charts.FONT },
            lineStyle: { color: t.axis, type: "solid", width: 1 }, data: [{ xAxis: nowIdx - 1 }] } : undefined }),
        ],
        _table: { columns: ["Hour", "Measured kWh", "Forecast kWh", "Low (10%)", "High (90%)"],
          rows: labels.map(function (h, i) { return [h.slice(0, 16), fmtN(measured[i]), lo[i] != null ? fmtN(p50[i]) : "", fmtN(lo[i]), lo[i] != null ? fmtN(lo[i] + band[i]) : ""]; }) },
      };
    });
  }
  function board(m) {
    var head = '<thead><tr><th>Model</th><th class="r">MAE</th><th class="r">RMSE</th><th class="r">WAPE</th><th class="r">R²</th><th class="r">Daily error</th><th class="r">Train time</th></tr></thead>';
    var rows = m.leaderboard.map(function (r) {
      return "<tr" + (r.selected ? ' class="sel"' : "") + "><td>" + esc(r.model) + (r.selected ? ' <span class="badge best">Selected</span>' : "") + "</td>" +
        '<td class="r">' + r.mae.toFixed(3) + '</td><td class="r">' + r.rmse.toFixed(3) + '</td><td class="r">' + r.wape.toFixed(1) + '%</td><td class="r">' + r.r2.toFixed(2) +
        '</td><td class="r">' + (r.daily_mae != null ? "±" + r.daily_mae.toFixed(2) + " kWh" : "--") + '</td><td class="r">' + (r.train_seconds ? r.train_seconds.toFixed(1) + " s" : "--") + "</td></tr>";
    }).join("");
    U.setHTML("fc-board", head + "<tbody>" + rows + "</tbody>");
    U.setText("fc-board-cap", "Scored on " + U.dayLabel(m.info.test_period[0]) + " to " + U.dayLabel(m.info.test_period[1]) + " (" + m.info.test_rows + " hours no model saw in training)");
  }
  function maeChart(m) {
    var rows = m.leaderboard.slice().reverse();
    Charts.set("ch-mae", function (t) {
      return {
        grid: Charts.grid({ top: 4, right: 60 }),
        tooltip: Charts.tooltip(t, function (p) { var r = rows[p[0].dataIndex]; return Charts.rows(t, r.model, [{ color: r.selected ? t.s[0] : t.deemph, name: "MAE", value: r.mae.toFixed(3) + " kWh" }]); }, { axisPointer: { type: "shadow" } }),
        xAxis: Charts.valAxis(t, { show: false }), yAxis: Charts.catAxis(t, rows.map(function (r) { return r.model; }), { axisLine: { show: false } }),
        series: [{ type: "bar", name: "MAE", barMaxWidth: 16, data: rows.map(function (r) { return { value: r.mae, itemStyle: { color: r.selected ? t.s[0] : t.deemph, borderRadius: [0, 4, 4, 0] } }; }),
          label: { show: true, position: "right", color: t.ink2, fontFamily: Charts.FONT, formatter: function (p) { return p.value.toFixed(3); } } }],
        _table: { columns: ["Model", "MAE kWh"], rows: m.leaderboard.map(function (r) { return [r.model, r.mae.toFixed(4)]; }) },
      };
    });
  }
  function importanceChart(m) {
    var top = m.importance.slice(0, 10), rev = top.slice().reverse();
    Charts.set("ch-importance", function (t) {
      return {
        grid: Charts.grid({ top: 4, right: 50 }),
        tooltip: Charts.tooltip(t, function (p) { var r = rev[p[0].dataIndex]; return Charts.rows(t, r.label, [{ color: t.s[0], name: "of total importance", value: (r.importance * 100).toFixed(1) + "%" }]); }, { axisPointer: { type: "shadow" } }),
        xAxis: Charts.valAxis(t, { show: false }), yAxis: Charts.catAxis(t, rev.map(function (r) { return r.label; }), { axisLine: { show: false } }),
        series: [Charts.bar("Importance", rev.map(function (r) { return r.importance; }), t.s[0], { barMaxWidth: 14, itemStyle: { color: t.s[0], borderRadius: [0, 4, 4, 0] },
          label: { show: true, position: "right", color: t.ink2, fontFamily: Charts.FONT, formatter: function (p) { return (p.value * 100).toFixed(1) + "%"; } } })],
        _table: { columns: ["Feature", "Importance"], rows: m.importance.map(function (r) { return [r.label, (r.importance * 100).toFixed(1) + "%"]; }) },
      };
    });
  }
  function modelInfo(m) {
    var i = m.info;
    var rows = [["Selected model", i.selected_model], ["Training hours", U.num(i.train_rows)], ["Test hours (held out)", U.num(i.test_rows)],
      ["Input features", i.features], ["80% interval coverage", U.pct(i.interval_coverage, 1) + " (before calibration " + U.pct(i.interval_coverage_uncalibrated, 1) + ")"],
      ["Interval method", "Quantile boosting + conformal calibration"], ["Trained at", U.dateTime(i.trained_at)], ["Training time", i.seconds + " s for all models"]];
    U.setHTML("fc-info", rows.map(function (x) { return "<dt>" + esc(x[0]) + "</dt><dd>" + esc(x[1]) + "</dd>"; }).join(""));
    var tf = m.test;
    Charts.set("ch-test", function (t) {
      return {
        grid: Charts.grid({ top: 30 }), legend: Charts.legend(t, { data: ["Measured", "Predicted"] }),
        tooltip: Charts.tooltip(t, Charts.axisFormatter(t, function (v) { return v.toFixed(2) + " kWh"; })),
        xAxis: Charts.catAxis(t, tf.ts.map(function (x) { return U.dayLabel(x); }), { boundaryGap: false, axisLabel: { color: t.ink2, fontSize: 11, interval: 47 } }),
        yAxis: Charts.valAxis(t, { name: "kWh" }),
        series: [Charts.line("Measured", tf.actual, t.s[0], { lineStyle: { width: 1.5, color: t.s[0] } }), Charts.line("Predicted", tf.predicted, t.s[1], { lineStyle: { width: 1.5, color: t.s[1] } })],
      };
    });
  }

  /* ================================================================== OPTIMIZER */
  function optQuery() {
    var q = [];
    if (S.opt.tasks) q.push("tasks=" + S.opt.tasks.join(","));
    q.push("comfort=" + S.opt.comfort);
    q.push("limit_kw=" + S.opt.limit);
    return "/api/optimize?" + q.join("&");
  }
  PAGES.optimizer = function () {
    var path = API.demo ? "/api/optimize" : optQuery();
    $("btn-optimize").disabled = true;
    load(path, 300000).then(function (r) { S.optData = r; renderOptimizer(r); }).catch(fail("optimizer"))
      .then(function () { $("btn-optimize").disabled = API.demo; });
    load("/api/recommendations", 300000).then(renderRecs).catch(fail("recommendations"));
  };
  function renderOptimizer(r) {
    if (!S.opt.tasks) S.opt.tasks = r.params.tasks_included.slice();
    U.setHTML("opt-tasks", r.params.tasks_available.map(function (a) {
      return '<button class="toggle-chip" data-task="' + a.id + '" aria-pressed="' + (S.opt.tasks.indexOf(a.id) >= 0) + '"' + (API.demo ? " disabled" : "") + ">" +
        window.icon(a.icon) + esc(a.name.replace(" (1 HP)", "").replace(" (scooter)", "")) + "</button>";
    }).join(""));
    U.setText("opt-gantt-title", r.weekday + "'s schedule (" + U.dayLabel(r.day) + ")");
    var sv = r.savings;
    U.setText("opt-daily", U.inr(sv.daily, 2));
    U.setText("opt-daily-sub", sv.daily_percent + "% of the day's electricity cost");
    U.setText("opt-month", U.inr(sv.monthly));
    U.setText("opt-month-sub", "From your weekday and weekend habits");
    U.setText("opt-year", U.inr(sv.yearly));
    U.setText("opt-year-sub", sv.co2_kg_month.toFixed(0) + " kg CO₂ less each month");
    $("opt-peak").innerHTML = r.optimized.peak_kw.toFixed(2) + "<small>kW</small>";
    U.setText("opt-peak-sub", "Was " + r.baseline.peak_kw.toFixed(2) + " kW at usual times");
    U.setText("opt-self", U.pct(sv.self_consumption_after));
    U.setText("opt-self-sub", "Was " + U.pct(sv.self_consumption_before) + " of tomorrow's solar");
    U.setText("opt-solar-cap", "Rooftop PV output " + r.weekday + " (kW), " + (r.solar_kw.reduce(function (a, b) { return a + b; }, 0) * 0.25).toFixed(1) + " kWh expected");
    var tod = S.meta.tariff.tod_periods;
    gantt(r, tod);
    profiles2(r);
    priceSolar(r, tod);
    var head = '<thead><tr><th>Appliance</th><th>Allowed</th><th>Time</th><th class="r">Per run</th><th class="r">Runs / month</th><th class="r">Per month</th></tr></thead>';
    U.setHTML("opt-table", head + "<tbody>" + r.tasks.map(function (x) {
      return "<tr><td>" + esc(x.name) + '<div class="faint" style="font-size:12.5px">' + x.power_kw.toFixed(2) + " kW for " + x.duration_h + " h</div></td>" +
        "<td>" + (x.window[0] === x.window[1] ? "Any time" : x.window[0] + "-" + x.window[1]) + "</td><td>" + (x.moved ? '<span class="from">' + x.baseline_start + "</span>" + x.optimized_start : x.baseline_start + ' <span class="faint">(unchanged)</span>') + "</td>" +
        '<td class="r">' + (x.saving > 0.005 ? U.inr(x.saving, 2) : "--") + '</td><td class="r">' + x.runs_per_month + '</td><td class="r">' + (x.monthly_saving > 0.5 ? U.inr(x.monthly_saving) : "--") + "</td></tr>";
    }).join("") + "</tbody>");
    U.setText("opt-table-cap", "Usual times learned from the last 60 days of smart-plug data (" + r.weekday + " habits); per-month figures also use the " + (r.other_day_type ? r.other_day_type.weekday.toLowerCase() : "other day") + " plan");
    var s = r.solver;
    var rows = [["Method", s.method], ["Status", s.status], ["Variables", s.variables ? U.num(s.variables) + " (" + s.binary_variables + " binary)" : "--"],
      ["Constraints", s.constraints ? U.num(s.constraints) : "--"], ["Solve time", (s.seconds * 1000).toFixed(0) + " ms"],
      ["Day cost, usual times", U.inr(r.baseline.cost, 2)], ["Day cost, optimised", U.inr(r.optimized.cost, 2)],
      ["Greedy heuristic", U.inr(r.greedy.cost, 2) + (r.greedy.matches_milp ? " (same plan)" : " (MILP better by " + U.inr(r.greedy.cost - r.optimized.cost, 2) + ")")],
      ["Base load from", r.base_source]];
    U.setHTML("opt-solver", rows.map(function (x) { return "<dt>" + esc(x[0]) + "</dt><dd>" + esc(x[1]) + "</dd>"; }).join(""));
  }
  function hourMap(h) { return h; }
  function gantt(r, tod) {
    var names = r.tasks.map(function (x) { return x.name; });
    var data = [];
    r.tasks.forEach(function (x, i) {
      [[x.baseline_slot, 0], [x.optimized_slot, 1]].forEach(function (pair) {
        var s = pair[0] / 4, e = (pair[0] + x.slots) / 4;
        if (e <= 24) data.push([i, s, e, pair[1]]);
        else { data.push([i, s, 24, pair[1]]); data.push([i, 0, e - 24, pair[1]]); }
      });
    });
    Charts.set("ch-gantt", function (t) {
      return {
        grid: { left: 8, right: 16, top: 30, bottom: 6, containLabel: true },
        legend: Charts.legend(t, { data: [{ name: "Usual time", itemStyle: { color: t.deemph } }, { name: "Optimised time", itemStyle: { color: t.s[0] } }], itemHeight: 10, itemWidth: 14 }),
        tooltip: { trigger: "item", backgroundColor: t.raised, borderColor: t.line2, textStyle: { color: t.ink, fontFamily: Charts.FONT },
          formatter: function (p) {
            var x = r.tasks[p.value[0]], opt = p.value[3] === 1;
            return Charts.rows(t, x.name, [{ color: opt ? t.s[0] : t.deemph, name: opt ? "optimised" : "usual time",
              value: (opt ? x.optimized_start + "-" + x.optimized_end : x.baseline_start + "-" + x.baseline_end) }]);
          } },
        xAxis: { type: "value", min: 0, max: 24, interval: 3, axisLabel: { color: t.ink2, fontFamily: Charts.FONT, formatter: function (v) { return (v < 10 ? "0" : "") + v + ":00"; } },
          splitLine: { lineStyle: { color: t.grid } }, axisLine: { lineStyle: { color: t.axis } } },
        yAxis: Charts.catAxis(t, names, { inverse: true, axisLine: { show: false }, axisLabel: { color: t.ink, fontSize: 13, fontFamily: Charts.FONT } }),
        series: [
          { name: "Usual time", type: "custom", data: data.filter(function (d) { return d[3] === 0; }), renderItem: ganttItem(t, 0), encode: { x: [1, 2], y: 0 },
            markArea: Charts.todBands(t, tod, hourMap) },
          { name: "Optimised time", type: "custom", data: data.filter(function (d) { return d[3] === 1; }), renderItem: ganttItem(t, 1), encode: { x: [1, 2], y: 0 } },
        ],
      };
    });
  }
  function ganttItem(t, kind) {
    return function (params, api) {
      var y = api.coord([0, api.value(0)])[1], x0 = api.coord([api.value(1), 0])[0], x1 = api.coord([api.value(2), 0])[0];
      var band = api.size([0, 1])[1], h = Math.min(18, band * 0.3);
      var top = kind === 0 ? y - h - 2 : y + 2;
      var rect = echarts.graphic.clipRectByRect({ x: x0, y: top, width: Math.max(2, x1 - x0), height: h },
        { x: params.coordSys.x, y: params.coordSys.y, width: params.coordSys.width, height: params.coordSys.height });
      return rect && { type: "rect", shape: Object.assign(rect, { r: 4 }), style: { fill: kind === 0 ? t.deemph : t.s[0] } };
    };
  }
  function profiles2(r) {
    var labels = r.slots;
    var maxY = 0;
    ["baseline", "optimized"].forEach(function (k) { r[k].load_kw.forEach(function (v) { maxY = Math.max(maxY, v); }); });
    r.solar_kw.forEach(function (v) { maxY = Math.max(maxY, v); });
    maxY = Math.ceil(maxY * 1.1 * 2) / 2;
    [["ch-before", "baseline"], ["ch-after", "optimized"]].forEach(function (pair) {
      var ev = r[pair[1]];
      var shift = ev.load_kw.map(function (v, i) { return Math.round(Math.max(0, v - r.base_kw[i]) * 1000) / 1000; });
      Charts.set(pair[0], function (t) {
        return {
          grid: Charts.grid({ top: 40 }), legend: Charts.legend(t, { data: ["Other household load", "Shiftable appliances", "Solar"] }),
          tooltip: Charts.tooltip(t, Charts.axisFormatter(t, function (v) { return v.toFixed(2) + " kW"; })),
          xAxis: Charts.catAxis(t, labels, { boundaryGap: false, axisLabel: { color: t.ink2, fontSize: 12, interval: 15 } }),
          yAxis: Charts.valAxis(t, { name: "kW", max: maxY, min: 0 }),
          series: [
            Charts.line("Other household load", r.base_kw, t.deemph, { stack: "l", areaStyle: { color: Charts.hexA(t.deemph, t.dark ? 0.55 : 0.6) }, lineStyle: { width: 1, color: t.deemph } }),
            Charts.line("Shiftable appliances", shift, t.s[0], { stack: "l", areaStyle: { color: Charts.hexA(t.s[0], 0.55) }, lineStyle: { width: 1, color: t.s[0] } }),
            Charts.line("Solar", r.solar_kw, t.s[1]),
          ],
          _table: { columns: ["Time", "Other load kW", "Shiftable kW", "Solar kW", "Grid import kW"], rows: labels.map(function (l, i) { return [l, r.base_kw[i], shift[i], r.solar_kw[i], ev.import_kw[i]]; }) },
        };
      });
    });
  }
  function priceSolar(r, tod) {
    Charts.set("ch-price", function (t) {
      return {
        grid: Charts.grid({ top: 26 }),
        tooltip: Charts.tooltip(t, Charts.axisFormatter(t, function (v) { return U.inr(v, 2) + " per kWh"; })),
        xAxis: Charts.catAxis(t, r.slots, { boundaryGap: false, axisLabel: { color: t.ink2, fontSize: 12, interval: 15 } }),
        yAxis: Charts.valAxis(t, { name: "Rs/kWh", min: 0 }),
        series: [Charts.line("Price", r.price, t.s[0], { step: "end", markArea: Charts.todBands(t, tod, function (h) { return r.slots[Math.min(95, Math.round(h * 4))]; }) })],
        _table: { columns: ["Time", "Rs/kWh", "Period"], rows: r.slots.map(function (l, i) { return [l, r.price[i].toFixed(2), r.period[i]]; }) },
      };
    });
    Charts.set("ch-solar", function (t) {
      return {
        grid: Charts.grid({ top: 26 }),
        tooltip: Charts.tooltip(t, Charts.axisFormatter(t, function (v) { return v.toFixed(2) + " kW"; })),
        xAxis: Charts.catAxis(t, r.slots, { boundaryGap: false, axisLabel: { color: t.ink2, fontSize: 12, interval: 15 } }),
        yAxis: Charts.valAxis(t, { name: "kW", min: 0 }),
        series: [Charts.line("Solar forecast", r.solar_kw, t.s[1], { areaStyle: Charts.area(t.s[1], 0.16) })],
        _table: { columns: ["Time", "Solar kW"], rows: r.slots.map(function (l, i) { return [l, r.solar_kw[i].toFixed(2)]; }) },
      };
    });
  }
  function renderRecs(d) {
    var list = d.recommendations || [];
    U.setHTML("recs", list.length ? list.map(function (r) {
      return '<div class="rec"><div><div class="rec-title">' + esc(r.title) + '</div><div class="rec-detail">' + esc(r.detail) + "</div>" +
        '<div style="margin-top:6px;display:flex;gap:6px;flex-wrap:wrap"><span class="badge">' + esc(r.effort) + "</span>" +
        (r.source ? '<span class="badge">Source: ' + esc(r.source) + "</span>" : "") + "</div></div>" +
        '<div class="rec-figs"><div class="rec-inr num">' + U.inr(r.inr_year) + ' <span class="faint" style="font-size:14px">a year</span></div>' +
        '<div class="rec-meta">' + U.num(r.kwh_year) + " kWh, " + U.num(r.co2_kg_year) + " kg CO₂</div></div></div>";
    }).join("") : '<div class="empty">No recommendations yet.</div>');
  }

  /* ================================================================== FAULTS */
  PAGES.faults = function () {
    U.setHTML("fault-grid", S.meta.faults.map(function (f) {
      var ic = { overload: "zap", voltage_sag: "activity", fridge_fault: "refrigerator", ac_left_on: "air-vent", vampire_load: "plug" }[f.kind] || "triangle-alert";
      return '<button class="fault-btn" data-fault="' + f.kind + '">' + window.icon(ic) + "<span>" + esc(f.label) +
        "<small>Runs for " + f.seconds + " s</small></span>" + window.icon("play") + "</button>";
    }).join(""));
    renderAlertLists();
    load("/api/anomalies", 120000).then(function (a) {
      if (!a.ready) {
        U.setText("fa-count", "Running");
        U.setText("fa-count-sub", "Detectors run in the background after start-up");
        setTimeout(function () { forget("/api/anomalies"); if (S.page === "faults") PAGES.faults(); }, 5000);
        return;
      }
      renderAnomalies(a);
    }).catch(fail("anomalies"));
  };
  function faultButtons(active) {
    document.querySelectorAll(".fault-btn").forEach(function (b) { b.classList.toggle("running", active.indexOf(b.getAttribute("data-fault")) >= 0); });
  }
  function renderAnomalies(a) {
    var s = a.summary, ev = a.evaluation;
    U.setText("fa-count", s.count);
    U.setText("fa-count-sub", "In " + (a.daily ? a.daily.days.length : 365) + " days of history");
    U.setText("fa-crit", s.critical);
    U.setText("fa-crit-sub", s.serious + " serious, " + s.warning + " warnings");
    $("fa-kwh").innerHTML = U.num(s.excess_kwh, 0) + "<small>kWh</small>";
    U.setText("fa-kwh-sub", "About " + U.inr(s.excess_cost) + " wasted");
    if (ev.available) {
      U.setText("fa-recall", ev.detected + " of " + ev.planted);
      U.setText("fa-recall-sub", "Planted faults detected (recall " + U.pct(ev.recall) + ")");
      U.setText("fa-prec", U.pct(ev.precision));
      U.setText("fa-prec-sub", ev.true_positive_incidents + " of " + ev.incidents_considered + " incidents were real faults (F1 " + ev.f1.toFixed(2) + ")");
    }
    var sevs = ["critical", "serious", "warning"];
    var dayIdx = {};
    (a.daily ? a.daily.days : []).forEach(function (d, i) { dayIdx[d] = i; });
    Charts.set("ch-timeline", function (t) {
      var col = { critical: t.critical, serious: t.serious, warning: t.warning };
      var sym = { critical: "diamond", serious: "triangle", warning: "circle" };
      return {
        grid: Charts.grid({ top: 36 }), legend: Charts.legend(t, { data: ["Daily use"].concat(sevs.map(U.sevLabel)), itemHeight: 8, itemWidth: 12 }),
        tooltip: Charts.tooltip(t, function (ps) {
          var i = ps[0].dataIndex, d = a.daily.days[i];
          var items = [{ color: t.deemph, name: "used", value: a.daily.kwh[i].toFixed(1) + " kWh" }];
          a.incidents.forEach(function (x) { if (x.start.slice(0, 10) <= d && d <= x.end.slice(0, 10)) items.push({ color: col[x.severity], name: U.sevLabel(x.severity), value: x.title }); });
          return Charts.rows(t, U.dayLabel(d), items);
        }),
        xAxis: Charts.catAxis(t, a.daily.days.map(U.dayLabel), { boundaryGap: false, axisLabel: { color: t.ink2, fontSize: 12, interval: 29 } }),
        yAxis: Charts.valAxis(t, { name: "kWh / day", min: 0 }),
        series: [Charts.line("Daily use", a.daily.kwh, t.deemph, { areaStyle: Charts.area(t.deemph, 0.18), lineStyle: { width: 1.5, color: t.deemph } })].concat(sevs.map(function (sv) {
          return { name: U.sevLabel(sv), type: "scatter", symbol: sym[sv], symbolSize: 13, itemStyle: { color: col[sv], borderColor: t.surface, borderWidth: 2 },
            data: a.incidents.filter(function (x) { return x.severity === sv && dayIdx[x.start.slice(0, 10)] != null; }).map(function (x) {
              var i = dayIdx[x.start.slice(0, 10)]; return [i, a.daily.kwh[i]];
            }) };
        })),
      };
    });
    var head = '<thead><tr><th>Severity</th><th>When</th><th>What happened</th><th class="r">Extra kWh</th><th class="r">Cost</th><th>Caught by</th><th>What to do</th></tr></thead>';
    U.setHTML("inc-table", head + "<tbody>" + a.incidents.map(function (x) {
      var when = x.start.slice(0, 10) === x.end.slice(0, 10) ? U.dayLabel(x.start) + (x.kind === "appliance_day" ? "" : ", " + U.hhmm(x.start) + "-" + U.hhmm(x.end)) : U.dayLabel(x.start) + " to " + U.dayLabel(x.end);
      return "<tr><td>" + U.sevChip(x.severity) + "</td><td style=\"white-space:nowrap\">" + esc(when) + "</td><td><b style=\"font-weight:560\">" + esc(x.title) + '</b><div class="muted" style="font-size:13px">' + esc(x.message) + "</div></td>" +
        '<td class="r">' + (x.excess_kwh ? x.excess_kwh.toFixed(1) : "--") + '</td><td class="r">' + (x.excess_cost ? U.inr(x.excess_cost) : "--") + "</td><td>" + x.detectors.map(function (d) { return '<span class="badge">' + esc(d) + "</span>"; }).join(" ") +
        '</td><td class="muted" style="font-size:13px;min-width:200px">' + esc(x.action) + "</td></tr>";
    }).join("") + "</tbody>");
    var pts = (a.scatter && a.scatter.points) || [];
    var normal = pts.filter(function (p) { return !p[2]; }), flagged = pts.filter(function (p) { return p[2]; });
    Charts.set("ch-iforest", function (t) {
      // centre each hour in its bucket and spread points a little so the dots do not stack
      var jit = function (p) { return [p[0] + 0.5 + ((p[4].charCodeAt(9) * 7 + p[4].charCodeAt(8)) % 10 - 4.5) / 14, p[1]]; };
      return {
        grid: Charts.grid({ top: 34 }), legend: Charts.legend(t, { data: ["Normal hours", "Flagged by Isolation Forest"], itemHeight: 8, itemWidth: 8, icon: "circle" }),
        tooltip: { trigger: "item", backgroundColor: t.raised, borderColor: t.line2, textStyle: { color: t.ink, fontFamily: Charts.FONT },
          formatter: function (p) { var src = p.seriesIndex === 0 ? normal[p.dataIndex] : flagged[p.dataIndex]; return Charts.rows(t, U.dateTime(src[4]), [{ color: p.color, name: "anomaly score " + src[3].toFixed(2), value: src[1].toFixed(2) + " kWh" }]); } },
        xAxis: { type: "value", min: 0, max: 24, interval: 3, axisLabel: { color: t.ink2, fontFamily: Charts.FONT, formatter: function (v) { return (v < 10 ? "0" : "") + v + ":00"; } }, splitLine: { show: false }, axisLine: { lineStyle: { color: t.axis } } },
        yAxis: Charts.valAxis(t, { name: "kWh in the hour" }),
        series: [
          { name: "Normal hours", type: "scatter", symbolSize: 5, itemStyle: { color: Charts.hexA(t.s[0], 0.35) }, data: normal.map(jit), large: true },
          { name: "Flagged by Isolation Forest", type: "scatter", symbolSize: 11, itemStyle: { color: t.critical, borderColor: t.surface, borderWidth: 2 }, data: flagged.map(jit) },
        ],
      };
    });
    if (ev.available) {
      U.setHTML("gt-table", "<thead><tr><th>Planted fault</th><th>When</th><th>Found?</th></tr></thead><tbody>" + ev.events.map(function (e) {
        return "<tr><td>" + esc(e.description) + "</td><td style=\"white-space:nowrap\">" + esc(U.dayLabel(e.start)) + "</td><td>" +
          (e.detected ? '<span class="sev" style="color:var(--good-ink)">' + window.icon("circle-check") + "Detected</span>" : '<span class="sev sev-critical">' + window.icon("x") + "Missed</span>") + "</td></tr>";
      }).join("") + "</tbody>");
    }
  }

  /* ================================================================== BILLING */
  PAGES.billing = function () {
    load("/api/bills", 300000).then(function (d) {
      var months = d.months;
      if (!S.billMonth) S.billMonth = months[months.length - 1].month;
      U.setHTML("bill-month", months.slice().reverse().map(function (m) {
        return '<option value="' + m.month + '"' + (m.month === S.billMonth ? " selected" : "") + ">" + esc(m.label) + (m.complete ? "" : " (so far)") + "</option>";
      }).join(""));
      billCharts(months);
      showBill();
    }).catch(fail("bills"));
    var t = S.meta.tariff;
    U.setText("bill-tariff-name", t.name);
    var rows = t.slabs.map(function (s, i) {
      var from = i === 0 ? 1 : t.slabs[i - 1].upto + 1;
      return [s.upto == null ? "Above " + (from - 1) + " units" : from + "-" + s.upto + " units", U.inr(s.rate, 2) + " per unit"];
    });
    rows.push(["Fixed charge", U.inr(t.fixed_charge_per_kw_month) + " per kW per month"], ["Electricity duty", t.electricity_duty_pct + "%"],
      ["Fuel surcharge (FPPAS)", t.fppas_pct + "%"], ["Solar export credit", U.inr(t.export_credit_per_kwh, 2) + " per unit"]);
    t.tod_periods.forEach(function (p) { rows.push([p.label + " (" + hm(p.start) + "-" + hm(p.end) + ")", (p.factor < 1 ? "" : "+") + Math.round((p.factor - 1) * 100) + "% on energy rate"]); });
    U.setHTML("tariff-kv", rows.map(function (x) { return "<dt>" + esc(x[0]) + "</dt><dd>" + esc(x[1]) + "</dd>"; }).join("") +
      '<dt style="grid-column:1/3;font-size:12.5px;margin-top:6px">' + esc(t.source) + "</dt>");
  };
  function hm(h) { var H = Math.floor(h), M = Math.round((h - H) * 60); return (H < 10 ? "0" : "") + H + ":" + (M < 10 ? "0" : "") + M; }
  function showBill() {
    load("/api/bill?month=" + S.billMonth, 60000).then(function (b) {
      U.setText("bill-cap", b.label + (b.complete ? "" : ", bill so far (" + b.days_billed.toFixed(1) + " of " + b.days_in_month + " days)"));
      var h = '<div class="bill-top"><div><div class="muted" style="font-size:13px">Amount payable</div><div class="bill-total num">' + U.inr(b.total, 2) + '</div></div>' +
        '<div style="text-align:right"><div class="muted" style="font-size:13px">Units from grid</div><div class="num" style="font-size:20px;font-weight:600">' + U.num(b.units_imported, 1) + "</div></div></div>";
      h += row("Energy charge (" + U.num(b.units_imported, 1) + " units)", U.inr(b.energy_charge, 2));
      b.slabs.forEach(function (s) { if (s.units > 0) h += row("Slab " + s.slab + ": " + U.num(s.units, 1) + " x " + U.inr(s.rate, 2), U.inr(s.amount, 2), "sub"); });
      if (b.tod_applied) {
        h += row("Peak-hour surcharge (" + U.num(b.import_by_period.peak, 1) + " units)", U.inr(b.tod_peak_surcharge, 2));
        h += row("Solar-hour rebate (" + U.num(b.import_by_period.solar, 1) + " units)", U.inr(b.tod_solar_rebate, 2), "credit");
      }
      h += row("Fixed charge (" + S.meta.site.sanctioned_load_kw + " kW)", U.inr(b.fixed_charge, 2));
      h += row("Electricity duty", U.inr(b.electricity_duty, 2));
      if (b.fppas) h += row("Fuel surcharge (FPPAS)", U.inr(b.fppas, 2));
      h += row("Solar export credit (" + U.num(b.units_exported, 1) + " units)", "−" + U.inr(b.export_credit, 2), "credit");
      h += row("Net payable", U.inr(b.total, 2), "total");
      h += '<div class="muted" style="font-size:13px;margin-top:10px">Average ' + U.inr(b.average_rate, 2) + " per grid unit, " + U.num(b.co2_kg, 0) + " kg CO₂</div>";
      U.setHTML("bill-doc", h);
      waterfall(b);
      todBlock(b);
    }).catch(fail("bill"));
  }
  function row(l, v, cls) { return '<div class="bill-row ' + (cls || "") + '"><span>' + esc(l) + "</span><span>" + esc(v) + "</span></div>"; }
  function waterfall(b) {
    var steps = [["Energy charge", b.energy_charge], ["Peak surcharge", b.tod_peak_surcharge], ["Solar rebate", b.tod_solar_rebate],
      ["Fixed charge", b.fixed_charge], ["Duty & surcharge", b.electricity_duty + b.fppas], ["Export credit", -b.export_credit]];
    var cats = [], base = [], up = [], down = [], cum = 0;
    steps.forEach(function (s) {
      if (Math.abs(s[1]) < 0.005) return;
      cats.push(s[0]);
      if (s[1] >= 0) { base.push(r2(cum)); up.push(r2(s[1])); down.push(null); cum += s[1]; }
      else { cum += s[1]; base.push(r2(cum)); up.push(null); down.push(r2(-s[1])); }
    });
    cats.push("Total"); base.push(0); up.push(r2(b.total)); down.push(null);
    Charts.set("ch-waterfall", function (t) {
      var lab = { show: true, position: "top", color: t.ink2, fontSize: 12, fontFamily: Charts.FONT, formatter: function (p) { return p.value == null ? "" : U.inr(p.value); } };
      return {
        grid: Charts.grid({ top: 34 }), legend: Charts.legend(t, { data: ["Charges", "Credits"], itemHeight: 10, itemWidth: 10 }),
        tooltip: Charts.tooltip(t, function (ps) {
          var i = ps[0].dataIndex, v = up[i] != null ? up[i] : -down[i];
          return Charts.rows(t, cats[i], [{ color: up[i] != null ? t.s[0] : t.s[2], name: up[i] != null ? "charge" : "credit", value: U.inr(v, 2) }]);
        }, { axisPointer: { type: "shadow" } }),
        xAxis: Charts.catAxis(t, cats, { axisLabel: { color: t.ink2, fontSize: 12, interval: 0, fontFamily: Charts.FONT } }),
        yAxis: Charts.valAxis(t, { name: "Rs" }),
        series: [{ name: "_base", type: "bar", stack: "w", data: base, itemStyle: { color: "transparent" }, silent: true, barMaxWidth: 36 },
          Charts.bar("Charges", up, t.s[0], { stack: "w", label: lab, barMaxWidth: 36 }),
          Charts.bar("Credits", down, t.s[2], { stack: "w", label: lab, barMaxWidth: 36 })],
        _table: { columns: ["Item", "Rs"], rows: cats.map(function (c, i) { return [c, (up[i] != null ? up[i] : -down[i]).toFixed(2)]; }) },
      };
    });
  }
  function todBlock(b) {
    var tot = b.units_imported || 1, p = b.import_by_period;
    var diff = b.tod_difference;
    var seg = function (v, col) { return '<i style="display:block;height:100%;width:' + (v / tot * 100).toFixed(1) + "%;background:" + col + '"></i>'; };
    U.setHTML("bill-tod",
      row("Bill with the Time-of-Day tariff", U.inr(b.total, 2)) + row("Same month on a flat tariff", U.inr(b.flat_total, 2)) +
      '<p style="margin:10px 0 12px;font-size:14px">' + (diff > 0 ? "ToD costs this home <b>" + U.inr(diff, 2) + " more</b>" : "ToD saves this home <b>" + U.inr(-diff, 2) + "</b>") +
      " this month: " + U.pct(p.peak / tot) + " of grid units fall in peak hours and only " + U.pct(p.solar / tot) + " in solar hours. " +
      (diff > 0 ? "Running the washing machine, pump and EV charging in solar hours (see the Optimizer) turns this around." : "Keep flexible loads in solar hours.") + "</p>" +
      '<div style="display:flex;height:8px;border-radius:4px;overflow:hidden;gap:2px">' + seg(p.solar, "var(--good)") + seg(p.normal, "var(--deemph)") + seg(p.peak, "var(--critical)") + "</div>" +
      '<div style="display:flex;gap:16px;flex-wrap:wrap;font-size:13px;color:var(--ink-2);margin-top:8px">' +
      '<span><i style="display:inline-block;width:10px;height:10px;border-radius:3px;background:var(--good);margin-right:6px"></i>Solar hours ' + U.num(p.solar, 1) + " units (20% cheaper)</span>" +
      '<span><i style="display:inline-block;width:10px;height:10px;border-radius:3px;background:var(--deemph);margin-right:6px"></i>Normal ' + U.num(p.normal, 1) + "</span>" +
      '<span><i style="display:inline-block;width:10px;height:10px;border-radius:3px;background:var(--critical);margin-right:6px"></i>Peak hours ' + U.num(p.peak, 1) + " units (10% dearer)</span></div>");
  }
  function billCharts(months) {
    var labels = months.map(function (m) { return U.monthLabel(m.month) + (m.complete ? "" : "*"); });
    Charts.set("ch-bills", function (t) {
      return {
        grid: Charts.grid({ top: 34 }), legend: Charts.legend(t, { itemHeight: 10, itemWidth: 10 }),
        tooltip: Charts.tooltip(t, Charts.axisFormatter(t, function (v) { return U.inr(v); }), { axisPointer: { type: "shadow" } }),
        xAxis: Charts.catAxis(t, labels), yAxis: Charts.valAxis(t, { name: "Rs" }),
        series: [Charts.bar("With ToD tariff", months.map(function (m) { return m.total; }), t.s[0], { barGap: "10%" }),
          Charts.bar("Flat tariff", months.map(function (m) { return m.flat_total; }), t.deemph)],
        _table: { columns: ["Month", "With ToD (Rs)", "Flat (Rs)", "Grid units", "Exported units"], rows: months.map(function (m) { return [m.label, m.total.toFixed(0), m.flat_total.toFixed(0), m.import_kwh, m.export_kwh]; }) },
      };
    });
    Charts.set("ch-co2", function (t) {
      return {
        grid: Charts.grid({ top: 26 }),
        tooltip: Charts.tooltip(t, Charts.axisFormatter(t, function (v) { return U.num(v, 0) + " kg CO₂"; }), { axisPointer: { type: "shadow" } }),
        xAxis: Charts.catAxis(t, labels), yAxis: Charts.valAxis(t, { name: "kg CO₂" }),
        series: [Charts.bar("Grid electricity", months.map(function (m) { return m.co2_kg; }), t.s[0])],
        _table: { columns: ["Month", "kg CO2", "Grid units"], rows: months.map(function (m) { return [m.label, m.co2_kg, m.import_kwh]; }) },
      };
    });
    var co2 = months.reduce(function (s, m) { return s + m.co2_kg; }, 0);
    var solar = months.reduce(function (s, m) { return s + m.solar_kwh; }, 0);
    var ef = S.meta.emission_factor;
    U.setText("co2-cap", "Last " + months.length + " months");
    var rows = [["Carbon from grid electricity", U.num(co2, 0) + " kg CO₂"], ["Trees needed to absorb it for a year", U.num(co2 / S.meta.kg_co2_per_tree_year, 0)],
      ["Per person (" + S.meta.site.occupants + " people)", U.num(co2 / S.meta.site.occupants, 0) + " kg"],
      ["Avoided by rooftop solar", U.num(solar * ef, 0) + " kg (" + U.num(solar, 0) + " kWh)"],
      ["Grid emission factor", ef + " kg CO₂ per kWh"], ["Source", S.meta.emission_source]];
    U.setHTML("co2-kv", rows.map(function (x) { return "<dt>" + esc(x[0]) + "</dt><dd>" + esc(x[1]) + "</dd>"; }).join(""));
  }

  /* ================================================================== WHAT-IF */
  PAGES.whatif = function () {
    load("/api/whatif/basis", 3600000).then(function (b) {
      S.wiBasis = b;
      if (S.wi.solar_kwp == null) S.wi.solar_kwp = b.solar_kwp;
      var a = b.assumptions;
      U.setHTML("wi-assumptions", [
        "AC: each degree warmer saves " + a.ac_saving_per_degree * 100 + "% (Bureau of Energy Efficiency); 24 \u00B0C is the BEE default.",
        "BLDC fans: about " + Math.round(a.bldc_ratio * 72) + " W against 72 W for a conventional fan.",
        "Load shifting moves washing machine, pump, iron and EV energy into " + a.solar_window[0] + ":00-" + a.solar_window[1] + ":00.",
        "Solar: " + U.inr(a.solar_cost_per_kwp) + " per kWp installed; PM Surya Ghar subsidy " + U.inr(a.subsidy.per_kw_first_2) + "/kW up to 2 kW, " + U.inr(a.subsidy.per_kw_third) + " for the third kW, capped at " + U.inr(a.subsidy.cap) + ".",
        "Bills use the real tariff (slabs, ToD, fixed charge, duty, export credit) on a typical day per month built from the last 12 months.",
        "Carbon: " + b.emission_factor + " kg CO₂ per grid kWh (CEA).",
      ].map(function (x) { return "<li>" + esc(x) + "</li>"; }).join(""));
      syncWhatIfInputs();
      runWhatIf();
    }).catch(fail("what-if basis"));
  };
  function syncWhatIfInputs() {
    $("wi-ac").value = S.wi.ac_delta; $("wi-shift").value = S.wi.shift * 100; $("wi-standby").value = S.wi.standby_cut * 100; $("wi-solar").value = S.wi.solar_kwp;
    $("wi-bldc").setAttribute("aria-pressed", String(S.wi.bldc)); $("wi-tod").setAttribute("aria-pressed", String(S.wi.tod));
  }
  function runWhatIf() {
    var b = S.wiBasis; if (!b) return;
    U.setText("wi-ac-v", S.wi.ac_delta + " °C"); U.setText("wi-shift-v", Math.round(S.wi.shift * 100) + "%");
    U.setText("wi-standby-v", Math.round(S.wi.standby_cut * 100) + "%"); U.setText("wi-solar-v", S.wi.solar_kwp + " kWp");
    var sc = WhatIf.scenario(b, S.wi), r = sc.result.annual, base = sc.baseline.annual;
    var delta = function (now, was, unit, fmtFn, lowerGood) {
      var d = now - was;
      if (Math.abs(d) < 0.5) return "Same as your home today";
      var good = lowerGood ? d < 0 : d > 0;
      return '<span class="' + (good ? "down-good" : "up-bad") + '">' + (d < 0 ? "−" : "+") + fmtFn(Math.abs(d)) + unit + "</span> vs today";
    };
    U.setText("wi-bill", U.inr(r.bill));
    $("wi-bill-sub").innerHTML = delta(r.bill, base.bill, "", function (v) { return U.inr(v); }, true);
    $("wi-kwh").innerHTML = U.num(r.import_kwh, 0) + "<small>kWh</small>";
    $("wi-kwh-sub").innerHTML = delta(r.import_kwh, base.import_kwh, " kWh", function (v) { return U.num(v, 0); }, true);
    $("wi-co2").innerHTML = U.num(r.co2_kg, 0) + "<small>kg</small>";
    $("wi-co2-sub").innerHTML = delta(r.co2_kg, base.co2_kg, " kg", function (v) { return U.num(v, 0); }, true);
    var pb = sc.payback;
    if (pb && pb.years) {
      $("wi-payback").innerHTML = pb.years.toFixed(1) + "<small>years</small>";
      U.setText("wi-payback-sub", U.inr(pb.net) + " after " + U.inr(pb.subsidy) + " subsidy, saves " + U.inr(pb.yearly_saving) + " a year");
    } else {
      U.setText("wi-payback", "--");
      U.setText("wi-payback-sub", S.wi.solar_kwp > 0 ? "No saving at this size" : "Add rooftop solar to see payback");
    }
    var labels = sc.result.months.map(function (m) { return m.month; });
    Charts.set("ch-wi", function (t) {
      return {
        grid: Charts.grid({ top: 34 }), legend: Charts.legend(t, { itemHeight: 10, itemWidth: 10 }),
        tooltip: Charts.tooltip(t, Charts.axisFormatter(t, function (v) { return U.inr(v); }), { axisPointer: { type: "shadow" } }),
        xAxis: Charts.catAxis(t, labels), yAxis: Charts.valAxis(t, { name: "Rs" }),
        series: [Charts.bar("Your home today", sc.baseline.months.map(function (m) { return m.bill; }), t.deemph, { barGap: "10%" }),
          Charts.bar("With these changes", sc.result.months.map(function (m) { return m.bill; }), t.s[0])],
        _table: { columns: ["Month", "Today (Rs)", "With changes (Rs)"], rows: labels.map(function (l, i) { return [l, sc.baseline.months[i].bill.toFixed(0), sc.result.months[i].bill.toFixed(0)]; }) },
      };
    });
  }

  /* ================================================================== DEVICES */
  PAGES.devices = function () {
    load("/api/breakdown?range=30d").then(function (b) {
      var by = {}; b.appliances.forEach(function (a) { by[a.id] = a; });
      var head = '<thead><tr><th>Appliance</th><th>Room</th><th class="r">Rated</th><th class="r">Standby</th><th class="r">Power factor</th><th>Schedulable</th><th class="r">kWh (30 days)</th><th class="r">Cost</th><th class="r">Hours on</th></tr></thead>';
      U.setHTML("dev-table", head + "<tbody>" + S.meta.appliances.map(function (a) {
        var u = by[a.id] || {};
        return "<tr><td>" + esc(a.name) + (a.metered ? "" : ' <span class="badge">Main-meter residual</span>') + '<div class="faint" style="font-size:12.5px">' + esc(a.note || "") + "</div></td><td>" + esc(a.room) +
          '</td><td class="r">' + U.num(a.rated_w) + ' W</td><td class="r">' + a.standby_w + ' W</td><td class="r">' + a.pf.toFixed(2) + "</td><td>" + (a.flexible ? "Yes" : "No") +
          '</td><td class="r">' + (u.kwh != null ? u.kwh.toFixed(1) : "--") + '</td><td class="r">' + (u.cost != null ? U.inr(u.cost) : "--") + '</td><td class="r">' + (u.hours_on != null ? u.hours_on : "--") + "</td></tr>";
      }).join("") + "</tbody>");
    }).catch(fail("appliances"));
    var origin = API.demo ? "http://<your-laptop-ip>:8000" : location.origin;
    U.setHTML("hw-steps", [
      "Wire a PZEM-004T v3.0 meter to an ESP32 (TX to GPIO16, RX to GPIO17, 5 V, GND). Mains wiring must be done by a qualified electrician.",
      "Open <code>firmware/esp32_pzem004t_node/esp32_pzem004t_node.ino</code>, set your Wi-Fi name, password and <code>SERVER_URL</code> = <code>" + esc(origin) + "/api/ingest</code>.",
      "Upload with Arduino IDE (board: ESP32 Dev Module, library: PZEM004Tv30). The node posts every 5 seconds with header <code>X-API-Key</code>.",
      "No hardware? Run <code>python tools/device_emulator.py</code> - it posts the same readings and this panel goes live.",
    ].map(function (x) { return "<li>" + x + "</li>"; }).join(""));
    API.get("/api/meta").then(function (m) {
      var d = m.database || {};
      var rows = [["Mode", API.demo ? "Offline demo snapshot" : "Live system"], ["Readings stored", U.num(d.site_rows) + " meter slots, " + U.num(d.appliance_rows) + " appliance slots"],
        ["History", (d.first_ts ? U.dayLabel(d.first_ts) + " " + d.first_ts.slice(0, 4) : "--") + " to " + (d.last_ts ? U.dateTime(d.last_ts) : "--")],
        ["Database size", d.size_mb != null ? d.size_mb + " MB (SQLite)" : "--"], ["Live update interval", m.tick_seconds + " s"],
        ["Forecasting model", m.models.forecaster], ["Fault detectors", m.models.detector], ["Hardware API key", m.ingest.key_hint]];
      U.setHTML("sys-kv", rows.map(function (x) { return "<dt>" + esc(x[0]) + "</dt><dd>" + esc(x[1]) + "</dd>"; }).join(""));
    }).catch(fail("system info"));
    U.setHTML("downloads", API.demo ? '<span class="muted">Downloads and the API are available in the full system.</span>' :
      '<a class="ghost" href="/api/export/readings.csv?days=7">' + window.icon("download") + "15-min readings, 7 days (CSV)</a>" +
      '<a class="ghost" href="/api/export/daily.csv?days=365">' + window.icon("download") + "Daily totals, 1 year (CSV)</a>" +
      '<a class="ghost" href="/docs" target="_blank" rel="noopener">' + window.icon("external-link") + "API documentation</a>");
    if (!API.demo) API.get("/api/devices").then(function (d) { (d.devices || []).forEach(function (x) { S.hwSeries[x.device_id] = (d.recent[x.device_id] || []).map(function (r) { return [r.ts, r.power]; }); }); if (S.last) hardwareTick(S.last); });
    else if (S.last) hardwareTick(S.last);
  };
  function hardwareTick(s) {
    var hw = s.hardware || [];
    var st = $("hw-status");
    if (!hw.length) { st.innerHTML = '<span class="dot wait"></span><span>Waiting for a hardware node</span>'; $("ch-hw").hidden = true; U.setHTML("hw-kv", ""); return; }
    var d = hw[0];
    st.innerHTML = '<span class="dot ' + (d.online ? "on" : "wait") + '"></span><span>' + esc(d.device_id) + (d.online ? " is online" : " is offline") + ", last reading " + esc(U.hhmm(d.last_seen)) + "</span>";
    var rows = [["Power", d.power.toFixed(1) + " W"], ["Voltage", d.voltage.toFixed(1) + " V"], ["Current", d.current.toFixed(2) + " A"],
      ["Energy (meter total)", d.energy_kwh != null ? d.energy_kwh.toFixed(3) + " kWh" : "--"], ["Frequency", d.frequency != null ? d.frequency.toFixed(2) + " Hz" : "--"],
      ["Power factor", d.pf != null ? d.pf.toFixed(2) : "--"], ["Readings received", U.num(d.count || 0)]];
    U.setHTML("hw-kv", rows.map(function (x) { return "<dt>" + esc(x[0]) + "</dt><dd>" + esc(x[1]) + "</dd>"; }).join(""));
    var ser = S.hwSeries[d.device_id] = S.hwSeries[d.device_id] || [];
    if (!ser.length || ser[ser.length - 1][0] !== d.last_seen) ser.push([d.last_seen, d.power]);
    if (ser.length > 150) ser.shift();
    $("ch-hw").hidden = false;
    Charts.set("ch-hw", function (t) {
      return {
        animation: false, grid: Charts.grid({ top: 26 }),
        tooltip: Charts.tooltip(t, Charts.axisFormatter(t, function (v) { return v.toFixed(1) + " W"; })),
        xAxis: Charts.catAxis(t, ser.map(function (x) { return U.hhmm(x[0]) + x[0].slice(16, 19); }), { boundaryGap: false }),
        yAxis: Charts.valAxis(t, { name: "W", min: 0 }),
        series: [Charts.line("Hardware node power", ser.map(function (x) { return x[1]; }), t.s[0], { areaStyle: Charts.area(t.s[0], 0.12) })],
      };
    });
  }

  /* ================================================================== events & boot */
  function wire() {
    document.addEventListener("click", function (e) {
      var nav = e.target.closest("[data-page]");
      if (nav) { location.hash = nav.getAttribute("data-page"); return; }
      var go = e.target.closest("[data-goto]");
      if (go) { location.hash = go.getAttribute("data-goto"); return; }
      var tt = e.target.closest("[data-table-toggle]");
      if (tt) {
        var panel = tt.closest(".panel"); panel.classList.toggle("show-table");
        tt.setAttribute("aria-pressed", String(panel.classList.contains("show-table")));
        var id = panel.getAttribute("data-table-for"); Charts.render(id); return;
      }
      var rg = e.target.closest("#an-range button");
      if (rg) { S.anRange = rg.getAttribute("data-range"); PAGES.analytics(); return; }
      var task = e.target.closest("[data-task]");
      if (task && !API.demo) {
        var id2 = task.getAttribute("data-task"), i = S.opt.tasks.indexOf(id2);
        if (i >= 0) { if (S.opt.tasks.length > 1) S.opt.tasks.splice(i, 1); } else S.opt.tasks.push(id2);
        task.setAttribute("aria-pressed", String(S.opt.tasks.indexOf(id2) >= 0)); return;
      }
      var fb = e.target.closest("[data-fault]");
      if (fb) {
        var kind = fb.getAttribute("data-fault");
        fb.classList.add("running");
        API.post("/api/simulate/fault", { kind: kind }).then(function (r) {
          toast({ severity: "info", title: "Fault injected", message: (r.label || kind) + " for " + r.seconds + " s. Watch for the alert." });
        }).catch(fail("fault injection"));
        return;
      }
      var ack = e.target.closest("[data-ack]");
      if (ack) {
        API.post("/api/alerts/" + ack.getAttribute("data-ack") + "/ack").then(function () {
          S.alerts.forEach(function (a) { if (String(a.id) === ack.getAttribute("data-ack")) a.acknowledged = 1; }); renderAlertLists();
        }).catch(fail("acknowledge"));
      }
    });
    $("btn-ack-all").onclick = function () {
      API.post("/api/alerts/ack-all").then(function () { S.alerts.forEach(function (a) { a.acknowledged = 1; }); renderAlertLists(); }).catch(fail("acknowledge"));
    };
    $("theme-btn").onclick = function () { setTheme(document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark"); };
    $("menu-btn").onclick = function () { $("side").classList.toggle("open"); };
    $("opt-comfort").oninput = function () { S.opt.comfort = +this.value; U.setText("opt-comfort-v", (+this.value).toFixed(2)); };
    $("opt-limit").oninput = function () { S.opt.limit = +this.value; U.setText("opt-limit-v", (+this.value).toFixed(2) + " kW"); };
    $("btn-optimize").onclick = function () { PAGES.optimizer(); };
    $("btn-retrain").onclick = function () {
      var btn = this; btn.disabled = true;
      var before = S.cache["/api/model"] && S.cache["/api/model"].data.info.trained_at;
      API.post("/api/model/retrain").then(function () {
        toast({ severity: "info", title: "Retraining started", message: "All five models are being retrained on the latest data (about 30 s)." });
        var poll = setInterval(function () {
          API.get("/api/model").then(function (m) {
            if (m.ready && m.info.trained_at !== before) {
              clearInterval(poll); btn.disabled = false; forget("/api/forecast"); forget("/api/model");
              toast({ severity: "info", title: "Models retrained", message: m.info.selected_model + " selected, MAE " + m.leaderboard[0].mae.toFixed(3) + " kWh per hour." });
              if (S.page === "forecast") PAGES.forecast();
            }
          });
        }, 3000);
      }).catch(function (e) { btn.disabled = false; fail("retraining")(e); });
    };
    $("bill-month").onchange = function () { S.billMonth = this.value; showBill(); };
    ["wi-ac", "wi-shift", "wi-standby", "wi-solar"].forEach(function (id) {
      $(id).oninput = function () {
        if (id === "wi-ac") S.wi.ac_delta = +this.value;
        if (id === "wi-shift") S.wi.shift = +this.value / 100;
        if (id === "wi-standby") S.wi.standby_cut = +this.value / 100;
        if (id === "wi-solar") S.wi.solar_kwp = +this.value;
        runWhatIf();
      };
    });
    $("wi-bldc").onclick = function () { S.wi.bldc = !S.wi.bldc; this.setAttribute("aria-pressed", String(S.wi.bldc)); runWhatIf(); };
    $("wi-tod").onclick = function () { S.wi.tod = !S.wi.tod; this.setAttribute("aria-pressed", String(S.wi.tod)); runWhatIf(); };
    $("wi-reset").onclick = function () {
      S.wi = { ac_delta: 0, shift: 0, standby_cut: 0, solar_kwp: S.wiBasis ? S.wiBasis.solar_kwp : 3, bldc: false, tod: S.wiBasis ? S.wiBasis.tariff.tod_enabled : true };
      syncWhatIfInputs(); runWhatIf();
    };
    window.addEventListener("resize", U.debounce(function () { Charts.resize(); }, 150));
    window.addEventListener("hashchange", route);
  }

  function boot() {
    icons();
    wire();
    setTheme(document.documentElement.getAttribute("data-theme") || "dark");
    if (API.demo) {
      document.body.classList.add("is-demo");
      U.setText("demo-date", U.dateTime(window.URJA_DEMO.generated));
      U.setText("src-text", "Demo snapshot");
    }
    clock(); setInterval(clock, 1000);
    API.get("/api/meta").then(function (m) {
      S.meta = m;
      S.wi.solar_kwp = m.site.solar_kwp;
      S.wi.tod = m.tariff.tod_enabled;
      $("wi-solar").value = m.site.solar_kwp;
      buildAppRows();
      EnergyFlow.build($("flow-wrap"));
      route();
      API.connect(live);
      setInterval(function () { if (S.page === "overview") { forget("/api/summary"); refreshSummary(); } }, 60000);
      setInterval(function () { if (S.page === "overview") { forget("/api/breakdown?range=today"); PAGES.overview(); } }, 300000);
    }).catch(function (e) {
      U.setHTML("main", '<div class="panel" style="margin-top:40px"><h2 class="panel-title">Cannot reach the UrjaSense server</h2><p class="panel-cap">Start it with <code>python run.py</code> and reload this page. (' + esc(e.message) + ")</p></div>");
    });
  }
  document.addEventListener("DOMContentLoaded", boot);
})();
