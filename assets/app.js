/* ModelLens landing page — small, dependency-free progressive enhancement.
   Everything here degrades gracefully: without JS the page is fully readable
   and the live panel shows the baked-in snapshot. */
(function () {
  "use strict";

  var doc = document;
  var $ = function (id) { return doc.getElementById(id); };

  /* ---------- header state ---------- */
  var header = $("site-header");
  function updateHeader() {
    if (header) header.classList.toggle("scrolled", window.scrollY > 8);
  }
  updateHeader();
  window.addEventListener("scroll", updateHeader, { passive: true });

  /* ---------- mobile navigation ---------- */
  var navToggle = $("nav-toggle");
  var primaryNav = $("primary-nav");
  function setNav(open) {
    if (!header || !navToggle) return;
    header.classList.toggle("nav-open", open);
    navToggle.setAttribute("aria-expanded", String(open));
  }
  if (navToggle && header) {
    navToggle.addEventListener("click", function () {
      setNav(!header.classList.contains("nav-open"));
    });
    if (primaryNav) {
      primaryNav.addEventListener("click", function (event) {
        if (event.target.closest("a")) setNav(false);
      });
    }
    doc.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && header.classList.contains("nav-open")) setNav(false);
    });
    doc.addEventListener("click", function (event) {
      if (header.classList.contains("nav-open") && !header.contains(event.target)) setNav(false);
    });
  }

  /* ---------- scroll reveal ---------- */
  var reveals = doc.querySelectorAll(".reveal");
  var reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if ("IntersectionObserver" in window && !reduceMotion) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) {
          entry.target.classList.add("in");
          io.unobserve(entry.target);
        }
      });
    }, { rootMargin: "0px 0px -8% 0px", threshold: 0.06 });
    reveals.forEach(function (el) {
      el.classList.add("reveal-pending");
      io.observe(el);
    });
  }

  /* ---------- copy buttons ---------- */
  function fallbackCopy(text) {
    var area = doc.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    doc.body.appendChild(area);
    area.focus();
    area.select();
    area.setSelectionRange(0, area.value.length);
    var ok = false;
    try { ok = doc.execCommand("copy"); } catch (err) { ok = false; }
    doc.body.removeChild(area);
    return ok;
  }
  doc.querySelectorAll("[data-copy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var block = btn.closest(".code-block");
      var pre = block && block.querySelector("pre");
      if (!pre) return;
      var text = pre.textContent.replace(/\s+$/, "");
      function done(ok) {
        btn.textContent = ok ? "Copied" : "Copy failed";
        btn.classList.toggle("copied", ok);
        window.clearTimeout(btn._copyTimer);
        btn._copyTimer = window.setTimeout(function () {
          btn.textContent = "Copy";
          btn.classList.remove("copied");
        }, 1800);
      }
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(text).then(function () { done(true); }, function () { done(fallbackCopy(text)); });
      } else {
        done(fallbackCopy(text));
      }
    });
  });

  /* ---------- live audit panel ---------- */
  function fmtInt(value) {
    var n = Number(value);
    return isFinite(n) ? Math.round(n).toLocaleString("en-US") : "—";
  }
  function fmtMs(value) {
    var n = Number(value);
    return isFinite(n) ? Math.round(n).toLocaleString("en-US") : "—";
  }
  function setText(id, value) {
    var el = $(id);
    if (el) el.textContent = value;
  }
  function setMetric(id, value, unit) {
    var el = $(id);
    if (!el) return;
    el.textContent = value;
    if (unit) {
      var em = doc.createElement("em");
      em.textContent = unit;
      el.appendChild(em);
    }
  }
  function shortReason(reason) {
    var text = String(reason || "");
    var match = text.match(/\((\d{3})/);
    return {
      code: match ? match[1] : "—",
      name: text.replace(/\s*\(.*\)\s*$/, "").trim() || text
    };
  }

  function renderAudit(audit) {
    if (!audit || typeof audit !== "object") return;
    var s = audit.summary || {};
    var advertised = Number(s.advertised) || 0;
    var alive = Number(s.alive) || 0;
    var never = Number(s.never);
    if (!isFinite(never)) never = Math.max(0, advertised - alive);

    if (audit.gateway) setText("live-gateway", String(audit.gateway));
    var when = String(audit.generated_at || "").match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/);
    if (when) {
      setText("live-when", when[1] + "-" + when[2] + "-" + when[3] + " · " + when[4] + ":" + when[5] + " UTC");
    }

    setText("live-advertised", fmtInt(advertised));
    setText("live-alive", fmtInt(alive));
    setText("live-never", fmtInt(never));
    setText("live-alive-pct", (Number(s.alive_pct) || (advertised ? alive / advertised * 100 : 0)).toFixed(1) + "% success");
    setText("live-never-pct", (advertised ? never / advertised * 100 : 0).toFixed(1) + "% failed");

    var p50 = s.latency_ms && s.latency_ms.p50;
    var ttft = s.ttft_ms && s.ttft_ms.p50;
    if (p50 === null || p50 === undefined) setMetric("live-latency", "—", "");
    else setMetric("live-latency", fmtMs(p50), "ms");
    if (ttft === null || ttft === undefined) setMetric("live-ttft", "—", "");
    else setMetric("live-ttft", fmtMs(ttft), "ms");

    var reliable = Number(s.reliable) || 0;
    var flaky = Number(s.flaky) || 0;
    function pctOf(n) { return advertised ? Math.max(0, Math.min(100, n / advertised * 100)) : 0; }
    var barReliable = $("live-bar-reliable");
    var barFlaky = $("live-bar-flaky");
    var barNever = $("live-bar-never");
    if (barReliable) barReliable.style.width = pctOf(reliable).toFixed(1) + "%";
    if (barFlaky) barFlaky.style.width = pctOf(flaky).toFixed(1) + "%";
    if (barNever) barNever.style.width = pctOf(never).toFixed(1) + "%";
    setText("live-reliable", fmtInt(reliable));
    setText("live-flaky", fmtInt(flaky));
    setText("live-never-count", fmtInt(never));

    var failures = Array.isArray(audit.failures) ? audit.failures.slice(0, 6) : [];
    var failList = $("live-failures");
    if (failList && failures.length) {
      var max = Math.max.apply(null, failures.map(function (f) { return Number(f.models) || 0; }).concat([1]));
      failList.textContent = "";
      failures.forEach(function (f) {
        var parts = shortReason(f.reason);
        var count = Number(f.models) || 0;
        var li = doc.createElement("li");
        var name = doc.createElement("span");
        name.className = "fail-name";
        name.appendChild(doc.createTextNode(parts.name + " "));
        var code = doc.createElement("code");
        code.textContent = parts.code;
        name.appendChild(code);
        var countEl = doc.createElement("span");
        countEl.className = "fail-count";
        countEl.textContent = fmtInt(count);
        var bar = doc.createElement("span");
        bar.className = "fail-bar";
        var fill = doc.createElement("i");
        fill.style.width = Math.round(count / max * 100) + "%";
        bar.appendChild(fill);
        li.appendChild(name);
        li.appendChild(countEl);
        li.appendChild(bar);
        failList.appendChild(li);
      });
    }

    var models = Array.isArray(audit.models) ? audit.models : [];
    var fastest = models
      .filter(function (m) { return m && m.verdict === "reliable" && typeof m.median_ms === "number" && isFinite(m.median_ms); })
      .sort(function (a, b) { return a.median_ms - b.median_ms; })
      .slice(0, 5);
    var body = $("live-fastest");
    if (body && fastest.length) {
      body.textContent = "";
      fastest.forEach(function (m) {
        var tr = doc.createElement("tr");
        var tdModel = doc.createElement("td");
        var code = doc.createElement("code");
        code.textContent = String(m.id || "");
        tdModel.appendChild(code);
        var tdMs = doc.createElement("td");
        tdMs.textContent = fmtMs(m.median_ms) + " ms";
        var tdN = doc.createElement("td");
        tdN.textContent = fmtInt(m.probes || m.n || 0);
        tr.appendChild(tdModel);
        tr.appendChild(tdMs);
        tr.appendChild(tdN);
        body.appendChild(tr);
      });
    }
    setText("live-source", "live from api/" + String(audit.gateway || "magpie") + ".json");
  }

  function loadLive() {
    if (!window.fetch) return;
    fetch("api/gateways.json", { cache: "no-cache" })
      .then(function (res) { if (!res.ok) throw new Error("HTTP " + res.status); return res.json(); })
      .then(function (index) {
        var gateways = index && Array.isArray(index.gateways) ? index.gateways : [];
        if (!gateways.length) throw new Error("no gateways");
        var gw = gateways[0].gateway;
        if (!gw) throw new Error("no gateway name");
        return fetch("api/" + encodeURIComponent(gw) + ".json", { cache: "no-cache" })
          .then(function (res) { if (!res.ok) throw new Error("HTTP " + res.status); return res.json(); });
      })
      .then(renderAudit)
      .catch(function () { setText("live-source", "static snapshot"); });
  }
  loadLive();

  /* ---------- PyPI downloads ----------
     The number comes from badges/badges.json, which pages.yml rebuilds every
     six hours. It is the same figure the README badge shows, so the two can
     never disagree. Nothing is shown if the fetch fails: a guess would be
     worse than an empty line. */
  function humanCount(n) {
    n = Number(n) || 0;
    if (n >= 1000000) return (n / 1000000).toFixed(1).replace(/\.0$/, "") + "M";
    if (n >= 1000) return (n / 1000).toFixed(1).replace(/\.0$/, "") + "k";
    return String(n);
  }

  function loadDownloads() {
    var el = $("live-downloads");
    if (!el || !window.fetch) return;
    fetch("badges/badges.json", { cache: "no-cache" })
      .then(function (res) { if (!res.ok) throw new Error("HTTP " + res.status); return res.json(); })
      .then(function (meta) {
        var d = meta && meta.downloads;
        if (!d) return;
        el.textContent = humanCount(d.last_month) + " downloads/month on PyPI";
      })
      .catch(function () { /* leave the static label alone */ });
  }
  loadDownloads();

  /* ---------- footer year ---------- */
  var year = $("year");
  if (year) year.textContent = String(new Date().getFullYear());
})();
