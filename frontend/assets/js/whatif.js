/* What-if simulator - runs in the browser on the typical-day "basis" from /api/whatif/basis.
   This is a line-for-line mirror of backend/whatif.py compute() and backend/tariff.py bill();
   tests/test_whatif_js.py runs both and checks they agree. */
(function () {
  "use strict";

  function todPeriod(tariff, h, tod) {
    if (tod && tariff.tod_enabled) {
      for (var i = 0; i < tariff.tod_periods.length; i++) {
        var p = tariff.tod_periods[i];
        if (p.start <= h && h < p.end) return p;
      }
    }
    return { name: "normal", factor: 1.0 };
  }

  function slab(tariff, kwh) {
    var remaining = Math.max(0, kwh), lower = 0, total = 0;
    for (var i = 0; i < tariff.slabs.length; i++) {
      var s = tariff.slabs[i];
      var cap = s.upto == null ? Infinity : s.upto - lower;
      var units = Math.min(remaining, cap);
      total += units * s.rate;
      remaining -= units;
      if (s.upto != null) lower = s.upto;
    }
    return total;
  }

  function bill(tariff, byPeriod, exportKwh, daysBilled, dim, sanctioned, tod) {
    var kwh = (byPeriod.solar || 0) + (byPeriod.normal || 0) + (byPeriod.peak || 0);
    var energy = slab(tariff, kwh);
    var rAvg = kwh > 0 ? energy / kwh : 0;
    var peakF = 1, solarF = 1;
    tariff.tod_periods.forEach(function (p) { if (p.name === "peak") peakF = p.factor; if (p.name === "solar") solarF = p.factor; });
    var peakAdj = tod ? rAvg * (byPeriod.peak || 0) * (peakF - 1) : 0;
    var solarAdj = tod ? rAvg * (byPeriod.solar || 0) * (solarF - 1) : 0;
    var fixed = sanctioned * tariff.fixed_charge_per_kw_month * Math.min(1, daysBilled / dim);
    var base = energy + peakAdj + solarAdj + fixed;
    var duty = base * tariff.electricity_duty_pct / 100;
    var fppas = base * tariff.fppas_pct / 100;
    var credit = exportKwh * tariff.export_credit_per_kwh;
    var total = Math.max(0, base + duty + fppas - credit);
    return { total: Math.round(total * 100) / 100, energy: energy, fixed: fixed, duty: duty, credit: credit };
  }

  function subsidy(kwp, s) {
    var v = s.per_kw_first_2 * Math.min(kwp, 2) + s.per_kw_third * Math.min(Math.max(kwp - 2, 0), 1);
    return Math.min(v, s.cap);
  }

  function compute(b, p) {
    var a = b.assumptions;
    var acF = 1 - a.ac_saving_per_degree * (p.ac_delta || 0);
    var fanF = p.bldc ? a.bldc_ratio : 1;
    var cut = p.standby_cut || 0, shift = p.shift || 0;
    var kwp = p.solar_kwp == null ? b.solar_kwp : p.solar_kwp;
    var kRatio = b.solar_kwp > 0 ? kwp / b.solar_kwp : 0;
    var w0 = a.solar_window[0], w1 = a.solar_window[1];
    var tod = p.tod == null ? b.tariff.tod_enabled : p.tod;
    var groups = b.groups;
    var tot = { bill: 0, import_kwh: 0, export_kwh: 0, load_kwh: 0, solar_kwh: 0 };
    var months = [];
    b.months.forEach(function (m) {
      var load = new Array(24).fill(0), flex = new Array(24).fill(0), h;
      Object.keys(m.apps).forEach(function (id) {
        var f = groups.ac.indexOf(id) >= 0 ? acF : (groups.fans.indexOf(id) >= 0 ? fanF : 1);
        var isFlex = groups.flexible.indexOf(id) >= 0;
        for (h = 0; h < 24; h++) {
          var v = m.apps[id][h] * f;
          if (isFlex) flex[h] += v; else load[h] += v;
        }
      });
      var sb = cut * m.standby_kwh_day / 24;
      for (h = 0; h < 24; h++) load[h] = Math.max(load[h] - sb, 0);
      var inWin = [], nWin = 0, moved = 0;
      for (h = 0; h < 24; h++) { inWin[h] = h >= w0 && h < w1; if (inWin[h]) nWin++; else moved += flex[h]; }
      moved *= shift;
      var imp = [], exp = [], sumImp = 0, sumExp = 0, sumLoad = 0, sumSolar = 0;
      var byPeriod = { solar: 0, normal: 0, peak: 0 };
      for (h = 0; h < 24; h++) {
        var fl = inWin[h] ? flex[h] + moved / nWin : flex[h] * (1 - shift);
        var L = load[h] + fl;
        var S = m.solar[h] * kRatio;
        imp[h] = Math.max(L - S, 0); exp[h] = Math.max(S - L, 0);
        sumImp += imp[h]; sumExp += exp[h]; sumLoad += L; sumSolar += S;
        byPeriod[todPeriod(b.tariff, h, tod).name] += imp[h] * m.days;
      }
      var bl = bill(b.tariff, byPeriod, sumExp * m.days, m.days, m.days, b.sanctioned_kw, tod);
      months.push({ month: m.label, bill: bl.total, import_kwh: Math.round(sumImp * m.days * 10) / 10,
        export_kwh: Math.round(sumExp * m.days * 10) / 10 });
      tot.bill += bl.total; tot.import_kwh += sumImp * m.days; tot.export_kwh += sumExp * m.days;
      tot.load_kwh += sumLoad * m.days; tot.solar_kwh += sumSolar * m.days;
    });
    Object.keys(tot).forEach(function (k) { tot[k] = Math.round(tot[k] * 10) / 10; });
    tot.co2_kg = Math.round(tot.import_kwh * b.emission_factor);
    return { annual: tot, months: months };
  }

  /* Scenario plus the comparisons the page needs (baseline and the no-solar case for payback). */
  function scenario(b, p) {
    var res = compute(b, p);
    var base = compute(b, { solar_kwp: b.solar_kwp, tod: b.tariff.tod_enabled });
    var kwp = p.solar_kwp == null ? b.solar_kwp : p.solar_kwp;
    var payback = null;
    if (kwp > 0) {
      var noSolar = compute(b, Object.assign({}, p, { solar_kwp: 0 }));
      var cost = kwp * b.assumptions.solar_cost_per_kwp;
      var sub = subsidy(kwp, b.assumptions.subsidy);
      var yearly = noSolar.annual.bill - res.annual.bill;
      payback = { cost: cost, subsidy: sub, net: cost - sub, yearly_saving: yearly,
        years: yearly > 0 ? (cost - sub) / yearly : null };
    }
    return { result: res, baseline: base, payback: payback };
  }

  var api = { compute: compute, scenario: scenario, bill: bill, slab: slab, subsidy: subsidy };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (typeof window !== "undefined") window.WhatIf = api;
})();
