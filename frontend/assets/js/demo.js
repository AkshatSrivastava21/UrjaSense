/* Offline demo: when the dashboard is opened as a single file (no Python server), this
   simulator stands in for the WebSocket stream. It replays the appliance schedule exported
   by tools/build_demo.py, draws power the way each appliance kind does, and runs the same
   alert rules as backend/live.py, so the fault lab still works. */
(function () {
  "use strict";
  var D = window.URJA_DEMO;
  if (!D) { window.DemoSim = null; return; }
  var L = D.live, RULES = L.rules;
  var faults = {}, counters = {}, lastAlert = {}, alerts = (D.data["/api/alerts"] || { alerts: [] }).alerts.slice();
  var nextId = alerts.reduce(function (m, a) { return Math.max(m, a.id); }, 0) + 1;
  var handlers = null, cloud = 1, freq = 50, acc = null, lastT = null;

  function istNow() {
    var d = new Date(Date.now() + (new Date().getTimezoneOffset() + 330) * 60000);
    return d;
  }
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function fmt(d) {
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " + pad(d.getHours()) + ":" +
      pad(d.getMinutes()) + ":" + pad(d.getSeconds());
  }
  function hourOf(d) { return d.getHours() + d.getMinutes() / 60 + d.getSeconds() / 3600; }
  function gauss() { var u = 1 - Math.random(), v = Math.random(); return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v); }
  function clip(x, a, b) { return Math.max(a, Math.min(b, x)); }
  function duty(kind, t) {
    if (kind === "inverter_ac") return clip(0.30 + 0.055 * (t - 24), 0.22, 1);
    if (kind === "compressor") return clip(0.30 + 0.008 * (t - 25), 0.22, 0.5);
    if (kind === "heater") return clip(0.75 - 0.03 * (t - 5), 0.3, 0.9);
    if (kind === "fan") return clip(0.35 + 0.06 * (t - 26), 0.35, 1);
    return 1;
  }
  function tempAt(h) {
    var i = Math.floor(h) % 24, j = (i + 1) % 24, f = h - Math.floor(h);
    return L.temps[i] * (1 - f) + L.temps[j] * f;
  }
  function session(app, h) {
    var list = L.sessions[app.id] || [];
    for (var k = 0; k < list.length; k++) {
      var s = list[k][0], e = list[k][1];
      if ((h >= s && h < e) || (h + 24 >= s && h + 24 < e) || (h - 24 >= s && h - 24 < e)) return list[k];
    }
    return null;
  }
  function instant(app, d, temp, sess) {
    var ts = d.getTime() / 1000 + app.offset, n = 1 + 0.015 * gauss();
    if (!sess) return app.standby_w ? app.standby_w * (1 + 0.03 * gauss()) : 0;
    var r = app.rated_w, k = app.kind, scale = sess[2];
    var into = (hourOf(d) - sess[0] + 24) % 24 * 60;   // minutes since the session began
    if (k === "inverter_ac") return r * duty(k, temp) * scale * (1 + 0.05 * Math.sin(2 * Math.PI * ts / 240)) * n;
    if (k === "compressor") return (ts % 1440) < duty(k, temp) * 1440 ? r * n : 3;
    if (k === "geyser") return into < 20 ? r * n : ((ts % 360) < 0.78 * 360 ? r * n : 0);
    if (k === "heater") return (ts % 600) < duty(k, temp) * 600 ? r * n : 1;
    if (k === "fan") return r * duty(k, temp) * scale * n;
    if (k === "pulsed") { var u = Math.abs(Math.sin(Math.floor(ts / 20) * 12.9898) * 43758.5453) % 1; return r * (0.3 + 0.7 * u) * scale * n; }
    if (k === "iron") return (ts % 60) < 33 ? r * n : 0;
    if (k === "washer") { var p = into % 15; return p < 3 ? 60 * n : p < 10 ? r * (0.55 + 0.15 * Math.sin(ts / 7)) * n : p < 13 ? 120 * n : r * n; }
    return r * scale * n;
  }
  function todOf(h) {
    var t = D.data["/api/meta"].tariff;
    if (t.tod_enabled) for (var i = 0; i < t.tod_periods.length; i++) {
      var p = t.tod_periods[i]; if (p.start <= h && h < p.end) return p;
    }
    return { name: "normal", factor: 1 };
  }
  function solarAt(h) {
    var i = Math.floor(h * 4) % 96;
    return L.solar_kw[i] * 1000;
  }

  /* Today's totals: the typical profile up to now (consistent with the time you open the demo). */
  function todayBase(h) {
    var tk = D.data["/api/summary"].typical_kw_by_hour, load = 0, solar = 0, imp = 0, exp = 0, cost = 0;
    for (var x = 0; x < Math.floor(h * 4); x++) {
      var hh = x / 4, kw = tk[Math.floor(hh)] / 1, s = L.solar_kw[x];
      load += kw * 0.25; solar += s * 0.25;
      var i = Math.max(kw - s, 0) * 0.25, e = Math.max(s - kw, 0) * 0.25;
      imp += i; exp += e; cost += i * L.rate * todOf(hh).factor * L.mult - e * L.export_credit;
    }
    return { load: load, solar: solar, imp: imp, exp: exp, cost: cost };
  }

  function streak(key, cond) { counters[key] = cond ? (counters[key] || 0) + 1 : 0; return counters[key]; }
  function raise(d, key, rule, sev, appId, title, msg, value, threshold) {
    var now = d.getTime();
    if (lastAlert[key] && now - lastAlert[key] < RULES.cooldown_seconds * 1000) return;
    lastAlert[key] = now;
    var a = { id: nextId++, ts: fmt(d), rule: rule, severity: sev, appliance_id: appId, title: title, message: msg,
      value: value, threshold: threshold, acknowledged: 0 };
    alerts.unshift(a);
    if (handlers) handlers.alert(Object.assign({ type: "alert" }, a));
  }

  function tick() {
    var d = istNow(), h = hourOf(d), temp = tempAt(h);
    var active = {}; Object.keys(faults).forEach(function (k) { if (faults[k] > Date.now()) active[k] = 1; else delete faults[k]; });
    var apps = {}, load = 0, va = 0, w = {};
    L.appliances.forEach(function (a) {
      var x = instant(a, d, temp, session(a, h));
      if (active.overload && ["geyser", "ac_bedroom", "ac_living", "kitchen", "ev_charger", "water_pump", "iron"].indexOf(a.id) >= 0) x = a.rated_w;
      if (active.fridge_fault && a.id === "fridge") x = a.rated_w * 2.6 * (1 + 0.02 * gauss());
      if (active.ac_left_on && a.id === "ac_living") x = 1100 * (1 + 0.02 * gauss());
      if (active.vampire_load && a.id === "other") x += 260;
      x = Math.max(0, x);
      w[a.id] = x; load += x; va += x / a.pf;
      apps[a.id] = [Math.round(x * 10) / 10, x > Math.max(a.standby_w * 2, a.rated_w * 0.08) ? 1 : 0];
    });
    cloud = clip(cloud + 0.08 * (1 - cloud) + 0.012 * gauss(), 0.55, 1.05);
    var solar = solarAt(h) * cloud;
    var imp = Math.max(load - solar, 0), exp = Math.max(solar - load, 0);
    var dip = (h >= 18.5 && h < 22.5) ? 2.5 : (h >= 7 && h < 10 ? 1 : 0);
    var v = 231.5 - 0.45 * load / 1000 - dip + 0.5 * gauss();
    if (active.voltage_sag) v = 196 + 1.2 * gauss();
    freq = clip(freq + 0.15 * (50 - freq) + 0.008 * gauss(), 49.85, 50.1);
    var dt = lastT ? Math.min((d - lastT) / 1000, 6) : 0; lastT = d;
    if (!acc || acc.day !== d.getDate()) { var b = todayBase(h); acc = { day: d.getDate(), load: b.load, solar: b.solar, imp: b.imp, exp: b.exp, cost: b.cost }; }
    var tod = todOf(h), price = L.rate * tod.factor * L.mult;
    acc.load += load * dt / 3.6e6; acc.solar += solar * dt / 3.6e6; acc.imp += imp * dt / 3.6e6; acc.exp += exp * dt / 3.6e6;
    acc.cost += imp * dt / 3.6e6 * price - exp * dt / 3.6e6 * L.export_credit;
    var s = {
      type: "tick", ts: fmt(d), load_w: Math.round(load * 10) / 10, solar_w: Math.round(solar * 10) / 10,
      import_w: Math.round(imp * 10) / 10, export_w: Math.round(exp * 10) / 10, voltage: Math.round(v * 10) / 10,
      current: Math.round(va / v * 100) / 100, pf: Math.round(load / Math.max(va, 1) * 1000) / 1000,
      frequency: Math.round(freq * 1000) / 1000, temp_c: Math.round(temp * 10) / 10, price: Math.round(price * 1000) / 1000,
      tod: tod.name, apps: apps,
      today: { load_kwh: acc.load, import_kwh: acc.imp, export_kwh: acc.exp, solar_kwh: acc.solar, cost: acc.cost,
        co2_kg: acc.imp * L.ef },
      faults: Object.keys(active), hardware: [],
    };
    // the same rules as backend/live.py
    var limit = L.sanctioned_kw * 1000;
    if (streak("overload", imp > limit) >= 3) raise(d, "overload", "overload", "critical", null, "Grid import above sanctioned load",
      "Drawing " + (imp / 1000).toFixed(1) + " kW from the grid against a sanctioned load of " + L.sanctioned_kw + " kW. The main breaker may trip - switch off the geyser or an AC.", imp / 1000, L.sanctioned_kw);
    if (streak("v_crit_low", v < RULES.voltage_crit_low) >= 2) raise(d, "v_crit_low", "voltage", "critical", null, "Severe under-voltage",
      "Supply at " + v.toFixed(0) + " V, more than 10% below 230 V. Motors and compressors can overheat; switch off the AC and fridge until it recovers.", v, RULES.voltage_crit_low);
    L.appliances.forEach(function (a) {
      if (a.metered && streak("draw_" + a.id, w[a.id] > RULES.abnormal_draw_factor * a.rated_w) >= 3)
        raise(d, "draw_" + a.id, "abnormal_draw", "serious", a.id, a.name + " drawing " + (w[a.id] / a.rated_w).toFixed(1) + "x its rated power",
          Math.round(w[a.id]) + " W against a rating of " + a.rated_w + " W - possible fault or short. Switch it off and get it checked.", w[a.id], a.rated_w * RULES.abnormal_draw_factor);
    });
    ["ac_bedroom", "ac_living"].forEach(function (id) {
      if (streak("cool_" + id, w[id] > 300 && temp < RULES.ac_cool_weather_c) >= 5)
        raise(d, "cool_" + id, "ac_cool_weather", "warning", id, (id === "ac_living" ? "Living room AC" : "Bedroom AC") + " running in cool weather",
          "It is " + temp.toFixed(0) + " \u00B0C outside - the AC was probably left on.", w[id], 300);
    });
    if (streak("unmetered", w.other > RULES.unmetered_load_w) >= 8)
      raise(d, "unmetered", "unmetered", "warning", "other", "Unmetered load of about " + Math.round(w.other) + " W",
        "The main meter reads " + Math.round(w.other) + " W more than all smart plugs combined - something not on a smart plug is drawing power.", w.other, RULES.unmetered_load_w);
    return s;
  }

  var FAULT_SECONDS = { overload: 60, voltage_sag: 40, fridge_fault: 90, ac_left_on: 120, vampire_load: 120 };
  window.DemoSim = {
    start: function (h) {
      handlers = h;
      h.status("demo");
      var buf = [], d0 = istNow();
      for (var k = 299; k >= 1; k--) {
        var d = new Date(d0.getTime() - k * 2000), hh = hourOf(d);
        var kw = D.data["/api/summary"].typical_kw_by_hour[Math.floor(hh)] * 1000 * (1 + 0.08 * gauss());
        var sol = solarAt(hh);
        buf.push({ ts: fmt(d), load_w: Math.max(kw, 40), solar_w: sol, import_w: Math.max(kw - sol, 0), voltage: 230 });
      }
      h.hello({ type: "hello", buffer: buf, alerts: alerts.slice(0, 20), last: null });
      lastT = istNow();
      h.tick(tick());
      setInterval(function () { h.tick(tick()); }, 2000);
    },
    post: function (path, body) {
      if (path === "/api/simulate/fault") {
        if (!FAULT_SECONDS[body.kind]) return Promise.reject(new Error("Unknown fault"));
        faults[body.kind] = Date.now() + FAULT_SECONDS[body.kind] * 1000;
        return Promise.resolve({ kind: body.kind, seconds: FAULT_SECONDS[body.kind] });
      }
      if (path === "/api/simulate/clear") { faults = {}; return Promise.resolve({ cleared: true }); }
      if (path === "/api/alerts/ack-all") { alerts.forEach(function (a) { a.acknowledged = 1; }); return Promise.resolve({ acknowledged: alerts.length }); }
      var m = path.match(/^\/api\/alerts\/(\d+)\/ack$/);
      if (m) { alerts.forEach(function (a) { if (a.id === +m[1]) a.acknowledged = 1; }); return Promise.resolve({ id: +m[1] }); }
      return Promise.reject(new Error("This action needs the full system - run python run.py"));
    },
    alerts: function () { return alerts; },
  };
})();
