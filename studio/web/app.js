(() => {
  "use strict";

  const state = {
    page: "home",
    samples: [],
    sampleId: null,
    header: null,
    meta: null,
    frames: [],
    events: [],
    code: "",
    params: {},
    simResult: null,
    simMode: "closed_loop",
    scopeView: "tracking",
    playIdx: 0,
    forkIdx: 0,
    playing: false,
    speed: 0.25,
    lastRaf: 0,
    hoverIdx: -1,
    draggingTimeline: false,
    appInfo: null,
    activeCustomCh: [],
    scopeNormalize: false,
    scopeStack: false,
    layoutMode: "full",
    quickPidResult: null,
    captureRunning: false,
    captureTimer: null,
    captureLastSeqId: null,
    customModel: {
      baseMesh: null,
      movingMesh: null,
      config: { channel: "measure", axis: "y", unit: "deg", style: "shaded", invert: false },
      cam: { yaw: 0.55, pitch: 0.42, zoom: 1.0, dragging: false, lastX: 0, lastY: 0 },
    },
    genMode: "lite",
    v2Channels: [
      { name: "throw_tgt", unit: "deg", role: 1 },
      { name: "throw_pos", unit: "deg", role: 2 },
      { name: "throw_vel", unit: "deg/s", role: 3 },
      { name: "valve_cmd", unit: "N·m", role: 4 },
      { name: "air_press", unit: "MPa", role: 6 },
    ],
  };

  const $ = (id) => document.getElementById(id);
  const escaped = text => { const span = document.createElement("span"); span.textContent = text; return span.innerHTML; };

  function switchPage(pageName) {
    state.page = pageName;
    document.querySelectorAll(".rail-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.page === pageName);
    });
    document.querySelectorAll(".app-page").forEach((p) => {
      p.classList.toggle("active", p.id === `page-${pageName}`);
    });
    const titles = {
      home: "离线调试工作台",
      studio: "全息 3D 还原 · 双线示波器 · C 代码平行宇宙推演",
      capture: "USB CDC / 串口可靠分包接收并自动保存 .mandom",
      connect: "STM32F4 / H7 极简 C99 黑匣子一键接入代码生成器",
      protocol: "RoboMaster 常见总线、裁判系统与 .mandom 二进制协议速查",
      settings: "运行环境与版本信息",
    };
    $("topbar-sub").textContent = titles[pageName] || "";
    if (pageName === "studio") {
      $("btn-enter-studio").textContent = "返回调试台";
      requestAnimationFrame(() => renderAll());
    } else if (pageName === "capture") {
      refreshCapturePorts();
      pollCaptureStatus();
      ensureCapturePolling();
    } else if (pageName === "connect") {
      refreshSnippet();
    }
    if (pageName !== "capture" && !state.captureRunning) {
      stopCapturePolling();
    }
  }

  // ==========================================
  // 初始化与数据加载
  // ==========================================
  async function init() {
    bindEvents();
    await loadInfo();
    await loadSamplesList();
    if (!datasetVersion && state.samples.length > 0) {
      await loadSample(state.samples[0].id);
    }
    refreshSnippet();
    restoreSavedModels();
    requestAnimationFrame(loop);
  }

  async function loadInfo() {
    try {
      const res = await fetch("/api/info");
      const data = await res.json();
      state.appInfo = data;
      $("app-version").textContent = "V" + data.version;
      const pill = $("cc-badge");
      if (data.ok && data.compiler && data.compiler.available) {
        pill.textContent = `热编译就绪 · ${data.compiler.version}`;
        if (data.compiler.bundled) {
          pill.textContent = "内置 GCC 就绪";
          $("home-compiler").textContent = "已检测到内置 GCC，选择案例后可直接自检与推演。";
        }
        pill.classList.remove("warn");
      } else {
        pill.textContent = "未检测到 GCC/Clang 编译器";
        $("home-compiler").textContent = "当前可看波形和试算 PID。深度自检与推演需要 GCC 或 Clang，安装后请重启工作台。";
        pill.classList.add("warn");
      }
      if (data.port) {
        $("port-badge").textContent = `独立端口 :${data.port}`;
      }
      const feats = data.features || [];
      if (!feats.includes("quick_pid") || !feats.includes("csv_preview")) {
        pill.textContent = "后端版本较旧，请重启工作台";
        pill.classList.add("warn");
      }
      $("settings-info").innerHTML = `
        <div>应用名称：<strong>${data.app} V${data.version}</strong></div>
        <div>独立监听端口：<strong>http://127.0.0.1:${data.port}/</strong>（已避开 8765 等仿真端口）</div>
        <div>C 热编译器：<strong>${data.compiler?.bundled ? "内置 · " : ""}${escaped(data.compiler?.version || "未知")}</strong></div>
        <div>编译器路径：<code>${escaped(data.compiler?.path || "未找到")}</code></div>
        <div>开源仓库：<a href="${data.repo}" target="_blank">${data.repo}</a></div>
      `;
    } catch (e) {
      $("cc-badge").textContent = "后端未连接";
      $("cc-badge").classList.add("warn");
    }
  }

  async function loadSamplesList() {
    const res = await fetch("/api/samples");
    const data = await res.json();
    state.samples = data.samples || [];
    const sel = $("sample-select");
    sel.innerHTML = "";
    const current = new Option(state.source?.filename || "当前日志", "");
    current.disabled = true;
    sel.add(current);
    const homeGrid = $("home-sample-cards");
    homeGrid.innerHTML = "";

    for (const s of state.samples) {
      const opt = document.createElement("option");
      opt.value = s.id;
      opt.textContent = s.title;
      sel.appendChild(opt);

      const card = document.createElement("div");
      card.className = "sample-card";
      card.innerHTML = `
        <div class="sc-sub">${s.subtitle}</div>
        <h3>${s.title}</h3>
        <p>${s.bug_summary || ""}</p>
        <div class="sc-cta">打开并倒流诊断 →</div>
      `;
      card.addEventListener("click", async () => {
        if (await loadSample(s.id)) switchPage("studio");
      });
      homeGrid.appendChild(card);
    }
  }

  function generatorOptions() {
    return {
      mode: state.genMode, type: $("gen-type").value,
      hz: Number($("gen-hz").value), sec: Number($("gen-sec").value),
      ch: Number($("gen-lite-ch")?.value || 4),
      name: $("gen-name").value || "Mandom-Robot",
      channels: state.genMode === "v2" ? state.v2Channels : [],
    };
  }

  async function generatorPost(url, opts) {
    const res = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(opts),
    });
    const data = await res.json();
    if (!data.ok) throw new Error(data.error || "生成失败");
    return data;
  }

  let previewVersion = 0;
  async function refreshSnippet() {
    const version = ++previewVersion;
    const { channels, mode, ch, ...opts } = generatorOptions();
    const isLite = mode === "lite";
    const v2 = mode === "v2";
    $("btn-gen-pack").textContent = isLite ? "下载 mandom_lite.h" : "下载 C99 接入包";
    $("gen-pack-hint").textContent = isLite
      ? "仅 1 个头文件，无额外 .c 依赖，适合日常调 PID 与快速抓波形。正式比赛需 DMA + 确认保护时切换 V1/V2。"
      : "含 SDK、配置、示例和说明。默认仅录波，提供完整状态并设置 has_state 后才保存快照。";
    $("gen-preview-title").textContent = isLite
      ? "极简 3 行接入示例（配合 mandom_lite.h）"
      : ("单文件模板（" + (v2 ? "mandom_v2_port.c" : "mandom_user_port.c") + "）");
    $("gen-preview-dep").textContent = isLite
      ? "只需把 mandom_lite.h 放进工程，无需添加 .c 或配置回调"
      : "需另接 sdk/c 和端口函数，按周期保存快照，须填入完整状态。";
    $("btn-gen-copy").disabled = true;
    try {
      const data = isLite
        ? await (await fetch("/api/snippet_lite?" + new URLSearchParams({ hz: opts.hz, sec: opts.sec, ch }))).json()
        : (v2 ? await generatorPost("/api/snippet_v2", { ...opts, channels })
              : await (await fetch("/api/snippet?" + new URLSearchParams(opts))).json());
      if (version !== previewVersion) return;
      if (!data.ok) throw new Error(data.error);
      $("gen-code-out").textContent = data.code;
      $("gen-ram-hint").textContent = data.ram_hint;
      $("btn-gen-copy").disabled = false;
    } catch (e) {
      if (version !== previewVersion) return;
      $("gen-code-out").textContent = "";
      $("gen-ram-hint").textContent = e.message;
    }
  }

  async function downloadSdk() {
    const btn = $("btn-gen-pack");
    btn.disabled = true;
    try {
      const opts = generatorOptions();
      if (opts.mode === "lite") {
        const res = await fetch("/api/lite_header");
        const data = await res.json();
        if (!data.ok) throw new Error(data.error || "下载失败");
        const a = document.createElement("a");
        a.href = URL.createObjectURL(new Blob([data.content], { type: "text/x-c" }));
        a.download = data.filename || "mandom_lite.h";
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 30000);
        return;
      }
      const data = await generatorPost("/api/sdk", opts);
      const bytes = Uint8Array.from(atob(data.zip), c => c.charCodeAt(0));
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([bytes], { type: "application/zip" }));
      a.download = "Mandom-" + opts.mode + "-" + opts.hz + "Hz.zip";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 30000);
    } catch (e) {
      alert("接入包生成失败 · " + e.message);
    } finally {
      btn.disabled = false;
    }
  }

  function renderV2ChannelEditor() {
    const list = $("v2-ch-list");
    list.innerHTML = "";
    const roles = [
      [0, "普通观测"], [1, "控制目标"], [2, "主反馈"],
      [3, "速率/角速度"], [4, "输出指令"], [5, "功率"], [6, "缓冲/气压"],
    ];
    state.v2Channels.forEach((ch, idx) => {
      const row = document.createElement("div");
      row.className = "v2-ch-row";
      const roleOpts = roles.map(([v, l]) => `<option value="${v}" ${ch.role === v ? "selected" : ""}>${l}</option>`).join("");
      row.innerHTML = `
        <input type="text" maxlength="15" value="${ch.name}" placeholder="通道名" />
        <input type="text" maxlength="7" value="${ch.unit}" placeholder="单位" />
        <select>${roleOpts}</select>
        <button type="button" class="v2-ch-del" title="删除">×</button>
      `;
      const [nameIn, unitIn] = row.querySelectorAll("input");
      const roleSel = row.querySelector("select");
      const delBtn = row.querySelector("button");
      nameIn.addEventListener("input", () => { ch.name = nameIn.value; refreshSnippet(); });
      unitIn.addEventListener("input", () => { ch.unit = unitIn.value; refreshSnippet(); });
      roleSel.addEventListener("change", () => { ch.role = parseInt(roleSel.value, 10); refreshSnippet(); });
      delBtn.addEventListener("click", () => {
        if (state.v2Channels.length <= 1) return;
        state.v2Channels.splice(idx, 1);
        renderV2ChannelEditor();
        refreshSnippet();
      });
      list.appendChild(row);
    });
  }

  let datasetVersion = 0;
  const jobs = new Map();

  function analysisAvailable(kind) {
    if (state.meta?.project) return state.appInfo?.compiler?.available !== false &&
      (kind === "verify_replay" || state.meta.baseline_passed);
    const numeric = kind === "verify_replay" && state.meta?.numeric_comparison_available;
    return state.sampleId && (state.meta?.binding_verified !== false || numeric) && state.appInfo?.compiler?.available !== false;
  }

  function refreshActions() {
    const invalid = document.querySelector("#param-sliders input:invalid");
    const blocked = !analysisAvailable() || !!invalid;
    $("project-save").disabled = !!invalid;
    $("project-save").textContent = state.meta?.project && unsavedWork() ? "保存工程 *" : "保存工程";
    const trial = state.meta?.project && currentTrial();
    $("trial-status").textContent = invalid ? invalid.getAttribute("aria-label") + " 超出范围，请输入 " + invalid.min + " 至 " + invalid.max + " 的有效数值。" :
      trial ? "正在试调 · 保存工程时另存草稿，自检仍使用原基线。" :
      state.savedTrial ? "当前使用基线 · 有试调草稿可载入。" : "";
    $("btn-run-sim").disabled = blocked || jobs.has("simulate");
    $("btn-run-sim").textContent = jobs.has("simulate") ? "正在编译并推演…" : "运行推演";
    $("btn-verify-replay").disabled = !analysisAvailable("verify_replay") || jobs.has("verify_replay");
    $("btn-verify-replay").textContent = jobs.has("verify_replay") ? "校验中…" : (state.meta?.numeric_comparison_available ? "仅比对数值" : state.meta?.project ? "自检基线" : "自检");
    const windowShort = state.forkIdx < 30 || state.frames.length - state.forkIdx < 5;
    $("btn-exec-sweep").disabled = blocked || jobs.has("sweep") || state.simMode === "shadow" || windowShort;
    $("sweep-move").classList.toggle("hidden", !windowShort || state.frames.length < 35 || state.simMode === "shadow");
    $("btn-open-sweep").disabled = blocked;
    for (const id of ["btn-load-fixed", "btn-load-buggy"]) $(id).disabled = !analysisAvailable();
    if (state.meta?.project) $("btn-load-buggy").disabled = false;
    $("cancel-analysis").classList.toggle("hidden", jobs.size === 0);
    $("cancel-sweep").classList.toggle("hidden", !jobs.has("sweep"));
  }

  function cancelJob(kind) {
    const id = jobs.get(kind);
    if (!id) return;
    jobs.delete(kind);
    fetch("/api/cancel", { method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({job_id: id}) }).catch(() => {});
    refreshActions();
  }

  function invalidateAnalysis() {
    for (const kind of [...jobs.keys()]) cancelJob(kind);
    state.simResult = null;
    $("consistency-card").classList.add("hidden");
    $("compile-error").classList.add("hidden");
    $("compile-status").textContent = analysisAvailable() ? "输入已更新，等待计算" : "仅查看原始数据";
    $("sweep-results").replaceChildren();
    $("sweep-status").textContent = "";
    refreshActions();
    resetVerdict();
    renderAll();
  }

  async function calculate(kind) {
    if (!analysisAvailable(kind)) return null;
    cancelJob(kind);
    const id = crypto.randomUUID();
    jobs.set(kind, id);
    refreshActions();
    try {
      const baseline = kind === "verify_replay" && state.meta.project;
      const res = await fetch("/api/" + kind, {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({job_id: id, confirm_numeric_only: kind === "verify_replay" && state.meta.numeric_comparison_available,
          sample_id: state.sampleId, mode: state.simMode,
          fork_index: state.forkIdx, start_index: state.forkIdx, params: baseline ? baseline.params : state.params,
          code: baseline ? baseline.code : $("code-editor").value, use_checkpoint: $("chk-use-checkpoint").checked,
          scope: $("sel-replay-scope").value}),
      });
      const data = await res.json();
      return jobs.get(kind) === id ? data : null;
    } catch (err) {
      return jobs.get(kind) === id ? {ok: false, error: err.message} : null;
    } finally {
      if (jobs.get(kind) === id) jobs.delete(kind);
      refreshActions();
    }
  }

  async function loadSample(id) {
    const version = ++datasetVersion;
    const res = await fetch(`/api/sample?id=${encodeURIComponent(id)}`);
    const data = await res.json();
    if (version !== datasetVersion) return;
    if (!data.ok) {
      alert("加载样本失败：" + data.error);
      return;
    }
    if (!allowReplacement()) return false;
    applyLoadedDataset(data);
    return true;
  }

  // 只在即将替换数据时询问。取消导入、解析失败或切换侧栏都不应抹掉当前工作。
  function pendingTrial() {
    if (!state.meta?.project) return false;
    if (document.querySelector("#param-sliders input:invalid")) return true;
    const trial = currentTrial(), saved = state.savedTrial;
    return !!trial && (!saved || trial.code !== saved.code ||
      Object.entries(trial.values).some(([key, value]) => saved.values[key] !== value));
  }
  function unsavedWork() {
    return !!state.source && (state.projectNeedsSave || pendingTrial() ||
      $("quick-note").value !== state.savedNote);
  }
  function allowReplacement() {
    if (!unsavedWork()) return true;
    const action = state.meta.project ? "保存工程" : "保存快速记录";
    return confirm("当前有未保存的修改。打开新记录会覆盖这些内容。可取消后先点「" + action + "」。继续打开吗？");
  }
  window.addEventListener("beforeunload", event => {
    if (!unsavedWork()) return;
    event.preventDefault();
    event.returnValue = true;
  });

  function quickParams() {
    const pidMode = $("qpid-mode").value;
    return {
      kp: Number($("qpid-kp").value || 0),
      ki: pidMode === "velocity" ? 0 : Number($("qpid-ki").value || 0),
      kd: Number($("qpid-kd").value || 0),
      kf: Number($("qpid-kf").value || 0),
      max_out: Number($("qpid-maxout").value || 0),
      max_i: pidMode === "velocity" ? 0 : Number($("qpid-maxi").value || 0),
    };
  }

  const openProject = projectEditor(state, quickParams, currentTrial, (data, view, quick, binding) => {
    if (binding) {
      if ((pendingTrial() || state.savedTrial) &&
          !confirm("重新绑定会清除当前试调草稿。可取消后先保存工程。确认重新绑定吗？")) return false;
    } else if (!allowReplacement()) return false;
    datasetVersion++;
    applyLoadedDataset(data);
    if (view) {
      if (state.meta.project && typeof view.note === "string") {
        $("project-note").value = $("quick-note").value = view.note.slice(0, 200);
      }
      if (view.trial) {
        const {values, code} = view.trial;
        const valid = values && state.meta.param_schema.every(({key,min,max}) =>
          Number.isFinite(values[key]) && values[key] >= min && values[key] <= max);
        if (valid && (code === undefined || typeof code === "string")) {
          state.savedTrial = {values, code};
          $("btn-load-trial").classList.remove("hidden");
        } else {
          alert("试调草稿格式或参数范围异常，已忽略草稿，仍可使用工程基线。");
        }
      }
      state.scopeWindow = createScopeWindow(state.axis, view.window);
      const radio = [...document.querySelectorAll('input[name="sim-mode"]')].find(el => el.value === view.mode);
      if (radio) { radio.checked = true; state.simMode = radio.value; }
      $("chk-use-checkpoint").checked = view.checkpoint !== false;
      $("sel-replay-scope").value = view.scope === "truncated_log" ? view.scope : "select_in_log";
      if (Number.isInteger(view.fork) && view.fork >= 0 && view.fork < state.frames.length) {
        state.playIdx = state.forkIdx = view.fork;
        state.playTime = state.axis.times[view.fork];
      }
      if (Number.isInteger(view.position) && view.position >= 0 && view.position < state.frames.length) {
        state.playIdx = view.position;
        state.playTime = state.axis.times[view.position];
      }
      if (state.header.is_v2 && Array.isArray(view.channels)) {
        const active = state.activeCustomCh.filter(i => view.channels.includes(i));
        if (active.length) state.activeCustomCh = active;
        buildCustomChannelPills(state.header.channels);
      }
      [...document.querySelectorAll("#scope-tabs .tab-btn")].find(b => b.dataset.view === view.tab && !b.classList.contains("hidden"))?.click();
      invalidateAnalysis();
    }
    if (quick) {
      const {pid, note} = quick;
      setLayoutMode("quick");
      $("quick-note").value = note;
      $("qpid-mode").value = pid.mode;
      ["target","measure","rate","cmd"].forEach((k,i) => { $("qpid-" + k).value = pid.mapping[i]; });
      ["kp","ki","kd","kf","maxout","maxi"].forEach((k,i) => { $("qpid-" + k).value = pid.values[i]; });
      syncQuickPidMode();
      syncGainRanges();
      $("scene-bug").textContent = "快速记录 · " + (note || "已恢复通道和参数，不含工程基线。");
    }
    switchPage("studio");
    state.savedNote = $("quick-note").value;
    state.projectNeedsSave = !!binding;
    refreshActions();
    if (quick?.pid.compared === true) runQuickPid();
    return true;
  }, refreshActions);

  function applyLoadedDataset(data) {
    state.projectNeedsSave = false;
    state.savedNote = $("project-note").value = $("quick-note").value = "";
    state.savedTrial = null;
    $("btn-load-trial").classList.add("hidden");
    state.source = data.source;
    $("log-settings").classList.toggle("hidden", !data.source || !data.header.channels?.length);
    $("log-settings").textContent = data.meta.is_csv ? data.header.sample_rate_hz + " Hz · 通道" : "通道设置";
    const project = !!data.meta.project;
    $("project-note").classList.toggle("hidden", !project);
    $("project-save").classList.toggle("hidden", !project);
    $("project-edit").textContent = project ? "工程设置" : "绑定工程";
    $("btn-load-fixed").classList.toggle("hidden", project);
    $("btn-load-buggy").textContent = project ? "恢复基线" : "恢复原参";
    state.sampleId = data.sample_id;
    state.header = data.header;
    state.meta = data.meta;
    state.hoverIdx = -1;
    state.playing = false;
    updatePlayBtn();
    state.customModel.config.channel = "measure";
    refreshModelChannelOptions();
    state.frames = data.frames || [];
    state.axis = createTimeAxis(state.frames, data.header.sample_rate_hz, data.header.checkpoint_times_us);
    state.scopeWindow = createScopeWindow(state.axis);
    $("scope-tooltip").classList.add("hidden");
    state.frames.forEach((f, i) => { f.t = state.axis.times[i]; });
    state.events = (data.events || []).map(ev => ({...ev, t_ms: state.axis.times[ev.index]}));
    state.code = data.code || "";
    state.params = structuredClone(data.meta.buggy_params || {});
    state.simResult = null;
    state.forkIdx = Math.max(0, Math.min(state.frames.length - 2, data.meta.recommended_fork || 0));
    state.playIdx = state.forkIdx;
    state.playTime = state.axis.times[state.playIdx] || 0;

    const current = $("sample-select").options[0];
    if (current) current.textContent = data.source?.filename || "当前日志";
    $("btn-enter-studio").title = data.meta.title;
    $("sample-select").value = state.samples.some((s) => s.id === data.sample_id) ? data.sample_id : "";
    $("scene-title").textContent = data.meta.title;
    const fmtTag = data.meta.is_csv ? `CSV · ${data.header.sample_rate_hz} Hz` : data.header.is_v2 ? `V2.0 · ${data.header.channels.length}通道 · ${data.header.frame_size}B/帧` : data.header.robot_type_name.split("（")[0];
    $("robot-badge").textContent = fmtTag;
    $("scene-bug").textContent = data.meta.bug_summary;

    // 若为 V2.0 自描述自定义通道文件，显示并默认激活“自定义通道”示波器页签
    const customTab = $("tab-custom-channels");
    if (data.header.is_v2 && data.header.channels && data.header.channels.length > 0) {
      customTab.classList.remove("hidden");
      state.activeCustomCh = data.header.channels.map((_, idx) => idx);
      buildCustomChannelPills(data.header.channels);
      document.querySelectorAll("#scope-tabs .tab-btn").forEach((b) => b.classList.remove("active"));
      customTab.classList.add("active");
      state.scopeView = "custom";
    } else {
      customTab.classList.add("hidden");
      $("custom-ch-bar").classList.add("hidden");
      state.activeCustomCh = [];
      if (state.scopeView === "custom") {
        state.scopeView = "tracking";
        document.querySelectorAll("#scope-tabs .tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === "tracking"));
      }
    }
    $("fix-hint").textContent = `参考修复思路：${data.meta.fix_summary}`;
    if (project) $("fix-hint").textContent = data.meta.fix_summary;
    $("code-filename").textContent = data.meta.algo_file || "algo.c";
    $("code-editor").value = state.code;
    $("compile-error").classList.add("hidden");
    $("compile-status").textContent = "修改后点击上方推演自动热编译";
    const ckCount = data.header.checkpoint_count || 0;
    $("ckpt-label").textContent = ckCount > 0 ? `状态快照 Checkpoint (${ckCount}条)` : "状态快照 (当前文件无快照)";
    $("consistency-card").classList.add("hidden");

    buildParamSliders();
    renderEventChips();
    populateQuickPidSelects();
    // 未绑定的普通 CSV/VOFA+/观测日志默认进入「快速调试」宽屏布局；完整案例/工程进入「深度分析」
    const autoQuick = !data.meta?.project && (data.meta?.is_csv || data.meta?.binding_verified === false);
    setLayoutMode(autoQuick ? "quick" : "full");
    if (project) {
      document.querySelector('#scope-tabs [data-view="tracking"]').click();
      document.querySelector('.itab-btn[data-itab="params"]').click();
    }
    invalidateAnalysis();
  }

  let qpidVersion = 0, previewTimer;
  const gainKeys = ["kp", "ki", "kd"];
  function syncGainRanges() {
    for (const key of gainKeys) {
      const value = Number($("qpid-" + key).value);
      const slider = $("slide-" + key);
      const extent = Math.abs(value) * 2 || 2;
      slider.min = -extent;
      slider.max = extent;
      slider.step = extent / 500;
      slider.value = value;
    }
  }

  function pidInputsChanged() {
    const redraw = !!state.quickPidResult;
    const live = $("qpid-live").checked;
    resetQuickPidUI(live ? "等待重算…" : "设置已改变，点击计算更新曲线。");
    if (redraw) drawScope();
    if (live) previewTimer = setTimeout(() => runQuickPid(), 180);
  }

  function setLayoutMode(mode) {
    state.layoutMode = mode === "quick" ? "quick" : "full";
    const studio = $("page-studio");
    studio.dataset.layout = state.layoutMode;
    studio.classList.remove("narrow-3d");
    $("btn-narrow-3d").setAttribute("aria-pressed", "false");
    document.querySelectorAll("#layout-toggle .lt-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.layout === state.layoutMode);
    });
    const sweepBtn = $("btn-open-sweep");
    if (sweepBtn) sweepBtn.classList.toggle("hidden", state.layoutMode === "quick");
    if (state.layoutMode === "quick") {
      document.querySelectorAll(".itab-btn").forEach((b) => b.classList.toggle("active", b.dataset.itab === "quickpid"));
      document.querySelectorAll(".itab-body").forEach((p) => p.classList.toggle("active", p.id === "itab-quickpid"));
    }
    requestAnimationFrame(() => renderAll());
  }

  function resetQuickPidUI(msg = "选择通道并点击「计算输出对比」，结果会直接叠画在示波器上。") {
    clearTimeout(previewTimer);
    qpidVersion++;
    state.quickPidResult = null;
    if (state.frames.length) updateTelemetry(state.playIdx);
    $("qpid-actions").classList.add("hidden");
    const card = $("qpid-result");
    if (card) {
      card.className = "verdict-card";
      card.textContent = msg;
    }
  }

  function syncQuickPidMode() {
    const isVel = $("qpid-mode")?.value === "velocity";
    const ki = $("qpid-ki"), maxi = $("qpid-maxi");
    $("slide-ki").disabled = isVel;
    if (ki) ki.disabled = isVel;
    if (maxi) maxi.disabled = isVel;
    const hint = $("qpid-mode-hint");
    if (hint) {
      hint.textContent = isVel
        ? "速度式模式：仅启用 Kp / Kd / Kf 与总输出限幅（已禁用 Ki 与 max_i）"
        : "位置式 PID：启用 Kp / Ki / Kd / Kf 与积分/总输出限幅";
    }
  }

  function populateQuickPidSelects() {
    const sels = ["qpid-target", "qpid-measure", "qpid-rate", "qpid-cmd"].map((id) => $(id));
    if (!sels[0]) return;
    const isCustom = Boolean(state.header?.channels?.length);
    const opts = isCustom
      ? state.header.channels.map((c, i) => ({ v: `ch:${i}`, t: `${c.name}${c.unit ? ` (${c.unit})` : ""}`, role: c.role }))
      : [
          { v: "target", t: "目标 (target)", role: 1 },
          { v: "measure", t: "反馈 (measure)", role: 2 },
          { v: "rate", t: "速率 (rate)", role: 3 },
          { v: "cmd_out", t: "输出 (cmd_out)", role: 4 },
        ];
    const roleDefaults = [1, 2, 3, 4];
    sels.forEach((sel, idx) => {
      sel.replaceChildren();
      if (idx >= 2) sel.add(new Option("（不使用）", ""));
      opts.forEach((o) => sel.add(new Option(o.t, o.v)));
      const match = opts.find((o) => o.role === roleDefaults[idx]);
      if (match) sel.value = match.v;
      else if (idx < 2 && opts[idx]) sel.value = opts[idx].v;
    });
    // 只有已绑定/内置样本才预填对应基线参数；新导入未绑定的 CSV/V2 必须重置默认参数，防止串用上一案例
    const bp = (state.meta?.binding_verified || state.meta?.project) ? state.meta?.buggy_params : null;
    $("qpid-kp").value = bp ? (bp.kp ?? 1) : 1;
    $("qpid-ki").value = bp ? (bp.ki ?? 0) : 0;
    $("qpid-kd").value = bp ? (bp.kd ?? 0) : 0;
    $("qpid-kf").value = bp ? (bp.kf ?? 0) : 0;
    $("qpid-maxout").value = bp ? (bp.max_out ?? 0) : 0;
    $("qpid-maxi").value = bp ? (bp.max_i ?? 0) : 0;
    $("qpid-mode").value = "position";
    $("qpid-live").checked = false;
    syncQuickPidMode();
    syncGainRanges();
    resetQuickPidUI();
  }

  function pidValue(frame, spec) {
    if (!spec) return null;
    return spec.startsWith("ch:") ? frame.ch?.[Number(spec.slice(3))] : frame[spec];
  }

  function exportPidCsv() {
    const result = state.quickPidResult;
    if (!result) return;
    const {mapping, series, params} = result;
    const rows = [["t_us", "target", "measure", "rate", "cmd_out", "pid_out", "pid_minus_actual",
      "pid_p", "pid_i", "pid_d", "pid_mode", ...Object.keys(params)].join(",")];
    const settings = [result.mode, ...Object.values(params)].join(",");
    state.frames.forEach((frame, i) => {
      const actual = pidValue(frame, mapping.cmd_out), out = series.cmd_out[i];
      const delta = Number.isFinite(out) && Number.isFinite(actual) ? +(out - actual).toFixed(6) : "";
      rows.push([Math.round(frame.t * 1000), pidValue(frame, mapping.target), pidValue(frame, mapping.measure),
        pidValue(frame, mapping.rate), actual, out, delta, series.p_term[i], series.i_term[i], series.d_term[i], settings].join(","));
    });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([rows.join("\r\n")], {type:"text/csv;charset=utf-8"}));
    link.download = (state.source?.filename || "log").replace(/\.[^.]+$/, "") + "-PID.csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }

  async function runQuickPid(action = "run") {
    if (!state.sampleId || !state.frames.length) return;
    const redraw = !!state.quickPidResult;
    resetQuickPidUI("计算中…");
    if (redraw) drawScope();
    const reqVer = qpidVersion;
    const reqSid = state.sampleId;
    const mapping = {
      target: $("qpid-target").value,
      measure: $("qpid-measure").value,
      rate: $("qpid-rate").value || null,
      cmd_out: $("qpid-cmd").value || null,
    };
    const pidMode = $("qpid-mode").value;
    if (!mapping.target || !mapping.measure || mapping.target === mapping.measure) {
      resetQuickPidUI("请分别选择不同的目标和反馈通道。");
      return;
    }
    if (action === "run" && [...document.querySelectorAll(".qpid-params input[type=number]")]
      .some(el => !el.disabled && (!el.value || !el.validity.valid))) {
      resetQuickPidUI("请填写有效参数，限幅不能为负值。");
      return;
    }
    const body = {
      sample_id: reqSid,
      action,
      pid_mode: pidMode,
      mapping,
      params: quickParams(),
    };
    const card = $("qpid-result");
    try {
      const res = await fetch("/api/quick_pid", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      // 丢弃过期异步响应（切换日志或重新发起计算后绝不污染当前结果）
      if (reqVer !== qpidVersion || reqSid !== state.sampleId) return;
      if (!data.ok) throw new Error(data.error || "计算失败");
      if (action === "estimate") {
        const e = data.estimate;
        $("qpid-kp").value = e.kp;
        $("qpid-ki").value = e.ki;
        $("qpid-kd").value = e.kd;
        $("qpid-maxout").value = e.max_out;
        $("qpid-maxi").value = e.max_i;
        $("qpid-kf").value = 0; // 估算只拟合 P、I、D，不能沿用旧前馈
        syncGainRanges();
        if ($("qpid-live").checked) previewTimer = setTimeout(() => runQuickPid(), 180);
        card.className = "verdict-card caution";
        card.textContent = `已填入估算初值（样本 ${e.samples} 帧）：Kp=${e.kp}, Ki=${e.ki}, Kd=${e.kd}。${e.note}`;
        return;
      }
      state.quickPidResult = {...data.result, mapping, params:body.params};
      updateTelemetry(state.playIdx);
      if (mapping.cmd_out?.startsWith("ch:")) {
        const index = Number(mapping.cmd_out.slice(3));
        if (!state.activeCustomCh.includes(index)) {
          state.activeCustomCh.push(index);
          buildCustomChannelPills(state.header.channels);
        }
        if (!["custom", "output"].includes(state.scopeView)) $("tab-custom-channels").click();
      }
      $("qpid-actions").classList.remove("hidden");
      $("btn-qpid-peak").classList.toggle("hidden", !data.result.max_abs_err);
      card.className = "verdict-card good";
      const r = data.result;
      card.textContent = r.has_real_cmd
        ? `输出对比完成（${r.compared_frames} 帧）：RMSE=${r.rmse_cmd}，最大误差=${r.max_abs_err}，峰值 ${r.peak_real_cmd} → ${r.peak_sim_cmd}，饱和 ${r.saturation_frames} 帧。${r.note}`
        : `已生成重算输出（峰值 ${r.peak_sim_cmd}，饱和 ${r.saturation_frames} 帧）。${r.note}`;
      if (state.scopeView !== "custom" && state.scopeView !== "output") {
        document.querySelector('#scope-tabs .tab-btn[data-view="output"]')?.click();
      } else {
        drawScope();
      }
    } catch (err) {
      if (reqVer !== qpidVersion || reqSid !== state.sampleId) return;
      card.className = "verdict-card warn";
      card.textContent = err.message;
    }
  }

  function buildCustomChannelPills(channels) {
    const bar = $("custom-ch-bar");
    bar.innerHTML = "";
    const allBtn = document.createElement("button");
    allBtn.type = "button";
    allBtn.className = "ch-all-btn";
    allBtn.textContent = "全显";
    allBtn.title = "显示全部通道（双击某个通道标签可单独聚焦）";
    allBtn.addEventListener("click", () => {
      state.activeCustomCh = channels.map((_, i) => i);
      buildCustomChannelPills(channels);
      drawScope();
    });
    bar.appendChild(allBtn);

    channels.forEach((ch, idx) => {
      const btn = document.createElement("button");
      btn.className = "ch-pill" + (state.activeCustomCh.includes(idx) ? " active" : "");
      btn.title = "单击开关 · 双击单独查看此通道";
      btn.innerHTML = `<span class="ch-dot" style="background:${ch.color}"></span>${escaped(ch.name)}${ch.unit ? `(${escaped(ch.unit)})` : ""}`;
      btn.addEventListener("click", () => {
        const pos = state.activeCustomCh.indexOf(idx);
        if (pos >= 0 && state.activeCustomCh.length > 1) {
          state.activeCustomCh.splice(pos, 1);
        } else if (pos < 0) {
          state.activeCustomCh.push(idx);
        }
        btn.classList.toggle("active", state.activeCustomCh.includes(idx));
        drawScope();
      });
      btn.addEventListener("dblclick", (e) => {
        e.preventDefault();
        state.activeCustomCh = [idx];
        buildCustomChannelPills(channels);
        drawScope();
      });
      bar.appendChild(btn);
    });
  }

  function resetVerdict() {
    const vc = $("verdict-card");
    vc.className = "verdict-card";
    vc.innerHTML = `<div class="verdict-text">已定位推荐分叉点 <strong>${frameTimeStr(state.forkIdx)}</strong>。可先点击「填入参考参数」或直接修改 C 代码后推演。</div>`;
    if (state.appInfo?.compiler?.available === false) vc.textContent = "自检和推演需要 GCC 或 Clang，安装后重启工作台。可先切到「快速调试」查看波形和对比 PID。";
    else if (state.meta?.project) vc.textContent = state.meta.baseline_passed ? "工程基线已核对，等待推演" : "请先用工程基线自检，至少保留 5 帧。";
    else if (!analysisAvailable()) vc.textContent = state.meta?.binding_warning || "当前可查看波形。运行控制器需要 GCC 或 Clang。";
    $("metrics-grid").innerHTML = "";
  }

  function frameTimeStr(idx) {
    const f = state.frames[idx];
    return f ? `${(f.t / 1000).toFixed(3)}s` : "0.000s";
  }

  // ==========================================
  // 参数滑块动态构建
  // ==========================================
  function getParamVal(key) {
    if (key.startsWith("aux")) {
      const i = parseInt(key.slice(3), 10);
      return (state.params.aux && state.params.aux[i]) || 0;
    }
    return state.params[key] ?? 0;
  }

  function setParamVal(key, val) {
    if (key.startsWith("aux")) {
      const i = parseInt(key.slice(3), 10);
      if (!state.params.aux) state.params.aux = [0, 0, 0, 0, 0, 0, 0, 0];
      state.params.aux[i] = val;
    } else {
      state.params[key] = val;
    }
  }

  function currentTrial() {
    const baseline = state.meta.project;
    const values = Object.fromEntries(state.meta.param_schema.map(({key}) => [key, getParamVal(key)]));
    const code = $("code-editor").value;
    if (code !== baseline.code.replace(/\r\n?/g, "\n")) return {values, code};
    if (JSON.stringify(state.params) !== JSON.stringify(baseline.params)) return {values};
    return null;
  }

  function buildParamSliders() {
    const box = $("param-sliders");
    box.innerHTML = "";
    const schema = (state.meta && state.meta.param_schema) || [];
    for (const item of schema) {
      const val = getParamVal(item.key);
      const wrap = document.createElement("div");
      wrap.className = "slider-item";
      wrap.innerHTML = `
        <div class="slider-head">
          <span>${item.label}</span>
          <input class="param-number" type="number" aria-label="${item.key}" id="val-${item.key}"
            min="${item.min}" max="${item.max}" step="any" required value="${val}" />
        </div>
        <input id="sl-${item.key}" type="range" min="${item.min}" max="${item.max}" step="${item.step}" value="${val}" />
      `;
      const input = wrap.querySelector('input[type="range"]');
      const field = wrap.querySelector(".param-number");
      field.title = "范围 " + item.min + " 至 " + item.max;
      field.addEventListener("input", () => {
        if (field.validity.valid) {
          input.value = field.value;
          setParamVal(item.key, field.valueAsNumber);
        }
        invalidateAnalysis();
      });
      input.addEventListener("input", () => {
        const num = parseFloat(input.value);
        setParamVal(item.key, num);
        field.value = num;
        invalidateAnalysis();
      });
      box.appendChild(wrap);
    }
  }

  function syncSliders() {
    const schema = (state.meta && state.meta.param_schema) || [];
    for (const item of schema) {
      const v = getParamVal(item.key);
      const sl = $(`sl-${item.key}`);
      const lbl = $(`val-${item.key}`);
      if (sl) sl.value = v;
      if (lbl) lbl.value = v;
    }
  }

  // ==========================================
  // 事件绑定
  // ==========================================
  function bindEvents() {
    // 左侧应用导航切换
    document.querySelectorAll(".rail-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchPage(btn.dataset.page));
    });
    $("rail-home-logo").addEventListener("click", () => switchPage("home"));
    $("btn-enter-studio").addEventListener("click", () => switchPage("studio"));
    $("btn-demo-pid").onclick = () => {
      const rows = ["t_us,target,measure,gyro,out"];
      // 离散单轴模型。每拍先记录控制器输入与输出，再推进速度和位置。
      let measure = 0, rate = 0;
      for (let i = 0; i < 1200; i++) {
        const t = i / 200;
        const target = 20 * Math.sin(3*t) + 5 * Math.sin(12*t);
        const out = 2 * (target - measure) - .1 * rate;
        rows.push([i*5000, target, measure, rate, out].join(","));
        rate += (100 * out - 3 * rate) / 200;
        measure += rate / 200;
      }
      handleUploadFile(new File([rows.join("\n")], "模拟练习-200Hz.csv"), {header:true, time:0, unit:"us"});
    };
    $("btn-go-capture").onclick = () => switchPage("capture");
    $("btn-go-connect").addEventListener("click", () => switchPage("connect"));
    $("home-file-input").addEventListener("change", (e) => {
      const f = e.target.files[0];
      if (f) handleUploadFile(f);
      e.target.value = "";
    });
    ["gen-type", "gen-hz", "gen-sec", "gen-name", "gen-lite-ch"].forEach((id) => {
      $(id).addEventListener("input", refreshSnippet);
    });
    document.querySelectorAll(".gen-mode-tabs .tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".gen-mode-tabs .tab-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.genMode = btn.dataset.genmode;
        $("gen-type-wrap").classList.toggle("hidden", state.genMode !== "v1");
        $("gen-lite-ch-wrap").classList.toggle("hidden", state.genMode !== "lite");
        $("gen-v2-editor").classList.toggle("hidden", state.genMode !== "v2");
        if (state.genMode === "v2") renderV2ChannelEditor();
        refreshSnippet();
      });
    });
    $("btn-add-ch").addEventListener("click", () => {
      if (state.v2Channels.length >= 32) return;
      state.v2Channels.push({ name: `ch_${state.v2Channels.length}`, unit: "", role: 0 });
      renderV2ChannelEditor();
      refreshSnippet();
    });
    $("btn-gen-pack").addEventListener("click", downloadSdk);
    $("btn-gen-copy").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("gen-code-out").textContent);
        $("btn-gen-copy").textContent = "✅ 已复制到剪贴板";
        setTimeout(() => { $("btn-gen-copy").textContent = "复制接入代码"; }, 1800);
      } catch (e) {
        alert("复制失败，请手动全选复制");
      }
    });

    $("sample-select").addEventListener("change", async (e) => {
      if (e.target.value) {
        const id = e.target.value;
        e.target.value = state.samples.some(s => s.id === state.sampleId) ? state.sampleId : "";
        if (await loadSample(id)) switchPage("studio");
      }
    });

    $("file-input").addEventListener("change", (e) => {
      const f = e.target.files[0];
      if (f) handleUploadFile(f);
      e.target.value = "";
    });

    // 拖放与文件选择器使用相同的日志和工程导入流程
    window.addEventListener("dragover", (e) => {
      e.preventDefault();
      $("drop-overlay").classList.remove("hidden");
    });
    $("drop-overlay").addEventListener("dragleave", () => {
      $("drop-overlay").classList.add("hidden");
    });
    window.addEventListener("drop", (e) => {
      e.preventDefault();
      $("drop-overlay").classList.add("hidden");
      const f = e.dataTransfer && e.dataTransfer.files[0];
      if (f) handleUploadFile(f);
    });

    // 示波器频道切换
    document.querySelectorAll("#scope-tabs .tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("#scope-tabs .tab-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.scopeView = btn.dataset.view;
        drawScope();
      });
    });

    // 右侧检查器 Tab 切换
    document.querySelectorAll(".itab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".itab-btn").forEach((b) => b.classList.remove("active"));
        document.querySelectorAll(".itab-body").forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        $(`itab-${btn.dataset.itab}`).classList.add("active");
      });
    });

    // 推演模式
    document.querySelectorAll('input[name="sim-mode"]').forEach((r) => {
      r.addEventListener("change", (e) => {
        state.simMode = e.target.value;
        invalidateAnalysis();
      });
    });

    $("cancel-analysis").addEventListener("click", () => {
      invalidateAnalysis();
      $("compile-status").textContent = "已取消计算";
    });
    $("cancel-sweep").addEventListener("click", () => {
      cancelJob("sweep");
      $("sweep-status").textContent = "已取消扫描";
    });
    $("code-editor").addEventListener("input", invalidateAnalysis);
    for (const id of ["chk-use-checkpoint", "sel-replay-scope"]) $(id).addEventListener("change", invalidateAnalysis);
    $("btn-run-sim").addEventListener("click", runSimulation);
    $("btn-verify-replay").addEventListener("click", runConsistencyCheck);
    $("log-settings").onclick = showLogSettings;
    $("log-cancel").onclick = () => $("log-dialog").close();
    $("log-form").onsubmit = applyLogSettings;
    $("btn-qpid-run").addEventListener("click", () => runQuickPid("run"));
    $("btn-qpid-est").addEventListener("click", () => runQuickPid("estimate"));
    for (const key of gainKeys) {
      const slider = $("slide-" + key), field = $("qpid-" + key);
      slider.oninput = () => { field.value = +Number(slider.value).toPrecision(8); pidInputsChanged(); };
      field.oninput = syncGainRanges;
    }
    document.querySelectorAll(".qpid-params input[type=number], .qpid-grid select").forEach(el => {
      el.addEventListener("input", () => {
        if (el.id === "qpid-mode") syncQuickPidMode();
        pidInputsChanged();
        if (el.tagName === "SELECT") renderAll();
      });
    });
    $("qpid-live").onchange = () => {
      if ($("qpid-live").checked) pidInputsChanged();
      else if (!state.quickPidResult) resetQuickPidUI();
    };
    $("btn-qpid-export").onclick = exportPidCsv;
    $("btn-qpid-focus").onclick = () => {
      if (state.scopeStack) $("scope-stack").click();
      if (state.scopeNormalize) $("scope-norm").click();
      document.querySelector('#scope-tabs [data-view="output"]').click();
    };
    $("btn-qpid-peak").onclick = () => {
      const idx = state.quickPidResult?.max_err_index;
      if (!Number.isInteger(idx)) return;
      $("btn-qpid-focus").click();
      stepFrame(idx - state.playIdx);
    };
    $("btn-qpid-clear").addEventListener("click", () => {
      resetQuickPidUI("已清除快速 PID 输出曲线。");
      drawScope();
    });
    document.querySelectorAll("#layout-toggle .lt-btn").forEach((btn) => {
      btn.addEventListener("click", () => setLayoutMode(btn.dataset.layout));
    });
    $("btn-show-3d").addEventListener("click", () => setLayoutMode("full"));
    $("btn-narrow-3d").onclick = () => {
      const shown = $("page-studio").classList.toggle("narrow-3d");
      $("btn-narrow-3d").setAttribute("aria-pressed", String(shown));
      renderAll();
    };
    $("scope-norm").addEventListener("click", () => {
      state.scopeNormalize = !state.scopeNormalize;
      if (state.scopeNormalize) state.scopeStack = false;
      $("scope-norm").classList.toggle("active", state.scopeNormalize);
      $("scope-stack").classList.toggle("active", state.scopeStack);
      drawScope();
    });
    $("scope-stack").addEventListener("click", () => {
      state.scopeStack = !state.scopeStack;
      if (state.scopeStack) state.scopeNormalize = false;
      $("scope-stack").classList.toggle("active", state.scopeStack);
      $("scope-norm").classList.toggle("active", state.scopeNormalize);
      drawScope();
    });
    $("btn-load-trial").onclick = () => {
      const trial = state.savedTrial;
      if (!trial || !state.meta?.project) return;
      if ((trial.code !== undefined || currentTrial()) &&
          !confirm("载入将替换编辑器里的试调参数和代码。草稿独立于基线指纹，请核对来源和代码后再运行。继续吗？")) return;
      state.params = structuredClone(state.meta.project.params);
      for (const {key} of state.meta.param_schema) setParamVal(key, trial.values[key]);
      $("code-editor").value = trial.code ?? state.meta.project.code;
      syncSliders();
      invalidateAnalysis();
      if (trial.code !== undefined) document.querySelector('.itab-btn[data-itab="code"]').click();
    };
    $("btn-load-buggy").addEventListener("click", () => {
      if (!state.meta) return;
      if (pendingTrial() && !confirm("恢复基线会替换未保存的试调参数和代码。继续吗？")) return;
      state.params = structuredClone(state.meta.buggy_params);
      if (state.meta.project) {
        $("code-editor").value = state.meta.project.code;
        syncSliders();
        invalidateAnalysis();
        return;
      }
      syncSliders();
      invalidateAnalysis();
      runSimulation();
    });
    $("btn-load-fixed").addEventListener("click", () => {
      if (!state.meta) return;
      state.params = structuredClone(state.meta.fixed_params);
      syncSliders();
      invalidateAnalysis();
      runSimulation();
    });

    // 播放控制
    $("btn-play").addEventListener("click", () => {
      state.playing = !state.playing;
      updatePlayBtn();
    });
    $("btn-step-back").addEventListener("click", () => stepFrame(-1));
    $("btn-step-fwd").addEventListener("click", () => stepFrame(1));
    $("speed-select").addEventListener("change", (e) => {
      state.speed = parseFloat(e.target.value) || 0.25;
    });
    $("btn-set-fork").addEventListener("click", () => {
      state.forkIdx = Math.max(0, Math.min(state.frames.length - 2, Math.round(state.playIdx)));
      invalidateAnalysis();
    });

    // 键盘快捷键
    window.addEventListener("keydown", (e) => {
      if (!$("sweep-modal").classList.contains("hidden")) {
        if (e.code === "Escape") $("btn-close-sweep").click();
        return;
      }
      if (document.querySelector("dialog[open]") || e.target.tagName === "SELECT") return;
      if (e.target.tagName === "TEXTAREA" || e.target.tagName === "INPUT") return;
      if (e.target.closest("#event-chips")) return;
      if (e.code === "Space") {
        e.preventDefault();
        state.playing = !state.playing;
        updatePlayBtn();
      } else if (e.code === "ArrowLeft") {
        e.preventDefault();
        stepFrame(e.shiftKey ? -20 : -1);
      } else if (e.code === "ArrowRight") {
        e.preventDefault();
        stepFrame(e.shiftKey ? 20 : 1);
      }
    });

    // Code editor Tab 缩进支持
    $("code-editor").addEventListener("keydown", (e) => {
      if (e.key === "Tab") {
        e.preventDefault();
        const ta = e.target;
        const s = ta.selectionStart;
        const end = ta.selectionEnd;
        ta.value = ta.value.substring(0, s) + "    " + ta.value.substring(end);
        ta.selectionStart = ta.selectionEnd = s + 4;
        invalidateAnalysis();
      }
    });

    // 时间轴拖拽与点击
    const tl = $("canvas-timeline");
    tl.addEventListener("mousedown", (e) => {
      state.draggingTimeline = true;
      seekByCanvasX(tl, e.clientX);
    });
    window.addEventListener("mousemove", (e) => {
      if (state.draggingTimeline) seekByCanvasX(tl, e.clientX);
    });
    window.addEventListener("mouseup", () => {
      state.draggingTimeline = false;
    });

    const sc = $("canvas-scope");
    $("scope-wrap").addEventListener("scroll", hideTip, { passive:true });
    let drag = null;
    function fraction(e) {
      const rect = sc.getBoundingClientRect();
      return (e.clientX - rect.left - scopeLeft) / Math.max(1, rect.width - scopeLeft - scopeRight);
    }
    function hideTip() {
      state.hoverIdx = -1;
      $("scope-tooltip").classList.add("hidden");
    }
    function refreshWindow() {
      hideTip();
      drawScope();
      drawTimeline(state.playIdx);
    }
    sc.addEventListener("wheel", e => {
      const x = fraction(e);
      if (!state.frames.length || x < 0 || x > 1 || e.ctrlKey || !e.deltaY) return;
      const wrap = $("scope-wrap");
      if (state.scopeStack && wrap.scrollHeight > wrap.clientHeight && !e.shiftKey) return;
      e.preventDefault();
      state.scopeWindow.zoom(x, e.deltaY < 0 ? 0.75 : 4 / 3);
      refreshWindow();
    }, { passive: false });
    sc.addEventListener("pointerdown", e => {
      if (!state.frames.length || !e.isPrimary || e.button !== 0) return;
      sc.setPointerCapture(e.pointerId);
      state.playing = false;
      updatePlayBtn();
      drag = { id:e.pointerId, x:e.clientX, start:state.scopeWindow.start, view:state.scopeWindow };
    });
    sc.addEventListener("pointermove", e => {
      if (!state.frames.length) return;
      const rect = sc.getBoundingClientRect();
      if (drag?.id === e.pointerId && drag.view === state.scopeWindow) {
        const dx = e.clientX - drag.x;
        if (!drag.moved && Math.abs(dx) < 4) return;
        drag.moved = true;
        sc.classList.add("dragging");
        drag.view.pan(drag.start - drag.view.start - dx * drag.view.span / Math.max(1, rect.width - scopeLeft - scopeRight));
        refreshWindow();
        return;
      }
      const x = fraction(e);
      const nearest = state.scopeWindow.nearest(x);
      const position = state.scopeWindow.ratio(nearest);
      if (x >= 0 && x <= 1 && position >= 0 && position <= 1) {
        state.hoverIdx = nearest;
        updateTooltip(e.clientX - rect.left, e.clientY - rect.top);
      } else hideTip();
      drawScope();
    });
    sc.addEventListener("pointerleave", () => { hideTip(); drawScope(); });
    sc.addEventListener("lostpointercapture", e => {
      if (drag?.id === e.pointerId) drag = null;
      sc.classList.remove("dragging");
    });
    sc.addEventListener("pointerup", e => {
      if (drag?.id !== e.pointerId || drag.moved || drag.view !== state.scopeWindow) return;
      const i = drag.view.nearest(Math.max(0, Math.min(1, fraction(e))));
      if (drag.view.ratio(i) < 0 || drag.view.ratio(i) > 1) return;
      if (e.shiftKey) drag.view.a = i;
      else if (e.altKey) drag.view.b = i;
      else {
        state.playIdx = i;
        state.playTime = state.axis.times[i];
      }
      hideTip();
      renderAll();
    });
    for (const key of ["a", "b"]) {
      $("cursor-" + key).onclick = () => {
        if (!state.frames.length) return;
        state.scopeWindow[key] = state.playIdx;
        drawScope();
      };
    }
    $("cursor-clear").onclick = () => {
      if (!state.frames.length) return;
      state.scopeWindow.a = state.scopeWindow.b = null;
      drawScope();
    };
    $("scope-reset").onclick = () => {
      if (!state.frames.length) return;
      state.scopeWindow.reset();
      refreshWindow();
    };

    // 批量自动调参弹窗
    function describeSweep() {
      const n = state.frames.length;
      let hint = "辨识区间还需要足够的输出变化。";
      if (state.simMode === "shadow") hint = "开环回放不支持排名，请选择条件推演或独立预测。";
      else if (state.forkIdx < 30 || n - state.forkIdx < 5)
        hint = n < 35 ? "记录太短，扫描至少需要 35 帧。" : "分叉前至少需 30 帧，从分叉点起至少需 5 帧。";
      $("sweep-window").textContent = "分叉点 " + frameTimeStr(state.forkIdx) + " · 前 " + state.forkIdx +
        " 帧，评估 " + (n - state.forkIdx) + " 帧。" + hint;
      const next = Math.max(30, Math.floor(n / 2));
      $("sweep-move").textContent = "将分叉点移到 " + frameTimeStr(next);
      $("sweep-move").onclick = () => {
        state.forkIdx = next;
        stepFrame(next - state.playIdx);
        invalidateAnalysis();
        describeSweep();
      };
    }
    $("btn-open-sweep").addEventListener("click", () => {
      describeSweep();
      $("sweep-modal").classList.remove("hidden");
    });
    $("btn-close-sweep").addEventListener("click", () => $("sweep-modal").classList.add("hidden"));
    $("btn-exec-sweep").addEventListener("click", runSweep);

    // 收黑匣子视图控制
    $("btn-cap-refresh").addEventListener("click", () => refreshCapturePorts());
    $("cap-port").onchange = () => {
      lostSelection = false;
      $("cap-start-error").classList.add("hidden");
      $("cap-port-hint").textContent = $("cap-port").value ? "请核对设备及发送端设置，点击开始后才会打开串口。" : "请选择实际连接的端口。";
      updateCaptureStart();
    };
    $("btn-cap-refresh-files").addEventListener("click", pollCaptureStatus);
    restoreCaptureSettings();
    $("cap-mode").onchange = () => { $("cap-start-error").classList.add("hidden"); syncCaptureMode(); pollCaptureStatus(); };
    for (const id of ["cap-hz","cap-channels","cap-baud"]) $(id).oninput = captureBudget;
    $("cap-pid").onclick = () => {
      $("cap-channels").value = 4;
      $("cap-names").value = "target,measure,gyro,out";
      captureBudget();
    };
    $("btn-cap-start").addEventListener("click", startCapture);
    $("btn-cap-stop").addEventListener("click", stopCapture);
    $("btn-cap-save-pending").addEventListener("click", savePendingCapture);

    // 轻量化 3D 模型导入与视角交互
    $("btn-open-model").addEventListener("click", () => {
      refreshModelChannelOptions();
      syncModelModalUI();
      $("model-modal").classList.remove("hidden");
    });
    $("btn-close-model").addEventListener("click", () => $("model-modal").classList.add("hidden"));
    $("btn-apply-model").addEventListener("click", () => {
      saveModelConfig();
      $("model-modal").classList.add("hidden");
      draw3D(Math.round(state.playIdx));
    });
    $("input-model-base").addEventListener("change", (e) => {
      const f = e.target.files && e.target.files[0];
      if (f) handleLoadModelFile("base", f);
      e.target.value = "";
    });
    $("input-model-moving").addEventListener("change", (e) => {
      const f = e.target.files && e.target.files[0];
      if (f) handleLoadModelFile("moving", f);
      e.target.value = "";
    });
    $("btn-clear-base").addEventListener("click", () => clearModelSlot("base"));
    $("btn-clear-moving").addEventListener("click", () => clearModelSlot("moving"));
    $("btn-reset-model").addEventListener("click", resetAllCustomModels);

    ["model-channel", "model-axis", "model-unit", "model-style", "model-invert"].forEach((id) => {
      $(id).addEventListener("change", () => {
        const cfg = state.customModel.config;
        cfg.channel = $("model-channel").value || "measure";
        cfg.axis = $("model-axis").value || "y";
        cfg.unit = $("model-unit").value || "deg";
        cfg.style = $("model-style").value || "shaded";
        cfg.invert = $("model-invert").checked;
        saveModelConfig();
        draw3D(Math.round(state.playIdx));
      });
    });

    const c3d = $("canvas-3d");
    c3d.addEventListener("mousedown", (e) => {
      if (!hasCustomModel()) return;
      state.customModel.cam.dragging = true;
      state.customModel.cam.lastX = e.clientX;
      state.customModel.cam.lastY = e.clientY;
    });
    window.addEventListener("mousemove", (e) => {
      const cam = state.customModel.cam;
      if (!cam.dragging) return;
      const dx = e.clientX - cam.lastX;
      const dy = e.clientY - cam.lastY;
      cam.lastX = e.clientX;
      cam.lastY = e.clientY;
      cam.yaw += dx * 0.01;
      cam.pitch = Math.max(-1.35, Math.min(1.35, cam.pitch + dy * 0.01));
      draw3D(Math.round(state.playIdx));
    });
    window.addEventListener("mouseup", () => {
      state.customModel.cam.dragging = false;
    });
    c3d.addEventListener("wheel", (e) => {
      if (!hasCustomModel()) return;
      e.preventDefault();
      const cam = state.customModel.cam;
      const factor = e.deltaY > 0 ? 0.92 : 1.09;
      cam.zoom = Math.max(0.45, Math.min(3.2, cam.zoom * factor));
      draw3D(Math.round(state.playIdx));
    }, { passive: false });
    c3d.addEventListener("dblclick", () => {
      if (!hasCustomModel()) return;
      state.customModel.cam.yaw = 0.55;
      state.customModel.cam.pitch = 0.42;
      state.customModel.cam.zoom = 1.0;
      draw3D(Math.round(state.playIdx));
    });

    window.addEventListener("resize", () => renderAll());
  }

  function stepFrame(delta) {
    if (!state.frames.length) return;
    state.playing = false;
    updatePlayBtn();
    state.playIdx = Math.max(0, Math.min(state.frames.length - 1, Math.round(state.playIdx) + delta));
    state.playTime = state.axis.times[state.playIdx];
    renderAll();
  }

  function updatePlayBtn() {
    $("btn-play").textContent = state.playing ? "⏸" : "▶";
  }

  function seekByCanvasX(canvas, clientX) {
    if (!state.frames.length) return;
    const rect = canvas.getBoundingClientRect();
    const padL = 68, padR = 14;
    const ratio = Math.max(0, Math.min(1, (clientX - rect.left - padL) / Math.max(1, rect.width - padL - padR)));
    state.playIdx = state.axis.nearest(ratio);
    state.playTime = state.axis.times[state.playIdx];
    renderAll();
  }

  function showLogSettings() {
    const csv = state.source.csv_options;
    const clock = $("log-source");
    $("log-clock").hidden = !csv;
    clock.options[0].disabled = csv?.time == null;
    clock.value = csv?.time != null && !csv.fixed ? "original" : "fixed";
    $("log-unit").value = csv?.unit || "us";
    $("log-hz").value = state.header.sample_rate_hz;
    clock.onchange = () => {
      const fixed = clock.value === "fixed";
      $("log-hz").disabled = $("log-hz-row").hidden = !csv || !fixed;
      $("log-unit-row").hidden = !csv || fixed;
      $("log-notice").textContent = !csv ? "二进制日志沿用设备时间戳。" :
        fixed ? "按等间隔重建时间轴，无法判断漏拍。原始时间列可随时恢复。" : "按原始时间列计算周期并保留断层。";
    };
    clock.onchange();
    $("log-error").textContent = "";
    $("log-names").replaceChildren(...state.header.channels.map((ch,i) => {
      const label = document.createElement("label"), input = document.createElement("input");
      label.textContent = "CH" + (i+1) + (ch.unit ? " · " + ch.unit : "");
      input.value = ch.name;
      input.required = true;
      input.maxLength = 64;
      input.className = "ctrl-input";
      label.append(input);
      return label;
    }));
    $("log-dialog").showModal();
  }

  async function applyLogSettings(e) {
    e.preventDefault();
    const dialog = $("log-dialog");
    const source = structuredClone(state.source);
    source.aliases = [...$("log-names").querySelectorAll("input")].map(el => el.value.trim());
    const csv = source.csv_options;
    if (csv) {
      csv.fixed = $("log-source").value === "fixed";
      if (csv.fixed) csv.hz = Number($("log-hz").value);
      else csv.unit = $("log-unit").value;
    }
    const config = state.meta.project;
    const version = ++datasetVersion;
    $("log-apply").disabled = true;
    try {
      const body = config ? {source, config} : source;
      const data = await fetch(config ? "/api/project" : "/api/upload", {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body),
      }).then(r => r.json());
      if (!dialog.open || version !== datasetVersion) return;
      if (!data.ok) throw Error(data.error);
      const {forkIdx, playIdx, scopeWindow, scopeView, activeCustomCh, layoutMode, params, savedTrial, savedNote} = state;
      const code = $("code-editor").value;
      const fields = [...document.querySelectorAll(".qpid-grid select,.qpid-params input[type=number],#quick-note")].map(el => [el.id,el.value]);
      invalidateAnalysis();
      applyLoadedDataset(data);
      state.params = params;
      state.savedTrial = savedTrial;
      state.savedNote = savedNote;
      state.projectNeedsSave = !!config;
      $("btn-load-trial").classList.toggle("hidden", !savedTrial);
      state.code = $("code-editor").value = code;
      syncSliders();
      state.forkIdx = forkIdx;
      state.playIdx = playIdx;
      state.playTime = state.axis.times[playIdx];
      state.scopeWindow.a = scopeWindow.a;
      state.scopeWindow.b = scopeWindow.b;
      state.activeCustomCh = activeCustomCh;
      buildCustomChannelPills(state.header.channels);
      fields.forEach(([id,value]) => { $(id).value = value; });
      $("project-note").value = $("quick-note").value;
      syncQuickPidMode();
      syncGainRanges();
      setLayoutMode(layoutMode);
      document.querySelector('#scope-tabs [data-view="' + scopeView + '"]')?.click();
      dialog.close();
      invalidateAnalysis();
    } catch (err) {
      $("log-error").textContent = err.message;
    } finally {
      $("log-apply").disabled = false;
    }
  }

  // 只记住当前会话里由用户确认过的原始列布局。无表头时无法判断含义，必须人工确认顺序。
  const pidChannels = ["target", "measure", "rate", "cmd"];
  function csvShape(info, header) {
    return header ? JSON.stringify(info.first.map(v => v.trim())) :
      JSON.stringify([info.stream || "", info.first.length]);
  }
  async function csvSettings(b64, version, upload) {
    const info = await fetch("/api/csv/preview", {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({content_b64:b64})}).then(r => r.json());
    if (version !== datasetVersion) return;
    if (!info.ok) throw Error(info.error);
    const dialog = $("csv-dialog"), time = $("csv-time"), head = $("csv-head");
    const hz = $("csv-hz"), unit = $("csv-unit");
    $("csv-preview").textContent = (info.stream ? "FireWater · " + info.stream + "（前缀已识别，首行为数据）\n" : "") + [info.first, info.example].map(row => row.join("    ")).join("\n");
    const fixed = $("csv-fixed"), estimate = $("csv-estimate"), error = $("csv-error");
    const form = dialog.querySelector("form"), submit = form.querySelector('[value="ok"]');
    const update = () => {
      error.textContent = "";
      const hasClock = time.value !== "";
      $("csv-fixed-wrap").hidden = !hasClock;
      const useClock = hasClock && !fixed.checked;
      hz.disabled = $("csv-hz-wrap").hidden = useClock;
      unit.disabled = $("csv-unit-wrap").hidden = !useClock;
      const count = info.first.length - Number(hasClock);
      let text = count + " 个信号通道 · ";
      if (!useClock) {
        text += hz.value && hz.validity.valid ? "每帧 " + +(1000 / Number(hz.value)).toPrecision(5) + " ms，按固定频率排列，无法判断漏拍。" :
          "请填发送端实际记录频率，注意控制周期与日志发送周期可能不同。";
      } else if (!unit.value) {
        text += "请先选时间单位，核对估算频率。";
      } else {
        const rows = [...(head.checked ? [] : [info.first]), ...(info.rows || [info.example])];
        const scale = {s:1e6,ms:1000,us:1}[unit.value];
        const stamps = rows.filter(row => row.length).map(row => row[time.value]?.trim() ? Number(row[time.value]) : NaN);
        const gaps = stamps.slice(1).map((v,i) => {
          let dt = (v - stamps[i]) * scale;
          if (scale === 1 && dt < -2147483648 && stamps[i] < 4294967296 && v >= 0) dt += 4294967296;
          return dt;
        }).sort((a,b) => a-b);
        const mid = Math.floor(gaps.length / 2);
        const dt = (gaps[mid] + gaps[Math.floor((gaps.length - 1) / 2)]) / 2;
        text += !gaps.length || gaps.some(x => !Number.isFinite(x) || x <= 0)
          ? "预览中时间重复、倒退或无效。请检查时间列，也可忽略时间戳并填写实际频率。"
          : "前 " + stamps.length + " 帧估算约 " + +(1e6 / dt).toPrecision(5) + " Hz（间隔 " +
            +(dt / 1000).toPrecision(5) + " ms）。请与发送端核对。";
      }
      estimate.textContent = text;
    };
    fixed.checked = false;
    head.checked = info.header;
    head.onchange = () => {
      const old = time.value;
      time.replaceChildren(new Option("无时间列 · 固定频率", ""));
      info.first.forEach((v,i) => time.add(new Option(head.checked ? v : "CH" + (i+1), i)));
      time.value = old;
      update();
    };
    time.onchange = () => { fixed.checked = false; update(); };
    hz.oninput = unit.onchange = fixed.onchange = update;
    head.onchange();
    time.value = info.time ?? "";
    unit.value = info.unit;
    hz.value = "";
    time.onchange();
    const reuse = $("csv-reuse"), previous = state.source?.csv_options;
    const compatible = previous && state.csvLayout?.sha === state.source.sha256 &&
      info.header === previous.header && state.csvLayout.shape === csvShape(info, info.header);
    $("csv-reuse-row").hidden = !compatible;
    reuse.checked = reuse.disabled = false;
    const mapping = pidChannels.map(k => $("qpid-" + k).value);
    if (compatible) {
      const clock = previous.time === null || previous.fixed ? previous.hz + " Hz" :
        "第 " + (previous.time + 1) + " 列时间戳 (" + previous.unit + ")";
      $("csv-reuse-label").textContent = (info.header ? "表头相同" : "无表头，请先确认列顺序相同") +
        " · 沿用 " + state.source.filename + " 的 " + clock + "、通道名和快速 PID 通道选择，不带入增益或基线。";
    }
    reuse.onchange = () => {
      const use = reuse.checked && compatible;
      head.checked = use ? previous.header : info.header;
      head.onchange();
      time.value = (use ? previous.time : info.time) ?? "";
      fixed.checked = use && previous.fixed;
      unit.value = use ? previous.unit : info.unit;
      hz.value = use && previous.hz ? previous.hz : "";
      head.disabled = !!info.stream || use;
      time.disabled = use;
      update();
    };
    submit.disabled = false;
    let result;
    $("csv-cancel").onclick = () => dialog.close();
    form.onsubmit = async e => {
      e.preventDefault();
      if (submit.disabled) return;
      const options = {time:time.value === "" ? null : Number(time.value), unit:unit.value,
        hz:hz.disabled ? 0 : Number(hz.value), header:head.checked, fixed:time.value !== "" && fixed.checked};
      submit.disabled = true;
      error.textContent = "校验整份日志中…";
      const use = compatible && reuse.checked;
      for (const el of [head, time, fixed, hz, unit, reuse]) el.disabled = true;
      try {
        const data = await upload(options, use ? state.source.aliases : undefined);
        if (!dialog.open || version !== datasetVersion) return;
        if (!data.ok) throw Error(data.error);
        result = {...data, csvShape:csvShape(info, options.header), pidMapping:use ? mapping : null};
        dialog.close();
      } catch (err) {
        if (version === datasetVersion && dialog.open) error.textContent = err.message;
      } finally {
        if (version === datasetVersion) {
          head.disabled = !!info.stream || !!use;
          time.disabled = !!use;
          reuse.disabled = fixed.disabled = submit.disabled = false;
          hz.disabled = $("csv-hz-wrap").hidden;
          unit.disabled = $("csv-unit-wrap").hidden;
        }
      }
    };
    head.disabled = !!info.stream;
    time.disabled = fixed.disabled = false;
    dialog.showModal();
    await new Promise(done => dialog.addEventListener("close", done, {once:true}));
    return result;
  }

  async function handleUploadFile(file, demoOptions) {
    const version = ++datasetVersion;
    if ($("csv-dialog").open) $("csv-dialog").close();
    try {
      await importFile(file, version, demoOptions);
    } catch (err) {
      if (version === datasetVersion) alert("无法打开文件，请检查文件和本地服务。" + err.message);
    }
  }

  async function importFile(file, version, demoOptions) {
    if (file.name.toLowerCase().endsWith(".mandomproj")) {
      try { await openProject(file, () => version === datasetVersion); }
      catch (err) { alert("打开工程失败 " + err.message); }
      return;
    }
    const buf = await file.arrayBuffer();
    const bytes = new Uint8Array(buf);
    let binary = "";
    for (let i = 0; i < bytes.length; i += 32768) binary += String.fromCharCode(...bytes.subarray(i,i+32768));
    const b64 = btoa(binary);
    const upload = (csv_options, aliases) => fetch("/api/upload", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename: file.name, content_b64: b64, csv_options, aliases }),
    }).then(r => r.json());
    const data = !demoOptions && /\.(csv|tsv)$/i.test(file.name)
      ? await csvSettings(b64, version, upload) : await upload(demoOptions);
    if (!data || version !== datasetVersion) return;
    if (!data.ok) {
      alert("导入失败：" + data.error);
      return;
    }
    if (!allowReplacement()) return;
    applyLoadedDataset(data);
    if (data.csvShape) state.csvLayout = {sha:data.source.sha256, shape:data.csvShape};
    if (data.pidMapping) {
      pidChannels.forEach((k, i) => { $("qpid-" + k).value = data.pidMapping[i]; });
      $("scene-bug").textContent = "已沿用时间和通道设置。请核对列顺序，重新估算或填写 PID 参数。";
    }
    if (demoOptions) $("scene-bug").textContent = "模拟练习 · 先估算初值，再计算输出对比。预期 Kp = 2、Ki = 0、Kd = 0.1。";
    switchPage("studio");
  }

  // ==========================================
  // 核心：C 热编译 + 平行宇宙推演
  // ==========================================
  async function runSimulation() {
    if (!state.sampleId) return;
    $("compile-error").classList.add("hidden");
    try {
      const data = await calculate("simulate");
      if (!data) return;
      if (!data.ok) {
        $("compile-status").textContent = "编译/执行出错";
        $("verdict-card").className = "verdict-card warn";
        $("verdict-card").textContent = "本次推演失败。" + (data.error || "请检查控制代码。");
        const errBox = $("compile-error");
        errBox.textContent = data.error || "未知错误";
        errBox.classList.remove("hidden");
        return;
      }

      state.simResult = data.result;
      const tag = data.result.cache_hit ? "命中缓存" : `编译耗时 ${data.result.compile_ms}ms`;
      $("compile-status").textContent = `✅ 热编译成功（${tag}）`;
      renderMetrics(data.result);
      // 自动跳到分叉点并播放一段对比，直观感受“时间倒流”
      state.playIdx = state.forkIdx;
      state.playTime = state.axis.times[state.playIdx] || 0;
      renderAll();
    } catch (e) {
      alert("推演请求失败：" + e.message);
    }
  }

  async function runConsistencyCheck() {
    if (!analysisAvailable("verify_replay")) return;
    if (state.meta.numeric_comparison_available && !confirm(
      "请先核对日志的通道、控制代码和参数。仅比对数值，未记录的辅助输入沿用接口默认值。不能据此确认算法版本或推荐参数。继续比对？"
    )) return;
    const card = $("consistency-card");
    card.className = "verdict-card";
    card.classList.remove("hidden");
    try {
      const data = await calculate("verify_replay");
      if (!data) return;
      if (!data.ok) {
        card.className = "verdict-card warn";
        card.textContent = "一致性校验失败 " + data.error;
        return;
      }
      const r = data.report;
      if (state.meta.project) {
        state.meta.baseline_passed = r.baseline_passed;
        refreshActions();
        if (!state.simResult) resetVerdict();
        $("scene-bug").textContent = r.baseline_passed ? "工程基线数值一致，可离线推演。固件身份未独立核实。" : "基线未通过，请核对记录、起点与参数。";
      }
      const si = r.state_info;
      const cls = r.level === "pass" ? "good" : (r.level === "warn" ? "caution" : "warn");
      const icon = r.level === "pass" ? "✅" : (r.level === "warn" ? "⚠️" : "❌");
      const ckText = si.checkpoint_index != null ? frameTimeStr(si.checkpoint_index) : "无";
      const ps = r.pipeline_summary || {};
      const pipeText = ps.has_pipeline_fields
        ? ` · 限幅${ps.clamped_frames}帧 / 限功率${ps.power_limited_frames}帧 / 安全保护${ps.safety_cutoff_frames}帧`
        : "";
      card.className = `verdict-card ${cls}`;
      const pidText = r.has_pid_terms === false
        ? "P/I/D: 未记录"
        : `P=${r.p_rmse} / I=${r.i_rmse} / D=${r.d_rmse}`;
      const prov = r.provenance || {};
      const logId = prov.log_identity || {};
      const codeId = prov.baseline_code || {};
      const paramId = prov.params_identity || {};
      const codeMatchTxt = codeId.matches_baseline === null ? "未绑定" : (codeId.matches_baseline ? "一致" : "已修改");
      const paramMatchTxt = paramId.matches_baseline === null ? "未绑定" : (paramId.matches_baseline ? "一致" : `已改(${(paramId.changed_keys || []).join(",")})`);
      const div = r.first_divergence;
      const divTxt = div
        ? `第 #${div.index} 帧 (${frameTimeStr(div.index)}，记录 ${div.logged_cmd} vs 重放 ${div.replayed_cmd}，差 ${div.abs_err})`
        : "无（全程在容差内）";
      card.innerHTML = `
        <div class="verdict-text">
          <strong>${icon} ${state.meta.project ? "基线自检 · " : ""}${escaped(r.verdict)}</strong>
          ${div ? '<br />首次分歧 ' + escaped(divTxt) : ""}
          <details><summary>查看日志、快照和分项误差</summary>
          <span>日志身份: ${escaped(logId.filename || "--")} (SHA:${logId.content_sha256 || "--"}) · 基线代码: ${codeId.algo_file || "--"}(${codeMatchTxt}) · 参数: ${paramMatchTxt}</span><br />
          <span>快照有效: <strong>${r.checkpoint_valid ? "是" : "否"}</strong> · 零状态预热: <strong>${r.zero_state_warmup ? "是" : "否"}</strong> · 来源: ${si.source_label} (快照:${ckText}，预热:${si.warmup_steps}帧)</span><br />
          <span>输出误差: RMSE=${r.cmd_rmse} / Max=${r.cmd_max_err} · 首次分歧: <strong>${divTxt}</strong></span><br />
          <span>语义: ${si.checkpoint_semantics_label} · ${pidText}${pipeText}</span><br />
          <span style="opacity:0.88">诊断: ${r.diagnosis}</span><br />
          <span style="opacity:0.78">边界: ${r.explicit_state_only_note || ""}</span></details>
        </div>`;
    } catch (e) {
      card.className = "verdict-card warn";
      card.innerHTML = `<div class="verdict-text">请求失败：${e.message}</div>`;
    }
  }

  function renderMetrics(res) {
    const m = res.metrics;
    const p = res.plant;
    const ev = res.evidence || {};
    const prov = res.provenance || {};
    const logId = prov.log_identity || {};
    const codeId = prov.baseline_code || {};
    const paramId = prov.params_identity || {};
    const si = res.state_info || { source_label: "未知", warmup_steps: 0, recovery_confidence_label: "--", checkpoint_semantics: "pre_step" };
    const vc = $("verdict-card");
    vc.className = "verdict-card " + (m.improved ? "good" : (m.sim_cutoffs > 0 || m.verdict_kind === "fail" ? "warn" : ""));
    const modeTitle = ev.mode_label || (res.mode === "shadow" ? "开环影子回放" : "沿用本次历史扰动的条件推演");
    const codeTag = codeId.candidate_sha256 || "--";
    const paramTag = paramId.matches_baseline === false ? `已改(${(paramId.changed_keys || []).join(",")})` : (paramId.candidate_sha256 || "--");
    vc.innerHTML = `
      <div class="verdict-text">
        <strong>${m.improved ? "✅" : "ℹ️"} 【${modeTitle}】${m.verdict}</strong><br />
        <span style="opacity:0.88">证据说明: ${ev.assumption_note || ""}</span><details><summary>查看辨识、快照与版本</summary>
        <span style="opacity:0.82">辨识: ${p.label} (有效样本 ${p.valid_samples}，R²=${p.r2}) · 快照有效:${res.checkpoint_valid ? "是" : "否"} · 零状态预热:${res.zero_state_warmup ? "是" : "否"} (${si.source_label}) ${si.note || ""}</span><br />
        <span style="opacity:0.75">日志:${logId.content_sha256 || "--"} · 代码:${codeTag} · 参数:${paramTag}</span></details>
      </div>`;

    const rtype = state.header.robot_type;
    const isIndep = res.mode === "independent_rollout";
    const fmtPair = (oldV, newV, suffix = "") =>
      isIndep || oldV === null || oldV === undefined
        ? `<span class="m-new">预测 ${newV}${suffix}</span>`
        : `<span class="m-old">${oldV}${suffix}</span> → <span class="m-new">${newV}${suffix}</span>`;

    const items = [];
    if (rtype === 2) {
      items.push(["最低缓冲(J)", fmtPair(m.min_real_buf_j, m.min_sim_buf_j)]);
      items.push(["断电帧数", fmtPair(m.real_cutoffs, m.sim_cutoffs)]);
      items.push(["速度 RMSE", fmtPair(m.real_rmse, m.sim_rmse)]);
    } else {
      items.push(["超调量(%)", fmtPair(m.real_overshoot_pct, m.sim_overshoot_pct, "%")]);
      items.push(["误差 RMSE", fmtPair(m.real_rmse, m.sim_rmse)]);
      items.push(["峰值输出", fmtPair(m.peak_real_cmd !== null ? Math.round(m.peak_real_cmd) : null, Math.round(m.peak_sim_cmd))]);
    }
    items.push(["调节时间", isIndep || m.real_settle_ms === null ? `预测 ${m.sim_settle_ms}ms` : `${m.real_settle_ms} → ${m.sim_settle_ms}ms`]);
    items.push(["分叉起点", frameTimeStr(res.fork_index)]);
    items.push(["热编译耗时", res.cache_hit ? "缓存秒开" : `${res.compile_ms} ms`]);

    $("metrics-grid").innerHTML = items
      .map(([k, v]) => `<div class="metric-box"><div class="metric-label">${k}</div><div class="metric-val">${v}</div></div>`)
      .join("");
  }

  // ==========================================
  // 批量自动调参
  // ==========================================
  async function runSweep() {
    if (!state.sampleId || $("btn-exec-sweep").disabled) return;
    $("sweep-results").replaceChildren();
    $("sweep-status").textContent = "正在评估多组参数…";
    const data = await calculate("sweep");
    if (!data) return;
    if (!data.ok) {
      $("sweep-status").textContent = "未生成排名。" + data.error +
        (data.error?.includes("激励不足") ? " 请在时间轴选取输出有明显变化之后的位置，点击「设为分叉点」再试。" : "");
      return;
    }
    $("sweep-status").textContent = `已完成，按综合代价分从优到劣排列（共展示 Top ${data.ranking.length}）`;
    const rtype = state.header.robot_type;
    const rows = data.ranking
      .map((r, i) => `
        <tr>
          <td>#${i + 1}</td>
          <td>${r.kp}</td>
          <td>${r.kd}</td>
          <td>${rtype === 2 ? `${r.min_buf_j}J / 断电${r.cutoffs}` : `${r.overshoot_pct}%`}</td>
          <td>${r.rmse}</td>
          <td>${r.score}</td>
          <td><button class="btn btn-xs btn-green-outline" data-kp="${r.kp}" data-kd="${r.kd}">应用并推演</button></td>
        </tr>`)
      .join("");
    $("sweep-results").innerHTML = `
      <table class="sweep-table">
        <thead>
          <tr><th>排名</th><th>Kp</th><th>Kd</th><th>${rtype === 2 ? "最低缓冲/断电" : "超调量"}</th><th>RMSE</th><th>综合分</th><th>操作</th></tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>`;
    $("sweep-results").querySelectorAll("button").forEach((b) => {
      b.addEventListener("click", () => {
        state.params.kp = parseFloat(b.dataset.kp);
        state.params.kd = parseFloat(b.dataset.kd);
        syncSliders();
        invalidateAnalysis();
        $("sweep-modal").classList.add("hidden");
        runSimulation();
      });
    });
  }

  // ==========================================
  // 异常事件标记条
  // ==========================================
  function renderEventChips() {
    const box = $("event-chips");
    box.scrollTop = 0;
    if (!state.events.length) {
      box.innerHTML = `<span class="muted-text">未检测到异常事件标记</span>`;
      return;
    }
    box.innerHTML = "";
    for (const ev of state.events) {
      const el = document.createElement("button");
      el.className = "event-chip" + (ev.kind === "trigger" ? " trigger" : "");
      el.textContent = `${(ev.t_ms / 1000).toFixed(2)}s ${ev.label}`;
      el.addEventListener("click", () => {
        state.playing = false;
        updatePlayBtn();
        state.playIdx = ev.index;
        state.playTime = ev.t_ms;
        renderAll();
      });
      box.appendChild(el);
    }
  }

  // ==========================================
  // 动画主循环 & Canvas 尺寸工具
  // ==========================================
  function loop(ts) {
    if (!state.lastRaf) state.lastRaf = ts;
    const dtMs = ts - state.lastRaf;
    state.lastRaf = ts;

    if (state.playing && state.frames.length > 0) {
      state.playTime = Math.min(state.axis.duration, state.playTime + dtMs * state.speed);
      state.playIdx = state.axis.at(state.playTime);
      if (state.playIdx >= state.frames.length - 1) {
        state.playIdx = state.frames.length - 1;
        state.playing = false;
        updatePlayBtn();
      }
      renderAll();
    }
    requestAnimationFrame(loop);
  }

  function prepCanvas(canvas) {
    const rect = canvas.parentElement.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(10, Math.floor(rect.width));
    const h = Math.max(10, Math.floor(rect.height));
    if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w, h };
  }

  function renderAll() {
    if (!state.frames.length) return;
    const idx = Math.max(0, Math.min(state.frames.length - 1, Math.round(state.playIdx)));
    if (state.scopeWindow.lastPlay !== idx) {
      if (state.scopeWindow.lastPlay != null) state.scopeWindow.follow(state.axis.times[idx]);
      state.scopeWindow.lastPlay = idx;
    }
    updateTelemetry(idx);
    draw3D(idx);
    drawScope();
    drawTimeline(idx);
  }

  // 观测日志没有固定控制字段。快速模式的读数直接取自用户选中的通道。
  function quickTracks() {
    if (state.layoutMode !== "quick" || !state.header?.channels?.length) return null;
    return ["target", "measure", "cmd"].map((key, i) => {
      const spec = $("qpid-" + key).value;
      const index = spec.startsWith("ch:") ? Number(spec.slice(3)) : -1;
      const channel = state.header.channels[index];
      return {
        label: ["目标", "反馈", "输出"][i],
        name: channel?.name,
        color: channel?.color || "#8a8a93",
        get: f => f.ch?.[index],
      };
    });
  }

  function updateTelemetry(idx) {
    const f = state.frames[idx];
    const s = state.simResult && state.simResult.series;
    const quick = quickTracks();
    if (quick) {
      const bar = $("telemetry-bar");
      bar.replaceChildren();
      const values = [f.t.toFixed(3) + " ms", ...quick.map(tr => {
        const v = tr.get(f);
        return tr.label + " " + (Number.isFinite(v) ? +v.toPrecision(6) : "—");
      })];
      const cmd = state.quickPidResult?.series.cmd_out[idx];
      if (Number.isFinite(cmd)) values.push("试算 " + +cmd.toPrecision(6));
      values.forEach((text,i) => {
        const item = document.createElement("span");
        item.textContent = text;
        item.title = quick[i-1]?.name || text;
        bar.append(item);
      });
      return;
    }
    const simM = s ? s.measure[idx] : null;
    const p24 = f.p24v == null ? "未记录" : (f.p24v & 0x02) ? "正常" : "底盘断电!";
    $("telemetry-bar").innerHTML = `
      <span>t=<strong>${(f.t / 1000).toFixed(3)}s</strong></span>
      <span>目标 <strong>${f.target?.toFixed(2) ?? "—"}</strong></span>
      <span class="t-red">真实 ${f.measure?.toFixed(2) ?? "—"}</span>
      ${simM !== null ? `<span class="t-green">推演 ${simM.toFixed(2)}</span>` : ""}
      <span>输出 <strong>${f.cmd_out == null ? "—" : +f.cmd_out.toPrecision(6)}</strong></span>
      <span>缓冲 <strong>${f.buf_j?.toFixed(1) ?? "—"}J</strong></span>
      <span class="t-gold">分叉 ${frameTimeStr(state.forkIdx)}</span>
      <span class="${f.p24v == null || (f.p24v & 0x02) ? "" : "t-red"}">24V:${p24}</span>
    `;
  }

  // ==========================================
  // 3D 简化车体全息渲染（纯 Canvas 3D 投影）
  // ==========================================
  function draw3D(idx) {
    const { ctx, w, h } = prepCanvas($("canvas-3d"));
    const f = state.frames[idx];
    const rtype = state.header.robot_type;
    const simM = state.simResult ? state.simResult.series.measure[idx] : null;
    const simBuf = state.simResult ? state.simResult.series.buf_j[idx] : null;
    const simP24 = state.simResult ? state.simResult.series.p24v[idx] : null;

    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = "#121214";
    ctx.fillRect(0, 0, w, h);

    const cx = w / 2;
    const cy = h * 0.54;

    // 若已导入自定义简化 3D 模型（.stl / .obj），使用零依赖全息叠影渲染
    if (hasCustomModel() && window.MandomModel3D &&
        (state.customModel.config.channel.startsWith("ch:") || f[state.customModel.config.channel] != null)) {
      const { realVal, simVal, targetVal, hasTarget, label } = readModelChannelValues(f, idx);
      window.MandomModel3D.renderCustomScene(ctx, w, h, {
        baseMesh: state.customModel.baseMesh,
        movingMesh: state.customModel.movingMesh,
        config: state.customModel.config,
        cam: state.customModel.cam,
        realVal,
        simVal,
        targetVal,
        hasTarget,
      });
      const mInfo = state.customModel.movingMesh;
      const bInfo = state.customModel.baseMesh;
      const unitStr = state.customModel.config.unit;
      const hud = [];
      if (mInfo) hud.push(`<span>${escaped(label)}: ${Number(realVal).toFixed(2)} ${unitStr}</span>`);
      if (simVal !== null && mInfo) hud.push(`<span class="t-green">预测: ${Number(simVal).toFixed(2)} ${unitStr}</span>`);
      const totalTris = (mInfo ? mInfo.triCount : 0) + (bInfo ? bInfo.triCount : 0);
      hud.push(`<span>自定义模型 · ${totalTris} 面</span>`);
      $("hud-overlay").innerHTML = hud.join("");
      return;
    }

    if (f.measure == null || f.target == null || (rtype === 2 && f.p24v == null)) {
      $("hud-overlay").textContent = "缺少机构映射，请查看原始通道";
      return;
    }
    // 绘制地面透视网格
    ctx.strokeStyle = "rgba(255, 255, 255, 0.06)";
    ctx.lineWidth = 1;
    for (let i = -4; i <= 4; i++) {
      ctx.beginPath();
      ctx.moveTo(cx + i * 28, cy + 78);
      ctx.lineTo(cx + i * 16, cy - 35);
      ctx.stroke();
    }
    for (let j = -2; j <= 3; j++) {
      const y = cy + j * 22;
      ctx.beginPath();
      ctx.moveTo(cx - 125, y);
      ctx.lineTo(cx + 125, y);
      ctx.stroke();
    }

    if (rtype === 1) {
      // 云台俯仰透视：底盘 + 四麦轮 + 目标虚线 + 真实红炮塔 + 平行宇宙绿幻影炮塔
      ctx.save();
      ctx.translate(cx, cy - 6);

      // 底盘框
      ctx.fillStyle = "#1f1f24";
      ctx.strokeStyle = "#484852";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.roundRect(-52, -40, 104, 80, 10);
      ctx.fill();
      ctx.stroke();
      // 4 个麦轮
      ctx.fillStyle = "#2c2c34";
      [[-58, -32], [44, -32], [-58, 12], [44, 12]].forEach(([x, y]) => {
        ctx.fillRect(x, y, 14, 22);
      });

      const drawTurret = (deg, color, dashed, label) => {
        const rad = (-deg * Math.PI) / 180;
        ctx.save();
        ctx.rotate(rad);
        ctx.strokeStyle = color;
        ctx.fillStyle = color;
        ctx.lineWidth = dashed ? 2 : 3;
        if (dashed) ctx.setLineDash([6, 4]);
        // 枪管
        ctx.beginPath();
        ctx.moveTo(0, 0);
        ctx.lineTo(0, -82);
        ctx.stroke();
        // 瞄准光束
        ctx.globalAlpha = 0.25;
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(0, -82);
        ctx.lineTo(0, -118);
        ctx.stroke();
        ctx.globalAlpha = 1;
        // 装甲头
        ctx.beginPath();
        ctx.arc(0, 0, dashed ? 18 : 21, 0, Math.PI * 2);
        ctx.fillStyle = dashed ? "rgba(82,176,134,0.16)" : "rgba(212,106,106,0.18)";
        ctx.fill();
        ctx.stroke();
        ctx.restore();
      };

      // 目标射线（青色）
      const tRad = (-f.target * Math.PI) / 180;
      ctx.save();
      ctx.rotate(tRad);
      ctx.strokeStyle = "rgba(98, 158, 212, 0.72)";
      ctx.setLineDash([4, 4]);
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      ctx.moveTo(0, 0);
      ctx.lineTo(0, -112);
      ctx.stroke();
      ctx.restore();

      // 真实历史云台（红）
      drawTurret(f.measure, "#d46a6a", false, "真实");
      // 平行宇宙幻影云台（绿）
      if (simM !== null) drawTurret(simM, "#52b086", true, "平行宇宙");

      ctx.restore();
      $("hud-overlay").innerHTML = `<span>视觉:${f.v_ok == null ? "未记录" : f.v_ok ? `${f.v_age}ms` : "<b style='color:#d46a6a'>丢帧!</b>"}</span><span>偏差:${(f.target - f.measure).toFixed(1)}°</span>`;
    } else if (rtype === 2) {
      // 全向底盘速度箭头 + 60J 缓冲能量双弧仪表
      ctx.save();
      ctx.translate(cx, cy - 6);
      const cutReal = (f.p24v & 0x02) === 0;
      const cutSim = simP24 !== null && (simP24 & 0x02) === 0;

      // 60J 能量外环（左半真实红，右半平行宇宙绿）
      const r = 74;
      const drawArc = (bufJ, color, startA, spanA) => {
        ctx.strokeStyle = "rgba(255,255,255,0.08)";
        ctx.lineWidth = 8;
        ctx.beginPath();
        ctx.arc(0, 0, r, startA, startA + spanA);
        ctx.stroke();
        const frac = Math.max(0, Math.min(1, bufJ / 60));
        ctx.strokeStyle = color;
        ctx.beginPath();
        ctx.arc(0, 0, r, startA, startA + spanA * frac);
        ctx.stroke();
      };
      drawArc(f.buf_j, cutReal ? "#d95050" : "#d46a6a", Math.PI * 0.65, Math.PI * 0.8);
      if (simBuf !== null) drawArc(simBuf, cutSim ? "#c9a24b" : "#52b086", -Math.PI * 0.45, Math.PI * 0.8);

      // 车身
      ctx.fillStyle = cutReal ? "rgba(212,106,106,0.22)" : "#1f1f24";
      ctx.strokeStyle = cutReal ? "#d46a6a" : "#629ed4";
      ctx.lineWidth = 2.0;
      ctx.beginPath();
      ctx.roundRect(-36, -44, 72, 88, 9);
      ctx.fill();
      ctx.stroke();

      // 速度矢量
      const vLen = f.measure * 16;
      ctx.strokeStyle = "#d46a6a";
      ctx.lineWidth = 3.5;
      ctx.beginPath();
      ctx.moveTo(0, 0);
      ctx.lineTo(0, -vLen);
      ctx.stroke();

      if (simM !== null) {
        ctx.strokeStyle = "#52b086";
        ctx.setLineDash([5, 3]);
        ctx.lineWidth = 3;
        ctx.beginPath();
        ctx.moveTo(10, 0);
        ctx.lineTo(10, -simM * 16);
        ctx.stroke();
      }
      ctx.restore();
      $("hud-overlay").innerHTML = `<span>实时功率:${f.p_act?.toFixed(1) ?? "—"}W / ${f.p_lim}W</span><span>缓冲:${f.buf_j?.toFixed(1) ?? "—"}J</span>`;
    } else {
      // 达妙 DM4310 关节 MIT 连杆摆动可视化
      ctx.save();
      ctx.translate(cx, cy + 16);
      // 固定基座
      ctx.fillStyle = "#2a2a32";
      ctx.fillRect(-34, 0, 68, 16);

      const drawArm = (rad, color, dashed) => {
        ctx.save();
        ctx.rotate(rad);
        ctx.strokeStyle = color;
        ctx.lineWidth = dashed ? 4 : 8;
        ctx.lineCap = "round";
        if (dashed) ctx.setLineDash([7, 5]);
        ctx.beginPath();
        ctx.moveTo(0, 0);
        ctx.lineTo(0, -90);
        ctx.stroke();
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(0, -90, dashed ? 7 : 9, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      };

      drawArm(f.target, "rgba(98,158,212,0.68)", true);
      drawArm(f.measure, "#d46a6a", false);
      if (simM !== null) drawArm(simM, "#52b086", true);

      ctx.fillStyle = "#c9a24b";
      ctx.beginPath();
      ctx.arc(0, 0, 10, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
      $("hud-overlay").innerHTML = `<span>关节角:${f.measure?.toFixed(2) ?? "—"} rad</span><span>角速度:${f.rate?.toFixed(1) ?? "—"} rad/s</span>`;
    }
  }

  // ==========================================
  // 高帧率双线对比示波器
  // ==========================================
  // 播放和鼠标移动时复用当前视图的列，切换数据、通道或推演结果才重新展开。
  let scopeCache;
  function getScopeSeries() {
    const key = [state.scopeView, state.layoutMode, state.activeCustomCh.join(","),
      $("qpid-target").value, $("qpid-measure").value, $("qpid-cmd").value].join(":");
    const qpid = state.quickPidResult;
    if (scopeCache?.frames !== state.frames || scopeCache.key !== key || scopeCache.sim !== state.simResult || scopeCache.qpid !== qpid) {
      scopeCache = { frames: state.frames, sim: state.simResult, qpid, key, series: buildScopeSeries().filter(s => s.data.some(Number.isFinite)) };
    }
    return scopeCache.series;
  }

  function buildScopeSeries() {
    const f = state.frames;
    const s = state.simResult && state.simResult.series;
    if (state.scopeView === "custom" && state.header && state.header.is_v2 && state.header.channels.length) {
      const list = [];
      for (const ci of state.activeCustomCh) {
        const ch = state.header.channels[ci];
        if (!ch) continue;
        list.push({
          name: `${ch.name}${ch.unit ? `(${ch.unit})` : ""}`,
          color: ch.color, custom: true,
          data: f.map((x) => x.ch?.[ci]),
          lw: 1.8,
        });
      }
      if (s) {
        list.push({ name: "推演反馈", color: "#52b086", data: s.measure, dash: [5, 3], lw: 1.8 });
      }
      if (state.quickPidResult) {
        list.push({ name: "快速 PID 输出", color: "#e4e4e7", data: state.quickPidResult.series.cmd_out, dash: [4, 3], lw: 1.6 });
      }
      return list;
    }
    const tracks = quickTracks();
    if (state.scopeView === "tracking" && tracks) {
      return tracks.slice(0, 2).map(tr => ({name:tr.label + " · " + tr.name, color:tr.color, data:f.map(tr.get)}));
    }
    if (state.scopeView === "tracking") {
      const list = [
        { name: "目标", color: "#629ed4", data: f.map((x) => x.target), dash: [4, 3] },
        { name: "真实历史", color: "#d46a6a", data: f.map((x) => x.measure) },
      ];
      if (s) list.push({ name: "推演反馈", color: "#52b086", data: s.measure, lw: 2.0 });
      return list;
    }
    if (state.scopeView === "output") {
      // 使用本次计算的实际通道，不把默认映射或其他控制器的分项混入输出对比。
      const pid = state.quickPidResult;
      if (pid || tracks) {
        const actual = pid ? pid.mapping.cmd_out : $("qpid-cmd").value;
        const pair = [];
        if (actual) pair.push({name:"真实输出", color:"#d46a6a", data:f.map(frame => pidValue(frame, actual))});
        if (s && state.layoutMode === "full")
          pair.push({name:"新代码输出", color:"#52b086", data:s.cmd_out, lw:2});
        if (pid) pair.push({name:"快速 PID 输出", color:"#e4e4e7", data:pid.series.cmd_out, dash:[4, 3], lw:1.8});
        return pair;
      }
      const list = [
        { name: "真实输出", color: "#d46a6a", data: f.map((x) => x.cmd_out) },
        { name: "P 项", color: "#629ed4", data: f.map((x) => x.p), dash: [5, 2] },
        { name: "I 项", color: "#9b8bc9", data: f.map((x) => x.i), dash: [3, 3] },
        { name: "D 项", color: "#d48d59", data: f.map((x) => x.d), dash: [2, 2] },
      ];
      if (s) list.push({ name: "新代码输出", color: "#52b086", data: s.cmd_out, lw: 2.0 });
      return list;
    }
    if (state.scopeView === "power") {
      const list = [
        { name: "功率上限(W)", color: "#629ed4", data: f.map((x) => x.p_lim), dash: [5, 3] },
        { name: "真实功率(W)", color: "#d46a6a", data: f.map((x) => x.p_act) },
        { name: "真实缓冲(J)", color: "#c9a24b", data: f.map((x) => x.buf_j) },
      ];
      if (s && state.header.robot_type === 2) list.push({ name: "推演缓冲(J)", color: "#52b086", data: s.buf_j, lw: 2.0 });
      return list;
    }
    return [
      { name: "真实速率", color: "#d46a6a", data: f.map((x) => x.rate) },
      { name: "视觉延迟(ms)", color: "#c9a24b", data: f.map((x) => x.v_age) },
    ];
  }

  function showMeasurement(series) {
    const view = state.scopeWindow;
    const channel = series.find(s => s.name === "真实历史" || s.name === "真实功率(W)") || series[0];
    const m = view.measure(channel?.data);
    const label = i => i == null ? "—" : +state.axis.times[i].toFixed(3) + " ms";
    const text = [];
    if (view.a != null || view.b != null) text.push("A " + label(view.a), "B " + label(view.b));
    if (m) {
      text.push("Δt " + +m.dt.toFixed(3) + " ms");
      if (m.hz != null) text.push("1/Δt " + +m.hz.toPrecision(5) + " Hz");
      if (channel) text.push(channel.name + " Δ(B−A) " + (m.dy == null ? "缺测" : +m.dy.toPrecision(5)));
    } else text.push(state.scopeStack && $("scope-wrap").scrollHeight > $("scope-wrap").clientHeight ? "滚轮换轨 · Shift + 滚轮缩放" : "滚轮缩放 · 拖动平移 · Shift / Alt + 单击设 A / B");
    const output = $("scope-reading");
    output.textContent = output.title = text.join("  ·  ");
  }

  const scopeLeft = 56, scopeRight = 16;
  let legendSeries;
  function updateScopeLegend(series) {
    if (legendSeries === series) return;
    legendSeries = series;
    const legend = $("scope-legend");
    legend.replaceChildren();
    // 自定义原始通道已有彩色选择按钮，图例只补充叠加曲线。
    for (const s of [...series, {name:"分叉点", color:"#c9a24b", dash:[4,4]}]) {
      if (s.custom) continue;
      const item = document.createElement("span");
      item.textContent = s.name;
      item.style.setProperty("--line-color", s.color);
      item.classList.toggle("dashed", !!s.dash);
      legend.append(item);
    }
  }

  function drawScope() {
    const outputTab = document.querySelector('#scope-tabs [data-view="output"]');
    const label = state.quickPidResult || state.header?.channels?.length ? "输出对比" : "输出与 P/I/D";
    if (outputTab.textContent !== label) outputTab.textContent = label;
    $("custom-ch-bar").classList.toggle("hidden", state.scopeView !== "custom");
    const scopeCanvas = $("canvas-scope");
    const wrap = $("scope-wrap");
    const series = getScopeSeries();
    updateScopeLegend(series);
    // 32 通道分轨时自动撑高画布并启用纵向滚动，杜绝刻度重叠与底部通道被裁切
    const padL = scopeLeft, padR = scopeRight, padT = 14, padB = 24;
    const laneGap = 4;
    const minLaneH = 38;
    const wrapH = wrap ? Math.max(120, Math.floor(wrap.clientHeight)) : 320;
    if (state.scopeStack && series.length > 0) {
      const neededH = padT + padB + series.length * minLaneH + (series.length - 1) * laneGap;
      if (neededH > wrapH) {
        scopeCanvas.style.height = neededH + "px";
      } else {
        scopeCanvas.style.height = "100%";
      }
    } else {
      scopeCanvas.style.height = "100%";
    }
    const rectW = Math.max(10, Math.floor((wrap || scopeCanvas.parentElement).clientWidth));
    const rectH = Math.max(10, Math.floor(scopeCanvas.clientHeight || wrapH));
    const dpr = window.devicePixelRatio || 1;
    if (scopeCanvas.width !== Math.floor(rectW * dpr) || scopeCanvas.height !== Math.floor(rectH * dpr)) {
      scopeCanvas.width = Math.floor(rectW * dpr);
      scopeCanvas.height = Math.floor(rectH * dpr);
    }
    const ctx = scopeCanvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const w = rectW, h = rectH;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = "#121214";
    ctx.fillRect(0, 0, w, h);

    if (!state.frames.length) return;
    const pw = w - padL - padR;
    const ph = h - padT - padB;

    const view = state.scopeWindow;
    showMeasurement(series);
    const first = state.axis.at(view.start);
    const lo = first + (state.axis.times[first] < view.start ? 1 : 0);
    const hi = state.axis.at(view.start + view.span);
    const ranges = series.map((sr) => {
      let mn = Infinity, mx = -Infinity;
      for (let i = lo; i <= hi; i++) {
        const v = sr.data[i];
        if (!Number.isFinite(v)) continue;
        if (v < mn) mn = v;
        if (v > mx) mx = v;
      }
      return { mn, mx, span: Number.isFinite(mn) ? mx - mn : 0 };
    });
    const validRanges = ranges.filter((r) => Number.isFinite(r.mn));
    if (!validRanges.length) {
      const hints = {
        output: "请选择历史输出通道，或计算快速 PID",
        power: "此记录缺少功率或缓冲数据",
        vision: "此记录缺少速率或视觉数据",
        tracking: "请核对目标和反馈通道",
        custom: "请在上方选择通道",
      };
      ctx.fillStyle = "#a1a1aa";
      ctx.font = "13px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(series.length ? "当前窗口无有效采样，试试全览" : hints[state.scopeView], w / 2, h / 2, w - 16);
      return;
    }
    let minV = validRanges.length ? Math.min(...validRanges.map((r) => r.mn)) : -1;
    let maxV = validRanges.length ? Math.max(...validRanges.map((r) => r.mx)) : 1;
    if (Math.abs(maxV - minV) < 1e-4) {
      minV -= 1; maxV += 1;
    } else {
      const margin = (maxV - minV) * 0.1;
      minV -= margin; maxV += margin;
    }
    // 自动提示量级悬殊（例如超时次数 80万 vs 角度 6.28），一键点归一化或分轨
    const posSpans = validRanges.map((r) => Math.max(r.span, Math.abs(r.mx), Math.abs(r.mn))).filter((x) => x > 1e-6);
    const bigDisparity = posSpans.length >= 2 && (Math.max(...posSpans) / Math.min(...posSpans)) > 100;
    const normBtn = $("scope-norm");
    if (normBtn) normBtn.classList.toggle("suggest", bigDisparity && !state.scopeNormalize && !state.scopeStack);
    const fmtTick = (v) => (Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(2));
    const toX = (i) => padL + view.ratio(i) * pw;
    const toYShared = (v) => padT + (1 - (v - minV) / (maxV - minV)) * ph;

    // 网格与 Y 轴刻度
    ctx.strokeStyle = "#222227";
    ctx.lineWidth = 1;
    ctx.font = "10px " + getComputedStyle(document.body).getPropertyValue("--font-mono");
    ctx.fillStyle = "#767680";
    ctx.textAlign = "right";
    if (state.scopeStack && series.length > 0) {
      const gap = laneGap;
      const lh = Math.max(minLaneH, (ph - gap * (series.length - 1)) / series.length);
      series.forEach((sr, sIdx) => {
        const y0 = padT + sIdx * (lh + gap);
        ctx.strokeStyle = "#222227";
        ctx.strokeRect(padL, y0, pw, lh);
        const r = ranges[sIdx];
        ctx.fillStyle = sr.color;
        ctx.textAlign = "right";
        if (lh >= 24) {
          ctx.fillText(Number.isFinite(r.mx) ? fmtTick(r.mx) : "—", padL - 6, y0 + 10);
          ctx.fillText(Number.isFinite(r.mn) ? fmtTick(r.mn) : "—", padL - 6, y0 + lh - 3);
        } else {
          ctx.fillText(Number.isFinite(r.mx) ? fmtTick(r.mx) : "—", padL - 6, y0 + lh * 0.7);
        }
      });
    } else {
      for (let g = 0; g <= 4; g++) {
        const val = state.scopeNormalize ? (1 - g / 4) : (maxV - (g / 4) * (maxV - minV));
        const y = padT + (g / 4) * ph;
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(w - padR, y);
        ctx.stroke();
        ctx.fillText(state.scopeNormalize ? (Math.round(val * 100) + "%") : fmtTick(val), padL - 6, y + 3);
      }
    }

    // X 轴时间刻度
    ctx.textAlign = "center";
    ctx.fillStyle = "#767680";
    const ticks = Math.max(1, Math.min(5, Math.floor(pw / 90)));
    const scale = view.span >= 1000 ? 1000 : 1;
    const digits = view.span / scale < 1 ? 3 : (scale === 1 ? 1 : 2);
    for (let g = 0; g <= ticks; g++) {
      const x = padL + (g / ticks) * pw;
      const time = (view.start + view.span * g / ticks) / scale;
      ctx.textAlign = g === ticks ? "right" : g === 0 ? "left" : "center";
      ctx.fillText(time.toFixed(digits) + (scale === 1 ? "ms" : "s"), x, h - 7);
    }
    ctx.save();
    ctx.beginPath();
    ctx.rect(padL, padT, pw, ph);
    ctx.clip();

    // 平行宇宙生效区域背景高亮
    const fx = toX(state.forkIdx);
    ctx.fillStyle = "rgba(82, 176, 134, 0.035)";
    ctx.fillRect(fx, padT, w - padR - fx, ph);

    // 绘制折线（支持常规共轴 / 0~100% 归一化 / PlotJuggler 式多轨分栏）
    const laneH = series.length > 0 ? Math.max(minLaneH, (ph - laneGap * (series.length - 1)) / series.length) : ph;
    series.forEach((sr, sIdx) => {
      const r = ranges[sIdx];
      let yFn = toYShared;
      if (state.scopeStack) {
        const y0 = padT + sIdx * (laneH + laneGap);
        const mn = Number.isFinite(r.mn) ? r.mn : -1;
        const sp = r.span > 1e-6 ? r.span : 2;
        const base = r.span > 1e-6 ? mn - sp * 0.08 : mn - 1;
        const eff = r.span > 1e-6 ? sp * 1.16 : 2;
        yFn = (v) => y0 + (1 - (v - base) / eff) * laneH;
      } else if (state.scopeNormalize) {
        const mn = Number.isFinite(r.mn) ? r.mn : -1;
        const sp = r.span > 1e-6 ? r.span : 2;
        const base = r.span > 1e-6 ? mn : mn - 1;
        yFn = (v) => padT + (1 - (v - base) / sp) * ph;
      }
      ctx.save();
      ctx.strokeStyle = sr.color;
      ctx.lineWidth = sr.lw || 1.5;
      if (sr.dash) ctx.setLineDash(sr.dash);
      ctx.beginPath();
      state.axis.trace(sr.data, pw, (i, move) => {
        const x = toX(i), y = yFn(sr.data[i]);
        if (move) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }, view);
      ctx.stroke();
      if (state.scopeStack) {
        const y0 = padT + sIdx * (laneH + laneGap);
        ctx.fillStyle = sr.color;
        ctx.textAlign = "left";
        ctx.fillText(sr.name, padL + 6, y0 + 11);
      }
      ctx.restore();
    });

    // 分叉点琥珀虚线
    ctx.save();
    ctx.strokeStyle = "#c9a24b";
    ctx.setLineDash([4, 4]);
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.moveTo(fx, padT);
    ctx.lineTo(fx, padT + ph);
    ctx.stroke();
    ctx.restore();

    // 当前播放头
    const px = toX(Math.round(state.playIdx));
    ctx.strokeStyle = "rgba(228,228,231,0.7)";
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(px, padT);
    ctx.lineTo(px, padT + ph);
    ctx.stroke();

    // 悬停十字准星
    if (state.hoverIdx >= 0 && state.hoverIdx < state.frames.length) {
      const hx = toX(state.hoverIdx);
      ctx.strokeStyle = "rgba(161, 161, 170, 0.35)";
      ctx.beginPath();
      ctx.moveTo(hx, padT);
      ctx.lineTo(hx, padT + ph);
      ctx.stroke();
    }
    for (const [key, color] of [["a", "#629ed4"], ["b", "#b495d6"]]) {
      if (view[key] == null) continue;
      const x = toX(view[key]);
      if (x < padL || x > w - padR) continue;
      ctx.fillStyle = color;
      ctx.fillRect(x - 1, padT, 2, ph);
      ctx.textAlign = x > w - padR - 16 ? "right" : "left";
      ctx.fillText(key.toUpperCase(), x + (ctx.textAlign === "right" ? -3 : 3), padT + (key === "a" ? 11 : 23));
    }
    ctx.restore();
  }

  function updateTooltip(mx, my) {
    const idx = state.hoverIdx;
    const tip = $("scope-tooltip");
    if (idx < 0 || !state.frames[idx]) {
      tip.classList.add("hidden");
      return;
    }
    const series = getScopeSeries();
    const lines = ["<strong>t = " + state.frames[idx].t.toFixed(3) + " ms</strong>"];
    const pitch = ($("canvas-scope").clientHeight - 34) / Math.max(1, series.length);
    const lane = Math.max(0, Math.floor((my - 14) / pitch));
    const visible = state.scopeStack ? series.slice(lane, lane + 1) : series;
    for (const s of visible) {
      lines.push(`<span style="color:${s.color}">■</span> ${escaped(s.name)}: ${Number.isFinite(s.data[idx]) ? +s.data[idx].toPrecision(6) : "未记录"}`);
    }
    tip.innerHTML = lines.join("<br />");
    tip.classList.remove("hidden");
    const scRect = $("canvas-scope").getBoundingClientRect();
    tip.style.left = `${Math.min(scRect.width - 170, mx + 12)}px`;
    tip.style.top = `${Math.max(8, my - 10)}px`;
  }

  // ==========================================
  // 剪辑软件式多轨事件时间轴
  // ==========================================
  function drawTimeline(playIdx) {
    const { ctx, w, h } = prepCanvas($("canvas-timeline"));
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = "#121214";
    ctx.fillRect(0, 0, w, h);

    const padL = 68, padR = 14;
    const pw = w - padL - padR;
    const n = state.frames.length;
    const toX = (i) => padL + state.axis.ratio(i) * pw;

    const quick = quickTracks();
    const tracks = [
      { label: "跟踪响应", color: "rgba(255,255,255,0.025)" },
      { label: "控制输出", color: "rgba(255,255,255,0.02)" },
      { label: "功率/视觉", color: "rgba(255,255,255,0.025)" },
      { label: "故障红点", color: "rgba(212,106,106,0.04)" },
    ];

    ctx.font = "10.5px " + getComputedStyle(document.body).getPropertyValue("--font-ui");
    // 事件条换行后按剩余高度分配轨道，保留最下面的触发标记。
    const height = Math.max(1, (h - 10) / tracks.length);
    tracks.forEach((tr, i) => {
      tr.y = 5 + i * height;
      tr.h = Math.max(1, height - 3);
      if (quick?.[i]) tr.label = quick[i].label;
    });
    for (const tr of tracks) {
      ctx.fillStyle = "#18181b";
      ctx.fillRect(0, tr.y, padL - 4, tr.h);
      ctx.fillStyle = "#8a8a93";
      ctx.textAlign = "right";
      ctx.fillText(tr.label, padL - 10, tr.y + tr.h / 2 + 4);

      ctx.fillStyle = tr.color;
      ctx.fillRect(padL, tr.y, pw, tr.h);
      ctx.strokeStyle = "#222227";
      ctx.strokeRect(padL, tr.y, pw, tr.h);
    }

    // 缩略曲线绘制
    const drawMiniLine = (y, th, getter, color) => {
      const values = state.frames.map(getter);
      let mn = Infinity, mx = -Infinity;
      for (const v of values) {
        if (!Number.isFinite(v)) continue;
        if (v < mn) mn = v;
        if (v > mx) mx = v;
      }
      if (!Number.isFinite(mn)) return;
      if (Math.abs(mx - mn) < 1e-4) { mn -= 1; mx += 1; }
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      state.axis.trace(values, pw, (i, move) => {
        const x = toX(i);
        const yy = y + th - 2 - ((values[i] - mn) / (mx - mn)) * (th - 4);
        if (move) ctx.moveTo(x, yy);
        else ctx.lineTo(x, yy);
      });
      ctx.stroke();
    };

    const lines = quick || [
      {get:f => f.measure, color:"#d46a6a"},
      {get:f => f.cmd_out, color:"#c9a24b"},
      {get:f => f.buf_j, color:"#52b086"},
    ];
    lines.forEach((tr,i) => drawMiniLine(tracks[i].y, tracks[i].h, tr.get, tr.color));

    ctx.fillStyle = "#7a9fc7";
    for (const i of state.axis.marks) ctx.fillRect(toX(i), 3, 1, 5);

    // 故障色块条
    for (let i = 0; i < n; i++) {
      if (state.frames[i].fault) {
        ctx.fillStyle = "rgba(212, 106, 106, 0.72)";
        ctx.fillRect(toX(i), tracks[3].y + 3, Math.max(2, pw / n), tracks[3].h - 6);
      }
    }

    // 事件标记红点 & 触发菱形
    for (const ev of state.events) {
      const x = toX(ev.index);
      ctx.fillStyle = ev.kind === "trigger" ? "#c9a24b" : "#d46a6a";
      ctx.beginPath();
      ctx.arc(x, tracks[3].y + tracks[3].h / 2, ev.kind === "trigger" ? 4.5 : 3.2, 0, Math.PI * 2);
      ctx.fill();
    }

    const view = state.scopeWindow;
    if (view.span < state.axis.duration) {
      const x = padL + pw * view.start / state.axis.duration;
      const width = Math.max(1, pw * view.span / state.axis.duration);
      ctx.fillStyle = "rgba(228,228,231,.07)";
      ctx.fillRect(x, 2, width, h - 4);
      ctx.strokeStyle = "#71717a";
      ctx.lineWidth = 1;
      ctx.strokeRect(x, 2, width, h - 4);
    }

    // 分叉点琥珀菱形竖线
    const fx = toX(state.forkIdx);
    ctx.strokeStyle = "#c9a24b";
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    ctx.moveTo(fx, 4);
    ctx.lineTo(fx, h - 4);
    ctx.stroke();
    ctx.fillStyle = "#c9a24b";
    ctx.beginPath();
    ctx.moveTo(fx, 0);
    ctx.lineTo(fx + 6, 7);
    ctx.lineTo(fx, 14);
    ctx.lineTo(fx - 6, 7);
    ctx.closePath();
    ctx.fill();

    // 当前播放头
    const px = toX(playIdx);
    ctx.strokeStyle = "#ffffff";
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    ctx.moveTo(px, 2);
    ctx.lineTo(px, h - 2);
    ctx.stroke();
  }

  // ==========================================
  // 收黑匣子（USB CDC / 串口可靠分包接收）
  // ==========================================
  function ensureCapturePolling() {
    if (state.captureTimer) return;
    let ticks = 0;
    state.captureTimer = setInterval(() => {
      if (++ticks % 5 === 0 && state.page === "capture" && !document.hidden &&
          !state.captureRunning && !captureBusy && document.activeElement !== $("cap-port")) refreshCapturePorts(true);
      if (state.page === "capture" || state.captureRunning) {
        pollCaptureStatus();
      } else {
        stopCapturePolling();
      }
    }, 600);
  }

  function stopCapturePolling() {
    if (state.captureTimer) {
      clearInterval(state.captureTimer);
      state.captureTimer = null;
    }
  }

  let refreshingPorts = false, portListKey = "", serialReady = false, lostSelection = false;
  function updateCaptureStart() {
    $("btn-cap-start").disabled = captureBusy || state.captureRunning || !serialReady || !$("cap-port").value;
  }

  async function refreshCapturePorts(background = false) {
    if (refreshingPorts || captureBusy || state.captureRunning) return;
    refreshingPorts = true;
    const sel = $("cap-port"), hint = $("cap-port-hint");
    try {
      const data = await fetch("/api/capture/ports").then(r => r.json());
      if (!data.ok) throw Error(data.error);
      if (captureBusy || state.captureRunning) return;
      const ports = (data.ports || []).sort((a,b) => Number(!!b.usb) - Number(!!a.usb));
      serialReady = !!data.pyserial_available;
      $("cap-pyserial-warn").classList.toggle("hidden", serialReady);
      const key = JSON.stringify([serialReady, ports]);
      if (background && key === portListKey) return;
      portListKey = key;
      const previous = sel.value;
      const keep = previous && ports.some(p => p.device === previous);
      if (previous) lostSelection = !keep;
      const usb = ports.filter(p => p.usb);
      sel.replaceChildren(new Option(ports.length ? "请选择设备端口" : "暂无可用串口", ""));
      for (const p of ports) {
        sel.add(new Option((p.usb ? "USB · " : "") + p.device + " — " + p.description, p.device));
      }
      if (keep) sel.value = previous;
      else if (!lostSelection && usb.length === 1) sel.value = usb[0].device;
      hint.textContent = data.hint || (lostSelection ? "原端口已断开，请重新选择设备。"
        : sel.value ? "已选 " + sel.value + "，请核对设备。点击开始后才连接。"
        : usb.length > 1 ? "检测到多个 USB 串口，请选择对应设备。"
        : "未识别到 USB 串口。连接后会自动刷新，也可手动选端口。");
    } catch (e) {
      serialReady = false;
      portListKey = "";
      hint.textContent = "枚举串口失败：" + e.message;
    } finally {
      refreshingPorts = false;
      updateCaptureStart();
    }
  }

  const captureFields = ["cap-mode","cap-hz","cap-channels","cap-baud","cap-names"];
  const captureKey = "mandom.capture.settings.v1";
  function restoreCaptureSettings() {
    try {
      const saved = JSON.parse(localStorage.getItem(captureKey));
      for (const id of captureFields) {
        const el = $(id), value = saved?.[id], old = el.value;
        if (typeof value !== "string") continue;
        el.value = value;
        if (el.validity.valid === false || (id === "cap-mode" && !el.value)) el.value = old;
      }
    } catch { /* 浏览器可能禁止本地存储 */ }
    syncCaptureMode();
  }

  function captureBudget() {
    const box = $("cap-budget");
    const binary = $("cap-mode").value === "justfloat";
    const n = Number($("cap-channels").value), hz = Number($("cap-hz").value);
    const baud = Number($("cap-baud").value);
    const bits = (n + 1) * 4 * 10 * hz;
    box.textContent = binary && n > 0 && hz > 0 && baud > 0
      ? "按 UART 8N1 需 " + bits + " bit/s，约占 " + (100 * bits / baud).toFixed(1) + "%。" +
        (bits > baud ? "已超出波特率，请降低频率或提高两端波特率。" : "") + "USB CDC 可忽略此估算。"
      : "";
    box.classList.toggle("over", binary && bits > baud);
  }

  function renderVofaPreview(data) {
    const hint = $("cap-live-hint");
    const values = $("cap-values");
    values.replaceChildren();
    const latest = data?.latest_values;
    const stale = data?.running && data.last_valid_age_ms > Math.max(2000, 3000 / data.hz);
    const bad = data?.rejected_frames > 0;
    hint.classList.toggle("over", !!stale || bad);
    if (!latest) {
      hint.textContent = data?.bytes_rx ? "有字节但尚未解出完整帧，请检查协议、波特率、帧尾和通道数。" :
        data?.running ? "串口已打开，等待数据。请确认发送端正在发数。" : "录制时这里会显示最新一帧，便于核对通道顺序。";
      return;
    }
    hint.textContent = (stale ? "数据已停更，显示最后有效帧" : data.running ? "最新有效帧" : "录制结束 · 最后一帧") +
      " · 按设定频率折算 " + (data.received_packets / data.hz).toFixed(2) + " 秒" +
      (bad ? " · 存在弃帧，请核对协议和列数" : "");
    latest.forEach((v, i) => {
      const tile = document.createElement("div"), label = document.createElement("span"), value = document.createElement("strong");
      tile.className = "cap-stat";
      label.className = "k";
      label.title = label.textContent = data.channel_names[i];
      value.textContent = +v.toPrecision(6);
      tile.append(label, value);
      values.append(tile);
    });
  }

  function syncCaptureMode() {
    captureBudget();
    const stream = $("cap-mode").value !== "mxpt";
    $("cap-vofa").classList.toggle("hidden", !stream);
    $("cap-preview").classList.toggle("hidden", !stream);
    $("cap-auto-save").closest("label").classList.toggle("hidden", stream);
    $("btn-cap-start").textContent = stream ? "开始录制" : "开始监听收包";
    $("btn-cap-stop").textContent = stream ? "停止并保存" : "停止监听";
    $("cap-progress-fill").parentElement.classList.toggle("hidden", stream);
    const labels = stream ? ["记录频率", "有效帧", "已收字节", "丢弃帧"] : ["会话 ID","分包进度","已收字节","校验/重传"];
    document.querySelectorAll("#page-capture .cap-stat .k").forEach((el, i) => { el.textContent = labels[i]; });
  }

  let captureEpoch = 0, captureBusy = false;
  async function startCapture() {
    if (captureBusy || state.captureRunning || !$("cap-baud").reportValidity()) return;
    const errBox = $("cap-start-error");
    errBox.classList.add("hidden");
    const mode = $("cap-mode").value;
    if (mode !== "mxpt" && (!$("cap-hz").reportValidity() || !$("cap-channels").reportValidity())) return;
    const port = $("cap-port").value;
    if (!port) {
      errBox.textContent = "请先选择要监听的串口设备，或点击【刷新端口】重试。";
      errBox.classList.remove("hidden");
      return;
    }
    const names = $("cap-names").value.trim();
    const settings = Object.fromEntries(captureFields.map(id => [id, $(id).value]));
    captureBusy = true;
    captureEpoch++;
    $("btn-cap-start").disabled = true;
    try {
      const res = await fetch("/api/capture/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          port,
          baudrate: parseInt($("cap-baud").value, 10) || 921600,
          mode,
          ...(mode === "mxpt" ? {auto_save: $("cap-auto-save").checked} :
            {hz: Number($("cap-hz").value), channels: Number($("cap-channels").value),
             names: names ? names.split(/[,，]/).map(s => s.trim()) : null}),
        }),
      });
      const data = await res.json();
      if (!data.ok) {
        errBox.textContent = data.error || "启动监听失败";
        errBox.classList.remove("hidden");
        return;
      }
      try { localStorage.setItem(captureKey, JSON.stringify(settings)); } catch { /* 隐私模式 */ }
      renderCaptureStatus(data);
      ensureCapturePolling();
    } catch (e) {
      errBox.textContent = "启动监听请求失败：" + e.message;
      errBox.classList.remove("hidden");
    } finally {
      captureBusy = false;
      updateCaptureStart();
    }
  }

  async function stopCapture() {
    if (captureBusy) return;
    captureBusy = true;
    captureEpoch++;
    $("btn-cap-stop").disabled = true;
    try {
      const res = await fetch("/api/capture/stop", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      const data = await res.json();
      if (!data.ok) throw Error(data.error);
      renderCaptureStatus(data);
    } catch (e) {
      const errBox = $("cap-error");
      errBox.textContent = "停止监听失败：" + e.message;
      errBox.classList.remove("hidden");
    } finally {
      captureBusy = false;
      $("btn-cap-stop").disabled = !state.captureRunning;
      updateCaptureStart();
    }
  }

  async function savePendingCapture() {
    const errBox = $("cap-error");
    errBox.classList.add("hidden");
    try {
      const res = await fetch("/api/capture/save_pending", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const data = await res.json();
      if (!data.ok) {
        errBox.textContent = data.error || "保存暂存副本失败";
        errBox.classList.remove("hidden");
        return;
      }
      renderCaptureStatus(data);
    } catch (e) {
      errBox.textContent = "保存暂存副本请求失败：" + e.message;
      errBox.classList.remove("hidden");
    }
  }

  async function openCapturedFile(filename) {
    const version = ++datasetVersion;
    try {
      const res = await fetch("/api/capture/open", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename }),
      });
      const data = await res.json();
      if (version !== datasetVersion) return;
      if (!data.ok) {
        alert("打开黑匣子失败：" + (data.error || "未知错误"));
        return;
      }
      if (!allowReplacement()) return;
      applyLoadedDataset(data);
      if (data.meta.is_csv) $("scene-bug").textContent = "VOFA+ 录制 · 时间按有效帧和填写的频率生成，不能据此判断漏拍。";
      switchPage("studio");
    } catch (e) {
      alert("打开黑匣子失败：" + e.message);
    }
  }

  let pollingCapture = false;
  async function pollCaptureStatus() {
    if (captureBusy || pollingCapture) return;
    pollingCapture = true;
    const epoch = captureEpoch;
    try {
      const res = await fetch("/api/capture/status");
      const data = await res.json();
      if (epoch === captureEpoch && data.ok) {
        renderCaptureStatus(data);
      }
    } catch (e) {
      $("cap-port-hint").textContent = "接收状态更新失败，请检查工作台服务是否运行。";
    } finally {
      pollingCapture = false;
    }
  }

  function renderCaptureStatus(data) {
    state.captureRunning = Boolean(data.running);
    if (state.captureRunning || data.has_unsaved_buffer) {
      $("cap-mode").value = data.mode || "mxpt";
      if (data.hz) $("cap-hz").value = data.hz;
      if (data.channels) $("cap-channels").value = data.channels;
      if (data.baudrate) $("cap-baud").value = data.baudrate;
      if (data.port) {
        const sel = $("cap-port");
        if (![...sel.options].some(opt => opt.value === data.port)) {
          sel.add(new Option(data.port, data.port));
          portListKey = "";
        }
        sel.value = data.port;
      }
      if (data.channel_names && state.captureRunning) {
        const defaults = data.channel_names.every((name,i) => name === "CH" + (i+1));
        $("cap-names").value = defaults ? "" : data.channel_names.join(",");
      }
    }
    for (const id of [...captureFields, "cap-pid", "cap-port", "cap-auto-save"]) {
      $(id).disabled = state.captureRunning || (id === "cap-mode" && data.has_unsaved_buffer);
    }
    syncCaptureMode();
    const stream = $("cap-mode").value !== "mxpt";
    const same = $("cap-mode").value === (data.mode || "mxpt");
    const pill = $("cap-state-pill");
    const statusMap = {
      idle: { text: "空闲", cls: "muted" },
      listening: { text: `监听中 · ${data.port || ""}`, cls: "" },
      receiving: { text: "正在收包...", cls: "" },
      completed: { text: "落盘并确认完成", cls: "" },
      pending_save: { text: "暂存待保存（未确认车端）", cls: "warn" },
      error: { text: "异常（车端原件已保留）", cls: "warn" },
    };
    if (stream) {
      statusMap.receiving.text = "录制中";
      statusMap.completed.text = "CSV 已保存";
      statusMap.error.text = "录制异常";
      statusMap.pending_save.text = "CSV 暂存待保存";
    }
    const meta = same && statusMap[data.status] || statusMap.idle;
    pill.textContent = meta.text;
    pill.className = "status-pill" + (meta.cls ? " " + meta.cls : "");

    updateCaptureStart();
    $("btn-cap-refresh").disabled = state.captureRunning;
    $("btn-cap-stop").disabled = !state.captureRunning;

    const pct = Math.max(0, Math.min(100, Number(data.progress_pct || 0)));
    $("cap-progress-text").textContent = `${pct.toFixed(1)}%`;
    $("cap-progress-fill").style.width = `${pct}%`;
    $("cap-session").textContent = data.session_id == null ? "--" : `#${data.session_id}`;
    $("cap-pkts").textContent = `${data.received_packets || 0} / ${data.total_packets || 0}`;
    const bytes = Number(data.bytes_rx || 0);
    $("cap-bytes").textContent = bytes >= 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${bytes} B`;
    $("cap-nacks").textContent = String(data.nack_count || 0) + " · 失步恢复 " + (data.resyncs || 0);

    if (stream) {
      renderVofaPreview(same ? data : null);
      $("cap-progress-text").textContent = same ? (data.received_packets || 0) + " 帧" : "等待录制";
      $("cap-session").textContent = same && data.hz ? data.hz + " Hz" : "--";
      $("cap-pkts").textContent = String(same ? data.received_packets : 0);
      $("cap-nacks").textContent = String(same ? data.rejected_frames : 0);
    }
    if (!same) {
      for (const id of ["cap-session","cap-pkts","cap-bytes","cap-nacks","cap-progress-text"]) $(id).textContent = "--";
      $("cap-progress-fill").style.width = "0%";
    }
    $("btn-cap-save-pending").classList.toggle("hidden", !data.has_unsaved_buffer);

    const errBox = $("cap-error");
    if (!same) {
      errBox.classList.add("hidden");
    } else if (stream && data.last_error) {
      errBox.textContent = data.last_error;
      errBox.classList.remove("hidden");
    } else if (data.last_error && (data.status === "error" || data.status === "pending_save")) {
      const recovery = data.has_unsaved_buffer ? "内存中仍有副本，请在退出前保存。"
        : "请核对文件列表，保留设备上的冻结记录，排除故障后重新导出。";
      errBox.textContent = data.last_error + " " + recovery;
      errBox.classList.remove("hidden");
    } else if (!data.last_error) {
      errBox.classList.add("hidden");
    }

    if (Array.isArray(data.logs) && data.logs.length > 0) {
      const logEl = $("cap-logs");
      const atBottom = logEl.scrollTop + logEl.clientHeight >= logEl.scrollHeight - 24;
      logEl.textContent = data.logs.join("\n");
      if (atBottom) logEl.scrollTop = logEl.scrollHeight;
    }

    const files = data.files || [];
    $("cap-file-count").textContent = String(files.length);
    const wrap = $("cap-files-wrap");
    if (!files.length) {
      wrap.innerHTML = `<div class="muted-text">暂无已接收文件。收包完成后会自动出现在这里，点击即可进入调试台。</div>`;
    } else {
      const tbl = document.createElement("table");
      tbl.className = "sweep-table";
      tbl.innerHTML = `<thead><tr><th>文件名</th><th>大小</th><th>接收时间</th><th>操作</th></tr></thead><tbody></tbody>`;
      const tb = tbl.querySelector("tbody");
      files.forEach((f) => {
        const tr = document.createElement("tr");
        const tdName = document.createElement("td");
        tdName.textContent = f.filename;
        const tdSize = document.createElement("td");
        tdSize.textContent = `${f.size_kb} KB`;
        const tdTime = document.createElement("td");
        tdTime.textContent = f.mtime_str;
        const tdAct = document.createElement("td");
        const btn = document.createElement("button");
        btn.className = "btn btn-xs btn-green-outline";
        btn.textContent = "打开调试";
        btn.addEventListener("click", () => openCapturedFile(f.filename));
        tdAct.appendChild(btn);
        tr.append(tdName, tdSize, tdTime, tdAct);
        tb.appendChild(tr);
      });
      wrap.innerHTML = "";
      wrap.appendChild(tbl);
    }

    // 检测到新保存的日志且勾选了“自动跳转到调试台”
    const seqId = Number(data.latest_seq_id || 0);
    if (state.captureLastSeqId === null) {
      state.captureLastSeqId = seqId;
    } else if (seqId > state.captureLastSeqId) {
      state.captureLastSeqId = seqId;
      if (state.page === "capture" && !data.last_error && data.latest_file && $("cap-auto-open").checked) {
        openCapturedFile(data.latest_file);
      }
    }
  }

  // ==========================================
  // 轻量化自定义 3D 模型管理（零依赖 STL / OBJ + IndexedDB 持久化）
  // ==========================================
  function hasCustomModel() {
    return Boolean(state.customModel.baseMesh || state.customModel.movingMesh);
  }

  function refreshModelChannelOptions() {
    const sel = $("model-channel");
    const prev = state.customModel.config.channel || "measure";
    sel.innerHTML = "";
    const opts = [
      { value: "measure", label: "主反馈 measure" },
      { value: "target", label: "目标值 target" },
      { value: "cmd_out", label: "控制输出 cmd_out" },
      { value: "rate", label: "速率 rate" },
    ];
    if (state.header && state.header.is_v2 && Array.isArray(state.header.channels)) {
      state.header.channels.forEach((ch, idx) => {
        opts.push({
          value: `ch:${idx}`,
          label: `自定义: ${ch.name}${ch.unit ? ` (${ch.unit})` : ""}`,
        });
      });
    }
    for (const o of opts) {
      const el = document.createElement("option");
      el.value = o.value;
      el.textContent = o.label;
      sel.appendChild(el);
    }
    sel.value = opts.some((o) => o.value === prev) ? prev : "measure";
    state.customModel.config.channel = sel.value;
  }

  function syncModelModalUI() {
    const fmt = (m) => {
      if (!m) return "未加载";
      return m.decimated
        ? `${m.filename}（原 ${m.rawCount} 面，已抽样为 ${m.triCount} 面）`
        : `${m.filename}（${m.triCount} 面）`;
    };
    $("model-base-info").textContent = fmt(state.customModel.baseMesh);
    $("model-moving-info").textContent = fmt(state.customModel.movingMesh);
    const cfg = state.customModel.config;
    if ($("model-channel").options.length) $("model-channel").value = cfg.channel || "measure";
    $("model-axis").value = cfg.axis || "y";
    $("model-unit").value = cfg.unit || "deg";
    $("model-style").value = cfg.style || "shaded";
    $("model-invert").checked = Boolean(cfg.invert);
    $("btn-open-model").textContent = hasCustomModel() ? "3D 模型 ✓" : "导入模型";
  }

  async function handleLoadModelFile(slot, file) {
    const errBox = $("model-error");
    errBox.classList.add("hidden");
    try {
      const buf = await file.arrayBuffer();
      const mesh = window.MandomModel3D.parseModelFile(file.name, buf);
      if (slot === "base") state.customModel.baseMesh = mesh;
      else state.customModel.movingMesh = mesh;
      await window.MandomModel3D.dbPut(slot, { filename: file.name, buffer: buf });
      syncModelModalUI();
      if (state.page === "studio") draw3D(Math.round(state.playIdx));
    } catch (e) {
      errBox.textContent = `导入失败：${e.message}`;
      errBox.classList.remove("hidden");
    }
  }

  async function clearModelSlot(slot) {
    if (slot === "base") state.customModel.baseMesh = null;
    else state.customModel.movingMesh = null;
    if (window.MandomModel3D) await window.MandomModel3D.dbDelete(slot);
    syncModelModalUI();
    if (state.page === "studio") draw3D(Math.round(state.playIdx));
  }

  async function resetAllCustomModels() {
    state.customModel.baseMesh = null;
    state.customModel.movingMesh = null;
    state.customModel.cam.yaw = 0.55;
    state.customModel.cam.pitch = 0.42;
    state.customModel.cam.zoom = 1.0;
    if (window.MandomModel3D) {
      await window.MandomModel3D.dbDelete("base");
      await window.MandomModel3D.dbDelete("moving");
    }
    syncModelModalUI();
    $("model-modal").classList.add("hidden");
    if (state.page === "studio") draw3D(Math.round(state.playIdx));
  }

  function saveModelConfig() {
    if (window.MandomModel3D) {
      window.MandomModel3D.dbPut("config", state.customModel.config);
    }
  }

  async function restoreSavedModels() {
    if (!window.MandomModel3D) return;
    const savedCfg = await window.MandomModel3D.dbGet("config");
    if (savedCfg && typeof savedCfg === "object") {
      Object.assign(state.customModel.config, savedCfg);
    }
    const base = await window.MandomModel3D.dbGet("base");
    if (base && base.buffer && base.filename) {
      try { state.customModel.baseMesh = window.MandomModel3D.parseModelFile(base.filename, base.buffer); } catch (_) {}
    }
    const moving = await window.MandomModel3D.dbGet("moving");
    if (moving && moving.buffer && moving.filename) {
      try { state.customModel.movingMesh = window.MandomModel3D.parseModelFile(moving.filename, moving.buffer); } catch (_) {}
    }
    syncModelModalUI();
    if (state.page === "studio" && state.frames.length) draw3D(Math.round(state.playIdx));
  }

  function readModelChannelValues(f, idx) {
    const chKey = state.customModel.config.channel || "measure";
    const sim = state.simResult && state.simResult.series;
    if (chKey.startsWith("ch:")) {
      const ci = parseInt(chKey.slice(3), 10);
      const val = f.ch && f.ch[ci] !== undefined ? f.ch[ci] : 0;
      const meta = state.header && state.header.channels && state.header.channels[ci];
      let simVal = null;
      if (sim && meta && meta.role === 2) simVal = sim.measure[idx];
      return { realVal: val, simVal, targetVal: f.target || 0, hasTarget: f.target != null, label: meta ? meta.name : chKey };
    }
    if (chKey === "target") {
      return { realVal: f.target || 0, simVal: null, targetVal: f.target || 0, hasTarget: false, label: "target" };
    }
    if (chKey === "cmd_out") {
      return {
        realVal: f.cmd_out || 0,
        simVal: sim && sim.cmd_out ? sim.cmd_out[idx] : null,
        targetVal: 0,
        hasTarget: false,
        label: "cmd_out",
      };
    }
    if (chKey === "rate") {
      return { realVal: f.rate || 0, simVal: null, targetVal: 0, hasTarget: false, label: "rate" };
    }
    return {
      realVal: f.measure || 0,
      simVal: sim && sim.measure ? sim.measure[idx] : null,
      targetVal: f.target || 0,
      hasTarget: true,
      label: "measure",
    };
  }

  init();
})();
