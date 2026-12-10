window.SM = {
  tokenKey: "sparsemap_token",
  sectorKeys: { capacity_lba: 1, start_lba: 1, length_sec: 1, hole_lba: 1, hole_len: 1, pin_lba: 1 },
  getToken() { try { return sessionStorage.getItem(this.tokenKey) || ""; } catch (e) { return ""; } },
  setToken(token) {
    try {
      if (token) sessionStorage.setItem(this.tokenKey, token);
      else sessionStorage.removeItem(this.tokenKey);
    } catch (e) {}
  },
  headers(extra) {
    const h = Object.assign({}, extra || {});
    const token = this.getToken();
    if (token) h["X-Sparsemap-Token"] = token;
    return h;
  },
  wireChrome() {
    const btn = document.getElementById("btn-logout");
    if (btn && !btn.dataset.bound) {
      btn.dataset.bound = "1";
      btn.onclick = async () => {
        try { await this.post("/api/logout", {}); } catch (e) {}
        this.setToken("");
        location.href = "/login";
      };
    }
    document.querySelectorAll("nav.sm-rail a").forEach((a) => {
      const href = a.getAttribute("href") || "";
      if (location.pathname.endsWith(href)) a.classList.add("active");
    });
  },
  chipForStatus(st) {
    const s = String(st || "");
    const bad = ["未对齐", "越界", "重叠", "校验不符", "阻断", "失败"];
    const good = ["已登记", "已分配", "已打洞", "已提交", "校验通过", "已钉住", "已升正"];
    if (bad.some((x) => s.indexOf(x) >= 0)) return "<span class='chip warn'>" + s + "</span>";
    if (good.some((x) => s.indexOf(x) >= 0)) return "<span class='chip ok'>" + s + "</span>";
    return "<span class='chip'>" + s + "</span>";
  },
  cell(key, value) {
    if (key === "status") return this.chipForStatus(value);
    if (/_html$/.test(key)) return value == null ? "" : String(value);
    if (this.sectorKeys[key] && value !== "" && value !== null && value !== undefined && !isNaN(Number(value))) {
      const n = Number(value);
      return n + " 扇区（" + (n * 512) + " 字节）";
    }
    if (value === null || value === undefined) return "";
    return String(value);
  },
  lockChipHtml(locked, label) {
    if (locked) return "<span class='chip warn lock-chip'>未划拨锁" + (label ? " · " + label : "") + "</span>";
    return "<span class='chip ok lock-chip'>已划拨" + (label ? " · " + label : "") + "</span>";
  },
  renderLockBoard(el, board) {
    if (!el || !board) return;
    const head = "<p class='muted'>未划拨 " + (board.locked_count || 0) + " / 共 " + (board.total || 0)
      + " 条；已划拨 " + (board.allocated_count || 0) + " 条。未划拨键在打洞回收与日志提交两面同时上锁。</p>";
    const items = (board.items || []).map((it) =>
      "<tr><td>" + this._esc(it.ext_code) + "</td><td>" + this.chipForStatus(it.status)
      + "</td><td>" + (it.locked ? this.lockChipHtml(true, it.ext_code) : this.lockChipHtml(false, it.ext_code))
      + "</td><td class='muted'>" + this._esc(it.reason || "") + "</td></tr>").join("");
    el.innerHTML = head + "<table><thead><tr><th>区段编号</th><th>段态徽标</th><th>划拨锁</th><th>拒因</th></tr></thead><tbody>"
      + (items || "<tr><td colspan='4' class='muted'>暂无区段</td></tr>") + "</tbody></table>";
  },
  renderReclaimQueue(el, queue) {
    if (!el || !queue) return;
    const can = (queue.reclaimable || []).map((it) =>
      "<span class='chip ok'>" + this._esc(it.ext_code) + " / " + this._esc(it.punch_code) + "</span>").join(" ");
    const blocked = (queue.blocked || []).map((it) =>
      "<tr><td>" + this._esc(it.ext_code) + "</td><td>" + this._esc(it.punch_code) + "</td><td>"
      + this.lockChipHtml(true, it.ext_code) + "</td><td class='muted'>" + this._esc(it.reason || "") + "</td></tr>").join("");
    const guides = (queue.punchable_extents || []).map((it) =>
      "<span class='chip ok'>" + this._esc(it.ext_code) + "</span>").join(" ");
    el.innerHTML =
      "<p><b>可回收向导（只含已划拨键）：</b> " + (guides || "<span class='muted'>没有已划拨区段，读不到可洞键</span>") + "</p>"
      + "<p class='muted'>待回收打洞：" + (can || "无") + "</p>"
      + "<p><b>未划拨拒因队列：</b></p>"
      + "<table><thead><tr><th>区段编号</th><th>打洞编号</th><th>锁</th><th>拒因</th></tr></thead><tbody>"
      + (blocked || "<tr><td colspan='4' class='muted'>没有被锁的打洞</td></tr>") + "</tbody></table>";
  },
  renderJournalProgress(el, cards) {
    if (!el) return;
    if (!cards || !cards.length) { el.innerHTML = "<p class='muted'>暂无日志</p>"; return; }
    el.innerHTML = "<table><thead><tr><th>日志编号</th><th>操作</th><th>宿主区段</th><th>进度灯</th><th>拒因</th></tr></thead><tbody>"
      + cards.map((c) => {
        let light;
        if (c.false_green) light = "<span class='chip warn lock-chip'>假绿拦截 · 已提交但宿主未划拨</span>";
        else if (c.ready) light = "<span class='chip ok'>已提交</span>";
        else if (c.allocation_locked) light = "<span class='chip warn lock-chip'>未划拨锁 · 不可推进</span>";
        else if (c.submittable) light = "<span class='chip ok'>可推进</span>";
        else light = "<span class='chip warn'>不可提交</span>";
        return "<tr><td>" + this._esc(c.jrn_code) + "</td><td>" + this._esc(c.op_kind) + "</td><td>"
          + this._esc(c.host_ext || "—") + "</td><td>" + light + "</td><td class='muted'>" + this._esc(c.reason || "") + "</td></tr>";
      }).join("") + "</tbody></table>";
  },
  _esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (ch) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  },
  async boot(title) {
    this.wireChrome();
    let me = null;
    try { me = await this.get("/api/me"); } catch (e) { me = null; }
    if (!me || !me.user) { location.href = "/login"; return; }
    const banner = document.getElementById("session-banner");
    if (banner) banner.textContent = me.user.username + " · " + me.user.role + (title ? " · " + title : "");
    if (me.user.role !== "mapper") {
      document.querySelectorAll("[data-write-only]").forEach((el) => {
        el.style.opacity = "0.55";
        el.querySelectorAll("input,button,select,textarea").forEach((node) => { node.disabled = true; });
      });
    }
    this.renderChainHint();
  },
  renderChainHint() {
    const box = document.getElementById("triage-hint");
    if (!box) return;
    this.get("/api/gate/triage").then((data) => {
      if (!data.items || !data.items.length) {
        box.innerHTML = "<span class='chip ok'>当前没有阻断</span>";
        return;
      }
      box.innerHTML = "<p class='muted'>共 " + data.count + " 条</p><ul>" +
        data.items.slice(0, 12).map((item) => "<li>" + this.chipForStatus(item.kind) + " " + item.ref + " · " + item.text + "</li>").join("") +
        "</ul>";
    }).catch((e) => { box.textContent = e.message || String(e); });
  },
  renderReadiness(el, readiness) {
    if (!el || !readiness) return;
    const checks = readiness.checks || [];
    el.innerHTML = "<p>" + (readiness.summary_zh || "") + "</p>" + checks.map((c) =>
      "<div class='chip " + (c.ok ? "ok" : "warn") + "'>" + c.title + "：" + (c.ok ? "可继续" : "挡住") + "</div> <span class='muted'>" + c.detail + "</span><br/>"
    ).join("");
  },
  async get(url) {
    const r = await fetch(url, { credentials: "same-origin", headers: this.headers() });
    if (r.status === 401) { this.setToken(""); location.href = "/login"; throw new Error("未登录"); }
    return r.json();
  },
  async post(url, body) {
    const r = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: this.headers({ "Content-Type": "application/json" }),
      body: JSON.stringify(body || {})
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || data.reason || ("HTTP " + r.status));
    return data;
  },
  async api(method, url, body) {
    const data = await this.post(url, body);
    if (data.token) this.setToken(data.token);
    return data;
  },
  renderTable(el, rows, prefer) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = "<p class='muted'>暂无数据</p>"; return; }
    const keys = prefer && prefer.length ? Array.from(new Set(prefer.concat(Object.keys(rows[0])))) : Object.keys(rows[0]);
    el.innerHTML = "<table><thead><tr>" + keys.map((k) => "<th>" + k + "</th>").join("") + "</tr></thead><tbody>" +
      rows.map((row) => "<tr>" + keys.map((k) => "<td>" + SM.cell(k, row[k]) + "</td>").join("") + "</tr>").join("") +
      "</tbody></table>";
  },
  flash(msg, isErr) {
    const bar = document.getElementById("flash-bar");
    const text = String(msg && msg.message ? msg.message : msg);
    if (!bar) { alert(text); return; }
    bar.classList.remove("hidden");
    bar.classList.toggle("err", !!isErr);
    bar.textContent = text;
  }
};
SM.wireChrome();
