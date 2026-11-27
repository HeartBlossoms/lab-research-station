(function () {
  var DUTY_KEY = "labDutyMode";

  function qs(sel) {
    return document.querySelector(sel);
  }

  function qsa(sel) {
    return Array.prototype.slice.call(document.querySelectorAll(sel));
  }

  function normalizeDuty(value) {
    return value === "magnet" ? "magnet" : "glass";
  }

  function readDutyFromUrl() {
    try {
      var params = new URLSearchParams(window.location.search);
      var raw = (params.get("duty") || "").toLowerCase();
      if (raw === "glass" || raw === "magnet") return raw;
    } catch (err) {}
    return null;
  }

  function serverDuty() {
    return normalizeDuty(document.body.getAttribute("data-duty") || "glass");
  }

  function currentDuty() {
    return normalizeDuty(
      readDutyFromUrl() ||
        document.body.getAttribute("data-duty") ||
        localStorage.getItem(DUTY_KEY) ||
        "glass"
    );
  }

  function withDuty(url, duty) {
    try {
      var u = new URL(url, window.location.origin);
      u.searchParams.set("duty", duty);
      return u.pathname + u.search + u.hash;
    } catch (err) {
      return url;
    }
  }

  function hasDualDutyPanels() {
    var switcher = qs(".duty-switch");
    if (switcher) {
      var mode = switcher.getAttribute("data-page-mode");
      if (mode === "server") return false;
      if (mode === "panels") return true;
    }
    var glass = false;
    var magnet = false;
    qsa("[data-duty-panel]").forEach(function (panel) {
      var kind = panel.getAttribute("data-duty-panel");
      if (kind === "glass") glass = true;
      if (kind === "magnet") magnet = true;
    });
    return glass && magnet;
  }

  function persistDuty(duty) {
    try {
      localStorage.setItem(DUTY_KEY, duty);
    } catch (err) {}
  }

  function syncChrome(duty) {
    document.body.setAttribute("data-duty", duty);
    document.documentElement.setAttribute("data-duty", duty);

    qsa(".duty-switch-btn").forEach(function (btn) {
      var active = btn.getAttribute("data-duty") === duty;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });

    qsa("a[data-duty-link]").forEach(function (a) {
      var href = a.getAttribute("href");
      a.setAttribute("href", withDuty(href, duty));
    });
  }

  function showDutyPanels(duty) {
    qsa("[data-duty-panel]").forEach(function (panel) {
      var match = panel.getAttribute("data-duty-panel") === duty;
      if (match) panel.removeAttribute("hidden");
      else panel.setAttribute("hidden", "");
    });
  }

  function navigateToDuty(duty) {
    persistDuty(duty);
    // 保留 member_id 等现有查询参数，只改 duty，避免搭档偏好页选人后闪退清空
    try {
      var next = new URL(window.location.href);
      next.searchParams.set("duty", duty);
      window.location.assign(next.pathname + next.search + next.hash);
    } catch (err) {
      window.location.assign(withDuty(window.location.pathname + window.location.hash, duty));
    }
  }

  function applyDuty(duty, options) {
    duty = normalizeDuty(duty);
    options = options || {};

    // 调班/历史/设置等页没有双面板：必须整页跳转，避免只改 Tab、内容还是另一套
    if (!hasDualDutyPanels()) {
      if (duty !== serverDuty() || options.forceNavigate) {
        navigateToDuty(duty);
        return;
      }
      persistDuty(duty);
      syncChrome(duty);
      return;
    }

    persistDuty(duty);
    syncChrome(duty);
    showDutyPanels(duty);

    if (options.updateUrl !== false) {
      try {
        var next = new URL(window.location.href);
        next.searchParams.set("duty", duty);
        window.history.replaceState({}, "", next.pathname + next.search + next.hash);
      } catch (err) {}
    }
  }

  function initDutySwitch() {
    var fromUrl = readDutyFromUrl();
    var stored = null;
    try {
      stored = localStorage.getItem(DUTY_KEY);
    } catch (err) {}
    stored = stored ? normalizeDuty(stored) : null;

    if (!hasDualDutyPanels()) {
      // 服务端已按 ?duty= 渲染内容。若本地记忆与服务器不一致且 URL 未声明，跳到记忆模式。
      if (!fromUrl && stored && stored !== serverDuty()) {
        navigateToDuty(stored);
        return;
      }
      var locked = fromUrl || serverDuty();
      persistDuty(locked);
      syncChrome(locked);
    } else {
      var duty = normalizeDuty(fromUrl || stored || serverDuty());
      applyDuty(duty, { updateUrl: !fromUrl });
    }

    qsa(".duty-switch-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var nextDuty = normalizeDuty(btn.getAttribute("data-duty"));
        if (!hasDualDutyPanels()) {
          if (nextDuty === serverDuty()) return;
          navigateToDuty(nextDuty);
          return;
        }
        applyDuty(nextDuty);
      });
    });
  }

  async function completeShift() {
    var btn = qs("#btn-complete");
    if (!btn || btn.disabled) return;

    var dialog = qs("#confirm-dialog");
    if (dialog && typeof dialog.showModal === "function") {
      dialog.showModal();
      dialog.addEventListener(
        "close",
        async function onClose() {
          dialog.removeEventListener("close", onClose);
          if (dialog.returnValue !== "confirm") return;
          await doComplete(btn);
        },
        { once: true }
      );
      return;
    }

    if (!window.confirm("确认完成本次洗玻璃？")) return;
    await doComplete(btn);
  }

  async function doComplete(btn) {
    btn.disabled = true;
    btn.textContent = "提交中…";
    try {
      var shiftId = btn.dataset.shiftId;
      var res = await fetch("/api/complete", {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
        },
        credentials: "same-origin",
        body: JSON.stringify({ shift_id: shiftId ? Number(shiftId) : null }),
      });
      var data = await res.json();
      if (!data.ok) {
        alert(data.error || "操作失败");
        btn.disabled = false;
        btn.textContent = "完成本次";
        return;
      }
      if (data.already_done) {
        alert(data.message || "该班已完成，未重复记账");
      }
      window.location.href = withDuty(window.location.pathname, "glass");
    } catch (err) {
      alert("网络错误，请稍后重试");
      btn.disabled = false;
      btn.textContent = "完成本次";
    }
  }

  async function undoLast() {
    var btn = qs("#btn-undo");
    if (!btn || btn.disabled) return;
    var password = window.prompt("请输入管理员密码以撤销：");
    if (password === null) return;
    if (!window.confirm("确认撤销上一步操作？")) return;
    btn.disabled = true;
    try {
      var res = await fetch("/api/undo", {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
        },
        credentials: "same-origin",
        body: JSON.stringify({ admin_password: password }),
      });
      var data = await res.json();
      if (!data.ok) {
        alert(data.error || "撤销失败");
        btn.disabled = false;
        return;
      }
      window.location.href = withDuty(window.location.pathname, "glass");
    } catch (err) {
      alert("网络错误，请稍后重试");
      btn.disabled = false;
    }
  }

  async function completeMagnetShift() {
    var btn = qs("#btn-magnet-complete");
    if (!btn || btn.disabled) return;

    var dialog = qs("#magnet-confirm-dialog");
    if (dialog && typeof dialog.showModal === "function") {
      dialog.returnValue = "";
      dialog.showModal();
      dialog.addEventListener(
        "close",
        async function onClose() {
          dialog.removeEventListener("close", onClose);
          if (dialog.returnValue !== "confirm") return;
          var actual = [
            Number(dialog.querySelector("[name=magnet-member1]").value),
            Number(dialog.querySelector("[name=magnet-member2]").value),
          ];
          if (actual[0] === actual[1]) {
            alert("请选择两位不同的实际完成人员");
            return;
          }
          await doMagnetComplete(btn, actual);
        },
        { once: true }
      );
      return;
    }

    if (!window.confirm("确认完成本次洗磁子？")) return;
    await doMagnetComplete(btn);
  }

  async function doMagnetComplete(btn, actualMembers) {
    btn.disabled = true;
    btn.textContent = "提交中…";
    try {
      var shiftId = btn.dataset.shiftId;
      var res = await fetch("/api/magnet/complete", {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
        },
        credentials: "same-origin",
        body: JSON.stringify({
          shift_id: shiftId ? Number(shiftId) : null,
          actual_member_ids: actualMembers,
        }),
      });
      var data = await res.json();
      if (!data.ok) {
        alert(data.error || "操作失败");
        btn.disabled = false;
        btn.textContent = "完成本次";
        return;
      }
      if (data.already_done) {
        alert(data.message || "该班已完成，未重复记账");
      }
      window.location.href = withDuty(window.location.pathname, "magnet");
    } catch (err) {
      alert("网络错误，请稍后重试");
      btn.disabled = false;
      btn.textContent = "完成本次";
    }
  }

  async function undoMagnetLast() {
    var btn = qs("#btn-magnet-undo") || qs("#btn-magnet-undo-history");
    if (!btn || btn.disabled) return;
    var password = window.prompt("请输入管理员密码以撤销洗磁子操作：");
    if (password === null) return;
    if (!window.confirm("确认撤销上一步洗磁子操作？")) return;
    btn.disabled = true;
    try {
      var res = await fetch("/api/magnet/undo", {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
        },
        credentials: "same-origin",
        body: JSON.stringify({ admin_password: password }),
      });
      var data = await res.json();
      if (!data.ok) {
        alert(data.error || "撤销失败");
        btn.disabled = false;
        return;
      }
      window.location.href = withDuty(window.location.pathname, "magnet");
    } catch (err) {
      alert("网络错误，请稍后重试");
      btn.disabled = false;
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    initDutySwitch();

    if (window.LabHistoryPage) {
      var histUndo = qs("#btn-undo-history");
      if (histUndo) histUndo.addEventListener("click", undoLast);
      var histMagnetUndo = qs("#btn-magnet-undo-history");
      if (histMagnetUndo) histMagnetUndo.addEventListener("click", undoMagnetLast);
    }

    if (!window.LabGlassHome) return;
    var completeBtn = qs("#btn-complete");
    if (completeBtn) completeBtn.addEventListener("click", completeShift);
    var undoBtn = qs("#btn-undo");
    if (undoBtn) undoBtn.addEventListener("click", undoLast);
    var magnetBtn = qs("#btn-magnet-complete");
    if (magnetBtn) magnetBtn.addEventListener("click", completeMagnetShift);
    var magnetUndoBtn = qs("#btn-magnet-undo");
    if (magnetUndoBtn) magnetUndoBtn.addEventListener("click", undoMagnetLast);
  });
})();
