(function () {
  function qs(sel) {
    return document.querySelector(sel);
  }

  async function completeShift() {
    const btn = qs("#btn-complete");
    if (!btn || btn.disabled) return;

    const dialog = qs("#confirm-dialog");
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

    if (!window.confirm("确认完成本次？")) return;
    await doComplete(btn);
  }

  async function doComplete(btn) {
    btn.disabled = true;
    btn.textContent = "提交中…";
    try {
      const shiftId = btn.dataset.shiftId;
      const res = await fetch("/api/complete", {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
        },
        credentials: "same-origin",
        body: JSON.stringify({ shift_id: shiftId ? Number(shiftId) : null }),
      });
      const data = await res.json();
      if (!data.ok) {
        alert(data.error || "操作失败");
        btn.disabled = false;
        btn.textContent = "完成本次";
        return;
      }
      if (data.already_done) {
        alert(data.message || "该班已完成，未重复记账");
      }
      window.location.reload();
    } catch (err) {
      alert("网络错误，请稍后重试");
      btn.disabled = false;
      btn.textContent = "完成本次";
    }
  }

  async function undoLast() {
    const btn = qs("#btn-undo");
    if (!btn || btn.disabled) return;
    const password = window.prompt("请输入管理员密码以撤销：");
    if (password === null) return;
    if (!window.confirm("确认撤销上一步操作？")) return;
    btn.disabled = true;
    try {
      const res = await fetch("/api/undo", {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
        },
        credentials: "same-origin",
        body: JSON.stringify({ admin_password: password }),
      });
      const data = await res.json();
      if (!data.ok) {
        alert(data.error || "撤销失败");
        btn.disabled = false;
        return;
      }
      window.location.reload();
    } catch (err) {
      alert("网络错误，请稍后重试");
      btn.disabled = false;
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    if (!window.LabGlassHome) return;
    const completeBtn = qs("#btn-complete");
    if (completeBtn) completeBtn.addEventListener("click", completeShift);
    const undoBtn = qs("#btn-undo");
    if (undoBtn) undoBtn.addEventListener("click", undoLast);
  });
})();
