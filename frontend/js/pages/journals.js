(function () {
  const api = "/api/journals";
  const title = "区段日志提交";
  async function refresh() {
    const rows = await SM.get(api);
    SM.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "jrn_code"]);
    const sum = await SM.get(api + "/summary");
    const bundle = await SM.get(api + "/bundle");
    const page = await SM.get(api + "/page");
    SM.renderLockBoard(document.getElementById("lock-board"), page.lock_board);
    SM.renderJournalProgress(document.getElementById("journal-progress"), page.journal_progress);
    document.getElementById("summary-box").textContent = JSON.stringify({
      summary: sum,
      page: {
        service: page.service,
        title: page.title,
        locked_journal_cards: (page.journal_progress || []).filter((c) => c.allocation_locked).length
      },
      bundle_head: (bundle.lines || []).slice(0, 2)
    }, null, 2);
  }
  function bind() {
    SM.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => SM.flash(e, true));
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await SM.post(api, body);
        SM.flash(title + "已写入", false);
        e.target.reset();
        await refresh();
      } catch (ex) { SM.flash(ex, true); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await SM.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        SM.renderReadiness(document.getElementById("readiness-box"), out.readiness);
      } catch (ex) { SM.flash(ex, true); }
    };

    const bp = document.getElementById("btn-probe");
    if (bp) bp.onclick = async () => {
      try {
        const out = await SM.post("/api/map/apply", {
          capacity: document.getElementById("apply-cap").value,
          ops: document.getElementById("apply-ops").value
        });
        document.getElementById("probe-out").textContent = JSON.stringify(out, null, 2);
      } catch (ex) { SM.flash(ex, true); }
    };

    const br = document.getElementById("btn-reconcile");
    if (br) br.onclick = async () => {
      try {
        const opsText = document.getElementById("rec-ops").value.trim()
          || document.getElementById("apply-ops").value;
        const out = await SM.post("/api/map/reconcile", {
          capacity: document.getElementById("rec-cap").value,
          ops: opsText
        });
        const redline = document.getElementById("redline-bytes");
        if (redline && out.mem_red_line_bytes) {
          redline.textContent = (out.mem_red_line_bytes / 1048576) + " MiB";
        }
        const shown = Object.assign({}, out);
        // 占用段可能很长，页面只截前 50 段，避免前端渲染膨胀
        if (Array.isArray(shown.used) && shown.used.length > 50) {
          shown.used_tail_hidden = shown.used.length - 50;
          shown.used = shown.used.slice(0, 50);
        }
        document.getElementById("rec-out").textContent = JSON.stringify(shown, null, 2);
      } catch (ex) { SM.flash(ex, true); }
    };
  }
  function start() {
    bind();
    setTimeout(async () => {
      try { await SM.boot(title); await refresh(); }
      catch (e) { SM.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
