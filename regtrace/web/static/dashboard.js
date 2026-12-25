// Dashboard charts. Each <div class="dash-chart"><canvas> carries its numbers in data- attributes
// (written by templates/dashboard.html). If Chart.js is not loaded, the canvases stay hidden and the
// tables on the page show the same numbers, so nothing is lost.
// "hbar" is a horizontal bar chart (used for bug types, easier to read than a ring). The chart itself is
// hidden from screen readers (aria-hidden) and the table next to it stays readable, so nobody loses the numbers.
// The bars grow in over about half a second, unless the person asked for less motion.
(function () {
  if (!window.Chart) {
    return;
  }
  var colours = ["#0f766e", "#e5484d", "#7c4dd6", "#e39b00", "#2f6fdb", "#1fa45a", "#d9730d", "#8b93a1", "#c2410c"];
  var reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  // The colours come from the style sheet, so the charts follow light and dark
  var css = function (name) { return window.getComputedStyle(document.documentElement).getPropertyValue(name).trim(); };
  var bar = css("--rt-accent");
  var charts = [];

  // Same font and grey as the rest of the page
  window.Chart.defaults.font.family = window.getComputedStyle(document.body).fontFamily;
  window.Chart.defaults.font.size = 12;
  window.Chart.defaults.color = css("--rt-fg-muted");

  document.querySelectorAll(".dash-chart canvas").forEach(function (canvas) {
    var labels = JSON.parse(canvas.dataset.labels);
    var values = JSON.parse(canvas.dataset.values);
    if (values.every(function (v) { return v === 0; })) {
      return; // nothing to draw
    }
    var kind = canvas.dataset.kind;
    var horizontal = kind === "hbar";
    var box = canvas.parentElement;
    box.style.display = "block";
    box.style.height = horizontal ? Math.max(96, labels.length * 34 + 40) + "px" : "180px";
    var fallback = box.nextElementSibling;  // the per-week table is not needed on screen once its chart is drawn
    if (fallback && fallback.classList.contains("chart-fallback")) {
      fallback.classList.add("visually-hidden");  // hidden from the eye only, a screen reader still reads it
    }
    var quietGrid = { grid: { display: false }, border: { display: false } };
    var numberAxis = { beginAtZero: true, ticks: { precision: 0 }, grid: { color: css("--rt-border") }, border: { display: false } };
    charts.push(new window.Chart(canvas, {
      type: kind === "doughnut" ? "doughnut" : "bar",
      data: {
        labels: labels,
        datasets: [{
          label: canvas.dataset.label,
          data: values,
          backgroundColor: kind === "doughnut" ? colours : bar,
          borderRadius: kind === "doughnut" ? 0 : 6,
          borderSkipped: false,
          maxBarThickness: 28
        }]
      },
      options: {
        indexAxis: horizontal ? "y" : "x",
        animation: reducedMotion ? false : { duration: 600, easing: "easeOutQuart" },
        maintainAspectRatio: false,
        plugins: { legend: { display: kind === "doughnut", position: "bottom" } },
        scales: kind === "doughnut" ? {} : (horizontal
          ? { x: numberAxis, y: quietGrid }
          : { y: numberAxis, x: quietGrid })
      }
    }));
  });

  // The light / dark button was pressed (static/app.js)
  document.addEventListener("rt-theme", function () {
    charts.forEach(function (chart) {
      var muted = css("--rt-fg-muted");
      Object.keys(chart.options.scales || {}).forEach(function (key) {
        var axis = chart.options.scales[key];
        axis.ticks = Object.assign({}, axis.ticks, { color: muted });
        if (axis.grid && axis.grid.color) {
          axis.grid.color = css("--rt-border");
        }
      });
      if (chart.config.type !== "doughnut") {
        chart.data.datasets[0].backgroundColor = css("--rt-accent");
      }
      chart.update("none");
    });
  });
})();
