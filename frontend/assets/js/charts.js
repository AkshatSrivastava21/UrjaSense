/* Chart registry and shared ECharts styling.
   Every chart is registered with a build(theme) function, so switching light/dark simply
   rebuilds the option from the new CSS tokens. Charts on hidden pages render when shown. */
(function () {
  "use strict";
  var FONT = "Anek, system-ui, -apple-system, 'Segoe UI', sans-serif";
  var BLUE_RAMP = ["#cce3fd", "#b6d5f8", "#9dc8f7", "#84b9f3", "#6aabf1", "#519ced", "#338ced", "#257de0",
    "#2370cd", "#1b64be", "#1757ac", "#0f4a96", "#0e3d7e"];

  function theme() {
    var c = U.css;
    var dark = document.documentElement.getAttribute("data-theme") !== "light";
    return {
      dark: dark, font: FONT,
      ink: c("--ink"), ink2: c("--ink-2"), ink3: c("--ink-3"), surface: c("--surface"), raised: c("--raised"),
      line: c("--line"), line2: c("--line-2"), grid: c("--grid"), axis: c("--axis"),
      deemph: c("--deemph"), deemph2: c("--deemph-2"),
      s: [c("--s1"), c("--s2"), c("--s3"), c("--s4"), c("--s5"), c("--s6"), c("--s7")],
      good: c("--good"), warning: c("--warning"), serious: c("--serious"), critical: c("--critical"),
      solarBand: c("--solar-band"), peakBand: c("--peak-band"),
      ramp: dark ? BLUE_RAMP.slice().reverse() : BLUE_RAMP,
    };
  }

  function hexA(hex, a) {
    var h = hex.replace("#", "");
    if (h.length === 3) h = h.split("").map(function (x) { return x + x; }).join("");
    var n = parseInt(h, 16);
    return "rgba(" + (n >> 16 & 255) + "," + (n >> 8 & 255) + "," + (n & 255) + "," + a + ")";
  }

  var registry = {};

  function panelOf(id) { return document.querySelector('[data-table-for="' + id + '"]'); }

  function fillTable(id, table) {
    var panel = panelOf(id);
    if (!panel || !table) return;
    var tv = panel.querySelector(".table-view");
    if (!tv) return;
    var html = '<table class="tbl"><thead><tr>' + table.columns.map(function (c, i) {
      return '<th' + (i ? ' class="r"' : "") + ">" + U.esc(c) + "</th>";
    }).join("") + "</tr></thead><tbody>";
    html += table.rows.map(function (r) {
      return "<tr>" + r.map(function (v, i) { return "<td" + (i ? ' class="r"' : "") + ">" + U.esc(v) + "</td>"; }).join("") + "</tr>";
    }).join("");
    tv.innerHTML = html + "</tbody></table>";
  }

  var Charts = {
    theme: theme, hexA: hexA, FONT: FONT,
    set: function (id, build) {
      registry[id] = registry[id] || {};
      registry[id].build = build;
      registry[id].dirty = true;
      Charts.render(id);
    },
    render: function (id) {
      var r = registry[id], el = U.$(id);
      if (!r || !el) return;
      if (el.offsetParent === null && !(el.closest(".panel") && el.closest(".panel").classList.contains("show-table"))) {
        r.dirty = true;
        return;
      }
      var t = theme();
      var opt = r.build(t);
      if (!opt) return;
      if (el.offsetParent !== null) {
        if (!r.chart || r.chart.isDisposed()) r.chart = echarts.init(el, null, { renderer: "canvas" });
        var table = opt._table; delete opt._table;
        r.chart.setOption(opt, true);
        fillTable(id, table);
      } else {
        fillTable(id, opt._table);
      }
      r.dirty = false;
    },
    patch: function (id, partial) {
      var r = registry[id];
      if (r && r.chart && !r.chart.isDisposed() && U.$(id).offsetParent !== null) r.chart.setOption(partial, false);
    },
    instance: function (id) { var r = registry[id]; return r && r.chart; },
    renderDirty: function () {
      Object.keys(registry).forEach(function (id) {
        var el = U.$(id);
        if (registry[id].dirty && el && el.offsetParent !== null) Charts.render(id);
      });
    },
    retheme: function () {
      Object.keys(registry).forEach(function (id) {
        var r = registry[id];
        if (r.chart && !r.chart.isDisposed()) r.chart.dispose();
        r.chart = null; r.dirty = true;
      });
      Charts.renderDirty();
    },
    resize: function () {
      Object.keys(registry).forEach(function (id) {
        var r = registry[id], el = U.$(id);
        if (r.chart && !r.chart.isDisposed() && el && el.offsetParent !== null) r.chart.resize();
      });
    },

    /* ---------------------------------------------------------------- shared pieces */
    grid: function (o) { return Object.assign({ left: 8, right: 14, top: 34, bottom: 6, containLabel: true }, o || {}); },
    catAxis: function (t, data, o) {
      return Object.assign({
        type: "category", data: data, boundaryGap: true,
        axisLine: { lineStyle: { color: t.axis } }, axisTick: { show: false },
        axisLabel: { color: t.ink2, fontSize: 12, fontFamily: FONT, hideOverlap: true }, splitLine: { show: false },
      }, o || {});
    },
    valAxis: function (t, o) {
      return Object.assign({
        type: "value", splitLine: { lineStyle: { color: t.grid, width: 1, type: "solid" } },
        axisLabel: { color: t.ink2, fontSize: 12, fontFamily: FONT }, axisLine: { show: false }, axisTick: { show: false },
        nameTextStyle: { color: t.ink2, fontSize: 12, fontFamily: FONT, align: "left", padding: [0, 0, 0, -4] },
      }, o || {});
    },
    timeAxis: function (t, o) {
      return Object.assign({
        type: "time", axisLine: { lineStyle: { color: t.axis } }, axisTick: { show: false },
        axisLabel: { color: t.ink2, fontSize: 12, fontFamily: FONT, hideOverlap: true }, splitLine: { show: false },
      }, o || {});
    },
    legend: function (t, o) {
      return Object.assign({
        top: 0, right: 0, itemGap: 16, itemWidth: 14, itemHeight: 4, icon: "roundRect",
        textStyle: { color: t.ink2, fontSize: 12.5, fontFamily: FONT },
      }, o || {});
    },
    tooltip: function (t, fmt, o) {
      return Object.assign({
        trigger: "axis", confine: true, backgroundColor: t.raised, borderColor: t.line2, borderWidth: 1,
        padding: [8, 11], textStyle: { color: t.ink, fontSize: 13, fontFamily: FONT },
        axisPointer: { type: "line", lineStyle: { color: t.axis, width: 1 }, shadowStyle: { color: t.line } },
        extraCssText: "border-radius:10px;box-shadow:0 10px 28px rgba(0,0,0,.28);", formatter: fmt,
      }, o || {});
    },
    /* Tooltip body: value first (strong), series name after (secondary), line key in the series colour. */
    rows: function (t, head, items) {
      var h = '<div style="font-size:12px;color:' + t.ink2 + ';margin-bottom:2px">' + U.esc(head) + "</div>";
      return h + items.map(function (it) {
        return '<div style="display:flex;align-items:center;gap:8px;margin-top:3px">' +
          '<span style="display:inline-block;width:12px;height:3px;border-radius:2px;background:' + it.color + '"></span>' +
          '<b style="font-weight:600">' + U.esc(it.value) + '</b><span style="color:' + t.ink2 + '">' + U.esc(it.name) + "</span></div>";
      }).join("");
    },
    axisFormatter: function (t, valueFn, headFn) {
      return function (params) {
        var arr = Array.isArray(params) ? params : [params];
        if (!arr.length) return "";
        var head = headFn ? headFn(arr[0]) : arr[0].axisValueLabel;
        var items = arr.filter(function (p) {
          var v = Array.isArray(p.value) ? p.value[1] : p.value;
          return p.seriesName && p.seriesName.charAt(0) !== "_" && v != null && v !== "-";
        }).map(function (p) {
          var v = Array.isArray(p.value) ? p.value[1] : p.value;
          return { color: typeof p.color === "string" ? p.color : t.s[0], name: p.seriesName, value: valueFn(v, p) };
        });
        return Charts.rows(t, head, items);
      };
    },
    line: function (name, data, color, o) {
      return Object.assign({
        name: name, type: "line", data: data, showSymbol: false, symbol: "circle", symbolSize: 8,
        lineStyle: { width: 2, color: color, cap: "round", join: "round" }, itemStyle: { color: color },
        emphasis: { focus: "none", scale: false }, smooth: false,
      }, o || {});
    },
    area: function (color, a) { return { color: hexA(color, a == null ? 0.10 : a) }; },
    bar: function (name, data, color, o) {
      return Object.assign({
        name: name, type: "bar", data: data, barMaxWidth: 24, itemStyle: { color: color, borderRadius: [4, 4, 0, 0] },
        emphasis: { itemStyle: { opacity: 0.85 } },
      }, o || {});
    },
    /* Stacked bars: 2px surface gap between segments, rounded corners only on the top segment of each column. */
    stacked: function (t, names, matrix, colors) {
      var n = matrix.length ? matrix[0].length : 0;
      var top = [];
      for (var i = 0; i < n; i++) {
        top[i] = -1;
        for (var s = matrix.length - 1; s >= 0; s--) { if (matrix[s][i] > 0) { top[i] = s; break; } }
      }
      return names.map(function (nm, s) {
        return {
          name: nm, type: "bar", stack: "total", barMaxWidth: 24, emphasis: { focus: "series" },
          itemStyle: { color: colors[s], borderColor: t.surface, borderWidth: 1 },
          data: matrix[s].map(function (v, i) {
            return top[i] === s ? { value: v, itemStyle: { borderRadius: [4, 4, 0, 0] } } : v;
          }),
        };
      });
    },
    todBands: function (t, periods, mapper) {
      // markArea data for ToD solar and peak periods; mapper converts an hour to an axis value
      var data = [];
      (periods || []).forEach(function (p) {
        data.push([{ xAxis: mapper(p.start), itemStyle: { color: p.name === "solar" ? t.solarBand : t.peakBand } },
          { xAxis: mapper(p.end) }]);
      });
      return { silent: true, data: data };
    },
  };
  window.Charts = Charts;
})();
