(() => {
  "use strict";

  // ==================== 全局状态 ====================
  const state = {
    loaded: false,
    desktop: false,
    activeTab: "audit",
    app: {},
    fileName: "",
    basic: null,
    style: null,
    ruler: null,
    recipe: null,
    conflicts: [],
    vertOriginY: 880,

    // 各页面视图状态
    previewDir: "ttb",
    previewZoom: 100,
    showBoxes: true,
    showGuides: true,
    previewFeatures: { vert: true, dlig: true, ss01: false, vpal: true, vkrn: true },

    punctMode: "v",
    punctFilter: "all",
    punctData: null,

    auditData: null,
    ligData: null,

    // 拼字工作台状态
    stitchQueue: [],       // [{ char, ids, can_stitch, stitched }]
    stitchChar: "",
    stitchCandsData: null,
    stitchSpec: null,      // 当前正在编辑的 spec
    stitchInspectSide: null, // 'a' | 'b' | null
    stitchContoursData: null,

    sheetDir: "ttb",
    dirtyTabs: new Set(["audit", "preview", "punctuation", "ligatures", "export"]),
  };

  // ==================== 工具函数 ====================
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function escHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toast(msg, kind = "info", duration = 2800) {
    const stack = $("#toast-stack");
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    stack.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, duration);
  }

  let busyCount = 0;
  function setBusy(on) {
    busyCount = Math.max(0, busyCount + (on ? 1 : -1));
    const ind = $("#busy-indicator");
    if (ind) ind.hidden = busyCount === 0;
  }

  function debounce(fn, wait = 240) {
    let timer = null;
    return (...args) => {
      clearTimeout(timer);
      timer = setTimeout(() => fn(...args), wait);
    };
  }

  async function apiGet(url) {
    const res = await fetch(url, { cache: "no-store" });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      throw new Error(data.error || `请求失败 (${res.status})`);
    }
    return data;
  }

  async function apiPost(url, body = {}) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      throw new Error(data.error || `请求失败 (${res.status})`);
    }
    return data;
  }

  function hasDesktopBridge() {
    return Boolean(window.pywebview && window.pywebview.api);
  }

  function markAllTabsDirty(except = null) {
    ["audit", "preview", "punctuation", "ligatures", "export"].forEach((t) => {
      if (t !== except) state.dirtyTabs.add(t);
    });
  }

  // ==================== 初始化与状态同步 ====================
  function applyServerState(payload) {
    state.loaded = Boolean(payload.loaded);
    state.app = payload.app || state.app;
    state.fileName = payload.file_name || "";
    state.basic = payload.basic || null;
    state.style = payload.style || null;
    state.ruler = payload.ruler || null;
    state.recipe = payload.recipe || null;
    if (Array.isArray(payload.conflicts)) {
      state.conflicts = payload.conflicts;
    }

    const upem = (state.basic && state.basic.upem) || 1000;
    state.vertOriginY = 0.88 * upem;

    renderTopbar();
    renderConflicts();

    $("#welcome-view").hidden = state.loaded;
    $("#workspace-view").hidden = !state.loaded;
    $("#tabbar").hidden = !state.loaded;
    $("#rule-switch").hidden = !state.loaded;
    $("#ruler-pill").hidden = !state.loaded;
    $("#btn-import-recipe").disabled = !state.loaded;

    if (state.loaded && state.recipe) {
      syncControlsFromRecipe();
      markAllTabsDirty();
      refreshActiveTab();
    }
  }

  function renderTopbar() {
    const box = $("#topbar-font-info");
    if (!state.loaded || !state.basic) {
      box.innerHTML = `<span class="pill pill-muted">未载入字体</span>`;
      return;
    }
    const b = state.basic;
    const prof = state.recipe?.profile === "handwriting" ? "手写(宽松)" : "标准";
    const profCls = state.recipe?.profile === "handwriting" ? "pill-warn" : "pill-blue";
    box.innerHTML = `
      <span class="pill"><strong>${escHtml(b.family)}</strong></span>
      <span class="pill ${profCls}">${prof}</span>
      <span class="pill pill-muted">汉字 ${b.cjk_basic_count} · 字形 ${b.num_glyphs} · UPEM ${b.upem}</span>
    `;
    if (state.ruler?.name) {
      const shortName = state.ruler.name.replace(/（.*?）/g, "").slice(0, 14);
      $("#ruler-name").textContent = `标尺：${shortName}`;
      $("#ruler-name").title = state.ruler.name;
    }
  }

  function renderConflicts() {
    const banner = $("#conflict-banner");
    const list = $("#conflict-list");
    if (!state.conflicts || state.conflicts.length === 0) {
      banner.hidden = true;
      list.innerHTML = "";
      return;
    }
    banner.hidden = false;
    list.innerHTML = state.conflicts
      .map((c) => `<li><strong>[${escHtml(c.target)}]</strong> ${escHtml(c.reason)}</li>`)
      .join("");
  }

  function syncControlsFromRecipe() {
    const r = state.recipe;
    if (!r) return;

    // 规则与容差
    $$("#rule-switch .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.profile === r.profile);
    });
    $("#input-tolerance").value = r.tolerance ?? 20;

    // 预览特性默认与配方对齐
    state.previewFeatures.ss01 = Boolean(r.ligatures?.ss01_slanted_exclaim);
    state.previewFeatures.vpal = Boolean(r.vmetrics?.vpal_enabled);
    state.previewFeatures.vkrn = Boolean(r.vmetrics?.punct_squeeze_enabled);
    $("#feat-ss01").checked = state.previewFeatures.ss01;
    $("#feat-vpal").checked = state.previewFeatures.vpal;
    $("#feat-vkrn").checked = state.previewFeatures.vkrn;

    // 竖排度量
    const vm = r.vmetrics || {};
    $("#vm-enabled").checked = Boolean(vm.enabled);
    $("#vm-fix-tsb").checked = Boolean(vm.fix_tsb);
    $("#vm-baseline-mode").value = vm.baseline_mode || "standard_em";
    $("#vm-fix-vhea").checked = Boolean(vm.fix_vhea_sign);
    $("#vm-fix-blank").checked = Boolean(vm.fix_blank_advance);
    $("#vm-fix-linegap").checked = Boolean(vm.fix_h_linegap);
    $("#vm-vpal-enabled").checked = Boolean(vm.vpal_enabled);
    const vpalPct = Math.round((vm.vpal_strength || 0) * 100);
    $("#vm-vpal-strength").value = vpalPct;
    $("#lbl-vpal-strength").textContent = `${vpalPct}%`;
    $("#vm-squeeze-enabled").checked = Boolean(vm.punct_squeeze_enabled);
    const sqPct = Math.round((vm.punct_squeeze_strength || 0) * 100);
    $("#vm-squeeze-strength").value = sqPct;
    $("#lbl-squeeze-strength").textContent = `${sqPct}%`;

    // 标点开关
    const p = r.punctuation || {};
    $("#p-enabled").checked = Boolean(p.enabled);
    $("#p-fix-h").checked = Boolean(p.fix_horizontal);
    $("#p-fix-v").checked = Boolean(p.fix_vertical);
    $("#p-wire-vert").checked = Boolean(p.wire_existing_vert);
    $("#p-gen-vert").checked = Boolean(p.generate_missing_vert);
    $("#p-quotes").checked = Boolean(p.quotes_to_double_prime);
    $("#p-small-kana").checked = Boolean(p.small_kana_vert);
    $("#p-rotate-colon").checked = Boolean(p.rotate_colon_vert);

    // 连字开关
    const l = r.ligatures || {};
    $("#l-enabled").checked = Boolean(l.enabled);
    $("#l-exclaim-enabled").checked = Boolean(l.exclaim_enabled);
    $("#l-comp-stroke").checked = Boolean(l.compensate_stroke);
    const compPct = Math.round((l.stroke_comp_factor || 0) * 100);
    $("#l-comp-factor").value = compPct;
    $("#lbl-comp-factor").textContent = `${compPct}%`;
    const jitPct = Math.round((l.handwriting_jitter || 0) * 100);
    $("#l-jitter").value = jitPct;
    $("#lbl-jitter").textContent = `${jitPct}%`;
    $("#l-ss01").checked = Boolean(l.ss01_slanted_exclaim);
    const deg = Math.round(l.ss01_slant_deg ?? 11);
    $("#l-ss01-deg").value = deg;
    $("#lbl-ss01-deg").textContent = `${deg}°`;

    // 拼字计数与导出名
    const stCount = Object.keys(r.stitches || {}).length;
    $("#badge-stitches").textContent = stCount > 0 ? String(stCount) : "";
    $("#stitch-saved-count").textContent = `已确认 ${stCount} 字`;
    renderSavedStitches();

    const exp = r.export || {};
    $("#exp-suffix").value = exp.name_suffix ?? "整修";
    $("#exp-version").value = exp.version_num ?? 1;
    $("#exp-custom-name").value = exp.custom_family_name ?? "";
    $("#exp-include-recipe").checked = exp.include_recipe_file !== false;
    updateExportNamePreview();
    renderTopbar();
  }

  async function patchRecipe(patch, refreshCurrent = true) {
    setBusy(true);
    try {
      const res = await apiPost("/api/recipe/update", { patch });
      state.recipe = res.recipe;
      syncControlsFromRecipe();
      markAllTabsDirty(refreshCurrent ? null : state.activeTab);
      if (refreshCurrent) {
        await refreshActiveTab(true);
      }
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(false);
    }
  }

  // ==================== 载入字体 / 标尺 / 配方 ====================
  function pickLocalFile(accept, onFile) {
    const inp = document.createElement("input");
    inp.type = "file";
    inp.accept = accept;
    inp.onchange = () => {
      if (inp.files && inp.files[0]) onFile(inp.files[0]);
    };
    inp.click();
  }

  async function uploadFontFile(file) {
    if (!file.name.toLowerCase().endsWith(".ttf")) {
      toast("当前仅支持 TrueType (.ttf) 字体文件。", "error");
      return;
    }
    setBusy(true);
    try {
      const buf = await file.arrayBuffer();
      const res = await fetch("/api/font/upload", {
        method: "POST",
        headers: {
          "Content-Type": "application/octet-stream",
          "X-Filename": encodeURIComponent(file.name),
        },
        body: buf,
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || "载入失败");
      applyServerState(data);
      toast(`已载入：${data.basic?.family || file.name}`, "ok");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(false);
    }
  }

  async function openFontAction() {
    if (hasDesktopBridge()) {
      setBusy(true);
      try {
        const res = await window.pywebview.api.pick_font();
        if (res.cancelled) return;
        if (!res.ok) throw new Error(res.error || "打开失败");
        applyServerState(res);
        toast(`已载入：${res.basic?.family || ""}`, "ok");
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setBusy(false);
      }
      return;
    }
    pickLocalFile(".ttf", uploadFontFile);
  }

  async function openSysFontModal() {
    $("#sysfont-modal").hidden = false;
    $("#sysfont-search").value = "";
    await loadSysFonts("");
    $("#sysfont-search").focus();
  }

  async function loadSysFonts(query) {
    const list = $("#sysfont-list");
    list.innerHTML = `<div class="muted">正在扫描本机字体目录…</div>`;
    try {
      const res = await apiGet(`/api/system-fonts?q=${encodeURIComponent(query)}`);
      if (!res.fonts.length) {
        list.innerHTML = `<div class="muted">未找到匹配的 .ttf 字体。</div>`;
        return;
      }
      list.innerHTML = res.fonts
        .map(
          (f) => `
          <button class="sysfont-item" data-path="${escHtml(f.path)}">
            <span><strong>${escHtml(f.name)}</strong></span>
            <span class="muted">${escHtml(f.folder)} · ${escHtml(f.size_mb)}</span>
          </button>`
        )
        .join("");
      list.querySelectorAll(".sysfont-item").forEach((btn) => {
        btn.onclick = async () => {
          $("#sysfont-modal").hidden = true;
          setBusy(true);
          try {
            const data = await apiPost("/api/font/open-path", { path: btn.dataset.path });
            applyServerState(data);
            toast(`已载入：${data.basic?.family || ""}`, "ok");
          } catch (err) {
            toast(err.message, "error");
          } finally {
            setBusy(false);
          }
        };
      });
    } catch (err) {
      list.innerHTML = `<div class="muted">读取失败：${escHtml(err.message)}</div>`;
    }
  }

  async function importRecipeAction() {
    if (!state.loaded) return;
    if (hasDesktopBridge()) {
      setBusy(true);
      try {
        const res = await window.pywebview.api.pick_recipe();
        if (res.cancelled) return;
        if (!res.ok) throw new Error(res.error || "导入配方失败");
        state.recipe = res.recipe;
        state.conflicts = res.conflicts || [];
        renderConflicts();
        syncControlsFromRecipe();
        markAllTabsDirty();
        await refreshActiveTab(true);
        toast("配方已重放", "ok");
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setBusy(false);
      }
      return;
    }
    pickLocalFile(".json", async (file) => {
      setBusy(true);
      try {
        const raw = JSON.parse(await file.text());
        const res = await apiPost("/api/recipe/import", { recipe: raw });
        state.recipe = res.recipe;
        state.conflicts = res.conflicts || [];
        renderConflicts();
        syncControlsFromRecipe();
        markAllTabsDirty();
        await refreshActiveTab(true);
        toast("配方已重放", "ok");
      } catch (err) {
        toast(`导入配方失败：${err.message}`, "error");
      } finally {
        setBusy(false);
      }
    });
  }

  // ==================== 标签切换 ====================
  function switchTab(tabName) {
    state.activeTab = tabName;
    $$(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
    $$(".tab-pane").forEach((p) => p.classList.toggle("active", p.id === `pane-${tabName}`));
    refreshActiveTab(false);
  }

  async function refreshActiveTab(force = false) {
    if (!state.loaded) return;
    const tab = state.activeTab;
    if (!force && !state.dirtyTabs.has(tab) && tab !== "stitcher") return;
    state.dirtyTabs.delete(tab);
    if (tab === "audit") await loadAudit();
    else if (tab === "preview") await loadPreview();
    else if (tab === "punctuation") await loadPunctuation();
    else if (tab === "ligatures") await loadLigatures();
    else if (tab === "export") await loadExportSheet();
  }

  // ==================== 模块 0：体检 ====================
  async function loadAudit() {
    setBusy(true);
    try {
      const data = await apiGet("/api/audit");
      state.auditData = data;
      renderAudit(data);
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(false);
    }
  }

  function statusBadge(st) {
    if (st === "ok") return `<span class="pill pill-ok">正常</span>`;
    if (st === "warn") return `<span class="pill pill-warn">建议</span>`;
    return `<span class="pill pill-error">需修复</span>`;
  }

  function renderAudit(data) {
    const before = data.before || {};
    const after = data.after || {};
    $("#audit-style-reason").textContent = before.style?.reason || "";

    const bc = before.counts || { ok: 0, warn: 0, error: 0 };
    const ac = after.counts || { ok: 0, warn: 0, error: 0 };
    $("#audit-counts-compare").innerHTML = `
      <span class="pill pill-muted">原字体：红 ${bc.error} / 黄 ${bc.warn} / 绿 ${bc.ok}</span>
      <span>→</span>
      <span class="pill pill-ok">整修后：红 ${ac.error} / 黄 ${ac.warn} / 绿 ${ac.ok}</span>
    `;
    const errLeft = ac.error + ac.warn;
    $("#badge-audit").textContent = errLeft > 0 ? String(errLeft) : "";

    const afterById = new Map((after.items || []).map((x) => [x.id, x]));
    const list = $("#audit-list");
    list.innerHTML = (before.items || [])
      .map((item) => {
        const aft = afterById.get(item.id);
        const fixed = aft && aft.status === "ok" && item.status !== "ok";
        const curBadge = statusBadge(aft ? aft.status : item.status);
        let btnHtml = "";
        if (item.fix_action === "open_stitcher") {
          btnHtml = `<button class="btn btn-sm" data-goto-tab="stitcher">前往拼字</button>`;
        } else if (item.fix_action) {
          btnHtml = `<button class="btn btn-sm ${fixed ? "" : "btn-primary"}" data-quick-fix="${escHtml(item.fix_action)}">${fixed ? "已启用" : "一键修复"}</button>`;
        }
        if (item.tab && item.fix_action !== "open_stitcher") {
          btnHtml += `<button class="btn btn-sm" data-goto-tab="${escHtml(item.tab)}">查看</button>`;
        }
        const afterNote =
          aft && aft.summary !== item.summary
            ? `<div class="audit-after-note">整修后：${escHtml(aft.summary)}</div>`
            : "";
        return `
          <div class="audit-row">
            <div class="audit-row-main">
              ${curBadge}
              <div>
                <div class="audit-cat">${escHtml(item.category)}</div>
                <div class="audit-title">${escHtml(item.title)}</div>
                <div class="audit-summary">原字体：${escHtml(item.summary)}</div>
                ${afterNote}
              </div>
            </div>
            <div class="audit-row-actions">${btnHtml}</div>
          </div>`;
      })
      .join("");

    list.querySelectorAll("[data-quick-fix]").forEach((btn) => {
      btn.onclick = () => runQuickFix(btn.dataset.quickFix);
    });
    list.querySelectorAll("[data-goto-tab]").forEach((btn) => {
      btn.onclick = () => switchTab(btn.dataset.gotoTab);
    });

    // 常用字缺字卡片
    const msets = before.missing_sets || {};
    const grid = $("#missing-sets-grid");
    grid.innerHTML = Object.entries(msets)
      .map(([key, info]) => {
        const chars = info.missing_chars || info.missing_preview || "";
        return `
          <div class="missing-set-card">
            <div class="card-head">
              <strong>${escHtml(info.label)}</strong>
              <span class="pill ${info.missing_count ? "pill-warn" : "pill-ok"}">缺 ${info.missing_count} / ${info.total}</span>
            </div>
            <div class="missing-chars-preview">${escHtml(chars.slice(0, 80)) || "已全部覆盖"}</div>
            ${
              info.missing_count > 0
                ? `<button class="btn btn-sm" data-send-missing="${escHtml(key)}">前 40 字送入拼字队列</button>`
                : ""
            }
          </div>`;
      })
      .join("");

    grid.querySelectorAll("[data-send-missing]").forEach((btn) => {
      btn.onclick = () => {
        const info = msets[btn.dataset.sendMissing];
        const raw = (info?.missing_chars || info?.missing_preview || "").slice(0, 40);
        if (!raw) return;
        sendCharsToStitchQueue(raw.split(""));
        switchTab("stitcher");
      };
    });
  }

  async function runQuickFix(action) {
    setBusy(true);
    try {
      const res = await apiPost("/api/quick-fix", { action });
      state.recipe = res.recipe;
      state.auditData = res.audit;
      syncControlsFromRecipe();
      markAllTabsDirty("audit");
      renderAudit(res.audit);
      toast("已按当前规则应用修复", "ok");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(false);
    }
  }

  // ==================== 模块 1 & 主界面：竖排/横排预览 ====================
  let previewSeq = 0;
  async function loadPreview() {
    const seq = ++previewSeq;
    const text = $("#preview-text").value;
    setBusy(true);
    try {
      const data = await apiPost("/api/preview", {
        text,
        direction: state.previewDir,
        features: state.previewFeatures,
      });
      if (seq !== previewSeq) return;
      if (data.vert_origin?.vert_origin_y) {
        state.vertOriginY = data.vert_origin.vert_origin_y;
      }
      renderPreviewStage(data);
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(false);
    }
  }

  function buildPreviewSvg(layout, upem) {
    const w = Math.max(100, layout.width || 1000);
    const h = Math.max(100, layout.height || 1000);
    const pxPerUnit = (state.previewZoom / 100) * (62 / upem);
    const cssW = Math.round(w * pxPerUnit);

    let boxesHtml = "";
    if (state.showBoxes && Array.isArray(layout.boxes)) {
      boxesHtml = layout.boxes
        .map((b) => {
          const stroke = b.collapsed ? "#c94a38" : "#85a6bd";
          const op = b.collapsed ? "0.9" : "0.7";
          return `<rect x="${b.x}" y="${b.y}" width="${b.w}" height="${b.h}" fill="none" stroke="${stroke}" stroke-width="${upem * 0.008}" stroke-dasharray="${upem * 0.025} ${upem * 0.018}" opacity="${op}" />`;
        })
        .join("");
    }

    let guidesHtml = "";
    if (state.showGuides && Array.isArray(layout.guides)) {
      guidesHtml = layout.guides
        .map(
          (g) =>
            `<line x1="${g.x1}" y1="${g.y1}" x2="${g.x2}" y2="${g.y2}" stroke="#c94a38" stroke-width="${upem * 0.009}" opacity="0.45" />`
        )
        .join("");
    }

    const glyphsHtml = (layout.glyphs || [])
      .map((g) => {
        if (!g.d) return "";
        const fill = g.is_notdef ? "#c94a38" : "#1f1c18";
        return `<path d="${g.d}" transform="translate(${g.tx}, ${g.ty}) scale(1, -1)" fill="${fill}" />`;
      })
      .join("");

    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${w} ${h}" style="width:${cssW}px;max-width:none;">${boxesHtml}${guidesHtml}${glyphsHtml}</svg>`;
  }

  function renderPreviewStage(data) {
    const upem = data.upem || 1000;
    $("#svg-wrap-orig").innerHTML = buildPreviewSvg(data.orig, upem);
    $("#svg-wrap-mod").innerHTML = buildPreviewSvg(data.mod, upem);
    const origCollapsed = Number(data.orig?.collapsed_count || 0);
    const modCollapsed = Number(data.mod?.collapsed_count || 0);
    $("#orig-glyph-count").innerHTML = `${(data.orig.glyphs || []).length} 个字形${origCollapsed > 0 ? ` · <span class="pill pill-error">竖排步进塌缩 ${origCollapsed} 字</span>` : ""}`;
    $("#mod-glyph-count").innerHTML = `${(data.mod.glyphs || []).length} 个字形${modCollapsed > 0 ? ` · <span class="pill pill-error">竖排步进塌缩 ${modCollapsed} 字</span>` : ""}`;

    const vo = data.vert_origin || {};
    const st = data.build_stats || {};
    const gsub = st.gsub || {};
    const gpos = st.gpos || {};
    $("#preview-meta-bar").innerHTML = `
      <span>竖排原点 vertOriginY：<strong>${vo.vert_origin_y ?? "-"}</strong> (${vo.mode === "mean_ink" ? "平均墨迹中线" : "标准字身框"})</span>
      <span>GSUB：vert ${gsub.vert ?? 0} / dlig ${gsub.dlig ?? 0} / ss01 ${gsub.ss01 ?? 0}</span>
      <span>GPOS：vpal ${gpos.vpal ?? 0} / vhal ${gpos.vhal ?? 0} / vkrn ${gpos.vkrn ?? 0}</span>
      <span>构建耗时：${st.elapsed_ms ?? "-"} ms</span>
    `;
  }

  // ==================== 模块 2：标点九宫格 ====================
  const GRID_SLOTS = [
    ["tl", "↖"], ["tc", "↑"], ["tr", "↗"],
    ["ml", "←"], ["mc", "•"], ["mr", "→"],
    ["bl", "↙"], ["bc", "↓"], ["br", "↘"],
  ];

  async function loadPunctuation() {
    setBusy(true);
    try {
      const data = await apiGet(`/api/punctuation?mode=${state.punctMode}`);
      state.punctData = data;
      renderPunctuationGrid(data);
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(false);
    }
  }

  function renderPunctuationGrid(data) {
    const upem = data.upem || 1000;
    const emTop = data.em_top ?? upem * 0.88;
    const cards = (data.cards || []).filter((c) => {
      if (state.punctFilter === "diff") {
        return c.status !== "ok" || c.changed || (c.override && c.override !== "ruler") || (c.rotation && c.rotation !== 0);
      }
      return true;
    });

    const grid = $("#punct-grid");
    if (!cards.length) {
      grid.innerHTML = `<div class="muted">当前筛选下没有需要显示的标点。</div>`;
      return;
    }

    grid.innerHTML = cards
      .map((c) => {
        const badge =
          c.status === "ok"
            ? `<span class="pill pill-ok">正常</span>`
            : c.status === "warn"
            ? `<span class="pill pill-warn">微偏/待接</span>`
            : `<span class="pill pill-error">明显偏离</span>`;
        const srcMap = {
          orig_vert: "原vert",
          fe_form: "FE段",
          prime_quote: "〝〟",
          named_vert: "命名竖排",
          generated: "自动生成",
          horizontal: "横排",
          keep: "保持",
        };
        const slotBtns = GRID_SLOTS.map(
          ([slot, lbl]) =>
            `<button data-char="${escHtml(c.char)}" data-slot="${slot}" class="${c.display_slot === slot ? "active" : ""}" title="移到 ${slot}">${lbl}</button>`
        ).join("");
        const origPath = c.orig_d
          ? `<path d="${c.orig_d}" fill="none" stroke="#999083" stroke-width="${upem * 0.016}" stroke-dasharray="${upem * 0.03} ${upem * 0.02}" />`
          : "";
        const modPath = c.mod_d ? `<path d="${c.mod_d}" fill="#1f1c18" opacity="0.92" />` : "";
        const rulerDot = `<circle cx="${c.ruler_cx}" cy="${c.ruler_cy}" r="${upem * 0.028}" fill="#c94a38" opacity="0.85" />`;

        return `
          <div class="punct-card status-${c.status}">
            <div class="punct-card-head">
              <div>
                <span class="punct-char">${escHtml(c.char)}</span>
                <span class="muted">${escHtml(c.cp)} · ${srcMap[c.source] || c.source}</span>
              </div>
              ${badge}
            </div>
            <div class="punct-svg-box">
              <svg viewBox="0 0 ${upem} ${upem}">
                <line x1="${upem / 2}" y1="0" x2="${upem / 2}" y2="${upem}" stroke="#e3dac9" stroke-width="${upem * 0.008}" />
                <line x1="0" y1="${upem / 2}" x2="${upem}" y2="${upem / 2}" stroke="#e3dac9" stroke-width="${upem * 0.008}" />
                <g transform="translate(0, ${emTop}) scale(1, -1)">
                  ${origPath}
                  ${modPath}
                  ${rulerDot}
                </g>
              </svg>
            </div>
            <div class="punct-meta">
              <span>偏差 ${c.orig_dev} → ${c.mod_dev}u</span>
              <span>${escHtml(c.size_hint || (c.changed ? "已位移" : "未动"))}</span>
            </div>
            <div class="punct-controls">
              <div class="mini-3x3">${slotBtns}</div>
              <div class="punct-quick-btns">
                <button class="btn btn-sm ${c.override === "ruler" ? "active" : ""}" data-char="${escHtml(c.char)}" data-slot="ruler">按标尺</button>
                <button class="btn btn-sm ${c.override === "orig" ? "active" : ""}" data-char="${escHtml(c.char)}" data-slot="orig">保持原样</button>
                <div class="punct-rot-row">
                  <button class="btn btn-sm" data-rot-char="${escHtml(c.char)}" data-rot-delta="-90" title="逆时针旋转 90°">↺</button>
                  <button class="btn btn-sm ${c.rotation ? "active" : ""}" data-rot-char="${escHtml(c.char)}" data-rot-reset="1" title="点击归零">${c.rotation ? `${c.rotation}°` : "0°"}</button>
                  <button class="btn btn-sm" data-rot-char="${escHtml(c.char)}" data-rot-delta="90" title="顺时针旋转 90°">↻</button>
                </div>
              </div>
            </div>
          </div>`;
      })
      .join("");

    grid.querySelectorAll("[data-slot]").forEach((btn) => {
      btn.onclick = () => {
        const ch = btn.dataset.char;
        const slot = btn.dataset.slot;
        const key = state.punctMode === "v" ? "v_overrides" : "h_overrides";
        const val = slot === "ruler" ? null : slot;
        patchRecipe({ punctuation: { [key]: { [ch]: val } } });
      };
    });

    grid.querySelectorAll("[data-rot-char]").forEach((btn) => {
      btn.onclick = () => {
        const ch = btn.dataset.rotChar;
        const rotKey = state.punctMode === "v" ? "v_rotations" : "h_rotations";
        const curRot = Number(state.recipe?.punctuation?.[rotKey]?.[ch] || 0);
        let nextRot = 0;
        if (!btn.dataset.rotReset) {
          const delta = Number(btn.dataset.rotDelta || 0);
          nextRot = (curRot + delta + 360) % 360;
        }
        patchRecipe({ punctuation: { [rotKey]: { [ch]: nextRot === 0 ? null : nextRot } } });
      };
    });
  }

  // ==================== 模块 3：连字 dlig ====================
  async function loadLigatures() {
    setBusy(true);
    try {
      const data = await apiGet("/api/ligatures");
      state.ligData = data;
      renderLigatures(data);
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(false);
    }
  }

  function renderLigatures(data) {
    const upem = data.upem || 1000;
    const emTop = data.em_top ?? upem * 0.88;

    $("#ss01-preview-chip").innerHTML = data.ss01_preview_d
      ? `<svg viewBox="0 0 ${upem} ${upem}" title="ss01 斜感叹号预览"><g transform="translate(0, ${emTop}) scale(1, -1)"><path d="${data.ss01_preview_d}" fill="#1f1c18" /></g></svg>`
      : `<span class="muted">ss01 未开启</span>`;

    const exGrid = $("#lig-exclaim-grid");
    exGrid.innerHTML = (data.exclaim_cards || [])
      .map((c) => {
        const vbW = Math.max(upem, c.adv_w || upem);
        const svgInner = c.svg_d
          ? `<svg viewBox="0 0 ${vbW} ${upem}">
               <rect x="0" y="0" width="${vbW}" height="${upem}" fill="none" stroke="#eee6d8" stroke-width="${upem * 0.01}" />
               <g transform="translate(0, ${emTop}) scale(1, -1)"><path d="${c.svg_d}" fill="#1f1c18" /></g>
             </svg>`
          : `<span class="muted">${c.available ? "未勾选" : "缺 ！/？"}</span>`;
        return `
          <div class="lig-card">
            <label class="chk-row">
              <input type="checkbox" data-combo="${escHtml(c.combo)}" ${c.checked ? "checked" : ""} ${c.available ? "" : "disabled"} />
              <strong>${escHtml(c.combo)}</strong>
            </label>
            <div class="lig-svg-box">${svgInner}</div>
            <div class="muted">${c.active ? `宽度 ${c.adv_w}u` : c.available ? "未生成" : "缺少基础字形"}</div>
          </div>`;
      })
      .join("");

    exGrid.querySelectorAll("input[data-combo]").forEach((chk) => {
      chk.onchange = () => {
        const combos = Array.from(exGrid.querySelectorAll("input[data-combo]:checked")).map(
          (el) => el.dataset.combo
        );
        patchRecipe({ ligatures: { combos } });
      };
    });

    const spGrid = $("#lig-special-grid");
    spGrid.innerHTML = (data.special_cards || [])
      .map((s) => {
        const span = s.span_em || 1;
        const hSvg = s.h_svg_d
          ? `<svg viewBox="0 0 ${upem * span} ${upem}"><g transform="translate(0, ${emTop}) scale(1, -1)"><path d="${s.h_svg_d}" fill="#1f1c18" /></g></svg>`
          : `<div class="muted">未启用</div>`;
        const vSvg = s.v_svg_d
          ? `<svg viewBox="0 0 ${upem} ${upem * span}"><g transform="translate(0, ${emTop}) scale(1, -1)"><path d="${s.v_svg_d}" fill="#1f1c18" /></g></svg>`
          : `<div class="muted">未启用</div>`;
        return `
          <div class="card">
            <label class="chk-row">
              <input type="checkbox" data-special-key="${escHtml(s.key)}" ${s.checked ? "checked" : ""} ${s.available ? "" : "disabled"} />
              <strong>${escHtml(s.label)}</strong> <code>${escHtml(s.input)}</code>
            </label>
            <div class="muted">${escHtml(s.desc)}</div>
            <div class="lig-special-previews">
              <div class="lig-special-box"><div class="muted">横排</div>${hSvg}</div>
              <div class="lig-special-box"><div class="muted">竖排</div>${vSvg}</div>
            </div>
          </div>`;
      })
      .join("");

    spGrid.querySelectorAll("input[data-special-key]").forEach((chk) => {
      chk.onchange = () => {
        patchRecipe({ ligatures: { [chk.dataset.specialKey]: chk.checked } });
      };
    });
  }

  // ==================== 模块 4：拼字补字 ====================
  function sendCharsToStitchQueue(chars) {
    const exist = new Set(state.stitchQueue.map((q) => q.char));
    const saved = state.recipe?.stitches || {};
    chars.forEach((ch) => {
      if (!ch || /\s/.test(ch) || exist.has(ch)) return;
      exist.add(ch);
      state.stitchQueue.push({
        char: ch,
        stitched: Boolean(saved[ch]),
        can_stitch: true,
      });
    });
    renderStitchQueue();
    if (!state.stitchChar && state.stitchQueue.length > 0) {
      selectStitchChar(state.stitchQueue[0].char);
    }
  }

  function renderStitchQueue() {
    const saved = state.recipe?.stitches || {};
    const list = $("#stitch-queue-list");
    if (!state.stitchQueue.length) {
      list.innerHTML = `<div class="muted">队列为空，可输入单个缺字或粘贴台词扫描。</div>`;
      return;
    }
    list.innerHTML = state.stitchQueue
      .map((q) => {
        const isDone = Boolean(saved[q.char]);
        const isActive = state.stitchChar === q.char;
        return `<button class="char-chip ${isActive ? "active" : ""} ${isDone ? "stitched" : ""}" data-qchar="${escHtml(q.char)}" title="${escHtml(q.ids || q.char)}">${escHtml(q.char)}</button>`;
      })
      .join("");

    list.querySelectorAll("[data-qchar]").forEach((btn) => {
      btn.onclick = () => selectStitchChar(btn.dataset.qchar);
    });
  }

  function renderSavedStitches() {
    const stitches = state.recipe?.stitches || {};
    const list = $("#stitch-saved-list");
    const entries = Object.entries(stitches);
    if (!entries.length) {
      list.innerHTML = `<div class="muted">尚未写入任何拼字。</div>`;
      return;
    }
    list.innerHTML = entries
      .map(
        ([ch, spec]) => `
        <div class="saved-stitch-item">
          <button class="btn-link" data-edit-stitch="${escHtml(ch)}"><strong>${escHtml(ch)}</strong> ← ${escHtml(spec.donor_a || "")}+${escHtml(spec.donor_b || "")}</button>
          <button class="btn-link" data-del-stitch="${escHtml(ch)}">删除</button>
        </div>`
      )
      .join("");

    list.querySelectorAll("[data-edit-stitch]").forEach((btn) => {
      btn.onclick = () => selectStitchChar(btn.dataset.editStitch);
    });
    list.querySelectorAll("[data-del-stitch]").forEach((btn) => {
      btn.onclick = async () => {
        setBusy(true);
        try {
          const res = await apiPost("/api/stitch/delete", { char: btn.dataset.delStitch });
          state.recipe.stitches = res.stitches || {};
          syncControlsFromRecipe();
          renderStitchQueue();
          markAllTabsDirty("stitcher");
          toast(`已移除拼字「${btn.dataset.delStitch}」`, "ok");
        } catch (err) {
          toast(err.message, "error");
        } finally {
          setBusy(false);
        }
      };
    });
  }

  async function selectStitchChar(ch, idsOverride = null) {
    if (!ch || ch.length !== 1) return;
    state.stitchChar = ch;
    state.stitchInspectSide = null;
    $("#contour-picker-box").hidden = true;
    renderStitchQueue();

    setBusy(true);
    try {
      const data = await apiPost("/api/stitch/candidates", {
        char: ch,
        ids_override: idsOverride,
      });
      state.stitchCandsData = data;
      renderStitchCandidates(data);

      // 若配方里已有保存记录，优先恢复它的参数；否则用第 1 个候选
      const existing = state.recipe?.stitches?.[ch];
      if (existing && !idsOverride) {
        loadSpecIntoEditor({ ...existing });
      } else if (data.candidates && data.candidates.length > 0) {
        const c0 = data.candidates[0];
        loadSpecIntoEditor({
          ids: data.ids || `${c0.op}${data.part_a || ""}${data.part_b || ""}`,
          op: c0.op,
          donor_a: c0.donor_a,
          donor_b: c0.donor_b,
          whole_a: Boolean(c0.whole_a),
          whole_b: Boolean(c0.whole_b),
          split_a: c0.split_a,
          split_b: c0.split_b,
          contours_a: [...c0.indices_a],
          contours_b: [...c0.indices_b],
          scale_b: 1.0,
          offset_b: 0.0,
          union: true,
        });
      } else {
        $("#stitch-controls").hidden = false;
        if (data.part_a || data.part_b) {
          loadSpecIntoEditor({
            ids: data.ids || "",
            op: data.op || "⿰",
            donor_a: data.part_a || "",
            donor_b: data.part_b || "",
            whole_a: true,
            whole_b: true,
            contours_a: null,
            contours_b: null,
            scale_b: 1.0,
            offset_b: 0.0,
            union: true,
          });
        } else {
          $("#stitch-stage").innerHTML = `<div class="muted">${escHtml(data.message || "未找到结构候选，可手动输入来源字。")}</div>`;
        }
      }
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(false);
    }
  }

  function renderStitchCandidates(data) {
    $("#stitch-target-title").textContent = `目标字：「${data.char}」${data.exists_in_font ? "（原字体已存在，保存将覆盖）" : ""}`;
    $("#stitch-ids-bar").hidden = false;

    const opts = data.ids_options || [];
    const sel = $("#stitch-ids-select");
    sel.innerHTML = opts.length
      ? opts.map((x) => `<option value="${escHtml(x)}" ${x === data.ids ? "selected" : ""}>${escHtml(x)}</option>`).join("")
      : `<option value="">自定义拆字</option>`;
    $("#stitch-ids-input").value = data.ids || "";
    $("#stitch-cands-msg").textContent =
      data.message || `拆字 ${data.ids || "-"}：左/上来源 ${(data.donors_a || []).join(" ")} · 右/下来源 ${(data.donors_b || []).join(" ")}`;

    const upem = data.upem || 1000;
    const emTop = state.vertOriginY || upem * 0.88;
    const grid = $("#stitch-cand-grid");

    if (!data.candidates || !data.candidates.length) {
      grid.innerHTML = `<div class="muted">暂无自动候选，请在右侧手动填入来源字或修改上方 IDS 拆字式。</div>`;
      return;
    }

    grid.innerHTML = data.candidates
      .map((c, idx) => {
        const stickyTag = c.sticky ? `<span class="pill pill-warn">粘连</span>` : "";
        return `
          <div class="cand-card" data-cand-idx="${idx}">
            <svg viewBox="0 0 ${upem} ${upem}">
              <g transform="translate(0, ${emTop}) scale(1, -1)">
                <path d="${c.svg_a || ""}" fill="#2d6a8e" opacity="0.88" />
                <path d="${c.svg_b || ""}" fill="#1f1c18" opacity="0.92" />
              </g>
            </svg>
            <div class="cand-meta">
              <strong>${escHtml(c.donor_a)}+${escHtml(c.donor_b)}</strong>
              <span>${c.score}分</span>
            </div>
            ${stickyTag}
          </div>`;
      })
      .join("");

    grid.querySelectorAll(".cand-card").forEach((card) => {
      card.onclick = () => {
        grid.querySelectorAll(".cand-card").forEach((x) => x.classList.remove("active"));
        card.classList.add("active");
        const c = data.candidates[Number(card.dataset.candIdx)];
        state.stitchInspectSide = null;
        $("#contour-picker-box").hidden = true;
        loadSpecIntoEditor({
          ids: data.ids || `${c.op}${data.part_a || ""}${data.part_b || ""}`,
          op: c.op,
          donor_a: c.donor_a,
          donor_b: c.donor_b,
          whole_a: Boolean(c.whole_a),
          whole_b: Boolean(c.whole_b),
          split_a: c.split_a,
          split_b: c.split_b,
          contours_a: [...c.indices_a],
          contours_b: [...c.indices_b],
          scale_b: 1.0,
          offset_b: 0.0,
          union: true,
        });
      };
    });
  }

  function loadSpecIntoEditor(spec) {
    state.stitchSpec = spec;
    $("#stitch-controls").hidden = false;
    $("#st-donor-a").value = spec.donor_a || "";
    $("#st-donor-b").value = spec.donor_b || "";
    $("#st-whole-a").checked = Boolean(spec.whole_a);
    $("#st-whole-b").checked = Boolean(spec.whole_b);
    const scalePct = Math.round((spec.scale_b ?? 1.0) * 100);
    $("#st-scale-b").value = scalePct;
    $("#lbl-st-scale").textContent = `${scalePct}%`;
    const offU = Math.round(spec.offset_b ?? 0);
    $("#st-offset-b").value = offU;
    $("#lbl-st-offset").textContent = `${offU}u`;
    $("#st-union").checked = spec.union !== false;
    refreshStitchPreview();
  }

  let stitchPreviewSeq = 0;
  async function refreshStitchPreview() {
    if (!state.stitchSpec) return;
    const seq = ++stitchPreviewSeq;
    const doUnion = $("#stitch-union-preview").checked;
    try {
      const res = await apiPost("/api/stitch/preview", {
        spec: state.stitchSpec,
        do_union: doUnion,
      });
      if (seq !== stitchPreviewSeq) return;
      if (!res.ok) {
        $("#stitch-stage").innerHTML = `<div class="muted">${escHtml(res.error || "无法预览")}</div>`;
        return;
      }
      // 同步自动切出的索引，方便后续点选轮廓编辑
      if (!state.stitchSpec.contours_a && res.indices_a) state.stitchSpec.contours_a = res.indices_a;
      if (!state.stitchSpec.contours_b && res.indices_b) state.stitchSpec.contours_b = res.indices_b;

      const upem = res.upem || 1000;
      const emTop = res.em_top ?? upem * 0.88;
      const splitLine =
        res.split_a != null
          ? state.stitchSpec.op === "⿱"
            ? `<line x1="0" y1="${res.split_a}" x2="${upem}" y2="${res.split_a}" stroke="#c94a38" stroke-width="${upem * 0.008}" stroke-dasharray="${upem * 0.025}" opacity="0.55" />`
            : `<line x1="${res.split_a}" y1="${emTop - upem}" x2="${res.split_a}" y2="${emTop}" stroke="#c94a38" stroke-width="${upem * 0.008}" stroke-dasharray="${upem * 0.025}" opacity="0.55" />`
          : "";
      const pathsHtml =
        doUnion && res.svg_merged
          ? `<path d="${res.svg_merged}" fill="#1f1c18" />`
          : `<path d="${res.svg_a || ""}" fill="#2d6a8e" opacity="0.88" /><path d="${res.svg_b || ""}" fill="#1f1c18" opacity="0.92" />`;

      $("#stitch-stage").innerHTML = `
        <svg viewBox="0 0 ${upem} ${upem}">
          <line x1="${upem / 2}" y1="0" x2="${upem / 2}" y2="${upem}" stroke="#ebe2d3" stroke-width="${upem * 0.008}" />
          <line x1="0" y1="${upem / 2}" x2="${upem}" y2="${upem / 2}" stroke="#ebe2d3" stroke-width="${upem * 0.008}" />
          <g transform="translate(0, ${emTop}) scale(1, -1)">
            ${splitLine}
            ${pathsHtml}
          </g>
        </svg>`;
    } catch (err) {
      $("#stitch-stage").innerHTML = `<div class="muted">${escHtml(err.message)}</div>`;
    }
  }

  async function inspectDonorContours(side) {
    if (!state.stitchSpec) return;
    const ch = side === "a" ? state.stitchSpec.donor_a : state.stitchSpec.donor_b;
    if (!ch) return;
    state.stitchInspectSide = side;
    setBusy(true);
    try {
      const data = await apiPost("/api/stitch/contours", {
        char: ch,
        op: state.stitchSpec.op || "⿰",
      });
      state.stitchContoursData = data;
      renderContourPicker(side, data);
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(false);
    }
  }

  function renderContourPicker(side, data) {
    const box = $("#contour-picker-box");
    box.hidden = false;
    const upem = data.upem || 1000;
    const emTop = state.vertOriginY || upem * 0.88;
    const key = side === "a" ? "contours_a" : "contours_b";
    const selected = new Set(state.stitchSpec[key] || []);
    const allPaths = (data.contours || []).map((c) => `<path d="${c.svg_d}" fill="#dcd3c4" />`).join("");

    box.innerHTML = (data.contours || [])
      .map((c) => {
        const isSel = selected.has(c.index);
        return `
          <div class="contour-chip ${isSel ? "selected" : ""}" data-cidx="${c.index}">
            <svg viewBox="0 0 ${upem} ${upem}">
              <g transform="translate(0, ${emTop}) scale(1, -1)">
                ${allPaths}
                <path d="${c.svg_d}" fill="${side === "a" ? "#2d6a8e" : "#c94a38"}" />
              </g>
            </svg>
            <div>#${c.index}</div>
          </div>`;
      })
      .join("");

    box.querySelectorAll(".contour-chip").forEach((chip) => {
      chip.onclick = () => {
        const idx = Number(chip.dataset.cidx);
        const cur = new Set(state.stitchSpec[key] || []);
        if (cur.has(idx)) cur.delete(idx);
        else cur.add(idx);
        state.stitchSpec[key] = Array.from(cur).sort((x, y) => x - y);
        state.stitchSpec[side === "a" ? "whole_a" : "whole_b"] = false;
        $(side === "a" ? "#st-whole-a" : "#st-whole-b").checked = false;
        chip.classList.toggle("selected", cur.has(idx));
        refreshStitchPreview();
      };
    });
  }

  // ==================== 模块 5：导出 & 对比图 ====================
  function updateExportNamePreview() {
    const custom = $("#exp-custom-name").value.trim();
    const suffix = $("#exp-suffix").value.trim() || "整修";
    const ver = Math.max(1, Number($("#exp-version").value) || 1);
    const base = (state.basic?.family || "font").replace(/[（(]\s*整修\s*v?\d+\s*[）)]$/u, "").trim();
    $("#exp-preview-name").textContent = custom || `${base}（${suffix} v${ver}）`;
  }

  async function loadExportSheet() {
    const wrap = $("#sheet-preview-wrap");
    wrap.innerHTML = `<div class="muted">正在排版生成测试对比图…</div>`;
    try {
      const res = await fetch(`/api/export/comparison?direction=${state.sheetDir}`, { cache: "no-store" });
      if (!res.ok) throw new Error("生成对比图失败");
      wrap.innerHTML = await res.text();
    } catch (err) {
      wrap.innerHTML = `<div class="muted">${escHtml(err.message)}</div>`;
    }
  }

  async function exportTtfAction() {
    if (hasDesktopBridge()) {
      setBusy(true);
      try {
        const res = await window.pywebview.api.save_ttf();
        if (res.cancelled) return;
        if (!res.ok) throw new Error(res.error || "导出失败");
        const box = $("#export-result-box");
        box.hidden = false;
        box.innerHTML = `
          <div><strong>已导出：</strong>${escHtml(res.export_names?.family || "")}</div>
          <div>TTF：<code>${escHtml(res.ttf_path)}</code></div>
          ${res.recipe_path ? `<div>配方：<code>${escHtml(res.recipe_path)}</code></div>` : ""}
          <button class="btn btn-sm mt-8" id="btn-reveal-ttf">在访达 / 资源管理器中显示</button>
        `;
        $("#btn-reveal-ttf").onclick = () => window.pywebview.api.reveal_file(res.ttf_path);
        toast("TTF 导出成功", "ok");
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setBusy(false);
      }
      return;
    }
    window.location.href = "/api/export/ttf";
  }

  async function exportRecipeAction() {
    if (hasDesktopBridge()) {
      const res = await window.pywebview.api.save_recipe();
      if (res && !res.cancelled && res.ok) toast(`已保存配方：${res.path}`, "ok");
      else if (res && res.error) toast(res.error, "error");
      return;
    }
    window.location.href = "/api/export/recipe";
  }

  async function exportComparisonAction(direction) {
    if (hasDesktopBridge()) {
      const res = await window.pywebview.api.save_comparison_svg(direction);
      if (res && !res.cancelled && res.ok) toast(`已保存对比图：${res.path}`, "ok");
      else if (res && res.error) toast(res.error, "error");
      return;
    }
    window.location.href = `/api/export/comparison?direction=${direction}&download=1`;
  }

  // ==================== 事件绑定 ====================
  function bindEvents() {
    // 顶栏与载入
    $("#btn-open-font").onclick = openFontAction;
    $("#btn-welcome-open").onclick = openFontAction;
    $("#btn-sys-fonts").onclick = openSysFontModal;
    $("#btn-welcome-sys").onclick = openSysFontModal;
    $("#btn-close-sysfont").onclick = () => { $("#sysfont-modal").hidden = true; };
    $("#sysfont-modal").onclick = (e) => {
      if (e.target.id === "sysfont-modal") $("#sysfont-modal").hidden = true;
    };
    $("#sysfont-search").oninput = debounce((e) => loadSysFonts(e.target.value), 200);
    $("#btn-import-recipe").onclick = importRecipeAction;
    $("#btn-dismiss-conflicts").onclick = () => { $("#conflict-banner").hidden = true; };

    // 拖拽载入 .ttf
    const dropZone = document.body;
    dropZone.addEventListener("dragover", (e) => {
      e.preventDefault();
      $("#drop-zone")?.classList.add("dragover");
    });
    dropZone.addEventListener("dragleave", () => {
      $("#drop-zone")?.classList.remove("dragover");
    });
    dropZone.addEventListener("drop", (e) => {
      e.preventDefault();
      $("#drop-zone")?.classList.remove("dragover");
      const file = e.dataTransfer?.files?.[0];
      if (file) uploadFontFile(file);
    });

    // 规则预设与容差
    $$("#rule-switch .seg-btn").forEach((btn) => {
      btn.onclick = async () => {
        if (!state.loaded) return;
        setBusy(true);
        try {
          const res = await apiPost("/api/recipe/profile", {
            profile: btn.dataset.profile,
            keep_user_work: true,
          });
          state.recipe = res.recipe;
          syncControlsFromRecipe();
          markAllTabsDirty();
          await refreshActiveTab(true);
          toast(`已切换至「${btn.textContent}」规则`, "ok");
        } catch (err) {
          toast(err.message, "error");
        } finally {
          setBusy(false);
        }
      };
    });
    $("#input-tolerance").onchange = (e) => {
      patchRecipe({ tolerance: Number(e.target.value) || 20 });
    };

    // 标尺
    $("#btn-change-ruler").onclick = async () => {
      if (hasDesktopBridge()) {
        setBusy(true);
        try {
          const res = await window.pywebview.api.pick_ruler_font();
          if (res.cancelled) return;
          if (!res.ok) throw new Error(res.error);
          state.ruler = res.ruler;
          renderTopbar();
          markAllTabsDirty();
          await refreshActiveTab(true);
          toast("已切换自定义标尺字体", "ok");
        } catch (err) {
          toast(err.message, "error");
        } finally {
          setBusy(false);
        }
      } else {
        const p = prompt("请输入本机自定义标尺 .ttf 文件路径：");
        if (!p) return;
        setBusy(true);
        try {
          const res = await apiPost("/api/ruler/open-path", { path: p });
          state.ruler = res.ruler;
          renderTopbar();
          markAllTabsDirty();
          await refreshActiveTab(true);
          toast("已切换自定义标尺", "ok");
        } catch (err) {
          toast(err.message, "error");
        } finally {
          setBusy(false);
        }
      }
    };
    $("#btn-reset-ruler").onclick = async () => {
      setBusy(true);
      try {
        const res = await apiPost("/api/ruler/reset", {});
        state.ruler = res.ruler;
        renderTopbar();
        markAllTabsDirty();
        await refreshActiveTab(true);
        toast("已恢复神龙默认标尺", "ok");
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setBusy(false);
      }
    };

    // 主导航
    $$(".tab-btn").forEach((btn) => {
      btn.onclick = () => switchTab(btn.dataset.tab);
    });

    // 体检一键全修
    $("#btn-fix-all").onclick = () => runQuickFix("all");

    // 预览控制
    $$("#preview-dir-group .seg-btn").forEach((btn) => {
      btn.onclick = () => {
        state.previewDir = btn.dataset.dir;
        $$("#preview-dir-group .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        loadPreview();
      };
    });
    $("#chk-show-boxes").onchange = (e) => { state.showBoxes = e.target.checked; loadPreview(); };
    $("#chk-show-guides").onchange = (e) => { state.showGuides = e.target.checked; loadPreview(); };
    $("#rng-preview-zoom").oninput = (e) => {
      state.previewZoom = Number(e.target.value);
      $("#lbl-preview-zoom").textContent = `${state.previewZoom}%`;
      if (state.activeTab === "preview") loadPreview();
    };
    ["vert", "dlig", "ss01", "vpal", "vkrn"].forEach((k) => {
      $(`#feat-${k}`).onchange = (e) => {
        state.previewFeatures[k] = e.target.checked;
        loadPreview();
      };
    });

    const debouncedPreview = debounce(loadPreview, 240);
    $("#preview-text").oninput = debouncedPreview;
    $$("[data-sample]").forEach((btn) => {
      btn.onclick = () => {
        $("#preview-text").value = btn.dataset.sample;
        loadPreview();
      };
    });
    $("#btn-insert-stitched").onclick = () => {
      const chars = Object.keys(state.recipe?.stitches || {}).join("");
      if (!chars) {
        toast("还没有保存的拼字，请先在「拼字补字」生成并保存。", "info");
        return;
      }
      $("#preview-text").value += `\n拼字：${chars}`;
      loadPreview();
    };

    // 竖排度量开关与滑块
    $("#vm-enabled").onchange = (e) => patchRecipe({ vmetrics: { enabled: e.target.checked } });
    $("#vm-fix-tsb").onchange = (e) => patchRecipe({ vmetrics: { fix_tsb: e.target.checked } });
    $("#vm-baseline-mode").onchange = (e) => patchRecipe({ vmetrics: { baseline_mode: e.target.value } });
    $("#vm-fix-vhea").onchange = (e) => patchRecipe({ vmetrics: { fix_vhea_sign: e.target.checked } });
    $("#vm-fix-blank").onchange = (e) => patchRecipe({ vmetrics: { fix_blank_advance: e.target.checked } });
    $("#vm-fix-linegap").onchange = (e) => patchRecipe({ vmetrics: { fix_h_linegap: e.target.checked } });
    $("#vm-vpal-enabled").onchange = (e) => patchRecipe({ vmetrics: { vpal_enabled: e.target.checked } });
    $("#vm-squeeze-enabled").onchange = (e) => patchRecipe({ vmetrics: { punct_squeeze_enabled: e.target.checked } });

    const debouncedVpal = debounce((val) => patchRecipe({ vmetrics: { vpal_strength: val } }), 240);
    $("#vm-vpal-strength").oninput = (e) => {
      const pct = Number(e.target.value);
      $("#lbl-vpal-strength").textContent = `${pct}%`;
      debouncedVpal(pct / 100);
    };
    const debouncedSqueeze = debounce((val) => patchRecipe({ vmetrics: { punct_squeeze_strength: val } }), 240);
    $("#vm-squeeze-strength").oninput = (e) => {
      const pct = Number(e.target.value);
      $("#lbl-squeeze-strength").textContent = `${pct}%`;
      debouncedSqueeze(pct / 100);
    };

    // 标点页
    $$("#punct-mode-group .seg-btn").forEach((btn) => {
      btn.onclick = () => {
        state.punctMode = btn.dataset.mode;
        $$("#punct-mode-group .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        loadPunctuation();
      };
    });
    $$("#punct-filter-group .seg-btn").forEach((btn) => {
      btn.onclick = () => {
        state.punctFilter = btn.dataset.filter;
        $$("#punct-filter-group .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        if (state.punctData) renderPunctuationGrid(state.punctData);
      };
    });
    $("#btn-clear-punct-overrides").onclick = () => {
      const ovKey = state.punctMode === "v" ? "v_overrides" : "h_overrides";
      const rotKey = state.punctMode === "v" ? "v_rotations" : "h_rotations";
      const curOv = state.recipe?.punctuation?.[ovKey] || {};
      const curRot = state.recipe?.punctuation?.[rotKey] || {};
      const clearOv = {};
      const clearRot = {};
      Object.keys(curOv).forEach((ch) => { clearOv[ch] = null; });
      Object.keys(curRot).forEach((ch) => { clearRot[ch] = null; });
      if (Object.keys(clearOv).length || Object.keys(clearRot).length) {
        patchRecipe({ punctuation: { [ovKey]: clearOv, [rotKey]: clearRot } });
      }
    };
    const pSwitchMap = [
      ["#p-enabled", "enabled"],
      ["#p-fix-h", "fix_horizontal"],
      ["#p-fix-v", "fix_vertical"],
      ["#p-wire-vert", "wire_existing_vert"],
      ["#p-gen-vert", "generate_missing_vert"],
      ["#p-quotes", "quotes_to_double_prime"],
      ["#p-small-kana", "small_kana_vert"],
      ["#p-rotate-colon", "rotate_colon_vert"],
    ];
    pSwitchMap.forEach(([sel, key]) => {
      $(sel).onchange = (e) => patchRecipe({ punctuation: { [key]: e.target.checked } });
    });

    // 连字页
    $("#l-enabled").onchange = (e) => patchRecipe({ ligatures: { enabled: e.target.checked } });
    $("#l-exclaim-enabled").onchange = (e) => patchRecipe({ ligatures: { exclaim_enabled: e.target.checked } });
    $("#l-comp-stroke").onchange = (e) => patchRecipe({ ligatures: { compensate_stroke: e.target.checked } });
    $("#l-ss01").onchange = (e) => patchRecipe({ ligatures: { ss01_slanted_exclaim: e.target.checked } });

    const debouncedComp = debounce((v) => patchRecipe({ ligatures: { stroke_comp_factor: v } }), 240);
    $("#l-comp-factor").oninput = (e) => {
      $("#lbl-comp-factor").textContent = `${e.target.value}%`;
      debouncedComp(Number(e.target.value) / 100);
    };
    const debouncedJitter = debounce((v) => patchRecipe({ ligatures: { handwriting_jitter: v } }), 240);
    $("#l-jitter").oninput = (e) => {
      $("#lbl-jitter").textContent = `${e.target.value}%`;
      debouncedJitter(Number(e.target.value) / 100);
    };
    const debouncedDeg = debounce((v) => patchRecipe({ ligatures: { ss01_slant_deg: v } }), 240);
    $("#l-ss01-deg").oninput = (e) => {
      $("#lbl-ss01-deg").textContent = `${e.target.value}°`;
      debouncedDeg(Number(e.target.value));
    };

    // 拼字页
    $("#btn-stitch-add-char").onclick = () => {
      const raw = $("#stitch-single-input").value.trim();
      if (!raw) return;
      const chars = Array.from(raw);
      sendCharsToStitchQueue(chars);
      selectStitchChar(chars[0]);
      $("#stitch-single-input").value = "";
    };
    $("#stitch-single-input").onkeydown = (e) => {
      if (e.key === "Enter") $("#btn-stitch-add-char").click();
    };
    $("#btn-stitch-scan").onclick = async () => {
      const text = $("#stitch-scan-text").value;
      if (!text.trim()) return;
      setBusy(true);
      try {
        const res = await apiPost("/api/stitch/scan-text", { text });
        const missing = res.missing || [];
        if (!missing.length) {
          toast("这段台词当前字体全部支持，没有缺字！", "ok");
          return;
        }
        missing.forEach((m) => {
          if (!state.stitchQueue.some((q) => q.char === m.char)) {
            state.stitchQueue.push(m);
          }
        });
        renderStitchQueue();
        selectStitchChar(missing[0].char);
        toast(`发现 ${missing.length} 个缺字，已加入队列`, "info");
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setBusy(false);
      }
    };
    $("#btn-stitch-load-sc").onclick = async () => {
      if (!state.auditData) await loadAudit();
      const chars = (state.auditData?.before?.missing_sets?.sc_l1?.missing_chars || "").slice(0, 40);
      if (!chars) {
        toast("简体常用字已全部覆盖！", "ok");
        return;
      }
      sendCharsToStitchQueue(Array.from(chars));
    };

    $("#stitch-ids-select").onchange = (e) => {
      $("#stitch-ids-input").value = e.target.value;
      if (state.stitchChar && e.target.value) {
        selectStitchChar(state.stitchChar, e.target.value);
      }
    };
    $("#btn-stitch-reparse").onclick = () => {
      if (!state.stitchChar) return;
      const ids = $("#stitch-ids-input").value.trim();
      selectStitchChar(state.stitchChar, ids || null);
    };

    $("#stitch-union-preview").onchange = refreshStitchPreview;
    $("#btn-st-apply-donors").onclick = () => {
      if (!state.stitchSpec) return;
      state.stitchSpec.donor_a = $("#st-donor-a").value.trim();
      state.stitchSpec.donor_b = $("#st-donor-b").value.trim();
      state.stitchSpec.whole_a = $("#st-whole-a").checked;
      state.stitchSpec.whole_b = $("#st-whole-b").checked;
      state.stitchSpec.contours_a = null;
      state.stitchSpec.contours_b = null;
      refreshStitchPreview();
    };

    const debouncedStitchPv = debounce(refreshStitchPreview, 90);
    $("#st-scale-b").oninput = (e) => {
      const pct = Number(e.target.value);
      $("#lbl-st-scale").textContent = `${pct}%`;
      if (state.stitchSpec) {
        state.stitchSpec.scale_b = pct / 100;
        debouncedStitchPv();
      }
    };
    $("#st-offset-b").oninput = (e) => {
      const val = Number(e.target.value);
      $("#lbl-st-offset").textContent = `${val}u`;
      if (state.stitchSpec) {
        state.stitchSpec.offset_b = val;
        debouncedStitchPv();
      }
    };
    $("#st-union").onchange = (e) => {
      if (state.stitchSpec) {
        state.stitchSpec.union = e.target.checked;
        refreshStitchPreview();
      }
    };
    $("#btn-inspect-a").onclick = () => inspectDonorContours("a");
    $("#btn-inspect-b").onclick = () => inspectDonorContours("b");
    $("#btn-stitch-reset-sliders").onclick = () => {
      if (!state.stitchSpec) return;
      state.stitchSpec.scale_b = 1.0;
      state.stitchSpec.offset_b = 0.0;
      loadSpecIntoEditor(state.stitchSpec);
    };
    $("#btn-stitch-save").onclick = async () => {
      if (!state.stitchChar || !state.stitchSpec) return;
      setBusy(true);
      try {
        const res = await apiPost("/api/stitch/save", {
          char: state.stitchChar,
          spec: state.stitchSpec,
        });
        state.recipe.stitches = res.stitches || {};
        syncControlsFromRecipe();
        renderStitchQueue();
        markAllTabsDirty("stitcher");
        toast(`已将「${state.stitchChar}」写入当前工程`, "ok");

        // 自动跳到队列下一个未拼的字
        const next = state.stitchQueue.find((q) => !state.recipe.stitches[q.char]);
        if (next && next.char !== state.stitchChar) {
          selectStitchChar(next.char);
        }
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setBusy(false);
      }
    };

    // 导出页
    const syncExportSettings = debounce(() => {
      patchRecipe(
        {
          export: {
            name_suffix: $("#exp-suffix").value.trim() || "整修",
            version_num: Math.max(1, Number($("#exp-version").value) || 1),
            custom_family_name: $("#exp-custom-name").value.trim(),
            include_recipe_file: $("#exp-include-recipe").checked,
          },
        },
        false
      );
    }, 250);
    ["#exp-suffix", "#exp-version", "#exp-custom-name"].forEach((sel) => {
      $(sel).oninput = () => {
        updateExportNamePreview();
        syncExportSettings();
      };
    });
    $("#exp-include-recipe").onchange = syncExportSettings;
    $("#btn-exp-ver-inc").onclick = () => {
      $("#exp-version").value = Math.max(1, Number($("#exp-version").value) || 1) + 1;
      updateExportNamePreview();
      syncExportSettings();
    };
    $("#btn-export-ttf").onclick = exportTtfAction;
    $("#btn-export-recipe").onclick = exportRecipeAction;
    $("#btn-export-svg-v").onclick = () => exportComparisonAction("ttb");
    $("#btn-export-svg-h").onclick = () => exportComparisonAction("ltr");

    $$("#sheet-dir-group .seg-btn").forEach((btn) => {
      btn.onclick = () => {
        state.sheetDir = btn.dataset.dir;
        $$("#sheet-dir-group .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        loadExportSheet();
      };
    });
  }

  // ==================== 启动引导 ====================
  async function bootstrap() {
    bindEvents();
    window.addEventListener("pywebviewready", () => {
      state.desktop = true;
    });
    if (hasDesktopBridge()) state.desktop = true;

    try {
      const data = await apiGet("/api/state");
      applyServerState(data);
    } catch (err) {
      toast(`初始化失败：${err.message}`, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", bootstrap);
})();
