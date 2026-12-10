(function () {
  const api = "/api/extents";
  const title = "区段分配";
  async function refresh() {
    const rows = await SM.get(api);
    const items = (rows.items || []).map((row) => ({
      id: row.id,
      ext_code: row.ext_code,
      vol_code: row.vol_code,
      start_lba: row.start_lba,
      length_sec: row.length_sec,
      status: row.status,
      alloc_badge_html: row.allocation_locked ? SM.lockChipHtml(true, row.ext_code) : SM.lockChipHtml(false, row.ext_code),
      note: row.note
    }));
    SM.renderTable(document.getElementById("data-table"), items,
      ["id", "ext_code", "vol_code", "start_lba", "length_sec", "status", "alloc_badge_html", "note"]);
    const sum = await SM.get(api + "/summary");
    const bundle = await SM.get(api + "/bundle");
    const page = await SM.get(api + "/page");
    SM.renderLockBoard(document.getElementById("lock-board"), page.lock_board);
    document.getElementById("summary-box").textContent = JSON.stringify({
      summary: sum,
      page: {
        service: page.service,
        title: page.title,
        lock_board: { locked_count: (page.lock_board || {}).locked_count, total: (page.lock_board || {}).total }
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
        const out = await SM.post("/api/map/probe", { text: document.getElementById("probe-text").value });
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
