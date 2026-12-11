/* 野猫修字台前端逻辑（与拼字台完全隔离，统一通过 /api/repair/* 与后端通信） */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const state = {
    appState: null,
    selectedId: null,
    direction: "vertical",
    previewText: "「你好，世界。」他说：真的吗？",
    previewFeatures: {
      vert: true,
      liga: true,
      dlig: true,
      salt: false,
      ss01: false,
      vpal: true,
      vhal: true,
      vkrn: true,
    },
    gridSelectedChar: "。",
    pendingDeps: null,
    isDesktop: Boolean(window.pywebview?.api),
    lastExportPath: "",
  };

  const VKRN_GROUP_LABELS = {
    top_top: "闭括号/句读连用（」。 / 。」等）",
    top_bot: "闭开括号相接（」「 / ）（等）",
    top_mid: "句读接居中标点（。！ / 」？等）",
    mid_top: "居中标点接闭括号（！」 / ？」等）",
    bot_bot: "双开括号连用（「（ / 『「等）",
  };

  function escapeHtml(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;",
    }[c]));
  }

  async function api(url, opts = {}) {
    const resp = await fetch(url, opts);
    const data = await resp.json();
    if (!resp.ok || data.ok === false) {
      throw new Error(data.error || `请求失败 (${resp.status})`);
    }
    return data;
  }

  async function postJson(url, body) {
    return api(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  function setStatus(msg, isErr = false) {
    const el = $("rep-status-msg");
    if (!el) return;
    el.textContent = msg;
    el.style.color = isErr ? "#b43c24" : "";
  }

  function notifyTabDirty() {
    const st = state.appState;
    window.dispatchEvent(new CustomEvent("nekotype:tab-dirty", {
      detail: { tab: "repair", dirty: Boolean(st && st.loaded && st.has_unsaved_changes) },
    }));
  }

  async function openFontPicker() {
    if (window.pywebview?.api?.repair_pick_font) {
      state.isDesktop = true;
      const res = await window.pywebview.api.repair_pick_font();
      if (res.cancelled) return;
      if (!res.ok) {
        setStatus(res.error || "打开字体失败", true);
        return;
      }
      onStateUpdated(res);
      setStatus(`已载入「${res.file_name}」并完成体检`);
      return;
    }
    $("rep-file-font").click();
  }

  async function uploadFontFile(file) {
    if (!file) return;
    try {
      setStatus(`正在读取并体检 ${file.name}……`);
      const buf = await file.arrayBuffer();
      const st = await api("/api/repair/font/open", {
        method: "POST",
        headers: { "X-Filename": encodeURIComponent(file.name) },
        body: buf,
      });
      onStateUpdated(st);
      setStatus(`已载入「${st.file_name}」· 所有修改项默认关闭`);
    } catch (err) {
      setStatus(err.message, true);
    }
  }

  async function openFontByPath(path, displayName) {
    try {
      setStatus(`正在读取并体检 ${displayName || path}……`);
      const st = await postJson("/api/repair/font/open", { path });
      onStateUpdated(st);
      setStatus(`已载入「${st.file_name}」· 所有修改项默认关闭`);
    } catch (err) {
      setStatus(err.message, true);
    }
  }

  function onStateUpdated(st) {
    state.appState = st;
    if (st?.loaded) {
      if (!state.selectedId && st.items?.length) {
        state.selectedId = st.items[0].id;
      }
      if (st.presets?.length && !state.previewText) {
        state.previewText = st.presets[0].text;
      }
    }
    renderAll();
    notifyTabDirty();
    if (st?.loaded) refreshPreview();
  }

  function renderAll() {
    const st = state.appState;
    const loaded = Boolean(st && st.loaded);
    $("rep-empty-view").classList.toggle("hidden", loaded);
    $("rep-workspace-view").classList.toggle("hidden", !loaded);
    $("rep-btn-import-recipe").disabled = !loaded;
    $("rep-btn-export-recipe").disabled = !loaded;
    $("rep-btn-export-font").disabled = !loaded;

    const pillBox = $("rep-font-pills");
    if (!loaded) {
      pillBox.innerHTML = '<span class="pill pill-muted">修字台尚未打开字体</span>';
      $("rep-report-strip").innerHTML = '<span class="muted-small">打开字体后显示改动对比与核验状态</span>';
      return;
    }

    const fi = st.font_info || {};
    const isOtf = fi.font_format === "otf";
    const fmt = isOtf ? "OTF (CFF)" : "TTF (glyf)";
    const enabledCount = (st.items || []).filter((it) => it.config?.enabled).length;
    pillBox.innerHTML = `
      <span class="pill"><strong>${escapeHtml(fi.family || st.file_name)}</strong> · ${escapeHtml(fi.subfamily || "Regular")}</span>
      <span class="pill pill-muted">${fmt} · ${fi.num_glyphs || 0} 字形 · v${escapeHtml(fi.font_revision || "")}</span>
      <span class="pill ${fi.has_vmtx ? "pill-ok" : "pill-warn"}">${fi.has_vmtx ? "已有 vmtx" : "无 vmtx"}</span>
      <span class="pill ${enabledCount > 0 ? "pill-ok" : "pill-muted"}">已开启 ${enabledCount} / ${(st.items || []).length} 项</span>
      ${st.has_unsaved_changes ? '<span class="pill pill-dirty">● 有未导出修改</span>' : ""}
    `;

    renderLeftColumn();
    renderRightDetail();
    renderPresetsBar();
    renderBottomReport();
  }

  function renderLeftColumn() {
    const st = state.appState;
    const sty = st.style_info || {};
    const prof = st.profile || "standard";

    const badge = $("rep-style-badge");
    const recLabel = sty.recommended === "handwriting" ? "手写 / 个性体" : "标准印刷体";
    badge.textContent = `体检倾向：${recLabel}`;
    $("rep-style-reason").textContent = sty.reason || "暂无风格识别说明";

    $("rep-prof-standard").classList.toggle("active", prof === "standard");
    $("rep-prof-handwriting").classList.toggle("active", prof === "handwriting");

    const wrap = $("rep-groups-container");
    wrap.innerHTML = "";
    const byGroup = new Map();
    for (const g of st.groups_order || []) byGroup.set(g, []);
    for (const it of st.items || []) {
      if (!byGroup.has(it.group)) byGroup.set(it.group, []);
      byGroup.get(it.group).push(it);
    }

    for (const [grp, items] of byGroup.entries()) {
      if (!items.length) continue;
      const onCnt = items.filter((x) => x.config?.enabled).length;
      const details = document.createElement("details");
      details.className = "rep-group";
      details.open = true;

      const summary = document.createElement("summary");
      summary.className = "rep-group-summary";
      summary.innerHTML = `<span>${escapeHtml(grp)}</span><span class="muted-small">${onCnt}/${items.length} 启用</span>`;
      details.appendChild(summary);

      const box = document.createElement("div");
      box.className = "rep-group-items";
      items.forEach((item) => {
        const row = document.createElement("div");
        row.className = "rep-item-row" + (item.id === state.selectedId ? " selected" : "");
        const fd = item.finding || {};
        let badgeHtml = "";
        if (item.modifies_original_outlines) {
          badgeHtml += '<span class="rep-badge-warn">改原轮廓</span>';
        }
        if (fd.need_fix) {
          badgeHtml += '<span class="rep-badge-need">建议开启</span>';
        } else if (fd.already_exists) {
          badgeHtml += '<span class="rep-badge-exist">已有/免改</span>';
        }
        const depsHtml = item.requires?.length
          ? `<span class="rep-badge-exist">依赖 ${item.requires.length} 项</span>`
          : "";

        row.innerHTML = `
          <div class="rep-item-main">
            <div class="rep-item-title-line">
              <span>${escapeHtml(item.title)}</span>
              ${badgeHtml}
              ${depsHtml}
            </div>
            <div class="rep-item-sub">${escapeHtml(fd.summary || item.what)}</div>
          </div>
          <input class="rep-switch" type="checkbox" ${item.config?.enabled ? "checked" : ""} title="开关此修改项" />
        `;

        row.addEventListener("click", (e) => {
          if (e.target.classList.contains("rep-switch")) return;
          state.selectedId = item.id;
          renderLeftColumn();
          renderRightDetail();
        });

        const sw = row.querySelector(".rep-switch");
        sw.addEventListener("change", async () => {
          await toggleOrPatchItem(item.id, { enabled: sw.checked });
        });

        box.appendChild(row);
      });

      details.appendChild(box);
      wrap.appendChild(details);
    }
  }

  async function toggleOrPatchItem(itemId, patch, autoEnableDeps = false) {
    try {
      setStatus("正在应用修改并重新自检…");
      const res = await postJson("/api/repair/item", {
        item_id: itemId,
        patch,
        auto_enable_deps: autoEnableDeps,
      });
      if (res.needs_deps) {
        state.pendingDeps = { itemId, patch, missingTitles: res.missing_titles || res.missing_deps };
        $("rep-deps-msg").innerHTML = `开启此项需要前置依赖项：<strong>${escapeHtml((res.missing_titles || []).join("、"))}</strong>。是否一起开启？`;
        $("rep-modal-deps").classList.remove("hidden");
        renderLeftColumn(); // 还原 checkbox 直到用户确认
        setStatus("等待确认依赖项…");
        return;
      }
      onStateUpdated(res);
      setStatus("已更新修改项并刷新改动核验");
    } catch (err) {
      setStatus(err.message, true);
      renderLeftColumn();
    }
  }

  function renderRightDetail() {
    const st = state.appState;
    const item = (st.items || []).find((x) => x.id === state.selectedId) || st.items?.[0];
    const box = $("rep-detail-panel");
    if (!item) {
      box.innerHTML = '<div class="muted-empty">点击左侧任意修改项查看详情与参数</div>';
      return;
    }

    const cfg = item.config || {};
    const fd = item.finding || {};
    const riskCls = item.modifies_original_outlines ? "rep-badge-warn" : "pill-muted";

    box.innerHTML = `
      <div class="rep-detail-meta">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <strong style="font-size:14px;">${escapeHtml(item.title)}</strong>
          <span class="pill ${riskCls}">风险：${escapeHtml(item.risk)}</span>
        </div>
        <div class="rep-detail-block"><strong>做什么：</strong>${escapeHtml(item.what)}</div>
        <div class="rep-detail-block"><strong>为什么：</strong>${escapeHtml(item.why)}</div>
        <div class="rep-detail-block"><strong>体检结果：</strong>${escapeHtml(fd.summary || "-")}</div>
        <div id="rep-item-params" class="rep-param-group"></div>
      </div>
    `;

    const paramBox = $("rep-item-params");
    renderItemParams(item, cfg, paramBox);
  }

  function renderItemParams(item, cfg, host) {
    const id = item.id;
    const applyPatch = (patch) => toggleOrPatchItem(id, patch, true);

    if (id === "vm.tsb") {
      host.innerHTML = `
        <label class="muted-small">纵排原点计算模式：</label>
        <select id="rep-p-tsb-mode" class="search-input" style="margin:0;">
          <option value="hhea_mid">hhea 上下极值中点（标准字体推荐）</option>
          <option value="ink_center">常用汉字墨迹几何中心（手写字体推荐）</option>
          <option value="vorg">跟随已有 VORG / vhea 原点</option>
        </select>
        <label class="muted-small">修改范围：</label>
        <select id="rep-p-tsb-scope" class="search-input" style="margin:0;">
          <option value="abnormal">仅修复偏离异常的字形</option>
          <option value="all">重算全部既有字形</option>
        </select>
      `;
      $("rep-p-tsb-mode").value = cfg.baseline_mode || "hhea_mid";
      $("rep-p-tsb-scope").value = cfg.scope || "abnormal";
      $("rep-p-tsb-mode").addEventListener("change", (e) => applyPatch({ baseline_mode: e.target.value }));
      $("rep-p-tsb-scope").addEventListener("change", (e) => applyPatch({ scope: e.target.value }));
      return;
    }

    if (id === "vm.linegap") {
      host.innerHTML = `
        <div class="slider-row">
          <label class="slider-label">目标 lineGap</label>
          <input id="rep-p-linegap" class="num-input" type="number" min="0" max="500" step="10" value="${Number(cfg.target ?? 0)}" />
        </div>
      `;
      $("rep-p-linegap").addEventListener("change", (e) => applyPatch({ target: Number(e.target.value) || 0 }));
      return;
    }

    if (id === "gp.vpal" || id === "gp.vhal") {
      const val = Number(cfg.strength ?? (id === "gp.vpal" ? 0.25 : 0.7));
      host.innerHTML = `
        <div class="slider-row">
          <label class="slider-label">紧排强度</label>
          <input id="rep-p-strength" type="range" min="0" max="1" step="0.05" value="${val}" />
          <span class="muted-small" id="rep-p-strength-val">${val.toFixed(2)}</span>
        </div>
      `;
      const sl = $("rep-p-strength");
      sl.addEventListener("input", () => { $("rep-p-strength-val").textContent = Number(sl.value).toFixed(2); });
      sl.addEventListener("change", () => applyPatch({ strength: Number(sl.value) }));
      return;
    }

    if (id === "gp.vkrn") {
      const val = Number(cfg.strength ?? 0.65);
      const groups = cfg.groups || {};
      host.innerHTML = `
        <div class="slider-row">
          <label class="slider-label">紧排强度</label>
          <input id="rep-p-vkrn-str" type="range" min="0.1" max="1" step="0.05" value="${val}" />
          <span class="muted-small">${val.toFixed(2)}</span>
        </div>
        <div class="muted-small">按组合类型开关：</div>
        <div id="rep-p-vkrn-groups" style="display:flex;flex-direction:column;gap:4px;"></div>
      `;
      $("rep-p-vkrn-str").addEventListener("change", (e) => applyPatch({ strength: Number(e.target.value) }));
      const gb = $("rep-p-vkrn-groups");
      Object.entries(VKRN_GROUP_LABELS).forEach(([k, label]) => {
        const chk = document.createElement("label");
        chk.className = "check-inline";
        const checked = groups[k] !== false;
        chk.innerHTML = `<input type="checkbox" ${checked ? "checked" : ""} /><span>${escapeHtml(label)}</span>`;
        chk.querySelector("input").addEventListener("change", (e) => {
          const next = { ...(cfg.groups || {}), [k]: e.target.checked };
          applyPatch({ groups: next });
        });
        gb.appendChild(chk);
      });
      return;
    }

    if (id === "pu.h_pos") {
      const tol = Number(cfg.tolerance ?? 20);
      const charsCfg = cfg.chars || {};
      const affected = item.finding?.affected_chars || [];
      host.innerHTML = `
        <div class="slider-row">
          <label class="slider-label">偏离容差</label>
          <input id="rep-p-htol" type="range" min="0" max="120" step="5" value="${tol}" />
          <span class="muted-small">${tol}u</span>
        </div>
        <div class="muted-small">逐字参与校正开关（不勾选则保持原字位置不动）：</div>
        <div id="rep-p-hchars" class="rep-punct-chars-list"></div>
      `;
      $("rep-p-htol").addEventListener("change", (e) => applyPatch({ tolerance: Number(e.target.value) }));
      const list = $("rep-p-hchars");
      const allPunct = (affected.length ? affected : (state.appState.punct_chars || []));
      allPunct.forEach((ch) => {
        const on = charsCfg[ch] !== false;
        const lbl = document.createElement("label");
        lbl.className = "rep-combo-chip";
        lbl.innerHTML = `<input type="checkbox" ${on ? "checked" : ""} /><span>${escapeHtml(ch)}</span>`;
        lbl.querySelector("input").addEventListener("change", (e) => {
          const next = { ...(cfg.chars || {}), [ch]: e.target.checked };
          applyPatch({ chars: next });
        });
        list.appendChild(lbl);
      });
      return;
    }

    if (id === "pu.v_gen") {
      host.innerHTML = `
        <label class="check-inline">
          <input id="rep-p-vgen-noscale" type="checkbox" ${cfg.handwriting_no_scale ? "checked" : ""} />
          <span>手写体不压缩缩放（仅刚体旋转与平移）</span>
        </label>
      `;
      $("rep-p-vgen-noscale").addEventListener("change", (e) => applyPatch({ handwriting_no_scale: e.target.checked }));
      return;
    }

    if (id === "pu.grid") {
      const ov = cfg.h_overrides || {};
      const puncts = state.appState.punct_chars || ["。", "、", "，", "．", "「", "」", "『", "』", "（", "）", "：", "；", "！", "？"];
      const slotLabels = state.appState.slot_labels || {
        tl: "左上", tc: "正上", tr: "右上",
        ml: "正左", mc: "正中", mr: "正右",
        bl: "左下", bc: "正下", br: "右下",
      };
      if (!puncts.includes(state.gridSelectedChar)) state.gridSelectedChar = puncts[0] || "。";
      const curSlot = ov[state.gridSelectedChar] || "";
      host.innerHTML = `
        <label class="muted-small">选择要手动指定位置的标点：</label>
        <select id="rep-p-grid-char" class="search-input" style="margin:0;"></select>
        <div class="rep-grid9" id="rep-p-grid9"></div>
        <button id="rep-p-grid-clear" class="btn btn-ghost btn-sm" style="margin-top:4px;">清除该标点的九宫格指定</button>
      `;
      const sel = $("rep-p-grid-char");
      puncts.forEach((ch) => {
        const opt = document.createElement("option");
        opt.value = ch;
        opt.textContent = ov[ch] ? `${ch}（已设为 ${slotLabels[ov[ch]] || ov[ch]}）` : ch;
        sel.appendChild(opt);
      });
      sel.value = state.gridSelectedChar;
      sel.addEventListener("change", (e) => {
        state.gridSelectedChar = e.target.value;
        renderRightDetail();
      });

      const g9 = $("rep-p-grid9");
      ["tl", "tc", "tr", "ml", "mc", "mr", "bl", "bc", "br"].forEach((s) => {
        const b = document.createElement("button");
        b.className = "rep-grid9-btn" + (curSlot === s ? " active" : "");
        b.textContent = slotLabels[s] || s;
        b.addEventListener("click", () => {
          const next = { ...ov, [state.gridSelectedChar]: s };
          applyPatch({ h_overrides: next });
        });
        g9.appendChild(b);
      });

      $("rep-p-grid-clear").addEventListener("click", () => {
        const next = { ...ov };
        delete next[state.gridSelectedChar];
        applyPatch({ h_overrides: next });
      });
      return;
    }

    if (id === "lg.exclaim") {
      const allCombos = state.appState.exclaim_combos || [];
      const activeSet = new Set(cfg.combos || []);
      host.innerHTML = `
        <label class="check-inline">
          <input id="rep-p-lgcomp" type="checkbox" ${cfg.compensate_stroke ? "checked" : ""} />
          <span>横压后自动笔画粗细补偿（标准体推荐）</span>
        </label>
        <div class="slider-row">
          <label class="slider-label">手写随机抖动</label>
          <input id="rep-p-lgjit" type="range" min="0" max="0.6" step="0.02" value="${Number(cfg.jitter ?? 0)}" />
          <span class="muted-small">${Number(cfg.jitter ?? 0).toFixed(2)}</span>
        </div>
        <div class="muted-small">15 组连字组合（可单独勾选）：</div>
        <div id="rep-p-combos" class="rep-combo-grid"></div>
      `;
      $("rep-p-lgcomp").addEventListener("change", (e) => applyPatch({ compensate_stroke: e.target.checked }));
      $("rep-p-lgjit").addEventListener("change", (e) => applyPatch({ jitter: Number(e.target.value) }));
      const cb = $("rep-p-combos");
      allCombos.forEach((combo) => {
        const chip = document.createElement("label");
        chip.className = "rep-combo-chip";
        chip.innerHTML = `<input type="checkbox" ${activeSet.has(combo) ? "checked" : ""} /><span>${escapeHtml(combo)}</span>`;
        chip.querySelector("input").addEventListener("change", (e) => {
          const next = new Set(cfg.combos || []);
          if (e.target.checked) next.add(combo);
          else next.delete(combo);
          applyPatch({ combos: allCombos.filter((x) => next.has(x)) });
        });
        cb.appendChild(chip);
      });
      return;
    }

    if (id === "lg.slant") {
      const deg = Number(cfg.slant_deg ?? 12);
      host.innerHTML = `
        <div class="slider-row">
          <label class="slider-label">旋转倾角</label>
          <input id="rep-p-slantdeg" type="range" min="4" max="24" step="1" value="${deg}" />
          <span class="muted-small">${deg}°</span>
        </div>
      `;
      $("rep-p-slantdeg").addEventListener("change", (e) => applyPatch({ slant_deg: Number(e.target.value) }));
      return;
    }

    if (id === "nm.rename") {
      host.innerHTML = `
        <label class="muted-small">命名策略：</label>
        <select id="rep-p-bump" class="search-input" style="margin:0;">
          <option value="minor">原名 + 递增小版本号 (+0.001)</option>
          <option value="major">原名 + 递增主版本号 (+0.1)</option>
          <option value="custom">使用自定义字体族名</option>
        </select>
        <input id="rep-p-customfam" class="search-input" type="text" placeholder="自定义家族名（选自定义或留空自动）" value="${escapeHtml(cfg.custom_family || "")}" />
        <label class="check-inline">
          <input id="rep-p-dropja" type="checkbox" ${cfg.drop_ja !== false ? "checked" : ""} />
          <span>同时清理日语 nameID（0x0411）</span>
        </label>
        <label class="check-inline">
          <input id="rep-p-credit" type="checkbox" ${cfg.include_credit ? "checked" : ""} />
          <span>在说明中附带野猫字台署名</span>
        </label>
      `;
      $("rep-p-bump").value = cfg.bump_mode || "minor";
      $("rep-p-bump").addEventListener("change", (e) => applyPatch({ bump_mode: e.target.value }));
      $("rep-p-customfam").addEventListener("change", (e) => applyPatch({ custom_family: e.target.value.trim() }));
      $("rep-p-dropja").addEventListener("change", (e) => applyPatch({ drop_ja: e.target.checked }));
      $("rep-p-credit").addEventListener("change", (e) => applyPatch({ include_credit: e.target.checked }));
    }
  }

  function renderPresetsBar() {
    const st = state.appState;
    const box = $("rep-presets-row");
    box.innerHTML = "";
    (st.presets || []).forEach((p) => {
      const b = document.createElement("button");
      b.className = "btn btn-secondary btn-sm" + (state.previewText === p.text ? " active" : "");
      b.textContent = p.label;
      b.addEventListener("click", () => {
        state.previewText = p.text;
        $("rep-custom-text").value = p.text;
        renderPresetsBar();
        refreshPreview();
      });
      box.appendChild(b);
    });
    if (!$("rep-custom-text").value) {
      $("rep-custom-text").value = state.previewText;
    }
  }

  async function refreshPreview() {
    if (!state.appState?.loaded) return;
    try {
      const data = await postJson("/api/repair/preview", {
        text: state.previewText,
        direction: state.direction,
        features: state.previewFeatures,
      });
      renderSvgPane($("rep-svg-before"), data.before, "原字体");
      renderSvgPane($("rep-svg-after"), data.after, "修整后");
    } catch (err) {
      setStatus(err.message, true);
      const errHtml = `<div class="muted-empty">预览加载失败：${escapeHtml(err.message)}</div>`;
      $("rep-svg-before").innerHTML = errHtml;
      $("rep-svg-after").innerHTML = errHtml;
    }
  }

  function renderSvgPane(container, layout, label) {
    if (!layout || !layout.items) {
      container.classList.remove("is-horiz");
      container.innerHTML = '<div class="muted-empty">暂无预览</div>';
      return;
    }
    const upem = layout.upem || 1000;
    const vertOrigin = layout.vert_origin_y ?? 880;
    const pad = 40;

    if (layout.direction === "horizontal") {
      container.classList.add("is-horiz");
      const vbX = -pad;
      const vbY = -(vertOrigin + pad);
      const vbW = Math.max(upem, layout.width) + pad * 2;
      const vbH = upem + pad * 2;
      const cellPx = 42;
      const scale = cellPx / upem;
      const svgW = Math.max(64, Math.round(vbW * scale));
      const svgH = Math.max(54, Math.round(vbH * scale));
      const parts = layout.items.map((it) => {
        const hi = it.is_new || (it.features && it.features.length > 0);
        const stroke = hi ? "#2e7d32" : "#dfd5c3";
        const fill = hi ? "#144d19" : "#1f1c18";
        const fallback = (!it.d && it.char && it.char.trim())
          ? `<text x="${it.ox + it.box_w * 0.5}" y="${-vertOrigin + upem * 0.62}" text-anchor="middle" font-size="${Math.round(upem * 0.52)}" fill="#b5ab99">${escapeHtml(it.char)}</text>`
          : "";
        return `
          <rect x="${it.ox}" y="${-vertOrigin}" width="${it.box_w}" height="${upem}" fill="none" stroke="${stroke}" stroke-dasharray="${hi ? "none" : "18 14"}" stroke-width="${hi ? 12 : 6}" />
          ${fallback}
          <g transform="translate(${it.ox}, 0) scale(1, -1)">
            <path d="${escapeHtml(it.d || "")}" fill="${fill}" />
          </g>
        `;
      }).join("");
      container.innerHTML = `<svg width="${svgW}" height="${svgH}" style="width:${svgW}px;height:${svgH}px;flex:0 0 auto;" viewBox="${vbX} ${vbY} ${vbW} ${vbH}" preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg">${parts}</svg>`;
      return;
    }

    // 竖排模式
    container.classList.remove("is-horiz");
    const vbX = -pad;
    const vbY = -pad;
    const vbW = Math.max(upem, layout.width) + pad * 2;
    const vbH = Math.max(upem, layout.height) + pad * 2;
    const cellPx = 46;
    const scale = cellPx / upem;
    const svgW = Math.max(56, Math.round(vbW * scale));
    const svgH = Math.max(64, Math.round(vbH * scale));
    const parts = layout.items.map((it) => {
      const hi = it.is_new || (it.features && it.features.length > 0);
      const stroke = hi ? "#2e7d32" : "#dfd5c3";
      const fill = hi ? "#144d19" : "#1f1c18";
      const originY = it.oy + vertOrigin - (it.yp || 0);
      const fallback = (!it.d && it.char && it.char.trim())
        ? `<text x="${it.box_w * 0.5}" y="${it.oy + it.adv * 0.66}" text-anchor="middle" font-size="${Math.round(upem * 0.52)}" fill="#b5ab99">${escapeHtml(it.char)}</text>`
        : "";
      return `
        <rect x="0" y="${it.oy}" width="${it.box_w}" height="${it.adv}" fill="none" stroke="${stroke}" stroke-dasharray="${hi ? "none" : "18 14"}" stroke-width="${hi ? 12 : 6}" />
        ${fallback}
        <g transform="translate(${it.ox}, ${originY}) scale(1, -1)">
          <path d="${escapeHtml(it.d || "")}" fill="${fill}" />
        </g>
      `;
    }).join("");
    container.innerHTML = `<svg width="${svgW}" height="${svgH}" style="width:${svgW}px;height:${svgH}px;flex:0 0 auto;" viewBox="${vbX} ${vbY} ${vbW} ${vbH}" preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg">${parts}</svg>`;
  }

  function renderBottomReport() {
    const rep = state.appState?.report;
    const strip = $("rep-report-strip");
    if (!rep) {
      strip.innerHTML = '<span class="muted-small">暂无对比报告</span>';
      return;
    }
    const v = rep.verify || {};
    const c = rep.counts || {};
    const tbls = rep.tables || {};
    const changedTbl = [...(tbls.added || []), ...(tbls.changed || [])].join(" / ") || "无";
    const untouchedCnt = (tbls.untouched || []).length;

    strip.innerHTML = `
      <span class="pill ${v.passed ? "pill-ok" : "pill-danger"}">${v.passed ? "✓ 范围核验通过" : "✗ 核验越界"}</span>
      <span class="muted-small">改动表：<strong>${escapeHtml(changedTbl)}</strong> · 原封不动表：<strong>${untouchedCnt} 张</strong></span>
      <span class="muted-small">新增字形 ${c.added_glyphs || 0} · 改原轮廓 ${c.modified_glyphs || 0} · tsb ${c.changed_tsb || 0}</span>
      <button id="rep-btn-show-report" class="btn btn-ghost btn-sm">查看详细报告</button>
    `;
    $("rep-btn-show-report").addEventListener("click", openReportModal);

    const exportBtn = $("rep-btn-export-font");
    exportBtn.disabled = !v.passed;
    exportBtn.title = v.passed ? "改动范围核验通过，可以安全导出" : (v.errors?.[0] || "核验未通过");
  }

  function openReportModal() {
    const rep = state.appState?.report;
    if (!rep) return;
    const v = rep.verify || {};
    const tbls = rep.tables || {};
    const body = $("rep-report-modal-body");

    const errsHtml = (v.errors && v.errors.length)
      ? `<div class="export-error-box">${v.errors.map((e) => `<div>• ${escapeHtml(e)}</div>`).join("")}</div>`
      : "";

    const groupsHtml = (rep.groups || []).map((g) => `
      <div class="rep-report-group-card">
        <h4>${escapeHtml(g.group)}</h4>
        ${(g.items || []).map((it) => `
          <div class="rep-report-row">
            <span>${it.enabled ? "☑" : "☐"} <strong>${escapeHtml(it.title)}</strong></span>
            <span class="muted-small">${escapeHtml(it.explain)}</span>
          </div>
        `).join("")}
      </div>
    `).join("");

    body.innerHTML = `
      <div style="margin-bottom:8px;font-size:12.5px;">
        <strong>核验结论：</strong>${escapeHtml(v.summary || "")}（SFNT 校验和：${v.sfnt_checksum_ok ? "通过 ✓" : "异常 ✗"}）<br/>
        <strong>新增/改动表：</strong>${escapeHtml([...(tbls.added || []), ...(tbls.changed || [])].join(", ") || "无")}<br/>
        <strong>原封不动表：</strong>${escapeHtml((tbls.untouched || []).join(", ") || "无")}
      </div>
      ${errsHtml}
      <div class="rep-report-groups">${groupsHtml}</div>
    `;
    $("rep-modal-report").classList.remove("hidden");
  }

  async function doExportFont() {
    try {
      if (window.pywebview?.api?.repair_save_font) {
        state.isDesktop = true;
        setStatus("请在保存框中选择导出路径…");
        const res = await window.pywebview.api.repair_save_font(true);
        if (res.cancelled) {
          setStatus("你取消了保存，修改仍保留在当前工程中");
          return;
        }
        if (!res.ok) throw new Error(res.error || "导出失败");
        state.lastExportPath = res.font_path;
        const latest = await api("/api/repair/state");
        onStateUpdated(latest);
        showExportSuccess(res.font_path, res.recipe_path, false);
        setStatus(`✓ 已导出修整字体：${res.font_path}`);
        return;
      }

      const resp = await fetch("/api/repair/export?kind=font");
      if (!resp.ok) {
        let msg = `导出失败 (${resp.status})`;
        try {
          const j = await resp.json();
          if (j.error) msg = j.error;
        } catch {}
        throw new Error(msg);
      }
      const blob = await resp.blob();
      const stem = (state.appState?.file_name || "repaired").replace(/\.(ttf|otf)$/i, "");
      const ext = state.appState?.font_info?.font_format === "otf" ? ".otf" : ".ttf";
      const dlName = state.appState?.any_enabled ? `${stem}_整修${ext}` : `${stem}${ext}`;
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = dlName;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      const latest = await api("/api/repair/state");
      onStateUpdated(latest);
      showExportSuccess(dlName, "", true);
      setStatus(`✓ 已下载修整字体：${dlName}`);
    } catch (err) {
      setStatus(`导出失败：${err.message}`, true);
    }
  }

  function showExportSuccess(fontPathOrName, recipePath, isBrowser) {
    const sum = $("export-done-summary");
    if (sum) {
      sum.innerHTML = isBrowser
        ? `<div>已触发浏览器下载修整字体：<strong>${escapeHtml(fontPathOrName)}</strong>（已通过改动范围核验与 SFNT 校验和检查）。</div>`
        : `<div>已保存修整字体到：<code>${escapeHtml(fontPathOrName)}</code></div>` +
          (recipePath ? `<div class="muted-small" style="margin-top:4px;">配套修字配方：<code>${escapeHtml(recipePath)}</code></div>` : "");
    }
    const revBtn = $("btn-reveal-exported");
    if (revBtn) {
      const canRev = Boolean(!isBrowser && fontPathOrName && window.pywebview?.api?.reveal_file);
      revBtn.classList.toggle("hidden", !canRev);
      revBtn.dataset.path = fontPathOrName || "";
    }
    $("modal-export-done").classList.remove("hidden");
  }

  function bindEvents() {
    $("rep-btn-open-font").addEventListener("click", openFontPicker);
    $("rep-btn-empty-open").addEventListener("click", openFontPicker);
    $("rep-file-font").addEventListener("change", (e) => {
      const f = e.target.files?.[0];
      if (f) uploadFontFile(f);
      e.target.value = "";
    });

    const loadDemo = async () => {
      try {
        setStatus("正在载入内置示例字体并体检…");
        const st = await postJson("/api/repair/font/open", { demo: true });
        onStateUpdated(st);
        setStatus("已载入内置演示字体（默认全部关闭）");
      } catch (err) {
        setStatus(err.message, true);
      }
    };
    $("rep-btn-empty-demo").addEventListener("click", loadDemo);

    const openSys = () => {
      if (window.NekoShellOpenSysFonts) window.NekoShellOpenSysFonts("repair");
    };
    $("rep-btn-sys-fonts").addEventListener("click", openSys);
    $("rep-btn-empty-sys").addEventListener("click", openSys);

    $("rep-prof-standard").addEventListener("click", async () => {
      const st = await postJson("/api/repair/profile", { profile: "standard" });
      onStateUpdated(st);
      setStatus("已切换参数推荐：标准字体（已开启项开关不受影响）");
    });
    $("rep-prof-handwriting").addEventListener("click", async () => {
      const st = await postJson("/api/repair/profile", { profile: "handwriting" });
      onStateUpdated(st);
      setStatus("已切换参数推荐：手写字体（已开启项开关不受影响）");
    });

    $("rep-btn-apply-rec").addEventListener("click", async () => {
      const st = await postJson("/api/repair/apply-recommended", {});
      onStateUpdated(st);
      setStatus("已根据字体体检结果与风格开启安全推荐项");
    });

    $("rep-btn-reset-all").addEventListener("click", async () => {
      const st = await postJson("/api/repair/reset", {});
      onStateUpdated(st);
      setStatus("已恢复全部修改项为默认关闭（与原字体逐字节一致）");
    });

    // 预览控制
    $("rep-dir-vert").addEventListener("click", () => {
      state.direction = "vertical";
      $("rep-dir-vert").classList.add("active");
      $("rep-dir-horiz").classList.remove("active");
      refreshPreview();
    });
    $("rep-dir-horiz").addEventListener("click", () => {
      state.direction = "horizontal";
      $("rep-dir-horiz").classList.add("active");
      $("rep-dir-vert").classList.remove("active");
      refreshPreview();
    });
    $("rep-btn-preview-apply").addEventListener("click", () => {
      state.previewText = $("rep-custom-text").value || "「你好，世界。」";
      renderPresetsBar();
      refreshPreview();
    });
    $("rep-custom-text").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        state.previewText = $("rep-custom-text").value || "「你好，世界。」";
        renderPresetsBar();
        refreshPreview();
      }
    });

    document.querySelectorAll(".rep-feat-toggle").forEach((chk) => {
      chk.addEventListener("change", () => {
        const tag = chk.dataset.feat;
        state.previewFeatures[tag] = chk.checked;
        if (tag === "salt") {
          state.previewFeatures.ss01 = chk.checked;
        }
        refreshPreview();
      });
    });

    // 依赖弹窗
    $("rep-btn-deps-confirm").addEventListener("click", async () => {
      $("rep-modal-deps").classList.add("hidden");
      const pend = state.pendingDeps;
      state.pendingDeps = null;
      if (pend) await toggleOrPatchItem(pend.itemId, pend.patch, true);
    });
    $("rep-btn-deps-cancel").addEventListener("click", () => {
      $("rep-modal-deps").classList.add("hidden");
      state.pendingDeps = null;
    });

    // 配方导入导出 & 字体导出
    $("rep-btn-import-recipe").addEventListener("click", async () => {
      if (window.pywebview?.api?.repair_pick_recipe) {
        const res = await window.pywebview.api.repair_pick_recipe();
        if (!res.cancelled && res.ok) {
          onStateUpdated(res);
          setStatus(`已导入修字台配方：${res.path}`);
        } else if (!res.cancelled && res.error) {
          setStatus(res.error, true);
        }
        return;
      }
      $("rep-file-recipe").click();
    });

    $("rep-file-recipe").addEventListener("change", async (e) => {
      const f = e.target.files?.[0];
      e.target.value = "";
      if (!f) return;
      try {
        const txt = await f.text();
        const st = await postJson("/api/repair/recipe/import", { recipe_json: txt });
        onStateUpdated(st);
        setStatus(`已导入配方：${f.name}`);
      } catch (err) {
        setStatus(err.message, true);
      }
    });

    $("rep-btn-export-recipe").addEventListener("click", async () => {
      if (window.pywebview?.api?.repair_save_recipe) {
        const res = await window.pywebview.api.repair_save_recipe();
        if (res.ok && !res.cancelled) setStatus(`已保存修字配方：${res.path}`);
        return;
      }
      const a = document.createElement("a");
      a.href = "/api/repair/export?kind=recipe";
      a.click();
    });

    $("rep-btn-export-font").addEventListener("click", doExportFont);

    window.NekoRepair = {
      openDroppedFile: uploadFontFile,
      openFontByPath,
    };
  }

  async function init() {
    bindEvents();
    try {
      const st = await api("/api/repair/state");
      onStateUpdated(st);
    } catch {}
  }

  init();
})();
