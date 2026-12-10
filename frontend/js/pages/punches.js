(function () {
  const api = "/api/punches";
  const title = "打洞回收";
  async function refresh() {
    const rows = await SM.get(api);
    const items = (rows.items || []).map((row) => ({
      id: row.id,
      punch_code: row.punch_code,
      ext_code: row.ext_code,
      hole_lba: row.hole_lba,
      hole_len: row.hole_len,
      status: row.status,
      alloc_badge_html: row.allocation_locked
        ? SM.lockChipHtml(true, row.ext_code)
        : SM.lockChipHtml(false, row.ext_code),
      reclaim_html: row.reclaimable
        ? "<span class='chip ok'>可回收</span>"
        : "<span class='chip warn lock-chip'>拒：" + SM._esc(row.lock_reason || "未划拨") + "</span>",
      note: row.note
    }));
    SM.renderTable(document.getElementById("data-table"), items,
      ["id", "punch_code", "ext_code", "hole_lba", "hole_len", "status", "alloc_badge_html", "reclaim_html", "note"]);
    const sum = await SM.get(api + "/summary");
    const bundle = await SM.get(api + "/bundle");
    const page = await SM.get(api + "/page");
    SM.renderLockBoard(document.getElementById("lock-board"), page.lock_board);
    SM.renderReclaimQueue(document.getElementById("reclaim-queue"), page.reclaim_queue);
    document.getElementById("summary-box").textContent = JSON.stringify({
      summary: sum,
      page: {
        service: page.service,
        title: page.title,
        allocation_locked_count: (page.summary || {}).allocation_locked_count,
        reclaimable: ((page.reclaim_queue || {}).reclaimable || []).length,
        blocked: ((page.reclaim_queue || {}).blocked || []).length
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
        const out = await SM.post("/api/map/punch", {
          ext_start: document.getElementById("ext-start").value,
          ext_len: document.getElementById("ext-len").value,
          hole_start: document.getElementById("hole-start").value,
          hole_len: document.getElementById("hole-len").value
        });
        document.getElementById("probe-out").textContent = JSON.stringify(out, null, 2);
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
