// Small helpers for every screen. Plain JavaScript, no library, works offline.
(function () {
  var reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // 1. A form that is being sent cannot be sent twice. Only a button that carries data-busy is changed:
  //    its label becomes the data-busy text and it is disabled. (This is only a guard for the person clicking;
  //    the server still checks for duplicates itself.)
  document.addEventListener("submit", function (event) {
    if (event.defaultPrevented) {
      return;  // for example the person pressed Cancel in a "Remove?" question
    }
    var button = event.submitter && event.submitter.hasAttribute("data-busy")
      ? event.submitter
      : event.target.querySelector("button[data-busy]");
    if (!button) {
      return;
    }
    button.dataset.label = button.textContent;
    button.textContent = button.dataset.busy;
    button.disabled = true;
  });

  // Back button: the browser may bring the page back with the button still disabled.
  window.addEventListener("pageshow", function (event) {
    if (!event.persisted) {
      return;
    }
    document.querySelectorAll("button[data-busy][disabled]").forEach(function (button) {
      button.disabled = false;
      if (button.dataset.label) {
        button.textContent = button.dataset.label;
      }
    });
  });

  // 2. The list of repositories is always open on a wide screen. On a narrow one it folds into a single row
  //    that shows the open repository, so the page content is not pushed down the screen.
  var menu = document.querySelector(".repo-menu");
  if (menu && window.matchMedia) {
    var wide = window.matchMedia("(min-width: 992px)");
    var sync = function () {
      menu.open = wide.matches;
    };
    sync();
    if (wide.addEventListener) {
      wide.addEventListener("change", sync);
    }
  }

  // 3. On a phone the tabs scroll sideways: bring the open tab to the middle so it is never hidden off screen.
  var tabs = document.querySelector(".tabs");
  var openTab = tabs && tabs.querySelector(".nav-link.active");
  if (openTab && tabs.scrollWidth > tabs.clientWidth) {
    tabs.scrollLeft = openTab.offsetLeft - (tabs.clientWidth - openTab.offsetWidth) / 2;
  }

  // 4. Dashboard: the big numbers count up from 0. A screen reader gets the final number straight away
  //    (a hidden copy), and nothing counts when the person asked for less motion.
  if (!reducedMotion) {
    document.querySelectorAll(".display-6").forEach(function (box) {
      var text = box.textContent.trim();
      var end = parseInt(text, 10);
      if (!/^\d+$/.test(text) || end < 2) {
        return;  // not a plain number, or nothing to count (0 and 1)
      }
      var spoken = document.createElement("span");
      spoken.className = "visually-hidden";
      spoken.textContent = text;
      box.parentNode.insertBefore(spoken, box);
      box.setAttribute("aria-hidden", "true");
      var started = null;
      var step = function (now) {
        started = started === null ? now : started;
        var done = Math.min((now - started) / 700, 1);
        box.textContent = String(Math.round(end * (1 - Math.pow(1 - done, 3))));   // starts fast, ends slowly
        if (done < 1) {
          window.requestAnimationFrame(step);
        }
      };
      box.textContent = "0";
      window.requestAnimationFrame(step);
    });
  }

  // 6. the light / dark button. The choice is remembered in this browser.
  var toggle = document.querySelector("[data-theme-toggle]");
  if (toggle) {
    var root = document.documentElement;
    var isDark = function () { return root.getAttribute("data-bs-theme") === "dark"; };
    var apply = function (theme) {
      root.setAttribute("data-bs-theme", theme);
      toggle.setAttribute("aria-pressed", String(theme === "dark"));
      document.dispatchEvent(new CustomEvent("rt-theme"));  // the Dashboard charts redraw in the new colours
    };
    // The wave: the new colours roll in from the right behind a smooth, wavy edge. `edge` is where that edge is
    // (percent from the left) and `shift` moves its ripples along, so it flows like water. Everything to the
    // right of the edge shows the new colours.
    var wave = function (edge, shift) {
      var points = [];
      for (var i = 0; i <= 60; i++) {
        var x = edge + 6 * Math.sin(i / 60 * Math.PI * 4 + shift);
        points.push(x.toFixed(2) + "% " + (i / 60 * 100).toFixed(2) + "%");
      }
      points.push("120% 100%", "120% 0%");
      return "polygon(" + points.join(", ") + ")";
    };
    toggle.setAttribute("aria-pressed", String(isDark()));
    toggle.addEventListener("click", function () {
      var theme = isDark() ? "light" : "dark";
      try { localStorage.setItem("rt-theme", theme); } catch (e) { /* storage blocked: lasts until the next page */ }
      if (!document.startViewTransition || reducedMotion) {
        apply(theme);  // an older browser, or the person asked for less motion: just change
        return;
      }
      root.classList.add("theme-wave");
      var change = document.startViewTransition(function () { apply(theme); });
      change.ready.then(function () {
        // from just off the right side (nothing shows) to just off the left side (everything shows)
        root.animate({ clipPath: [wave(108, 0), wave(70, 1.8), wave(32, 3.6), wave(-8, 5.4)] },
          { duration: 1100, easing: "ease-in-out", pseudoElement: "::view-transition-new(root)" });
      }).catch(function () { /* the browser skipped the animation: the colours have still changed */ });
      change.finished.finally(function () { root.classList.remove("theme-wave"); });
    });
  }

  // 5. Login screen: "Development sign-in" and "Back" slide the left side between the two forms without loading a
  //    new page. The address and the tab title follow, so the browser's Back button works too. Without JavaScript
  //    the same links open /dev/login and /login, which show the same page with the right form.
  var panes = document.querySelector(".auth-panes");
  if (panes && panes.querySelector(".auth-pane--dev")) {
    var views = {
      github: { path: "/login", title: "Sign in" },
      dev: { path: "/dev/login", title: "Development sign-in" }
    };
    var show = function (view, remember) {
      if (panes.getAttribute("data-view") === view) {
        return;
      }
      panes.setAttribute("data-view", view);
      document.title = views[view].title;
      if (remember) {
        history.pushState({ view: view }, "", views[view].path);
      }
      // Move the keyboard to the form that is now showing.
      var target = view === "dev" ? document.getElementById("login") : panes.querySelector('[data-auth-switch="dev"]');
      if (target) {
        target.focus({ preventScroll: true });
      }
    };
    document.addEventListener("click", function (event) {
      var link = event.target.closest && event.target.closest("[data-auth-switch]");
      if (!link || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
        return;  // not ours, or the person wants the link in a new tab
      }
      event.preventDefault();
      show(link.getAttribute("data-auth-switch"), true);
    });
    window.addEventListener("popstate", function () {
      show(location.pathname === views.dev.path ? "dev" : "github", false);
    });
  }
})();
