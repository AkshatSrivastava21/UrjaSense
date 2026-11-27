/* Live energy-flow diagram: rooftop solar, the grid and the home, with particles whose
   speed follows the power on each path. Static (no particles) under reduced motion. */
(function () {
  "use strict";
  var NS = "http://www.w3.org/2000/svg";
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var nodes = {
    solar: { x: 92, y: 88, label: "Solar", icon: "sun", color: "--s2" },
    grid: { x: 92, y: 272, label: "Grid", icon: "utility-pole", color: "--s7" },
    home: { x: 338, y: 180, label: "Home", icon: "house", color: "--s1" },
  };
  var paths = {
    solarHome: { d: "M126 98 C 214 108, 250 140, 302 166", color: "--s2" },
    gridHome: { d: "M126 262 C 214 252, 250 222, 302 194", color: "--s7" },
    homeGrid: { d: "M302 194 C 250 222, 214 252, 126 262", color: "--s3" },
    solarGrid: { d: "M92 124 L 92 236", color: "--s3" },
  };
  var state = { svg: null, els: {}, flows: { solarHome: 0, gridHome: 0, homeGrid: 0, solarGrid: 0 }, raf: 0, last: 0 };

  function el(tag, attrs, parent) {
    var e = document.createElementNS(NS, tag);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    if (parent) parent.appendChild(e);
    return e;
  }

  function build(container) {
    var svg = el("svg", { viewBox: "0 0 440 362", role: "img", "aria-label": "Live energy flow between solar, grid and home" });
    Object.keys(paths).forEach(function (k) {
      var p = el("path", { d: paths[k].d, class: "path", id: "flow-" + k }, svg);
      state.els[k] = { path: p, len: 0, particles: [] };
    });
    Object.keys(nodes).forEach(function (k) {
      var n = nodes[k];
      var g = el("g", { transform: "translate(" + n.x + "," + n.y + ")" }, svg);
      el("circle", { r: 34, class: "node-ring" }, g);
      var ic = el("svg", { x: -14, y: -14, width: 28, height: 28, viewBox: "0 0 24 24", fill: "none", "stroke-width": 1.8,
        "stroke-linecap": "round", "stroke-linejoin": "round" }, g);
      ic.innerHTML = window.ICONS[n.icon];
      ic.setAttribute("stroke", "var(" + n.color + ")");
      var lab = el("text", { y: k === "solar" ? -66 : 56, "text-anchor": "middle", class: "node-label" }, g);
      lab.textContent = n.label;
      var val = el("text", { y: k === "solar" ? -45 : 78, "text-anchor": "middle", class: "node-value num" }, g);
      val.textContent = "--";
      state.els["v_" + k] = val;
      state.els["l_" + k] = lab;
    });
    if (!reduce) {
      Object.keys(paths).forEach(function (k) {
        for (var i = 0; i < 4; i++) {
          var c = el("circle", { class: "particle", r: 4.2, cx: -20, cy: -20 }, svg);
          c.style.fill = "var(" + paths[k].color + ")";
          state.els[k].particles.push({ el: c, t: i / 4 });
        }
      });
    }
    container.insertBefore(svg, container.firstChild);   // the caption (#flow-note) stays below the diagram
    state.svg = svg;
    Object.keys(paths).forEach(function (k) { state.els[k].len = state.els[k].path.getTotalLength(); });
    if (!reduce) loop(0);
  }

  function kw(w) { return (w / 1000).toFixed(w >= 10000 ? 1 : 2) + " kW"; }

  function update(s) {
    if (!state.svg) return;
    var solarHome = Math.min(s.solar_w, s.load_w);
    state.flows = { solarHome: solarHome, gridHome: s.import_w, homeGrid: 0, solarGrid: s.export_w };
    state.els.v_solar.textContent = kw(s.solar_w);
    state.els.v_home.textContent = kw(s.load_w);
    state.els.v_grid.textContent = s.export_w > s.import_w ? kw(s.export_w) : kw(s.import_w);
    state.els.l_grid.textContent = s.export_w > s.import_w ? "Grid (exporting)" : "Grid (importing)";
    Object.keys(paths).forEach(function (k) {
      var on = state.flows[k] > 15;
      var p = state.els[k].path;
      p.classList.toggle("active", on);
      p.style.stroke = on ? Charts.hexA(U.css(paths[k].color), 0.38) : "";
      state.els[k].particles.forEach(function (pt) { pt.el.style.display = on ? "" : "none"; });
    });
    var note = U.$("flow-note");
    if (note) {
      var share = s.load_w > 0 ? Math.min(1, solarHome / s.load_w) : 0;
      note.textContent = s.solar_w > 20
        ? "Solar is covering " + Math.round(share * 100) + "% of the home right now" +
          (s.export_w > 20 ? ", the surplus goes to the grid" : "")
        : "No solar output now - the home runs on grid power";
    }
  }

  function loop(ts) {
    var dt = state.last ? Math.min((ts - state.last) / 1000, 0.1) : 0;
    state.last = ts;
    if (!document.hidden && state.svg && state.svg.getBoundingClientRect().width > 0) {
      Object.keys(paths).forEach(function (k) {
        var e = state.els[k], power = state.flows[k];
        if (power <= 15 || !e.len) return;
        var speed = Math.min(0.9, 0.12 + power / 6000);   // path lengths per second
        e.particles.forEach(function (pt) {
          pt.t = (pt.t + speed * dt) % 1;
          var p = e.path.getPointAtLength(pt.t * e.len);
          pt.el.setAttribute("cx", p.x.toFixed(1));
          pt.el.setAttribute("cy", p.y.toFixed(1));
        });
      });
    }
    state.raf = requestAnimationFrame(loop);
  }

  window.EnergyFlow = { build: build, update: update };
})();
