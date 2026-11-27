/* Data source. In the full system everything comes from the FastAPI server (REST + WebSocket).
   In the single-file offline demo (window.URJA_DEMO), REST answers come from an embedded
   snapshot and the live stream from DemoSim. Pages never need to know which one is active. */
(function () {
  "use strict";
  var DEMO = window.URJA_DEMO || null;

  function asJson(r) {
    if (r.ok) return r.json();
    return r.json().catch(function () { return {}; }).then(function (b) {
      var d = b && b.detail;
      throw new Error(typeof d === "string" ? d : (r.status + " " + r.statusText));
    });
  }

  var API = {
    demo: !!DEMO,
    get: function (path) {
      if (DEMO) {
        var v = DEMO.data[path];
        if (v === undefined) {
          var base = path.split("?")[0];
          v = DEMO.data[base];
        }
        if (v === undefined) return Promise.reject(new Error("Not included in the demo snapshot: " + path));
        return Promise.resolve(JSON.parse(JSON.stringify(v)));
      }
      return fetch(path, { headers: { Accept: "application/json" } }).then(asJson);
    },
    post: function (path, body) {
      if (DEMO) return window.DemoSim.post(path, body || {});
      return fetch(path, {
        method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: body ? JSON.stringify(body) : undefined,
      }).then(asJson);
    },
    connect: function (handlers) {
      if (DEMO) { window.DemoSim.start(handlers); return; }
      var retry = 0;
      function open() {
        var proto = location.protocol === "https:" ? "wss:" : "ws:";
        var ws = new WebSocket(proto + "//" + location.host + "/ws/live");
        ws.onopen = function () { retry = 0; handlers.status("live"); };
        ws.onmessage = function (e) {
          var m;
          try { m = JSON.parse(e.data); } catch (err) { return; }
          if (m.type === "hello") handlers.hello(m);
          else if (m.type === "tick") handlers.tick(m);
          else if (m.type === "alert") handlers.alert(m);
        };
        ws.onclose = function () {
          handlers.status("reconnecting");
          setTimeout(open, Math.min(10000, 1000 * Math.pow(2, retry++)));
        };
        ws.onerror = function () { try { ws.close(); } catch (err) { /* already closed */ } };
      }
      open();
    },
  };
  window.API = API;
})();
