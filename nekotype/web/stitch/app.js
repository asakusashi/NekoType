(() => {
  "use strict";

  const RECENT_KEY = "nekotype_recent_fonts_v2";
  const AUTOSAVE_PREFIX = "nekotype_autosave_v2_";
  const $ = (id) => document.getElementById(id);

  const state = {
    appState: null,
    isDesktop: false,
    targetChar: "",
    missingList: [],
    candidates: [],
    candMeta: null,
    selectedCandIdx: -1,
    tweakPart: "b", // "a" | "b"
    spec: {
      op: "⿰",
      donor_a: "",
      donor_b: "",
      contours_a: null,
      contours_b: null,
      whole_a: false,
      whole_b: false,
      scale_a: 1.0,
      offset_a: 0,
      scale_b: 1.0,
      offset_b: 0,
      allow_replace: false,
    },
    donorContours: { a: null, b: null },
    previewData: null,
    refChar: "",
    viewingExisting: false,
    pendingAutosave: null,
    lastExportedPath: "",
  };

  function setStatus(msg, isError = false) {
    const el = $("status-msg");
    el.textContent = msg;
    el.style.color = isError ? "var(--error)" : "var(--muted)";
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    const data = await res.json();
    if (!res.ok || data.ok === false) {
      throw new Error(data.error || `请求失败 (${res.status})`);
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

  // ===== 本地最近打开 & 按字体哈希自动保存 =====
  function loadRecentFonts() {
    try {
      return JSON.parse(localStorage.getItem(RECENT_KEY) || "[]");
    } catch {
      return [];
    }
  }

  function recordRecentFont(appState) {
    if (!appState || !appState.loaded || appState.is_demo) return;
    const item = {
      name: appState.file_name,
      family: appState.basic?.family || appState.file_name,
      path: appState.orig_path || "",
      ts: Date.now(),
    };
    const list = loadRecentFonts().filter((x) => x.name !== item.name || x.path !== item.path);
    list.unshift(item);
    try {
      localStorage.setItem(RECENT_KEY, JSON.stringify(list.slice(0, 6)));
    } catch {}
    renderRecentFonts();
  }

  function renderRecentFonts() {
    const list = loadRecentFonts();
    const box = $("recent-fonts-box");
    const container = $("recent-fonts-list");
    container.innerHTML = "";
    if (!list.length) {
      box.classList.add("hidden");
      return;
    }
    box.classList.remove("hidden");
    list.forEach((item) => {
      const btn = document.createElement("button");
      btn.className = "btn btn-secondary btn-sm";
      btn.textContent = item.family || item.name;
      btn.title = item.path || "拖入该字体文件即可继续";
      btn.addEventListener("click", async () => {
        if (item.path) {
          try {
            setStatus(`正在打开 ${item.name}……`);
            const st = await postJson("/api/stitch/font/open", { path: item.path });
            onFontLoaded(st);
          } catch (err) {
            setStatus(err.message, true);
          }
        } else {
          setStatus(`请重新拖入字体文件：${item.name}`);
          $("file-font-input").click();
        }
      });
      container.appendChild(btn);
    });
  }

  function saveAutosave(appState) {
    const hash = appState?.basic?.font_hash;
    if (!hash || !appState?.recipe) return;
    try {
      localStorage.setItem(AUTOSAVE_PREFIX + hash, JSON.stringify(appState.recipe));
    } catch {}
  }

  function checkAutosave(appState) {
    const hash = appState?.basic?.font_hash;
    if (!hash) return;
    try {
      const raw = localStorage.getItem(AUTOSAVE_PREFIX + hash);
      if (!raw) {
        $("autosave-banner").classList.add("hidden");
        return;
      }
      const parsed = JSON.parse(raw);
      const count = Object.keys(parsed?.stitches || {}).length;
      const curCount = Object.keys(appState.recipe?.stitches || {}).length;
      if (count > 0 && curCount === 0) {
        state.pendingAutosave = parsed;
        $("autosave-text").textContent = `检测到本字体上次未导出的拼字记录（共 ${count} 字），是否立即恢复？`;
        $("autosave-banner").classList.remove("hidden");
      } else {
        $("autosave-banner").classList.add("hidden");
      }
    } catch {
      $("autosave-banner").classList.add("hidden");
    }
  }

  // ===== 字体加载与状态同步 =====
  function onFontLoaded(st) {
    state.appState = st;
    state.targetChar = "";
    state.missingList = [];
    state.candidates = [];
    state.selectedCandIdx = -1;
    state.previewData = null;
    state.refChar = "";
    state.viewingExisting = false;
    if ($("input-ref-char")) $("input-ref-char").value = "";
    if ($("ref-status-msg")) $("ref-status-msg").textContent = "";

    renderWorkspaceState();
    recordRecentFont(st);
    checkAutosave(st);

    if (st.is_demo && !$("input-script-text").value.trim()) {
      $("input-script-text").value = "姐，妹妹说今天天气晴朗，森里开满了萌芽的小花！嘛，快来看看吧？";
      scanScriptText();
    } else if ($("input-script-text").value.trim()) {
      scanScriptText();
    }
    setStatus(`已载入「${st.basic.family}」（${st.basic.num_glyphs} 字形 · 版本 ${st.basic.font_revision}）`);
  }

  function renderWorkspaceState() {
    const st = state.appState;
    const loaded = Boolean(st && st.loaded);

    $("empty-view").classList.toggle("hidden", loaded);
    $("workspace-view").classList.toggle("hidden", !loaded);
    $("btn-import-record").disabled = !loaded;
    $("btn-export-record").disabled = !loaded;
    $("btn-export-ttf").disabled = !loaded;
    $("btn-undo").disabled = !loaded || !st.can_undo;
    $("btn-redo").disabled = !loaded || !st.can_redo;

    const badgeArea = $("font-badge-area");
    if (!loaded) {
      badgeArea.innerHTML = '<span class="pill pill-muted">未打开字体</span>';
      return;
    }

    const b = st.basic;
    const stitches = st.recipe?.stitches || {};
    const count = Object.keys(stitches).length;
    const hasUnsaved = Boolean(st.dirty && count > 0);
    const fmtLabel = b.font_format === "otf" ? (b.is_cid ? "OTF · CID" : "OTF") : "TTF";
    badgeArea.innerHTML = `
      <span class="pill"><strong>${escapeHtml(b.family)}</strong> · ${escapeHtml(b.subfamily)}</span>
      <span class="pill pill-muted">${fmtLabel} · ${b.num_glyphs} 字形 · v${escapeHtml(b.font_revision)}</span>
      <span class="pill ${b.has_vmtx ? "pill-ok" : "pill-muted"}">${b.has_vmtx ? "含竖排度量" : "横排字体"}</span>
      <span class="pill pill-ok">已拼 ${count} 字</span>
      ${hasUnsaved ? `<span class="pill pill-dirty">● 有 ${count} 字未导出</span>` : ""}
    `;

    const expPill = $("export-status-pill");
    const revealLastBtn = $("btn-reveal-last");
    if (expPill) {
      expPill.classList.remove("hidden", "pill-dirty", "pill-ok", "pill-muted");
      if (hasUnsaved) {
        expPill.textContent = `● 有 ${count} 字尚未导出 TTF`;
        expPill.classList.add("pill-dirty");
      } else if (st.last_exported_path) {
        expPill.textContent = `✓ 已导出：${st.last_exported_path}`;
        expPill.classList.add("pill-ok");
      } else {
        expPill.classList.add("hidden");
      }
    }
    if (revealLastBtn) {
      const canReveal = Boolean(st.last_exported_path && (state.isDesktop || window.pywebview?.api?.reveal_file));
      revealLastBtn.classList.toggle("hidden", !canReveal);
    }

    renderStitchedList();
    syncExportOptionsUI();
    saveAutosave(st);
    window.dispatchEvent(new CustomEvent("nekotype:tab-dirty", {
      detail: { tab: "stitch", dirty: Boolean(st && st.loaded && st.dirty && Object.keys(st.recipe?.stitches || {}).length > 0) },
    }));
  }

  function syncExportOptionsUI() {
    const exp = state.appState?.recipe?.export || {};
    $("chk-rename").checked = Boolean(exp.rename_enabled);
    $("rename-extra").classList.toggle("hidden", !exp.rename_enabled);
    $("sel-bump-mode").value = exp.bump_mode || "minor";
    $("input-custom-family").value = exp.custom_family_name || "";
    $("chk-credit").checked = Boolean(exp.include_credit);
  }

  function renderStitchedList() {
    const container = $("stitched-list");
    const stitches = state.appState?.recipe?.stitches || {};
    const chars = Object.keys(stitches);
    $("stitched-count-badge").textContent = String(chars.length);
    if (!chars.length) {
      container.innerHTML = '<div class="muted-empty">还没有已确认的拼字</div>';
      return;
    }
    container.innerHTML = "";
    chars.forEach((ch) => {
      const sp = stitches[ch];
      const div = document.createElement("div");
      div.className = "stitched-item" + (ch === state.targetChar ? " active" : "");
      div.title = `${sp.donor_a} + ${sp.donor_b}`;
      const label = document.createElement("span");
      label.textContent = ch;
      const del = document.createElement("button");
      del.className = "stitched-del";
      del.textContent = "×";
      del.title = `移除「${ch}」的拼字`;
      del.addEventListener("click", async (e) => {
        e.stopPropagation();
        const st = await postJson("/api/stitch/undo", { action: "delete", char: ch });
        state.appState = st;
        renderWorkspaceState();
        refreshMissingMarkers();
        setStatus(`已移除「${ch}」的拼字记录`);
      });
      div.appendChild(label);
      div.appendChild(del);
      div.addEventListener("click", () => selectTargetChar(ch, sp));
      container.appendChild(div);
    });
  }

  // ===== 扫描缺字与批量初拼 =====
  async function scanScriptText() {
    const text = $("input-script-text").value;
    if (!text.trim()) {
      state.missingList = [];
      renderMissingList();
      return;
    }
    try {
      const res = await postJson("/api/stitch/scan", { text });
      state.missingList = res.missing || [];
      renderMissingList();
      if (state.missingList.length > 0 && !state.targetChar) {
        const first = state.missingList.find((m) => !m.stitched) || state.missingList[0];
        selectTargetChar(first.char);
      }
      setStatus(`台词扫描完成：共发现 ${state.missingList.length} 个缺字`);
    } catch (err) {
      setStatus(err.message, true);
    }
  }

  function refreshMissingMarkers() {
    const stitched = state.appState?.recipe?.stitches || {};
    state.missingList.forEach((m) => {
      m.stitched = Boolean(stitched[m.char]);
    });
    renderMissingList();
  }

  function renderMissingList() {
    const box = $("missing-list");
    const batchBar = $("batch-bar");
    box.innerHTML = "";
    if (!state.missingList.length) {
      batchBar.classList.add("hidden");
      return;
    }
    batchBar.classList.remove("hidden");
    const canStitchCount = state.missingList.filter((m) => m.can_stitch && !m.stitched).length;
    const stitchedCount = state.missingList.filter((m) => m.stitched).length;
    $("scan-summary").textContent = `缺 ${state.missingList.length} 字 · 已拼 ${stitchedCount}`;
    $("btn-batch-auto").disabled = canStitchCount === 0;

    state.missingList.forEach((item) => {
      const btn = document.createElement("button");
      btn.className = "char-chip";
      if (item.char === state.targetChar) btn.classList.add("active");
      if (item.stitched) btn.classList.add("stitched");
      else if (!item.can_stitch) btn.classList.add("unsupported");
      btn.title = item.stitched ? "已拼好，点击可复核或修改" : (item.can_stitch ? "点击开始拼字" : "非标准左右/上下结构，可点开手动指定部件");

      const chSpan = document.createElement("span");
      chSpan.textContent = item.char;
      const tag = document.createElement("span");
      tag.className = "chip-tag";
      tag.textContent = item.stitched ? "✓" : (item.can_stitch ? (item.op === "⿱" ? "上下" : "左右") : "手拆");
      btn.appendChild(chSpan);
      btn.appendChild(tag);
      btn.addEventListener("click", () => {
        const saved = state.appState?.recipe?.stitches?.[item.char];
        selectTargetChar(item.char, saved || null);
      });
      box.appendChild(btn);
    });
  }

  async function batchAutoApplyFirst() {
    const todo = state.missingList.filter((m) => m.can_stitch && !m.stitched);
    if (!todo.length) return;
    setStatus(`正在为 ${todo.length} 个缺字批量匹配第 1 名候选……`);
    const items = [];
    for (const m of todo) {
      try {
        const res = await postJson("/api/stitch/candidates", { char: m.char });
        if (res.candidates && res.candidates.length > 0) {
          const c = res.candidates[0];
          items.push({
            char: m.char,
            spec: {
              op: c.op,
              donor_a: c.donor_a,
              donor_b: c.donor_b,
              contours_a: c.indices_a,
              contours_b: c.indices_b,
              whole_a: c.whole_a,
              whole_b: c.whole_b,
              scale_a: 1.0,
              offset_a: 0,
              scale_b: 1.0,
              offset_b: 0,
            },
          });
        }
      } catch {}
    }
    if (!items.length) {
      setStatus("没有找到可批量自动应用候选的缺字，请逐个手动拼字", true);
      return;
    }
    const st = await postJson("/api/stitch/confirm", { items });
    state.appState = st;
    renderWorkspaceState();
    refreshMissingMarkers();
    const first = items[0].char;
    selectTargetChar(first, st.recipe.stitches[first]);
    setStatus(`已批量应用 ${st.batch_added} 个第 1 名候选！请使用右侧「✓ 合格 / ✗ 重选」逐个复核`);
  }

  // ===== 选择目标字 & 加载候选 =====
  async function selectTargetChar(ch, existingSpec = null, idsOverride = null) {
    if (!ch || ch.length !== 1) return;
    state.targetChar = ch;
    $("input-target-char").value = ch;
    renderMissingList();
    renderStitchedList();

    try {
      const res = await postJson("/api/stitch/candidates", {
        char: ch,
        ids_override: idsOverride,
      });
      state.candMeta = res;
      state.candidates = res.candidates || [];

      const pill = $("target-status-pill");
      pill.classList.remove("hidden", "pill-ok", "pill-warn", "pill-muted");
      if (state.appState?.recipe?.stitches?.[ch]) {
        pill.textContent = "已拼字";
        pill.classList.add("pill-ok");
      } else if (res.exists_in_font) {
        pill.textContent = "原字体已有";
        pill.classList.add("pill-warn");
      } else {
        pill.textContent = "缺字";
        pill.classList.add("pill-muted");
      }

      $("replace-warning-box").classList.toggle("hidden", !res.exists_in_font);
      $("chk-allow-replace").checked = Boolean(existingSpec?.allow_replace);

      if (res.op) setManualOp(res.op);
      if (res.part_a) $("input-part-a").value = res.part_a;
      if (res.part_b) $("input-part-b").value = res.part_b;
      populateManualDonorOptions(res);

      const hint = $("ids-fallback-hint");
      if (!res.supported) {
        hint.textContent = res.message;
        hint.classList.remove("hidden");
      } else if (res.message) {
        hint.textContent = res.message;
        hint.classList.remove("hidden");
      } else {
        hint.classList.add("hidden");
      }

      renderCandidatesGrid();

      if (existingSpec) {
        state.viewingExisting = false;
        applySpecToEditor(existingSpec);
      } else if (state.candidates.length > 0) {
        state.viewingExisting = false;
        pickCandidate(0);
      } else if (res.existing_glyph) {
        state.selectedCandIdx = -1;
        state.viewingExisting = true;
        $("btn-confirm-stitch").disabled = true;
        updatePreview();
      } else {
        state.viewingExisting = false;
        $("btn-confirm-stitch").disabled = true;
        if (state.refChar) {
          updatePreview();
        } else {
          clearPreview();
        }
      }
      $("review-actions").classList.toggle("hidden", !state.appState?.recipe?.stitches?.[ch]);
    } catch (err) {
      setStatus(err.message, true);
    }
  }

  function populateManualDonorOptions(res) {
    const fill = (id, list) => {
      const dl = $(id);
      if (!dl) return;
      dl.innerHTML = "";
      (list || []).forEach((ch) => {
        const opt = document.createElement("option");
        opt.value = ch;
        dl.appendChild(opt);
      });
    };
    fill("datalist-donors-a", res.donors_a);
    fill("datalist-donors-b", res.donors_b);
    if (res.donors_a?.length && !$("input-manual-donor-a").value.trim()) {
      $("input-manual-donor-a").value = res.donors_a[0];
    }
    if (res.donors_b?.length && !$("input-manual-donor-b").value.trim()) {
      $("input-manual-donor-b").value = res.donors_b[0];
    }
  }

  function setManualOp(op) {
    state.spec.op = op === "⿱" ? "⿱" : "⿰";
    $("op-lr").classList.toggle("active", state.spec.op === "⿰");
    $("op-tb").classList.toggle("active", state.spec.op === "⿱");
    if ($("mid-op-lr")) $("mid-op-lr").classList.toggle("active", state.spec.op === "⿰");
    if ($("mid-op-tb")) $("mid-op-tb").classList.toggle("active", state.spec.op === "⿱");
  }

  function setReferenceChar(ch) {
    const val = (ch || "").trim();
    state.refChar = val ? val[0] : "";
    if ($("input-ref-char")) $("input-ref-char").value = state.refChar;
    if (state.refChar && $("chk-ref-overlay")) $("chk-ref-overlay").checked = true;
    updatePreview();
    if (state.refChar) {
      setStatus(`已将「${state.refChar}」设为参考叠影，切换缺字时会继续保留方便对齐位置`);
    } else {
      if ($("ref-status-msg")) $("ref-status-msg").textContent = "";
    }
  }

  function renderCandidatesGrid() {
    const grid = $("candidates-grid");
    grid.innerHTML = "";
    const existing = state.candMeta?.existing_glyph;
    if (!existing && !state.candidates.length) {
      grid.innerHTML = '<div class="grid-placeholder">当前没有现成候选。可以直接在上方「手选两字拼」填入字体里任意两个字来拼，或在左侧切换「左右 / 上下」拆字。</div>';
      return;
    }
    const upem = state.candMeta?.upem || 1000;
    const emTop = 0.88 * upem;

    // 第一位：如果原字体已有该字，置顶显示（支持查看原字及一键「设为参考」）
    if (existing) {
      const card = document.createElement("div");
      card.className = "cand-card cand-existing" + (state.viewingExisting ? " active" : "");

      const rank = document.createElement("span");
      rank.className = "cand-rank";
      rank.textContent = "原";

      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("class", "cand-svg");
      svg.setAttribute("viewBox", `0 ${-emTop} ${upem} ${upem}`);
      const g = document.createElementNS("http://www.w3.org/2000/svg", "g");
      g.setAttribute("transform", "scale(1, -1)");
      const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
      p.setAttribute("d", existing.svg_d || "");
      p.setAttribute("fill", "#1f1c18");
      g.appendChild(p);
      svg.appendChild(g);

      const meta = document.createElement("div");
      meta.className = "cand-meta";
      const lbl = document.createElement("span");
      lbl.className = "badge-existing";
      lbl.textContent = `已有「${existing.char}」`;

      const refBtn = document.createElement("button");
      refBtn.className = "cand-ref-btn";
      refBtn.textContent = "设为参考";
      refBtn.title = `把「${existing.char}」叠到右侧大图作对齐参考`;
      refBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        setReferenceChar(existing.char);
      });

      meta.appendChild(lbl);
      meta.appendChild(refBtn);
      card.appendChild(rank);
      card.appendChild(svg);
      card.appendChild(meta);
      card.addEventListener("click", () => {
        state.selectedCandIdx = -1;
        state.viewingExisting = true;
        renderCandidatesGrid();
        updatePreview();
        setStatus(`正在预览原字体已有字「${existing.char}」（点右下角「设为参考」或切换其他缺字可继续对齐）`);
      });
      grid.appendChild(card);
    }

    state.candidates.forEach((c, idx) => {
      const card = document.createElement("div");
      card.className = "cand-card" + (idx === state.selectedCandIdx ? " active" : "");

      const rank = document.createElement("span");
      rank.className = "cand-rank";
      rank.textContent = idx < 9 ? String(idx + 1) : "";

      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("class", "cand-svg");
      svg.setAttribute("viewBox", `0 ${-emTop} ${upem} ${upem}`);
      const g = document.createElementNS("http://www.w3.org/2000/svg", "g");
      g.setAttribute("transform", "scale(1, -1)");

      const pa = document.createElementNS("http://www.w3.org/2000/svg", "path");
      pa.setAttribute("d", c.svg_a || "");
      pa.setAttribute("fill", "#1f1c18");

      const pb = document.createElementNS("http://www.w3.org/2000/svg", "path");
      pb.setAttribute("d", c.svg_b || "");
      pb.setAttribute("fill", "#2d6a8e");

      g.appendChild(pa);
      g.appendChild(pb);
      svg.appendChild(g);

      const meta = document.createElement("div");
      meta.className = "cand-meta";
      const lbl = document.createElement("span");
      lbl.className = "cand-label";
      lbl.textContent = `${c.donor_a} + ${c.donor_b}`;

      const badge = document.createElement("span");
      if (c.whole_fallback) {
        badge.className = "badge-whole";
        badge.textContent = "整字压缩";
      } else if (c.sticky) {
        badge.className = "badge-sticky";
        badge.textContent = "粘连";
      } else {
        badge.className = "badge-clean";
        badge.textContent = "干净";
      }

      meta.appendChild(lbl);
      meta.appendChild(badge);
      card.appendChild(rank);
      card.appendChild(svg);
      card.appendChild(meta);
      card.addEventListener("click", () => pickCandidate(idx));
      grid.appendChild(card);
    });
  }

  function pickCandidate(idx) {
    if (idx < 0 || idx >= state.candidates.length) return;
    state.selectedCandIdx = idx;
    state.viewingExisting = false;
    const c = state.candidates[idx];
    const spec = {
      op: c.op,
      donor_a: c.donor_a,
      donor_b: c.donor_b,
      contours_a: [...c.indices_a],
      contours_b: [...c.indices_b],
      whole_a: Boolean(c.whole_a),
      whole_b: Boolean(c.whole_b),
      scale_a: 1.0,
      offset_a: 0,
      scale_b: 1.0,
      offset_b: 0,
      allow_replace: $("chk-allow-replace").checked,
    };
    $("input-manual-donor-a").value = c.donor_a;
    $("input-manual-donor-b").value = c.donor_b;
    $("chk-manual-whole-a").checked = Boolean(c.whole_a);
    $("chk-manual-whole-b").checked = Boolean(c.whole_b);
    renderCandidatesGrid();
    applySpecToEditor(spec, c.sticky);
  }

  async function applySpecToEditor(spec, autoExpandSticky = false) {
    state.spec = {
      op: spec.op === "⿱" ? "⿱" : "⿰",
      donor_a: spec.donor_a || "",
      donor_b: spec.donor_b || "",
      contours_a: spec.contours_a ? [...spec.contours_a] : null,
      contours_b: spec.contours_b ? [...spec.contours_b] : null,
      whole_a: Boolean(spec.whole_a),
      whole_b: Boolean(spec.whole_b),
      scale_a: Number(spec.scale_a ?? 1.0),
      offset_a: Number(spec.offset_a ?? 0),
      scale_b: Number(spec.scale_b ?? 1.0),
      offset_b: Number(spec.offset_b ?? 0),
      allow_replace: Boolean(spec.allow_replace),
    };
    syncTweakSlidersUI();
    $("btn-confirm-stitch").disabled = !state.spec.donor_a || !state.spec.donor_b;
    await Promise.all([loadDonorContours(autoExpandSticky), updatePreview()]);
  }

  function syncTweakSlidersUI() {
    const isA = state.tweakPart === "a";
    $("tweak-target-a").classList.toggle("active", isA);
    $("tweak-target-b").classList.toggle("active", !isA);
    const sVal = isA ? state.spec.scale_a : state.spec.scale_b;
    const oVal = isA ? state.spec.offset_a : state.spec.offset_b;
    $("slider-scale").value = sVal.toFixed(2);
    $("num-scale").value = sVal.toFixed(2);
    $("slider-offset").value = String(Math.round(oVal));
    $("num-offset").value = String(Math.round(oVal));
  }

  // ===== 轮廓分组（含直接点击预览图轮廓切换归属） =====
  async function loadDonorContours(autoExpandSticky = false) {
    if (!state.spec.donor_a || !state.spec.donor_b) return;
    $("donor-a-label").textContent = state.spec.donor_a;
    $("donor-b-label").textContent = state.spec.donor_b;
    try {
      const [ra, rb] = await Promise.all([
        postJson("/api/stitch/contours", { char: state.spec.donor_a, op: state.spec.op }),
        postJson("/api/stitch/contours", { char: state.spec.donor_b, op: state.spec.op }),
      ]);
      state.donorContours = { a: ra, b: rb };
      if (!state.spec.contours_a && ra.split) state.spec.contours_a = [...ra.split.indices_a];
      if (!state.spec.contours_b && rb.split) state.spec.contours_b = [...rb.split.indices_b];
      if (autoExpandSticky || ra.split?.sticky || rb.split?.sticky) {
        $("contours-drawer").open = true;
      }
      renderContoursChips();
    } catch {}
  }

  function renderContoursChips() {
    const renderSide = (side, data, boxId) => {
      const box = $(boxId);
      box.innerHTML = "";
      if (!data || !data.contours) return;
      const selected = new Set(side === "a" ? (state.spec.contours_a || []) : (state.spec.contours_b || []));
      data.contours.forEach((c) => {
        const chip = document.createElement("button");
        chip.className = "contour-chip" + (selected.has(c.index) ? " selected" : "");
        chip.textContent = `#${c.index + 1}`;
        chip.title = "点击勾选或取消该轮廓";
        chip.addEventListener("click", () => {
          toggleContour(side, c.index);
        });
        box.appendChild(chip);
      });
    };
    renderSide("a", state.donorContours.a, "donor-a-contours");
    renderSide("b", state.donorContours.b, "donor-b-contours");
  }

  function toggleContour(side, idx) {
    const key = side === "a" ? "contours_a" : "contours_b";
    const cur = new Set(state.spec[key] || []);
    if (cur.has(idx)) cur.delete(idx);
    else cur.add(idx);
    state.spec[key] = Array.from(cur).sort((x, y) => x - y);
    renderContoursChips();
    updatePreview();
  }

  // ===== 预览与视觉对比 =====
  function clearPreview() {
    $("preview-svg").innerHTML = "";
    $("small-preview-svg-24").innerHTML = "";
    $("small-preview-svg-16").innerHTML = "";
    $("contrast-strip").innerHTML = "";
    $("sentence-ltr-svg").innerHTML = "";
    $("sentence-ttb-svg").innerHTML = "";
  }

  async function updatePreview() {
    const hasPair = Boolean(state.spec.donor_a && state.spec.donor_b);
    if (!hasPair && !state.viewingExisting && !state.refChar) return;
    try {
      const data = await postJson("/api/stitch/preview", {
        char: state.targetChar,
        spec: hasPair ? state.spec : {},
        sample_text: $("input-script-text").value,
        ref_char: state.refChar,
      });
      state.previewData = data;
      const refMsg = $("ref-status-msg");
      if (refMsg) {
        if (data.ref_glyph && !data.ref_glyph.exists) {
          refMsg.textContent = `原字体无「${data.ref_glyph.char}」`;
        } else if (data.ref_glyph && data.ref_glyph.exists) {
          refMsg.textContent = `叠影：「${data.ref_glyph.char}」`;
        } else {
          refMsg.textContent = "";
        }
      }
      renderPreviewSVG();
      renderContrastAndSentence();
    } catch (err) {
      setStatus(err.message, true);
    }
  }

  function renderPreviewSVG() {
    const d = state.previewData;
    if (!d) return;
    const upem = d.upem || 1000;
    const emTop = d.em_top ?? 0.88 * upem;
    const emBottom = d.em_bottom ?? (emTop - upem);
    const dark = $("chk-dark-preview").checked;
    const showGuides = $("chk-guides").checked;
    const showRef = Boolean($("chk-ref-overlay")?.checked);
    const refOpacity = Number($("slider-ref-opacity")?.value || 0.32);

    $("preview-stage").classList.toggle("dark", dark);
    $("small-preview-box").classList.toggle("hidden", !$("chk-small-preview").checked);

    const svg = $("preview-svg");
    svg.setAttribute("viewBox", `0 ${-emTop} ${upem} ${upem}`);

    const strokeGuide = dark ? "rgba(255,255,255,0.18)" : "rgba(31,28,24,0.16)";
    const fillA = dark ? "#f4f4f5" : "#1f1c18";
    const fillB = dark ? "#60a5fa" : "#2d6a8e";
    const fillRef = dark ? "#f472b6" : "#e11d48";

    let html = "";
    if (showGuides) {
      const splitRatio = state.spec.op === "⿰" ? 0.44 : 0.54;
      html += `<g stroke="${strokeGuide}" stroke-width="2" fill="none">`;
      html += `<rect x="4" y="${-emTop + 4}" width="${upem - 8}" height="${upem - 8}" />`;
      html += `<line x1="${upem / 2}" y1="${-emTop}" x2="${upem / 2}" y2="${-emBottom}" stroke-dasharray="10 8" />`;
      html += `<line x1="0" y1="${-(emTop - upem / 2)}" x2="${upem}" y2="${-(emTop - upem / 2)}" stroke-dasharray="10 8" />`;
      if (state.spec.op === "⿰") {
        html += `<line x1="${upem * splitRatio}" y1="${-emTop}" x2="${upem * splitRatio}" y2="${-emBottom}" stroke="rgba(201,74,56,0.45)" stroke-dasharray="6 6" />`;
      } else {
        html += `<line x1="0" y1="${-(emBottom + upem * splitRatio)}" x2="${upem}" y2="${-(emBottom + upem * splitRatio)}" stroke="rgba(201,74,56,0.45)" stroke-dasharray="6 6" />`;
      }
      html += `</g>`;
    }

    // 底层：参考叠影 + 主部件轮廓
    html += `<g transform="scale(1, -1)">`;
    if (showRef && d.ref_glyph?.exists && d.ref_glyph.svg_d) {
      html += `<path d="${d.ref_glyph.svg_d}" fill="${fillRef}" fill-opacity="${refOpacity}" style="pointer-events:none" />`;
    }
    if (state.viewingExisting && d.existing_svg) {
      html += `<path d="${d.existing_svg}" fill="${fillA}" />`;
    } else {
      html += `<path d="${d.svg_a || ""}" fill="${fillA}" style="cursor:pointer" data-part="a" />`;
      html += `<path d="${d.svg_b || ""}" fill="${fillB}" style="cursor:pointer" data-part="b" />`;
    }
    html += `</g>`;
    svg.innerHTML = html;

    // 直接点击大图上的轮廓切换微调对象或切换轮廓归属
    svg.querySelectorAll("path[data-part]").forEach((el) => {
      el.addEventListener("click", () => {
        const part = el.getAttribute("data-part");
        if (part === "a" || part === "b") {
          state.tweakPart = part;
          syncTweakSlidersUI();
          $("contours-drawer").open = true;
          setStatus(`已切换当前微调与轮廓焦点到「${part === "a" ? "左/上部件" : "右/下部件"}」`);
        }
      });
    });

    // 小字号预览
    const smallInner = (state.viewingExisting && d.existing_svg)
      ? `<path d="${d.existing_svg}" fill="${fillA}" />`
      : `<path d="${d.svg_a || ""}" fill="${fillA}" /><path d="${d.svg_b || ""}" fill="${fillA}" />`;
    const smallHtml = `<g transform="scale(1,-1)">${smallInner}</g>`;
    ["small-preview-svg-24", "small-preview-svg-16"].forEach((sid) => {
      const s = $(sid);
      s.setAttribute("viewBox", `0 ${-emTop} ${upem} ${upem}`);
      s.innerHTML = smallHtml;
    });
  }

  function renderContrastAndSentence() {
    const d = state.previewData;
    if (!d) return;
    const upem = d.upem || 1000;
    const emTop = d.em_top ?? 0.88 * upem;

    // 同字体常用字并排对比
    const strip = $("contrast-strip");
    strip.innerHTML = "";
    const addCell = (svgInner, isTarget = false) => {
      const div = document.createElement("div");
      div.className = "contrast-cell" + (isTarget ? " is-target" : "");
      div.innerHTML = `<svg width="100%" height="100%" viewBox="0 ${-emTop} ${upem} ${upem}"><g transform="scale(1,-1)">${svgInner}</g></svg>`;
      strip.appendChild(div);
    };
    (d.contrast_chars || []).forEach((rc) => {
      addCell(`<path d="${rc.svg_d}" fill="#1f1c18" />`, false);
    });
    if (state.viewingExisting && d.existing_svg) {
      addCell(`<path d="${d.existing_svg}" fill="#1f1c18" />`, true);
    } else {
      addCell(`<path d="${d.svg_a || ""}" fill="#1f1c18" /><path d="${d.svg_b || ""}" fill="#2d6a8e" />`, true);
    }

    // 横排与竖排台词预览
    const seq = d.sentence_glyphs || [];
    const n = Math.max(seq.length, 1);
    const ltr = $("sentence-ltr-svg");
    ltr.setAttribute("viewBox", `0 ${-emTop} ${n * upem} ${upem}`);
    let ltrHtml = "";
    seq.forEach((g, idx) => {
      const x = idx * upem;
      if (g.is_target) {
        ltrHtml += `<g transform="translate(${x},0) scale(1,-1)"><path d="${g.svg_a || ""}" fill="#c94a38"/><path d="${g.svg_b || ""}" fill="#c94a38"/></g>`;
      } else if (g.svg_d) {
        ltrHtml += `<g transform="translate(${x},0) scale(1,-1)"><path d="${g.svg_d}" fill="#1f1c18"/></g>`;
      }
    });
    ltr.innerHTML = ltrHtml;

    const ttb = $("sentence-ttb-svg");
    ttb.setAttribute("viewBox", `0 ${-emTop} ${upem} ${n * upem}`);
    let ttbHtml = "";
    seq.forEach((g, idx) => {
      const y = idx * upem;
      if (g.is_target) {
        ttbHtml += `<g transform="translate(0,${y}) scale(1,-1)"><path d="${g.svg_a || ""}" fill="#c94a38"/><path d="${g.svg_b || ""}" fill="#c94a38"/></g>`;
      } else if (g.svg_d) {
        ttbHtml += `<g transform="translate(0,${y}) scale(1,-1)"><path d="${g.svg_d}" fill="#1f1c18"/></g>`;
      }
    });
    ttb.innerHTML = ttbHtml;
  }

  // ===== 确认拼字 & 自动跳下一字 =====
  async function confirmCurrentStitch() {
    if (!state.targetChar || !state.spec.donor_a || !state.spec.donor_b) return;
    try {
      state.spec.allow_replace = $("chk-allow-replace").checked;
      const st = await postJson("/api/stitch/confirm", {
        char: state.targetChar,
        spec: state.spec,
      });
      const justConfirmed = state.targetChar;
      state.appState = st;
      renderWorkspaceState();
      refreshMissingMarkers();
      setStatus(`已确认「${justConfirmed}」（共 ${Object.keys(st.recipe.stitches).length} 字）`);

      // 自动跳到下一个尚未拼的缺字
      const nextMissing = state.missingList.find((m) => m.char !== justConfirmed && !m.stitched);
      if (nextMissing) {
        await selectTargetChar(nextMissing.char);
      }
    } catch (err) {
      setStatus(err.message, true);
    }
  }

  // ===== 导出流程（确认清单 + 导出 + 安装清缓存指引） =====
  async function openExportChecklist() {
    const triggerBtn = $("btn-export-ttf");
    const origBtnText = triggerBtn.textContent;
    triggerBtn.disabled = true;
    triggerBtn.textContent = "正在自检…";
    $("export-error-box").classList.add("hidden");
    $("export-error-box").textContent = "";

    try {
      setStatus("正在运行导出前自检……");
      const preview = await postJson("/api/stitch/export", {
        action: "preview",
        export: {
          rename_enabled: $("chk-rename").checked,
          bump_mode: $("sel-bump-mode").value,
          custom_family_name: $("input-custom-family").value.trim(),
          include_credit: $("chk-credit").checked,
        },
      });
      const v = preview.verify || {};
      const box = $("export-checklist");
      const zeroWarn = preview.applied === 0
        ? `<div class="checklist-warn">当前实际新增 0 字：请先确认你已在右侧点击过「确认拼字并跳下一字」，否则导出的字体不会包含新字。</div>`
        : "";
      box.innerHTML = `
        ${zeroWarn}
        <div class="check-row"><span>新增拼字数量</span><strong>${preview.applied} 字${preview.skipped?.length ? `（跳过原字体已有 ${preview.skipped.length} 字）` : ""}</strong></div>
        <div class="check-row"><span>原字体未被修改自检</span><strong style="color:var(--ok)">${v.ok ? "✓ 已通过（SFNT " + (v.summary?.sfnt_checksum || "") + "）" : "✗ 未通过"}</strong></div>
        <div class="check-row"><span>预计输出文件名</span><code>${escapeHtml(preview.file_name)}</code></div>
        <div class="check-row"><span>是否改名避缓存</span><strong>${preview.rename_enabled ? "是（" + escapeHtml(preview.export_names?.family || "") + "）" : "否（保留原字体名称）"}</strong></div>
        <div class="check-row"><span>版本号变化</span><strong>v${escapeHtml(preview.orig_revision)} → v${escapeHtml(preview.new_revision)}</strong></div>
      `;
      $("btn-do-export").disabled = false;
      $("btn-do-export").textContent = "确认导出字体";
      $("modal-export-confirm").classList.remove("hidden");
      setStatus("导出前自检通过，请核对确认清单并选择保存位置");
    } catch (err) {
      setStatus(err.message, true);
    } finally {
      triggerBtn.disabled = !state.appState?.loaded;
      triggerBtn.textContent = origBtnText;
    }
  }

  async function executeExport() {
    const btn = $("btn-do-export");
    const errBox = $("export-error-box");
    const origText = btn.textContent;
    errBox.classList.add("hidden");
    errBox.textContent = "";
    btn.disabled = true;
    btn.textContent = "正在保存，请稍候…";

    const opts = {
      rename_enabled: $("chk-rename").checked,
      bump_mode: $("sel-bump-mode").value,
      custom_family_name: $("input-custom-family").value.trim(),
      include_credit: $("chk-credit").checked,
    };

    try {
      const hasNativeSave = Boolean(window.pywebview?.api?.save_ttf);
      if (hasNativeSave) {
        state.isDesktop = true;
        btn.textContent = "请在弹出的保存框中选择目录…";
        const res = await window.pywebview.api.save_ttf(opts);
        if (res.cancelled) {
          setStatus("你取消了保存文件，当前拼字仍处于未导出状态");
          return;
        }
        if (!res.ok) {
          throw new Error(res.error || "导出写入文件失败");
        }
        $("modal-export-confirm").classList.add("hidden");
        const latest = await api("/api/stitch/state");
        state.appState = latest;
        renderWorkspaceState();
        showExportDoneModal(res, false);
        setStatus(`✓ 已真实保存到磁盘：${res.ttf_path}`);
        return;
      }

      // 浏览器模式：fetch 校验响应并生成下载
      const preview = await postJson("/api/stitch/export", { action: "preview", export: opts });
      const qs = new URLSearchParams({
        kind: "ttf",
        rename: opts.rename_enabled ? "1" : "0",
        bump: opts.bump_mode,
        family: opts.custom_family_name,
      });
      const resp = await fetch(`/api/stitch/export?${qs.toString()}`);
      if (!resp.ok) {
        let msg = `导出下载失败 (${resp.status})`;
        try {
          const j = await resp.json();
          if (j.error) msg = j.error;
        } catch {}
        throw new Error(msg);
      }
      const blob = await resp.blob();
      if (!blob || blob.size === 0) {
        throw new Error("导出的字体数据为空，请重试");
      }
      const blobUrl = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = blobUrl;
      a.download = preview.file_name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(blobUrl), 10000);

      $("modal-export-confirm").classList.add("hidden");
      const latest = await api("/api/stitch/state");
      state.appState = latest;
      renderWorkspaceState();
      showExportDoneModal(preview, true);
      setStatus(`✓ 已触发浏览器下载：${preview.file_name}（请到系统「下载」文件夹查看）`);
    } catch (err) {
      const msg = err?.message || String(err);
      errBox.textContent = `导出失败：${msg}`;
      errBox.classList.remove("hidden");
      setStatus(`导出失败：${msg}`, true);
    } finally {
      btn.disabled = false;
      btn.textContent = origText;
    }
  }

  function showExportDoneModal(info, isBrowserDownload = false) {
    document.getElementById("btn-open-in-stitch")?.classList.add("hidden");
    state.lastExportedPath = info.ttf_path || "";
    const sum = $("export-done-summary");
    const locLabel = info.ttf_path
      ? `<code>${escapeHtml(info.ttf_path)}</code>`
      : `<code>${escapeHtml(info.file_name || "")}</code> <span class="muted-small">（已下载至浏览器「下载 / Downloads」目录）</span>`;
    sum.innerHTML = `
      <div class="check-row"><span>保存位置</span><span>${locLabel}</span></div>
      ${info.recipe_path ? `<div class="check-row"><span>同步拼字记录</span><code>${escapeHtml(info.recipe_path)}</code></div>` : ""}
      <div class="check-row"><span>文件大小</span><strong>${info.bytes ? (info.bytes.toLocaleString() + " bytes") : "-"}</strong></div>
      <div class="check-row"><span>SHA-256</span><code>${escapeHtml(info.sha256 || "-")}</code></div>
    `;
    const revealBtn = $("btn-reveal-exported");
    revealBtn.classList.toggle("hidden", !state.lastExportedPath || isBrowserDownload);
    revealBtn.dataset.path = state.lastExportedPath || "";

    // 默认按平台选中指引 Tab
    const isWin = navigator.userAgent.includes("Windows");
    switchInstallTab(isWin ? "win" : "mac");
    $("modal-export-done").classList.remove("hidden");
  }

  function switchInstallTab(osName) {
    document.querySelectorAll(".guide-tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.os === osName);
    });
    $("guide-mac").classList.toggle("hidden", osName !== "mac");
    $("guide-win").classList.toggle("hidden", osName !== "win");
  }

  // ===== 工具函数 =====
  function escapeHtml(str) {
    return String(str ?? "").replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;",
    }[c]));
  }

  async function uploadFontFile(file) {
    if (!file) return;
    try {
      setStatus(`正在读取 ${file.name}……`);
      const buf = await file.arrayBuffer();
      const st = await api("/api/stitch/font/open", {
        method: "POST",
        headers: { "X-Filename": encodeURIComponent(file.name) },
        body: buf,
      });
      onFontLoaded(st);
    } catch (err) {
      setStatus(err.message, true);
    }
  }

  async function openFontPicker() {
    if (state.isDesktop && window.pywebview?.api?.pick_font) {
      const res = await window.pywebview.api.pick_font();
      if (res.cancelled) return;
      if (!res.ok) {
        setStatus(res.error || "打开字体失败", true);
        return;
      }
      onFontLoaded(res);
      return;
    }
    $("file-font-input").click();
  }

  async function openSystemFontsModal() {
    window.__NEKO_SYSFONT_TARGET = "stitch";
    $("modal-sysfonts").classList.remove("hidden");
    await refreshSystemFonts("");
  }

  async function refreshSystemFonts(q) {
    const box = $("sysfonts-list");
    box.innerHTML = '<div class="muted-empty">正在扫描本机字体（.ttf / .otf）……</div>';
    try {
      const data = await api(`/api/stitch/state?fonts=1&q=${encodeURIComponent(q)}`);
      const list = data.system_fonts || [];
      box.innerHTML = "";
      if (!list.length) {
        box.innerHTML = '<div class="muted-empty">没有找到匹配的 .ttf / .otf 字体</div>';
        return;
      }
      list.forEach((f) => {
        const row = document.createElement("div");
        row.className = "sysfont-row";
        row.innerHTML = `<span><strong>${escapeHtml(f.name)}</strong> <small class="muted-small">${escapeHtml(f.format || "TTF")} · ${escapeHtml(f.folder)}</small></span><span class="muted-small">${escapeHtml(f.size_mb)}</span>`;
        row.addEventListener("click", async () => {
          $("modal-sysfonts").classList.add("hidden");
          if (window.__NEKO_SYSFONT_TARGET === "repair" && window.NekoRepair?.openFontByPath) {
            await window.NekoRepair.openFontByPath(f.path, f.name);
            return;
          }
          setStatus(`正在打开 ${f.name}……`);
          const st = await postJson("/api/stitch/font/open", { path: f.path });
          onFontLoaded(st);
        });
        box.appendChild(row);
      });
    } catch (err) {
      box.innerHTML = `<div class="muted-empty">${escapeHtml(err.message)}</div>`;
    }
  }

  window.NekoShellOpenSysFonts = async function (targetTab) {
    window.__NEKO_SYSFONT_TARGET = targetTab || "stitch";
    $("modal-sysfonts").classList.remove("hidden");
    await refreshSystemFonts("");
  };

  // ===== 绑定事件与快捷键 =====
  function bindEvents() {
    $("btn-open-font").addEventListener("click", openFontPicker);
    $("btn-empty-open").addEventListener("click", openFontPicker);
    $("file-font-input").addEventListener("change", (e) => {
      const f = e.target.files?.[0];
      if (f) uploadFontFile(f);
      e.target.value = "";
    });

    $("btn-empty-demo").addEventListener("click", async () => {
      try {
        const st = await postJson("/api/stitch/font/open", { demo: true });
        onFontLoaded(st);
      } catch (err) {
        setStatus(err.message, true);
      }
    });

    $("btn-system-fonts").addEventListener("click", openSystemFontsModal);
    $("btn-empty-sys").addEventListener("click", openSystemFontsModal);
    $("input-sysfont-q").addEventListener("input", (e) => refreshSystemFonts(e.target.value));

    // 拖放文件转发及对外联动钩子暴露给共用壳层
    window.NekoStitch = {
      openDroppedFile: uploadFontFile,
      openFontByPath: async (fpath, displayName) => {
        setStatus(`正在打开 ${displayName || fpath}……`);
        const st = await postJson("/api/stitch/font/open", { path: fpath });
        onFontLoaded(st);
      },
    };

    // 自动保存恢复
    $("btn-restore-autosave").addEventListener("click", async () => {
      if (!state.pendingAutosave) return;
      try {
        const st = await postJson("/api/stitch/undo", {
          action: "import",
          recipe: state.pendingAutosave,
        });
        state.appState = st;
        state.pendingAutosave = null;
        $("autosave-banner").classList.add("hidden");
        renderWorkspaceState();
        refreshMissingMarkers();
        setStatus("已恢复上次未导出的拼字记录");
      } catch (err) {
        setStatus(err.message, true);
      }
    });
    $("btn-dismiss-autosave").addEventListener("click", () => {
      $("autosave-banner").classList.add("hidden");
    });

    // 导入 / 导出拼字记录
    $("btn-import-record").addEventListener("click", async () => {
      if (state.isDesktop && window.pywebview?.api?.pick_recipe) {
        const res = await window.pywebview.api.pick_recipe();
        if (res.cancelled) return;
        if (!res.ok) { setStatus(res.error, true); return; }
        state.appState = res;
        renderWorkspaceState();
        refreshMissingMarkers();
        setStatus("已导入拼字记录");
        return;
      }
      $("file-record-input").click();
    });
    $("file-record-input").addEventListener("change", async (e) => {
      const f = e.target.files?.[0];
      if (!f) return;
      try {
        const raw = JSON.parse(await f.text());
        const st = await postJson("/api/stitch/undo", { action: "import", recipe: raw });
        state.appState = st;
        renderWorkspaceState();
        refreshMissingMarkers();
        setStatus(`已导入拼字记录：${f.name}`);
      } catch (err) {
        setStatus(`导入记录失败：${err.message}`, true);
      }
      e.target.value = "";
    });
    $("btn-export-record").addEventListener("click", async () => {
      if (state.isDesktop && window.pywebview?.api?.save_recipe) {
        const res = await window.pywebview.api.save_recipe();
        if (res.ok && !res.cancelled) setStatus(`已保存拼字记录：${res.path}`);
        return;
      }
      const a = document.createElement("a");
      a.href = "/api/stitch/export?kind=recipe";
      a.click();
    });

    // 目标字与手动拆字
    $("btn-gen-candidates").addEventListener("click", () => {
      const ch = $("input-target-char").value.trim();
      if (ch) selectTargetChar(ch[0]);
    });
    $("input-target-char").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        const ch = $("input-target-char").value.trim();
        if (ch) selectTargetChar(ch[0]);
      }
    });

    ["op-lr", "op-tb", "mid-op-lr", "mid-op-tb"].forEach((id) => {
      if ($(id)) $(id).addEventListener("click", () => setManualOp($(id).dataset.op));
    });
    $("btn-manual-apply").addEventListener("click", () => {
      const ch = $("input-target-char").value.trim();
      const a = $("input-part-a").value.trim();
      const b = $("input-part-b").value.trim();
      if (!ch || !a || !b) {
        setStatus("请填写目标字和左右/上下两个参考字", true);
        return;
      }
      selectTargetChar(ch[0], null, `${state.spec.op}${a[0]}${b[0]}`);
    });

    // 中栏直接指定任意两个字拼接
    const triggerManualPair = () => {
      const da = $("input-manual-donor-a").value.trim();
      const db = $("input-manual-donor-b").value.trim();
      if (!da || !db) {
        setStatus("请在「手选两字拼」中填入两个存在于当前字体的字", true);
        return;
      }
      state.selectedCandIdx = -1;
      state.viewingExisting = false;
      renderCandidatesGrid();
      applySpecToEditor({
        op: state.spec.op,
        donor_a: da[0],
        donor_b: db[0],
        contours_a: null,
        contours_b: null,
        whole_a: $("chk-manual-whole-a").checked,
        whole_b: $("chk-manual-whole-b").checked,
        scale_a: 1.0,
        offset_a: 0,
        scale_b: 1.0,
        offset_b: 0,
        allow_replace: $("chk-allow-replace").checked,
      }, false);
      setStatus(`已切换为手动组合：${da[0]} + ${db[0]}`);
    };
    $("btn-manual-pair").addEventListener("click", triggerManualPair);
    ["input-manual-donor-a", "input-manual-donor-b"].forEach((id) => {
      $(id).addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          triggerManualPair();
        }
      });
    });

    // 参考字叠影
    $("input-ref-char").addEventListener("change", (e) => setReferenceChar(e.target.value));
    $("input-ref-char").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        setReferenceChar(e.target.value);
      }
    });
    $("chk-ref-overlay").addEventListener("change", renderPreviewSVG);
    $("slider-ref-opacity").addEventListener("input", renderPreviewSVG);
    $("btn-clear-ref").addEventListener("click", () => setReferenceChar(""));

    $("btn-scan-text").addEventListener("click", scanScriptText);
    $("btn-batch-auto").addEventListener("click", batchAutoApplyFirst);

    // 预览选项与微调滑块
    ["chk-guides", "chk-dark-preview", "chk-small-preview"].forEach((id) => {
      $(id).addEventListener("change", renderPreviewSVG);
    });
    $("chk-allow-replace").addEventListener("change", () => {
      state.spec.allow_replace = $("chk-allow-replace").checked;
    });

    $("tweak-target-a").addEventListener("click", () => {
      state.tweakPart = "a";
      syncTweakSlidersUI();
    });
    $("tweak-target-b").addEventListener("click", () => {
      state.tweakPart = "b";
      syncTweakSlidersUI();
    });

    const applyTweakChange = (scaleVal, offsetVal) => {
      const s = Math.max(0.45, Math.min(1.5, Number(scaleVal) || 1.0));
      const o = Math.max(-500, Math.min(500, Number(offsetVal) || 0));
      if (state.tweakPart === "a") {
        state.spec.scale_a = s;
        state.spec.offset_a = o;
      } else {
        state.spec.scale_b = s;
        state.spec.offset_b = o;
      }
      syncTweakSlidersUI();
      updatePreview();
    };

    $("slider-scale").addEventListener("input", (e) => applyTweakChange(e.target.value, $("num-offset").value));
    $("num-scale").addEventListener("change", (e) => applyTweakChange(e.target.value, $("num-offset").value));
    $("slider-offset").addEventListener("input", (e) => applyTweakChange($("num-scale").value, e.target.value));
    $("num-offset").addEventListener("change", (e) => applyTweakChange($("num-scale").value, e.target.value));

    // 双击恢复默认
    $("slider-scale").addEventListener("dblclick", () => applyTweakChange(1.0, $("num-offset").value));
    $("lbl-scale").addEventListener("dblclick", () => applyTweakChange(1.0, $("num-offset").value));
    $("slider-offset").addEventListener("dblclick", () => applyTweakChange($("num-scale").value, 0));
    $("lbl-offset").addEventListener("dblclick", () => applyTweakChange($("num-scale").value, 0));
    $("btn-reset-tweak").addEventListener("click", () => applyTweakChange(1.0, 0));

    // 确认 & 批量复核
    $("btn-confirm-stitch").addEventListener("click", confirmCurrentStitch);
    $("btn-review-keep").addEventListener("click", confirmCurrentStitch);
    $("btn-review-drop").addEventListener("click", async () => {
      if (!state.targetChar) return;
      const st = await postJson("/api/stitch/undo", { action: "delete", char: state.targetChar });
      state.appState = st;
      renderWorkspaceState();
      refreshMissingMarkers();
      $("review-actions").classList.add("hidden");
      setStatus(`已清除「${state.targetChar}」的批量初选，请重新挑选`);
    });

    // 撤销 / 重做
    $("btn-undo").addEventListener("click", async () => {
      const st = await postJson("/api/stitch/undo", { action: "undo" });
      state.appState = st;
      renderWorkspaceState();
      refreshMissingMarkers();
    });
    $("btn-redo").addEventListener("click", async () => {
      const st = await postJson("/api/stitch/undo", { action: "redo" });
      state.appState = st;
      renderWorkspaceState();
      refreshMissingMarkers();
    });

    // 改名开关 & 导出
    $("chk-rename").addEventListener("change", () => {
      $("rename-extra").classList.toggle("hidden", !$("chk-rename").checked);
    });
    $("btn-export-ttf").addEventListener("click", openExportChecklist);
    $("btn-do-export").addEventListener("click", executeExport);
    $("btn-reveal-exported").addEventListener("click", () => {
      if (state.lastExportedPath && window.pywebview?.api?.reveal_file) {
        window.pywebview.api.reveal_file(state.lastExportedPath);
      }
    });
    $("btn-reveal-last").addEventListener("click", () => {
      const p = state.appState?.last_exported_path || state.lastExportedPath;
      if (p && window.pywebview?.api?.reveal_file) {
        window.pywebview.api.reveal_file(p);
      }
    });

    document.querySelectorAll(".guide-tab").forEach((b) => {
      b.addEventListener("click", () => switchInstallTab(b.dataset.os));
    });
    document.querySelectorAll(".modal-close").forEach((btn) => {
      btn.addEventListener("click", () => $(btn.dataset.close).classList.add("hidden"));
    });
    $("btn-shortcuts").addEventListener("click", () => $("modal-shortcuts").classList.toggle("hidden"));

    // 全局快捷键（仅拼字台激活时生效）
    window.addEventListener("keydown", async (e) => {
      if (window.__NEKO_ACTIVE_TAB && window.__NEKO_ACTIVE_TAB !== "stitch") return;
      const tag = document.activeElement?.tagName;
      const inInput = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";

      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") {
        if (!state.appState?.loaded) return;
        e.preventDefault();
        const act = e.shiftKey ? "redo" : "undo";
        const st = await postJson("/api/stitch/undo", { action: act });
        state.appState = st;
        renderWorkspaceState();
        refreshMissingMarkers();
        return;
      }

      if (e.key === "?" && !inInput) {
        e.preventDefault();
        $("modal-shortcuts").classList.toggle("hidden");
        return;
      }
      if (e.key === "Escape") {
        document.querySelectorAll(".modal").forEach((m) => m.classList.add("hidden"));
        return;
      }
      if (inInput || !state.appState?.loaded) return;

      if (e.key >= "1" && e.key <= "9") {
        const idx = Number(e.key) - 1;
        if (idx < state.candidates.length) {
          e.preventDefault();
          pickCandidate(idx);
        }
        return;
      }
      if (e.key === "Enter" && !$("btn-confirm-stitch").disabled) {
        e.preventDefault();
        confirmCurrentStitch();
        return;
      }
      if (e.key === "Tab" && state.spec.donor_a) {
        e.preventDefault();
        state.tweakPart = state.tweakPart === "a" ? "b" : "a";
        syncTweakSlidersUI();
        return;
      }
      const step = e.shiftKey ? 20 : 4;
      if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) {
        e.preventDefault();
        const delta = (e.key === "ArrowRight" || e.key === "ArrowUp") ? step : -step;
        const curOff = state.tweakPart === "a" ? state.spec.offset_a : state.spec.offset_b;
        const curScale = state.tweakPart === "a" ? state.spec.scale_a : state.spec.scale_b;
        applyTweakChange(curScale, curOff + delta);
      }
    });

    // 未导出修改离开提示
    window.addEventListener("beforeunload", (e) => {
      const hasStitches = Object.keys(state.appState?.recipe?.stitches || {}).length > 0;
      if (state.appState?.dirty && hasStitches) {
        e.preventDefault();
        e.returnValue = "当前还有已拼字尚未导出为 TTF，确定离开吗？";
      }
    });
  }

  async function init() {
    renderRecentFonts();
    bindEvents();
    if (window.pywebview?.api) {
      state.isDesktop = true;
    } else {
      window.addEventListener("pywebviewready", () => {
        state.isDesktop = true;
        if (state.appState?.loaded) renderWorkspaceState();
      });
    }
    try {
      const st = await api("/api/stitch/state");
      if (st.loaded) onFontLoaded(st);
    } catch {}
  }

  init();
})();
