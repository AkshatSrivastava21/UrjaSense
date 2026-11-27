/* Small helpers shared by every page. */
(function () {
  "use strict";
  var inr0 = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
  var inr2 = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  var U = {
    $: function (id) { return document.getElementById(id); },
    esc: function (s) {
      return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
        return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
      });
    },
    css: function (name) {
      return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    },
    setText: function (id, text) { var el = U.$(id); if (el) el.textContent = text; },
    setHTML: function (id, html) { var el = U.$(id); if (el) el.innerHTML = html; },
    num: function (v, d) {
      if (v == null || isNaN(v)) return "--";
      return Number(v).toLocaleString("en-IN", { minimumFractionDigits: d || 0, maximumFractionDigits: d || 0 });
    },
    inr: function (v, decimals) {
      if (v == null || isNaN(v)) return "--";
      var neg = v < 0;
      var s = decimals ? inr2.format(Math.abs(v)) : inr0.format(Math.abs(Math.round(v)));
      return (neg ? "−" : "") + "₹" + s;
    },
    kwh: function (v, d) { return v == null ? "--" : U.num(v, d == null ? (v < 10 ? 2 : v < 100 ? 1 : 0) : d) + " kWh"; },
    kw: function (w) { return w == null ? "--" : (w / 1000).toFixed(w >= 10000 ? 1 : 2); },
    watts: function (w) {
      if (w == null) return "--";
      return w >= 1000 ? (w / 1000).toFixed(2) + " kW" : Math.round(w) + " W";
    },
    pct: function (v, d) { return v == null || isNaN(v) ? "--" : (v * 100).toFixed(d == null ? 0 : d) + "%"; },
    hhmm: function (ts) { return ts ? ts.slice(11, 16) : "--"; },
    dayLabel: function (ts) { // "2026-11-27" -> "27 Nov"
      if (!ts) return "--";
      return parseInt(ts.slice(8, 10), 10) + " " + MONTHS[parseInt(ts.slice(5, 7), 10) - 1];
    },
    monthLabel: function (ym) { // "2026-11" -> "Nov 26"
      return MONTHS[parseInt(ym.slice(5, 7), 10) - 1] + " " + ym.slice(2, 4);
    },
    dateTime: function (ts) { return U.dayLabel(ts) + ", " + U.hhmm(ts); },
    parseTs: function (ts) { // naive IST string -> Date in local clock (only used for axis math)
      return new Date(ts.slice(0, 10) + "T" + ts.slice(11, 19));
    },
    signed: function (v, unit, d) {
      if (v == null || isNaN(v)) return "--";
      var s = Math.abs(v).toFixed(d == null ? 0 : d);
      return (v > 0 ? "+" : v < 0 ? "−" : "") + s + (unit || "");
    },
    debounce: function (fn, ms) {
      var t; return function () { var a = arguments, self = this; clearTimeout(t); t = setTimeout(function () { fn.apply(self, a); }, ms); };
    },
    sevIcon: function (sev) {
      return { critical: "octagon-alert", serious: "triangle-alert", warning: "circle-alert", info: "info" }[sev] || "info";
    },
    sevLabel: function (sev) {
      return { critical: "Critical", serious: "Serious", warning: "Warning", info: "Info" }[sev] || sev;
    },
    sevChip: function (sev) {
      return '<span class="sev sev-' + U.esc(sev) + '">' + window.icon(U.sevIcon(sev)) + U.sevLabel(sev) + "</span>";
    },
    ago: function (ts, nowTs) {
      var a = U.parseTs(ts), b = nowTs ? U.parseTs(nowTs) : new Date();
      var s = Math.max(0, (b - a) / 1000);
      if (s < 60) return Math.round(s) + "s ago";
      if (s < 3600) return Math.round(s / 60) + " min ago";
      if (s < 86400) return Math.round(s / 3600) + " h ago";
      return U.dayLabel(ts);
    },
    MONTHS: MONTHS,
  };
  window.U = U;
})();
