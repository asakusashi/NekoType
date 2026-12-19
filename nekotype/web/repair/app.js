/* 野猫修字台前端逻辑（与拼字台完全隔离，统一通过 /api/repair/* 与后端通信）
 * 已完成：
 * - P9 局部 DOM 刷新（保持右侧控件滚动与输入焦点）
 * - B3 简洁核验状态圆点（⏳ 核验中 / ✓ 已通过 / ✗ 核验未通过）与后台防抖轮询
 * - U1 乐观更新开关与并发请求序号淘汰
 * - U2 卡片内联依赖提示条
 * - U3 级联关闭提示条 + 一键撤销；U4 撤销/重做与 ⌘Z/⌘⇧Z
 * - U5 滑块本地即时微调显示，松手提交；数字框回车提交
 * - U6 高亮受影响字符 + 「只看这一项」独立预览；U7 选中自动切换示例句
 * - U8 左栏按 建议修 -> 可选 -> 无需修 排序，默认折叠无需修项
 * - U9 底栏一行摘要，点击展开详细报告；U10 风格参数变化反馈 & 容差可调
 * - U11 「采用推荐设置」先弹清单确认；U12 按 sha256 自动保存恢复
 * - U13 导出成功后支持「在拼字台中打开此文件」；U14 键盘 ↑↓ / 空格 / ⌘E
 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const AUTOSAVE_PREFIX = "nekotype_repair_autosave_v1:";

  const state = {
    appState: null,
    selectedId: null,
    detailRenderedId: null,
    direction: "vertical",
    previewText: "「你好，世界。」他说：真的吗？",
    customTextLocked: false,
    soloMode: false,
    previewFeatures: {
      vert: true, liga: true, dlig: true, salt: false, ss01: false,
      vpal: true, vhal: true, vkrn: true,
    },
    gridSelectedChar: "。",
    inlineDeps: null,       // { itemId, patch, missingTitles }
    expandedNoNeedGroups: new Set(),
    pendingItems: new Set(), // U1 正在等待后端返回的项 ID
    reqSeq: 0,
    verifyPollTimer: null,
    pendingAutosave: null,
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

  // ===== U12 按字体哈希自动保存 =====
  function saveAutosave(st) {
    if (!st?.loaded || !st.font_info?.sha256) return;
    const key = AUTOSAVE_PREFIX + st.font_info.sha256;
    if (!st.any_enabled) {
      try { localStorage.removeItem(key); } catch {}
      return;
    }
    const itemsMap = {};
    (st.items || []).forEach((it) => { itemsMap[it.id] = it.config; });
    const payload = {
      schema: "nekotype.repair.v1",
      profile: st.profile,
      tolerance: st.tolerance,
      items: itemsMap,
      saved_at: Date.now(),
    };
    try { localStorage.setItem(key, JSON.stringify(payload)); } catch {}
  }

  function checkAutosave(st) {
    const banner = $("rep-autosave-banner");
    if (!st?.loaded || !st.font_info?.sha256 || st.any_enabled) {
      banner.classList.add("hidden");
      state.pendingAutosave = null;
      return;
    }
    try {
      const raw = localStorage.getItem(AUTOSAVE_PREFIX + st.font_info.sha256);
      if (!raw) {
        banner.classList.add("hidden");
        return;
      }
      const parsed = JSON.parse(raw);
      const cnt = Object.values(parsed.items || {}).filter((x) => x?.enabled).length;
      if (cnt > 0) {
        state.pendingAutosave = raw;
        $("rep-autosave-text").textContent = `检测到上次在「${st.file_name}」保存的 ${cnt} 项修字配置，是否恢复？`;
        banner.classList.remove("hidden");
      } else {
        banner.classList.add("hidden");
      }
    } catch {
      banner.classList.add("hidden");
    }
  }

  // ===== B3 后台完整核验轻量轮询 =====
  function scheduleVerifyPoll(st) {
    if (state.verifyPollTimer) {
      clearTimeout(state.verifyPollTimer);
      state.verifyPollTimer = null;
    }
    if (!st?.loaded) return;
    if (st.verify_status === "pending" || st.verify_status === "running") {
      state.verifyPollTimer = setTimeout(async () => {
        try {
          const latest = await api("/api/repair/state");
          if (!state.appState || latest.version >= state.appState.version) {
            state.appState = latest;
            renderHeaderPills();
            renderBottomReport();
            scheduleVerifyPoll(latest);
          }
        } catch {
          if (state.appState?.version !== st.version) return;
          const retry = (st.retry || 0) + 1;
          if (retry <= 3) scheduleVerifyPoll({...st, retry});
          else setStatus("暂未收到核验结果，请点报告重新检查。修改仍保留。", true);
        }
      }, 500);
    }
  }

  // ===== 载入字体 =====
  async function openFontPicker() {
    if (window.pywebview?.api?.repair_pick_font) {
      state.isDesktop = true;
      const res = await window.pywebview.api.repair_pick_font();
      if (res.cancelled) return;
      if (!res.ok) {
        setStatus(res.error || "打开字体失败", true);
        return;
      }
      onFontLoaded(res);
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
      onFontLoaded(st);
    } catch (err) {
      setStatus(err.message, true);
    }
  }

  async function openFontByPath(path, displayName) {
    try {
      setStatus(`正在读取并体检 ${displayName || path}……`);
      const st = await postJson("/api/repair/font/open", { path });
      onFontLoaded(st);
    } catch (err) {
      setStatus(err.message, true);
    }
  }

  function onFontLoaded(st) {
    clearTimeout(typingTimer);
    lineResult = null;
    state.soloMode = false;
    $("rep-chk-solo").checked = false;
    state.previewText = "「你好，世界。」他说：真的吗？";
    $("rep-custom-text").value = state.previewText;
    state.selectedId = st?.items?.[0]?.id || null;
    state.detailRenderedId = null;
    state.customTextLocked = false;
    state.inlineDeps = null;
    state.expandedNoNeedGroups.clear();
    $("rep-style-changed-msg").classList.add("hidden");
    $("rep-cascade-banner").classList.add("hidden");
    onStateUpdated(st, { rebuildDetail: true, refreshPrev: true });
    checkAutosave(st);
    setStatus(`已载入「${st.file_name}」（耗时 ${st.last_build_ms || 0} ms）· 所有修改项默认关闭`);
  }

  // P9 局部刷新协调器：只更新变化区域，避免打断右栏输入焦点与滚动
  function onStateUpdated(st, opts = {}) {
    $("rep-summary").classList.add("hidden");
    state.appState = st;
    const loaded = Boolean(st && st.loaded);
    $("rep-empty-view").classList.toggle("hidden", loaded);
    $("rep-workspace-view").classList.toggle("hidden", !loaded);
    $("rep-btn-import-recipe").disabled = !loaded;
    $("rep-btn-export-recipe").disabled = !loaded;
    $("rep-btn-export-font").disabled = !loaded;
    $("rep-btn-undo").disabled = !loaded || !st.can_undo;
    $("rep-btn-redo").disabled = !loaded || !st.can_redo;

    if (!loaded) {
      renderHeaderPills();
      $("rep-report-strip").innerHTML = '<span class="muted-small">打开字体后显示改动对比与核验状态</span>';
      return;
    }

    if (!state.selectedId && st.items?.length) {
      state.selectedId = st.items[0].id;
    }
    const tolInp = $("rep-tolerance-input");
    if (tolInp && document.activeElement !== tolInp) {
      tolInp.value = String(st.tolerance ?? 20);
    }

    renderHeaderPills();
    renderLeftColumn();
    if (opts.rebuildDetail || state.detailRenderedId !== state.selectedId) {
      renderRightDetail();
    } else {
      syncRightDetailMetaOnly();
    }
    renderPresetsBar();
    renderBottomReport();
    notifyTabDirty();
    saveAutosave(st);
    scheduleVerifyPoll(st);
    if (opts.refreshPrev !== false) refreshPreview();
  }

  function renderHeaderPills() {
    const st = state.appState;
    const pillBox = $("rep-font-pills");
    if (!st?.loaded) {
      pillBox.innerHTML = '<span class="pill pill-muted">修字台尚未打开字体</span>';
      return;
    }
    const fi = st.font_info || {};
    const fmt = fi.font_format === "otf" ? "OTF (CFF)" : "TTF (glyf)";
    const enabledCount = (st.items || []).filter((it) => it.config?.enabled).length;
    pillBox.innerHTML = `
      <span class="pill"><strong>${escapeHtml(fi.family || st.file_name)}</strong> · ${escapeHtml(fi.subfamily || "Regular")}</span>
      <span class="pill pill-muted">${fmt} · ${fi.num_glyphs || 0} 字形 · v${escapeHtml(fi.font_revision || "")}</span>
      <span class="pill ${fi.has_vmtx ? "pill-ok" : "pill-warn"}">${fi.has_vmtx ? "已有 vmtx" : "无 vmtx"}</span>
      <span class="pill ${enabledCount > 0 ? "pill-ok" : "pill-muted"}">已开启 ${enabledCount} / ${(st.items || []).length} 项</span>
      ${st.has_unsaved_changes ? '<span class="pill pill-dirty">● 有未导出修改</span>' : ""}
    `;
  }

  function _itemPriority(it) {
    if (it.finding?.need_fix || it.config?.enabled) return 0; // 建议修 / 已启用
    if (it.finding?.already_exists && !it.finding?.need_fix) return 2; // 无需修
    return 1; // 可选
  }

  let typingTimer;
  let lineResult = null;
  let previewSeq = 0;
  const favoritesKey = "nekotype.guide.effects.v1";
  function renderGuide(st) {
    const hand = st.profile === "handwriting";
    const options = hand ? [
      ["vm.create","无法正常竖排 · 补建字距"],
      ["vm.blank_adv","空格挤在一起"],
      ["vm.vadv","字距忽松忽紧 · 仅修异常"],
      ["vm.tsb","上下错位 · 试调全字体异常上边距"],
      ["pu.kana","小假名位置不合适"],
      ["pu.v_wire","标点或线条没转向"],
      ["pu.v_gen","缺少竖排标点形"],
      ["pu.quote","引号位置不合适"]
    ] : [
      ["lg.exclaim","叹问连字　！？　！！"],
      ["lg.dash","连接破折号　——"],
      ["lg.ellipsis","均匀省略号　……"],
      ["lg.wave","连接波浪线　～～"],
      ["pu.v_wire","接入已有竖排标点"],
      ["pu.v_gen","补竖排标点"],
      ["pu.quote","竖排弯引号"]
    ];
    const guide = $("rep-guide");
    guide.innerHTML = hand ? "<b>哪里看着不对？</b>" : "<b>你想加什么效果？</b>";
    const enabled = st.items.filter(it => it.config.enabled);
    const note = document.createElement("small");
    note.textContent = enabled.length ? "已开启：" + enabled.map(it => it.title).join("、") :
      "选一项试修，重复点击取消。修改影响整份副本，原字体不变。";
    guide.appendChild(note);
    $("favorite-tools").classList.toggle("hidden", hand);
    $("rep-rename").textContent = st.items.find(i=>i.id==="nm.rename").config.enabled ?
      "✓ " + st.export_family : "独立命名";
    const text = state.previewText;
    const current = lineResult?.text === text && lineResult.version === st.version ? lineResult : null;
    const other = document.createElement("details");
    other.innerHTML = "<summary>其他可选效果</summary>";
    let count = 0;
    for (const [id, label] of options) {
      const item = st.items.find(it => it.id === id);
      const affected = item?.finding.affected_chars || [];
      const hits = affected.filter(ch => text.includes(ch));
      const combos = (st.combos || []).filter(c => text.includes(c) && !affected.includes(c)
        && !Array.from(c).some(ch => current?.missing.includes(ch)));
      const abnormal = current?.abnormal || [];
      if (!item || (!item.config.enabled && !item.finding.need_fix && !(id === "vm.vadv" && abnormal.length))) continue;
      const relevant = {
        "vm.create": true, "vm.blank_adv": /[ 　]/.test(text), "vm.vadv": abnormal.length,
        "vm.tsb": false, "pu.quote": /[“”‘’]/.test(text), "lg.dash": /[─—―]{2}/.test(text),
        "lg.wave": /[〜～~]{2}/.test(text), "lg.ellipsis": text.includes("……"), "lg.exclaim": combos.length
      }[id] ?? hits.length;
      const parent = !state.customTextLocked || relevant || item.config.enabled ? guide : other;
      if (parent === guide) count++;
      const btn = document.createElement("button");
      btn.className = "btn " + (item.config.enabled ? "btn-primary" : "btn-secondary");
      btn.textContent = (item.config.enabled ? "✓ " : "+ ") + label;
      btn.disabled = state.pendingItems.size > 0 || (state.customTextLocked && !current);
      btn.onclick = () => {
        selectItem(id);
        const patch = { enabled: !item.config.enabled };
        if (patch.enabled) {
          const scoped = state.customTextLocked && parent === guide;
          if (id === "vm.vadv") Object.assign(patch, {mode:"only_abnormal", only_chars:scoped ? abnormal : []});
          if (id === "vm.tsb") Object.assign(patch, {scope:"abnormal",baseline_mode:"ink_center"});
          if (id === "pu.v_wire" || id === "pu.v_gen") patch.only_chars = scoped ? hits : [];
          if (id === "pu.v_gen") patch.chars = Object.fromEntries(affected.map(ch=>[ch,!scoped || hits.includes(ch)]));
          if (id === "lg.exclaim") patch.combos = scoped && combos.length ? combos : st.combos;
        }
        toggleOrPatchItem(id, patch, false, {rebuildDetail:true});
      };
      parent.appendChild(btn);
      const info = document.createElement("small");
      info.className = "muted-small";
      info.textContent = item.finding.summary + (id === "pu.v_wire" ? " " + (item.finding.affected_chars || []).join("") : "");
      if (state.customTextLocked && parent === guide && !item.config.enabled) {
        const scope = id === "vm.vadv" ? abnormal : id === "lg.exclaim" ? combos :
          ["pu.v_wire","pu.v_gen"].includes(id) ? hits : [];
        if (scope.length) info.textContent = "本句涉及 " + scope.join("、") + " · 仅处理相关字形";
      }
      if (item.config.enabled && id === "lg.exclaim") info.textContent = "处理组合 " + item.config.combos.join("、");
      if (item.config.enabled && item.config.only_chars?.length) info.textContent = "处理范围 " + item.config.only_chars.join("、");
      parent.appendChild(info);
    }
    if (!count) guide.appendChild(document.createTextNode("当前句未发现对应问题。若只是一处歪斜，建议在 PS 局部调整。"));
    if (other.children.length > 1) guide.appendChild(other);
  }

  function renderLeftColumn() {
    const st = state.appState;
    renderGuide(st);
    const sty = st.style_info || {};
    const prof = st.profile || "standard";

    const recLabel = sty.recommended === "handwriting" ? "手写 / 个性体" : "标准印刷体";
    $("rep-style-badge").textContent = `推荐：${recLabel}`;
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

    for (const [grp, rawItems] of byGroup.entries()) {
      if (!rawItems.length) continue;
      // U8: 建议修 -> 可选 -> 无需修 排序
      const items = [...rawItems].sort((a, b) => _itemPriority(a) - _itemPriority(b));
      const noNeedItems = items.filter((x) => _itemPriority(x) === 2);
      const visibleItems = state.expandedNoNeedGroups.has(grp)
        ? items
        : items.filter((x) => _itemPriority(x) !== 2);

      const onCnt = rawItems.filter((x) => x.config?.enabled).length;
      const details = document.createElement("details");
      details.className = "rep-group";
      details.open = true;

      const summary = document.createElement("summary");
      summary.className = "rep-group-summary";
      summary.innerHTML = `<span>${escapeHtml(grp)}</span><span class="muted-small">${onCnt}/${rawItems.length} 启用</span>`;
      details.appendChild(summary);

      const box = document.createElement("div");
      box.className = "rep-group-items";

      visibleItems.forEach((item) => {
        box.appendChild(_buildItemNode(item));
      });

      if (noNeedItems.length > 0) {
        const foldBtn = document.createElement("div");
        foldBtn.className = "rep-no-need-toggle";
        const isExp = state.expandedNoNeedGroups.has(grp);
        foldBtn.textContent = isExp
          ? `收起无需处理的 ${noNeedItems.length} 项 ▲`
          : `另有 ${noNeedItems.length} 项字体已具备/无需处理（点击展开）▼`;
        foldBtn.addEventListener("click", () => {
          if (state.expandedNoNeedGroups.has(grp)) state.expandedNoNeedGroups.delete(grp);
          else state.expandedNoNeedGroups.add(grp);
          renderLeftColumn();
        });
        box.appendChild(foldBtn);
      }

      details.appendChild(box);
      wrap.appendChild(details);
    }
  }

  function _buildItemNode(item) {
    const itemWrap = document.createElement("div");
    itemWrap.className = "rep-item-wrap";

    const row = document.createElement("div");
    row.className = "rep-item-row" + (item.id === state.selectedId ? " selected" : "");
    row.dataset.itemId = item.id;
    const fd = item.finding || {};
    let badgeHtml = "";
    if (item.modifies_original_outlines) badgeHtml += '<span class="rep-badge-warn">改原轮廓</span>';
    if (fd.need_fix) badgeHtml += '<span class="rep-badge-need">建议开启</span>';
    else if (fd.already_exists) badgeHtml += '<span class="rep-badge-exist">已有/免改</span>';

    const depsHtml = item.requires?.length
      ? `<span class="rep-badge-exist">依赖 ${item.requires.length} 项</span>` : "";
    const spinning = state.pendingItems.has(item.id)
      ? '<span class="rep-card-spinner" title="正在后台更新…"></span>' : "";

    row.innerHTML = `
      <div class="rep-item-main">
        <div class="rep-item-title-line">
          <span>${escapeHtml(item.title)}</span>
          ${badgeHtml}${depsHtml}
        </div>
        <div class="rep-item-sub">${escapeHtml(fd.summary || item.what)}</div>
      </div>
      <div class="rep-switch-wrap">
        ${spinning}
        <input class="rep-switch" type="checkbox" ${item.config?.enabled ? "checked" : ""} title="开关此修改项" />
      </div>
    `;

    row.addEventListener("click", (e) => {
      if (e.target.classList.contains("rep-switch")) return;
      selectItem(item.id);
    });

    const sw = row.querySelector(".rep-switch");
    sw.addEventListener("change", async () => {
      await toggleOrPatchItem(item.id, { enabled: sw.checked });
    });
    itemWrap.appendChild(row);

    // U2 卡片内联依赖提示条（不弹打断模态框）
    if (state.inlineDeps && state.inlineDeps.itemId === item.id) {
      const bar = document.createElement("div");
      bar.className = "rep-inline-deps";
      bar.innerHTML = `
        <span>需要先开启：<strong>${escapeHtml((state.inlineDeps.missingTitles || []).join("、"))}</strong></span>
        <span style="display:flex;gap:5px;">
          <button class="btn btn-primary btn-sm rep-dep-yes">一起开启</button>
          <button class="btn btn-ghost btn-sm rep-dep-no">取消</button>
        </span>
      `;
      bar.querySelector(".rep-dep-yes").addEventListener("click", async () => {
        const pend = state.inlineDeps;
        state.inlineDeps = null;
        if (pend) await toggleOrPatchItem(pend.itemId, pend.patch, true);
      });
      bar.querySelector(".rep-dep-no").addEventListener("click", () => {
        state.inlineDeps = null;
        renderLeftColumn();
      });
      itemWrap.appendChild(bar);
    }

    return itemWrap;
  }

  function selectItem(itemId) {
    state.selectedId = itemId;
    const item = (state.appState?.items || []).find((x) => x.id === itemId);
    // U7: 切换选中项时自动切至最能体现本项效果的示例句（未手工输入锁定时）
    if (item && item.sample_text && !state.customTextLocked) {
      state.previewText = item.sample_text;
      const inp = $("rep-custom-text");
      if (inp) inp.value = item.sample_text;
    }
    renderLeftColumn();
    renderRightDetail();
    renderPresetsBar();
    refreshPreview();
  }

  async function toggleOrPatchItem(itemId, patch, autoEnableDeps = false, opts = {}) {
    const seq = ++state.reqSeq;
    const targetItem = (state.appState?.items || []).find((x) => x.id === itemId);
    const prevCfg = targetItem ? JSON.parse(JSON.stringify(targetItem.config || {})) : null;

    // U1 乐观更新：开关立即可见反馈，同时标记加载圈
    if (targetItem) {
      Object.assign(targetItem.config, patch);
    }
    state.pendingItems.add(itemId);
    state.inlineDeps = null;
    renderLeftColumn();
    renderHeaderPills();

    try {
      const res = await postJson("/api/repair/item", {
        item_id: itemId,
        patch,
        auto_enable_deps: autoEnableDeps,
      });
      state.pendingItems.delete(itemId);

      // P3 过期请求丢弃
      if (seq !== state.reqSeq) return;

      if (res.needs_deps) {
        if (targetItem && prevCfg) targetItem.config = prevCfg;
        state.inlineDeps = {
          itemId,
          patch,
          missingTitles: res.missing_titles || res.missing_deps,
        };
        renderLeftColumn();
        renderHeaderPills();
        setStatus(`开启「${targetItem?.title || itemId}」需要先开启依赖项`);
        return;
      }

      // U3: 若级联关闭了其他项，弹出可撤销横幅提示
      const autoDis = res.auto_disabled || [];
      if (autoDis.length > 0) {
        $("rep-cascade-text").textContent = `关闭「${targetItem?.title || itemId}」同时关闭了依赖它的：${autoDis.map((x) => x.title).join("、")}`;
        $("rep-cascade-banner").classList.remove("hidden");
      } else {
        $("rep-cascade-banner").classList.add("hidden");
      }

      onStateUpdated(res, {
        rebuildDetail: Boolean(opts.rebuildDetail),
        refreshPrev: true,
      });
      setStatus(`已更新（快速耗时 ${res.last_build_ms || 0} ms）`);
    } catch (err) {
      state.pendingItems.delete(itemId);
      if (seq === state.reqSeq) {
        if (targetItem && prevCfg) targetItem.config = prevCfg;
        renderLeftColumn();
        try {
          const latest = await api("/api/repair/state");
          if (seq === state.reqSeq) onStateUpdated(latest, {rebuildDetail:true});
        } catch { /* 保留最后读到的方案 */ }
        if (seq === state.reqSeq) setStatus(err.message, true);
      }
    }
  }

  function syncRightDetailMetaOnly() {
    const item = (state.appState?.items || []).find((x) => x.id === state.selectedId);
    if (!item) return;
    const fdEl = $("rep-detail-finding");
    if (fdEl) {
      fdEl.innerHTML = `<strong>体检结果：</strong>${escapeHtml(item.finding?.summary || "-")}`;
    }
  }

  function renderRightDetail() {
    const st = state.appState;
    const item = (st.items || []).find((x) => x.id === state.selectedId) || st.items?.[0];
    const box = $("rep-detail-panel");
    if (!item) {
      state.detailRenderedId = null;
      box.innerHTML = '<div class="muted-empty">点击左侧任意修改项查看详情与参数</div>';
      return;
    }

    state.detailRenderedId = item.id;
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
        <div id="rep-detail-finding" class="rep-detail-block"><strong>体检结果：</strong>${escapeHtml(fd.summary || "-")}</div>
        <div id="rep-item-params" class="rep-param-group"></div>
      </div>
    `;

    renderItemParams(item, cfg, $("rep-item-params"));
  }

  function renderItemParams(item, cfg, host) {
    const id = item.id;
    const applyPatch = (patch, rebuildDetail = false) =>
      toggleOrPatchItem(id, patch, true, { rebuildDetail });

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

    if (id === "vm.vadv") {
      host.innerHTML = `
        <label class="muted-small">步进统一策略：</label>
        <select id="rep-p-vadv-mode" class="search-input" style="margin:0;">
          <option value="fullwidth_to_upem">统一全部全角字形为 1-em（推荐）</option>
          <option value="only_abnormal">仅修复为 0 或严重偏离步进</option>
        </select>
      `;
      $("rep-p-vadv-mode").value = cfg.mode || "fullwidth_to_upem";
      $("rep-p-vadv-mode").addEventListener("change", (e) => applyPatch({ mode: e.target.value }));
      return;
    }

    if (id === "vm.linegap") {
      host.innerHTML = `
        <div class="slider-row">
          <label class="slider-label">目标 lineGap</label>
          <input id="rep-p-linegap" class="num-input" type="number" min="0" max="500" step="10" value="${Number(cfg.target ?? 0)}" />
        </div>
      `;
      const inp = $("rep-p-linegap");
      inp.addEventListener("change", (e) => applyPatch({ target: Number(e.target.value) || 0 }));
      inp.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); applyPatch({ target: Number(inp.value) || 0 }); }
      });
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
          <span class="muted-small" id="rep-p-vkrn-val">${val.toFixed(2)}</span>
        </div>
        <div class="muted-small">按组合类型开关：</div>
        <div id="rep-p-vkrn-groups" style="display:flex;flex-direction:column;gap:4px;"></div>
      `;
      const sl = $("rep-p-vkrn-str");
      sl.addEventListener("input", () => { $("rep-p-vkrn-val").textContent = Number(sl.value).toFixed(2); });
      sl.addEventListener("change", () => applyPatch({ strength: Number(sl.value) }));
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
          <span class="muted-small" id="rep-p-htol-val">${tol}u</span>
        </div>
        <div class="muted-small">逐字参与校正开关（不勾选则保持原字位置不动）：</div>
        <div id="rep-p-hchars" class="rep-punct-chars-list"></div>
      `;
      const sl = $("rep-p-htol");
      sl.addEventListener("input", () => { $("rep-p-htol-val").textContent = `${sl.value}u`; });
      sl.addEventListener("change", () => applyPatch({ tolerance: Number(sl.value) }));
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
        tl: "左上", tc: "正上", tr: "右上", ml: "正左", mc: "正中", mr: "正右", bl: "左下", bc: "正下", br: "右下",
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
          applyPatch({ h_overrides: next }, true);
        });
        g9.appendChild(b);
      });

      $("rep-p-grid-clear").addEventListener("click", () => {
        const next = { ...ov };
        delete next[state.gridSelectedChar];
        applyPatch({ h_overrides: next }, true);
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
        <label class="check-inline">
          <input id="rep-p-lg-liga" type="checkbox" ${cfg.also_liga ? "checked" : ""} />
          <span>同时挂入标准连字 <code>liga</code>（PS 默认生效，免勾自由连字）</span>
        </label>
        <div class="slider-row">
          <label class="slider-label">手写随机抖动</label>
          <input id="rep-p-lgjit" type="range" min="0" max="0.6" step="0.02" value="${Number(cfg.jitter ?? 0)}" />
          <span class="muted-small" id="rep-p-lgjit-val">${Number(cfg.jitter ?? 0).toFixed(2)}</span>
        </div>
        <div class="muted-small">15 组连字组合（可单独勾选）：</div>
        <div id="rep-p-combos" class="rep-combo-grid"></div>
      `;
      $("rep-p-lgcomp").addEventListener("change", (e) => applyPatch({ compensate_stroke: e.target.checked }));
      $("rep-p-lg-liga").addEventListener("change", (e) => applyPatch({ also_liga: e.target.checked }));
      const jSl = $("rep-p-lgjit");
      jSl.addEventListener("input", () => { $("rep-p-lgjit-val").textContent = Number(jSl.value).toFixed(2); });
      jSl.addEventListener("change", () => applyPatch({ jitter: Number(jSl.value) }));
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
          <span class="muted-small" id="rep-p-slantdeg-val">${deg}°</span>
        </div>
      `;
      const sl = $("rep-p-slantdeg");
      sl.addEventListener("input", () => { $("rep-p-slantdeg-val").textContent = `${sl.value}°`; });
      sl.addEventListener("change", () => applyPatch({ slant_deg: Number(sl.value) }));
      return;
    }

    if (id === "lg.slant_lig" || id === "lg.dash" || id === "lg.ellipsis") {
      const defaultLiga = id === "lg.dash" || id === "lg.ellipsis";
      const checked = cfg.also_liga !== undefined ? Boolean(cfg.also_liga) : defaultLiga;
      host.innerHTML = `
        <label class="check-inline">
          <input id="rep-p-also-liga" type="checkbox" ${checked ? "checked" : ""} />
          <span>同时挂入标准连字 <code>liga</code>（PS 默认直接生效；不勾则仅挂 <code>dlig</code>）</span>
        </label>
      `;
      $("rep-p-also-liga").addEventListener("change", (e) => applyPatch({ also_liga: e.target.checked }));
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
        <input id="rep-p-customfam" class="search-input" type="text" placeholder="自定义家族名（回车应用）" value="${escapeHtml(cfg.custom_family || "")}" />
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
      const famInp = $("rep-p-customfam");
      famInp.addEventListener("change", () => applyPatch({ custom_family: famInp.value.trim() }));
      famInp.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); applyPatch({ custom_family: famInp.value.trim() }); }
      });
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
        clearTimeout(typingTimer);
        state.customTextLocked = false;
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
    const seq = ++previewSeq;
    if (!state.appState?.loaded) return;
    try {
      const data = await postJson("/api/repair/preview", {
        text: state.previewText,
        direction: state.direction,
        features: state.previewFeatures,
        highlight_item_id: state.selectedId,
        solo_item_id: state.soloMode ? state.selectedId : null,
      });
      if (seq !== previewSeq || data.version !== state.appState.version) return;
      lineResult = data;
      renderGuide(state.appState);
      const changed = chars => chars.length ? chars.join(" ") : "无变化";
      $("rep-sample").textContent = (data.missing.length ? "缺字 " + data.missing.join("") + "，请先到拼字台。 " : "") +
        (data.abnormal.length ? "字距待查 " + data.abnormal.join("") + "。 " : "") +
        "基础排版 " + changed(data.check.basic) + "　当前模拟 " + changed(data.check.selected);
      renderSvgPane($("rep-svg-before"), data.before);
      renderSvgPane($("rep-svg-after"), data.after);
    } catch (err) {
      setStatus(err.message, true);
      if (seq !== previewSeq) return;
      const errHtml = `<div class="muted-empty">预览加载失败：${escapeHtml(err.message)}</div>`;
      $("rep-svg-before").innerHTML = errHtml;
      $("rep-svg-after").innerHTML = errHtml;
    }
  }

  function renderSvgPane(container, layout) {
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
      const scale = 42 / upem;
      const svgW = Math.max(64, Math.round(vbW * scale));
      const svgH = Math.max(54, Math.round(vbH * scale));
      const parts = layout.items.map((it) => {
        const isNewOrFeat = it.is_new || (it.features && it.features.length > 0);
        const isHl = Boolean(it.highlighted);
        const stroke = isHl ? "#d97706" : (isNewOrFeat ? "#2e7d32" : "#dfd5c3");
        const sw = isHl ? 18 : (isNewOrFeat ? 12 : 6);
        const fill = isNewOrFeat ? "#144d19" : (isHl ? "#92400e" : "#1f1c18");
        const boxFill = isHl ? "rgba(217, 119, 6, 0.08)" : "none";
        const fallback = (!it.d && it.char && it.char.trim())
          ? `<text x="${it.ox + it.box_w * 0.5}" y="${-vertOrigin + upem * 0.62}" text-anchor="middle" font-size="${Math.round(upem * 0.52)}" fill="#b5ab99">${escapeHtml(it.char)}</text>` : "";
        return `
          <rect x="${it.ox}" y="${-vertOrigin}" width="${it.box_w}" height="${upem}" fill="${boxFill}" stroke="${stroke}" stroke-dasharray="${(isHl || isNewOrFeat) ? "none" : "18 14"}" stroke-width="${sw}" />
          ${fallback}
          <g transform="translate(${it.ox}, 0) scale(1, -1)">
            <path d="${escapeHtml(it.d || "")}" fill="${fill}" />
          </g>
        `;
      }).join("");
      container.innerHTML = `<svg width="${svgW}" height="${svgH}" style="width:${svgW}px;height:${svgH}px;flex:0 0 auto;" viewBox="${vbX} ${vbY} ${vbW} ${vbH}" preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg">${parts}</svg>`;
      return;
    }

    container.classList.remove("is-horiz");
    const vbX = -pad;
    const vbY = -pad;
    const vbW = Math.max(upem, layout.width) + pad * 2;
    const vbH = Math.max(upem, layout.height) + pad * 2;
    const scale = 46 / upem;
    const svgW = Math.max(56, Math.round(vbW * scale));
    const svgH = Math.max(64, Math.round(vbH * scale));
    const parts = layout.items.map((it) => {
      const isNewOrFeat = it.is_new || (it.features && it.features.length > 0);
      const isHl = Boolean(it.highlighted);
      const stroke = isHl ? "#d97706" : (isNewOrFeat ? "#2e7d32" : "#dfd5c3");
      const sw = isHl ? 18 : (isNewOrFeat ? 12 : 6);
      const fill = isNewOrFeat ? "#144d19" : (isHl ? "#92400e" : "#1f1c18");
      const boxFill = isHl ? "rgba(217, 119, 6, 0.08)" : "none";
      const originY = it.oy + (it.origin ?? vertOrigin) - (it.yp || 0);
      const fallback = (!it.d && it.char && it.char.trim())
        ? `<text x="${it.box_w * 0.5}" y="${it.oy + it.adv * 0.66}" text-anchor="middle" font-size="${Math.round(upem * 0.52)}" fill="#b5ab99">${escapeHtml(it.char)}</text>` : "";
      return `
        <rect x="0" y="${it.oy}" width="${it.box_w}" height="${it.adv}" fill="${boxFill}" stroke="${stroke}" stroke-dasharray="${(isHl || isNewOrFeat) ? "none" : "18 14"}" stroke-width="${sw}" />
        ${fallback}
        <g transform="translate(${it.ox}, ${originY}) scale(1, -1)">
          <path d="${escapeHtml(it.d || "")}" fill="${fill}" />
        </g>
      `;
    }).join("");
    container.innerHTML = `<svg width="${svgW}" height="${svgH}" style="width:${svgW}px;height:${svgH}px;flex:0 0 auto;" viewBox="${vbX} ${vbY} ${vbW} ${vbH}" preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg">${parts}</svg>`;
  }

  // U9 & B3: 底栏一行简洁摘要 + 核验圆点 + 一键展开详细报告
  function renderBottomReport() {
    const st = state.appState;
    const rep = st?.report;
    const strip = $("rep-report-strip");
    if (!rep) {
      strip.innerHTML = '<span class="muted-small">暂无对比报告</span>';
      return;
    }
    const vStatus = st.verify_status || rep.verify?.status || (rep.verify?.passed ? "passed" : "failed");
    const c = rep.counts || {};
    const enabledCount = (st.items || []).filter((it) => it.config?.enabled).length;

    let dotHtml = "";
    if (vStatus === "pending" || vStatus === "running") {
      dotHtml = '<span class="rep-verify-dot pending">⏳ 核验中</span>';
    } else if (vStatus === "passed") {
      const ms = st.last_verify_ms ? ` (${st.last_verify_ms}ms)` : "";
      dotHtml = `<span class="rep-verify-dot passed">✓ 已通过${ms}</span>`;
    } else {
      dotHtml = '<span class="rep-verify-dot failed">✗ 核验未通过</span>';
    }

    strip.innerHTML = `
      ${dotHtml}
      <span>已开 <strong>${enabledCount}</strong> 项 · 新增 <strong>${c.added_glyphs || 0}</strong> 字形 · 修改 <strong>${c.modified_glyphs || 0}</strong> 个原字形</span>
      <button id="rep-btn-show-report" class="btn btn-ghost btn-sm">查看详细报告</button>
    `;
    $("rep-btn-show-report").addEventListener("click", openReportModal);
    if (vStatus === "failed") {
      for (const [name, endpoint] of [["恢复上次通过的方案","restore-verified"],["重新检查","build"]]) {
        const button = document.createElement("button");
        button.className = "btn btn-secondary btn-sm";
        button.textContent = name;
        button.onclick = async () => {
          try {
            await postJson("/api/repair/" + endpoint, {force:true});
            onStateUpdated(await api("/api/repair/state"), {rebuildDetail:true});
          } catch (err) { setStatus(err.message,true); }
        };
        strip.appendChild(button);
      }
    }

    const exportBtn = $("rep-btn-export-font");
    exportBtn.disabled = vStatus === "failed";
    exportBtn.title = vStatus === "failed" ? (rep.verify?.errors?.[0] || "核验未通过") : "导出前将确认完整核验通过";
  }

  async function openReportModal() {
    if (state.appState?.verify_status === "pending" || state.appState?.verify_status === "running") {
      try {
        setStatus("正在完成完整改动范围核验…");
        await postJson("/api/repair/build", {});
        const latest = await api("/api/repair/state");
        onStateUpdated(latest, { refreshPrev: false });
      } catch {}
    }
    const rep = state.appState?.report;
    if (!rep) return;
    const v = rep.verify || {};
    const tbls = rep.tables || {};
    const body = $("rep-report-modal-body");

    const errsHtml = (v.errors && v.errors.length)
      ? `<div class="export-error-box">${v.errors.map((e) => `<div>• ${escapeHtml(e)}</div>`).join("")}</div>` : "";
    const addedLabels = (rep.added_glyph_names && rep.added_glyph_names.length)
      ? `<div class="muted-small" style="margin-top:4px;">新增字形用途：${escapeHtml(rep.added_glyph_names.slice(0, 12).join("、"))}${rep.added_glyph_names.length > 12 ? "…" : ""}</div>` : "";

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
        ${addedLabels}
      </div>
      ${errsHtml}
      <div class="rep-report-groups">${groupsHtml}</div>
    `;
    $("rep-modal-report").classList.remove("hidden");
  }

  // U11 推荐设置先弹逐项确认清单
  async function openRecommendedModal() {
    try {
      const data = await api("/api/repair/recommended-plan");
      $("rep-btn-rec-confirm").textContent = "确认开启";
      const plan = data.plan || [];
      const body = $("rep-rec-modal-body");
      if (!plan.length) {
        body.innerHTML = '<div class="muted-empty">当前字体无需开启额外推荐修复项 ✓</div>';
        $("rep-btn-rec-confirm").disabled = true;
      } else {
        $("rep-btn-rec-confirm").disabled = false;
        body.innerHTML = "";
        plan.forEach((it) => {
          const row = document.createElement("label");
          row.className = "rep-rec-row";
          row.innerHTML = `
            <input type="checkbox" data-rec-id="${escapeHtml(it.id)}" ${it.selected ? "checked" : ""} />
            <div>
              <div><strong>${escapeHtml(it.title)}</strong> <small class="muted-small">（${escapeHtml(it.group)} · 风险：${escapeHtml(it.risk)}）</small></div>
              <div class="muted-small">${escapeHtml(it.reason)}</div>
            </div>
          `;
          body.appendChild(row);
        });
      }
      $("rep-modal-recommend").classList.remove("hidden");
    } catch (err) {
      setStatus(err.message, true);
    }
  }

  async function doExportFont() {
    try {
      setStatus("正在执行导出前完整范围核验…");
      if (window.pywebview?.api?.repair_save_font) {
        state.isDesktop = true;
        const res = await window.pywebview.api.repair_save_font(true);
        if (res.cancelled) {
          setStatus("你取消了保存，修改仍保留在当前工程中");
          return;
        }
        if (!res.ok) throw new Error(res.error || "导出失败");
        state.lastExportPath = res.font_path;
        const latest = await api("/api/repair/state");
        onStateUpdated(latest, { refreshPrev: false });
        showExportSuccess(res.font_path, res.recipe_path, false);
        setStatus(`✓ 已导出修整字体：${res.font_path}`);
        return;
      }

      const resp = await fetch("/api/repair/export?kind=font");
      if (!resp.ok) {
        let msg = `导出失败 (${resp.status})`;
        try { const j = await resp.json(); if (j.error) msg = j.error; } catch {}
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
      onStateUpdated(latest, { refreshPrev: false });
      showExportSuccess(dlName, "", true);
      setStatus(`已请求浏览器下载，未确认落盘：${dlName}`);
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
    if (sum) {
      const guide = document.createElement("p");
      guide.textContent = (!isBrowser && !recipePath ? "字体已保存，配方未保存，请单独导出配方。 " : "") +
        "PS 尚未确认。请用副本选择「" + state.appState.export_family +
        "」，保持字号、行距和方向一致，比较下面的台词。";
      const sample = document.createElement("input");
      sample.readOnly = true;
      sample.style.width = "100%";
      sample.value = state.previewText;
      sample.onclick = () => sample.select();
      sum.append(guide, sample);
    }
    const revBtn = $("btn-reveal-exported");
    if (revBtn) {
      const canRev = Boolean(!isBrowser && fontPathOrName && window.pywebview?.api?.reveal_file);
      revBtn.classList.toggle("hidden", !canRev);
      revBtn.dataset.path = fontPathOrName || "";
    }
    // U13: 修字完成后可直接一键跳转到拼字台打开此导出文件（遵循先修后拼推荐顺序）
    const stitchJumpBtn = $("btn-open-in-stitch");
    if (stitchJumpBtn) {
      const canJump = Boolean(!isBrowser && fontPathOrName && window.NekoStitch?.openFontByPath);
      stitchJumpBtn.classList.toggle("hidden", !canJump);
      stitchJumpBtn.dataset.path = fontPathOrName || "";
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

    $("rep-btn-empty-demo").addEventListener("click", async () => {
      try {
        setStatus("正在载入内置示例字体并体检…");
        const st = await postJson("/api/repair/font/open", { demo: true });
        onFontLoaded(st);
      } catch (err) {
        setStatus(err.message, true);
      }
    });

    const openSys = () => { if (window.NekoShellOpenSysFonts) window.NekoShellOpenSysFonts("repair"); };
    $("rep-btn-sys-fonts").addEventListener("click", openSys);
    $("rep-btn-empty-sys").addEventListener("click", openSys);

    // U4 撤销/重做
    $("rep-btn-undo").addEventListener("click", async () => {
      const st = await postJson("/api/repair/undo", { action: "undo" });
      onStateUpdated(st, { rebuildDetail: true });
      setStatus("已撤销上一步修字操作");
    });
    $("rep-btn-redo").addEventListener("click", async () => {
      const st = await postJson("/api/repair/undo", { action: "redo" });
      onStateUpdated(st, { rebuildDetail: true });
      setStatus("已重做修字操作");
    });

    // U3 级联关闭提示栏撤销
    $("rep-btn-cascade-undo").addEventListener("click", async () => {
      $("rep-cascade-banner").classList.add("hidden");
      const st = await postJson("/api/repair/undo", { action: "undo" });
      onStateUpdated(st, { rebuildDetail: true });
      setStatus("已撤销关闭操作");
    });
    $("rep-btn-cascade-close").addEventListener("click", () => {
      $("rep-cascade-banner").classList.add("hidden");
    });

    // U12 自动保存恢复
    $("rep-btn-restore-autosave").addEventListener("click", async () => {
      if (!state.pendingAutosave) return;
      try {
        const st = await postJson("/api/repair/recipe/import", { recipe_json: state.pendingAutosave });
        state.pendingAutosave = null;
        $("rep-autosave-banner").classList.add("hidden");
        onStateUpdated(st, { rebuildDetail: true });
        setStatus("已恢复上次自动保存的修字配置");
      } catch (err) {
        setStatus(err.message, true);
      }
    });
    $("rep-btn-dismiss-autosave").addEventListener("click", () => {
      state.pendingAutosave = null;
      $("rep-autosave-banner").classList.add("hidden");
    });

    function guidedAction(fn) {
      return async () => {
        try { await fn(); }
        catch (err) { setStatus("未完成：" + err.message, true); }
      };
    }
    $("rep-pin").onclick = guidedAction(async () => {
      const bridge = window.pywebview?.api;
      const effects = bridge?.repair_favorites ? await bridge.repair_favorites(true) :
        (await postJson("/api/repair/favorites", {})).effects;
      const count = Object.keys(effects).length;
      if (!count) return setStatus("请先选择至少一种常用效果");
      if (!bridge?.repair_favorites) localStorage.setItem(favoritesKey, JSON.stringify(effects));
      setStatus("已记住 " + count + " 种效果及标点范围，不保存台词与字体");
    });
    $("rep-recall").onclick = guidedAction(async () => {
      const bridge = window.pywebview?.api;
      const effects = bridge?.repair_favorites ? await bridge.repair_favorites(false) :
        JSON.parse(localStorage.getItem(favoritesKey) || "{}");
      const st = await postJson("/api/repair/recall", {effects});
      if (!st.applied_effects) return setStatus("没有需要补加的常用效果");
      onStateUpdated(st, {rebuildDetail:true});
      setStatus("已按当前字体试用 " + st.applied_effects + " 项，可整体撤销。");
    });
    $("rep-rename").onclick = () => {
      const item = state.appState.items.find(i=>i.id==="nm.rename");
      toggleOrPatchItem(item.id,{enabled:!item.config.enabled,drop_ja:false});
    };
    function features(extra) {
      document.querySelectorAll(".rep-feat-toggle").forEach(el => {
        const key = el.dataset.feat;
        el.checked = key === "vert" || (extra && key !== "salt");
        state.previewFeatures[key] = el.checked;
      });
      state.previewFeatures.ss01 = false;
      refreshPreview();
    }
    $("rep-basic").onclick = () => features(false);
    $("rep-extra").onclick = () => features(true);
    $("rep-mode").onclick = () => {
      const guided = $("rep-workspace-view").classList.toggle("guided");
      $("rep-mode").textContent = guided ? "高级选项" : "返回简易模式";
    };
    $("rep-diagnose").onclick = () => {
      const st = state.appState;
      const el = $("rep-summary");
      el.value = JSON.stringify({app:"NekoType 0.5.0",format:st.font_info.font_format,
        profile:st.profile, verification:st.verify_status,
        direction:state.direction, counts:st.report?.counts, sampleChanges:lineResult?.check?.selected?.length,
        missingCount:lineResult?.missing?.length, stage:st.verify_status==="failed" ? "verify" : "preview",
        enabled:st.items.filter(i=>i.config.enabled).map(i=>i.id),
        findings:st.items.filter(i=>i.finding.need_fix).map(i=>[i.id,i.finding.count])}) +
        "\n请区分字体、字符及 PS 设置问题，给最小修复和撤销方法。";
      el.classList.remove("hidden");
      el.select();
      setStatus("摘要已选中，可复制。请自行补充症状，未上传任何内容。");
    };

    // U10 切换风格模板并展示参数差异
    const switchProfile = async (prof) => {
      const st = await postJson("/api/repair/profile", { profile: prof });
      onStateUpdated(st, { rebuildDetail: true });
      const chg = st.changed_params || [];
      const msgBox = $("rep-style-changed-msg");
      if (chg.length > 0) {
        const labels = chg.slice(0, 4).map((x) => `${x.title}.${x.key}→${JSON.stringify(x.new)}`).join("，");
        msgBox.textContent = `已切换为「${prof === "handwriting" ? "手写" : "标准"}」推荐参数，调整了 ${chg.length} 项：${labels}${chg.length > 4 ? "…" : ""}（你的开关状态未重置）`;
        msgBox.classList.remove("hidden");
      } else {
        msgBox.classList.add("hidden");
      }
    };
    $("rep-prof-standard").addEventListener("click", () => switchProfile("standard"));
    $("rep-prof-handwriting").addEventListener("click", () => switchProfile("handwriting"));

    // O5 全局偏离容差回车提交
    const tolInp = $("rep-tolerance-input");
    const submitTol = async () => {
      if (!state.appState?.loaded) return;
      const st = await postJson("/api/repair/tolerance", { tolerance: Number(tolInp.value) || 0 });
      onStateUpdated(st);
      setStatus(`全局偏离容差已设为 ${st.tolerance}u`);
    };
    tolInp.addEventListener("change", submitTol);
    tolInp.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); submitTol(); } });

    // U11 先弹窗确认推荐列表，再应用
    $("rep-btn-apply-rec").addEventListener("click", openRecommendedModal);
    $("rep-btn-rec-confirm").addEventListener("click", async () => {
      const checked = Array.from(document.querySelectorAll("#rep-rec-modal-body input[type='checkbox']:checked"))
        .map((el) => el.dataset.recId);
      const extra = new Set();
      function includeDeps(id) {
        const item = state.appState.items.find(it => it.id === id);
        for (const dep of item.requires) {
          if (!checked.includes(dep) && !extra.has(dep) &&
              !state.appState.items.find(it => it.id === dep).config.enabled) {
            extra.add(dep);
            includeDeps(dep);
          }
        }
      }
      checked.forEach(includeDeps);
      if (extra.size) {
        for (const id of extra) {
          let input = document.querySelector('[data-rec-id="' + id + '"]');
          if (!input) {
            const row = document.createElement("label");
            row.className = "rep-rec-row";
            input = document.createElement("input");
            input.type = "checkbox";
            input.dataset.recId = id;
            row.append(input, document.createTextNode("前置项 · " + state.appState.items.find(it=>it.id===id).title));
            $("rep-rec-modal-body").prepend(row);
          }
          input.checked = true;
          input.parentElement.scrollIntoView({block:"nearest"});
        }
        $("rep-btn-rec-confirm").textContent = "已补选 " + extra.size + " 个前置项，再次确认";
        return;
      }
      $("rep-modal-recommend").classList.add("hidden");
      const st = await postJson("/api/repair/apply-recommended", { selected_ids: checked });
      onStateUpdated(st, { rebuildDetail: true });
      setStatus("当前共开启 " + st.items.filter(i => i.config.enabled).length + " 项（含前置项）");
    });

    $("rep-btn-reset-all").addEventListener("click", async () => {
      const st = await postJson("/api/repair/reset", {});
      onStateUpdated(st, { rebuildDetail: true });
      setStatus("已恢复全部修改项为默认关闭（与原字体逐字节一致）");
    });

    // 预览控制
    $("rep-chk-solo").addEventListener("change", (e) => {
      state.soloMode = e.target.checked;
      refreshPreview();
    });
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
    function applyText() {
      clearTimeout(typingTimer);
      state.customTextLocked = true;
      state.previewText = $("rep-custom-text").value || "「你好，世界。」";
      renderPresetsBar();
      refreshPreview();
    }
    $("rep-btn-preview-apply").addEventListener("click", applyText);
    $("rep-custom-text").addEventListener("input", (e) => {
      clearTimeout(typingTimer);
      previewSeq++;
      lineResult = null;
      state.customTextLocked = true;
      state.previewText = e.target.value;
      renderGuide(state.appState);
      if (!e.isComposing) typingTimer = setTimeout(applyText, 320);
    });
    $("rep-custom-text").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing) {
        e.preventDefault();
        applyText();
      }
    });

    document.querySelectorAll(".rep-feat-toggle").forEach((chk) => {
      chk.addEventListener("change", () => {
        const tag = chk.dataset.feat;
        state.previewFeatures[tag] = chk.checked;
        if (tag === "salt") state.previewFeatures.ss01 = chk.checked;
        refreshPreview();
      });
    });

    // 配方与导出
    $("rep-btn-import-recipe").addEventListener("click", async () => {
      if (window.pywebview?.api?.repair_pick_recipe) {
        const res = await window.pywebview.api.repair_pick_recipe();
        if (!res.cancelled && res.ok) {
          onStateUpdated(res, { rebuildDetail: true });
          setStatus(`已导入修字台配方：${res.path}`);
        } else if (!res.cancelled && res.error) setStatus(res.error, true);
        return;
      }
      $("rep-file-recipe").click();
    });
    $("rep-file-recipe").addEventListener("change", async (e) => {
      const f = e.target.files?.[0];
      e.target.value = "";
      if (!f) return;
      try {
        const st = await postJson("/api/repair/recipe/import", { recipe_json: await f.text() });
        onStateUpdated(st, { rebuildDetail: true });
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

    // U13 导出弹窗 -> 在拼字台中打开此文件
    $("btn-open-in-stitch")?.addEventListener("click", async () => {
      const p = $("btn-open-in-stitch").dataset.path;
      $("modal-export-done").classList.add("hidden");
      if (p && window.NekoShellSwitchTab && window.NekoStitch?.openFontByPath) {
        window.NekoShellSwitchTab("stitch");
        await window.NekoStitch.openFontByPath(p, p.split(/[\\/]/).pop());
      }
    });

    // U14 键盘快捷键：↑↓ 切换修改项，空格开关，⌘Z/⌘⇧Z 撤销/重做，⌘E 导出
    window.addEventListener("keydown", async (e) => {
      if (window.__NEKO_ACTIVE_TAB !== "repair" || !state.appState?.loaded) return;
      const tag = document.activeElement?.tagName;
      const inInput = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";

      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") {
        e.preventDefault();
        const act = e.shiftKey ? "redo" : "undo";
        if ((act === "undo" && state.appState.can_undo) || (act === "redo" && state.appState.can_redo)) {
          const st = await postJson("/api/repair/undo", { action: act });
          onStateUpdated(st, { rebuildDetail: true });
          setStatus(act === "undo" ? "已撤销" : "已重做");
        }
        return;
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "e") {
        e.preventDefault();
        if (!$("rep-btn-export-font").disabled) doExportFont();
        return;
      }
      if (inInput || $("rep-workspace-view").classList.contains("guided")) return;

      const visibleOrder = Array.from(document.querySelectorAll("#rep-groups-container .rep-item-row"))
        .map((el) => el.dataset.itemId)
        .filter(Boolean);
      if ((e.key === "ArrowDown" || e.key === "ArrowUp") && visibleOrder.length) {
        e.preventDefault();
        const curIdx = visibleOrder.indexOf(state.selectedId);
        const nextIdx = e.key === "ArrowDown"
          ? Math.min(visibleOrder.length - 1, curIdx + 1)
          : Math.max(0, curIdx - 1);
        selectItem(visibleOrder[nextIdx]);
        return;
      }
      if (e.key === " " && state.selectedId) {
        e.preventDefault();
        const cur = (state.appState.items || []).find((x) => x.id === state.selectedId);
        if (cur) await toggleOrPatchItem(cur.id, { enabled: !cur.config?.enabled });
      }
    });

    window.NekoRepair = {
      openDroppedFile: uploadFontFile,
      openFontByPath,
    };
  }

  async function init() {
    bindEvents();
    try {
      const st = await api("/api/repair/state");
      if (st.loaded) onFontLoaded(st);
    } catch {}
  }

  init();
})();
