// 工程包只保存在用户选择的文件中。打开时不执行代码。
function projectEditor(state, quickParams, currentTrial, apply, refreshActions) {
  const $ = id => document.getElementById(id);
  const dlg = $("project-dialog");
  const labels = {target:"目标", measure:"反馈", rate:"速度", cmd_out:"输出",
    ref_power_actual:"功率 W", ref_buffer_energy:"缓冲 J", ref_power_limit:"限功率 W", power_24v_mask:"供电掩码"};
  let revision = 0;
  function changed() {
    revision++;
    $("project-confirm").checked = false;
    $("project-error").textContent = "";
  }
  dlg.addEventListener("input", e => { if (e.target !== $("project-confirm")) changed(); });
  dlg.addEventListener("close", changed);
  function mapFields(mapping = {}) {
    const box = $("project-map"), channels = state.header.channels;
    box.replaceChildren();
    if (!channels.length) {
      box.textContent = "V1 固定字段，直接使用原始目标、反馈、速度和控制输出。";
      return;
    }
    const count = $("project-model").value === "2" ? 8 : 4;
    Object.keys(labels).slice(0, count).forEach((key, i) => {
      const label = document.createElement("label"), select = document.createElement("select");
      label.textContent = labels[key];
      select.dataset.field = key;
      select.className = "ctrl-input";
      select.add(new Option("选择通道", ""));
      channels.forEach((ch, j) => select.add(new Option(ch.name + " " + ch.unit, j)));
      const choices = channels.map((ch,j) => ch.role === i+1 ? j : -1).filter(j => j >= 0);
      select.value = mapping[key] ?? (choices.length === 1 ? choices[0] : "");
      label.append(select);
      box.append(label);
    });
  }
  const paramLabels = {kp:"比例 Kp", ki:"积分 Ki", kd:"微分 Kd", kf:"前馈 Kf",
    max_out:"输出限幅 max_out", max_i:"积分限幅 max_i"};
  const raw = $("project-params");
  function readParams() {
    let params;
    try { params = JSON.parse(raw.value); }
    catch { throw Error("参数 JSON 格式有误，请检查引号、逗号和括号。"); }
    if (!params || typeof params !== "object" || Array.isArray(params))
      throw Error("参数应为包含 kp、ki 等字段的 JSON 对象。");
    return params;
  }
  for (const [key, title] of Object.entries(paramLabels)) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    label.textContent = title;
    input.id = "baseline-" + key;
    input.className = "ctrl-input";
    input.type = "number";
    input.step = "any";
    input.required = true;
    if (key.startsWith("max_")) input.min = "0";
    input.oninput = () => {
      const params = readParams();
      params[key] = Number.isFinite(input.valueAsNumber) ? input.valueAsNumber : null;
      raw.value = JSON.stringify(params, null, 2);
    };
    label.append(input);
    $("baseline-fields").append(label);
  }
  function showParams(asJson) {
    const params = readParams();
    for (const key of Object.keys(paramLabels))
      $("baseline-" + key).value = Number.isFinite(params[key]) ? params[key] : "";
    raw.hidden = !asJson;
    $("baseline-fields").hidden = asJson;
    $("toggle-param-json").textContent = asJson ? "返回数值框" : "编辑 JSON";
    $("toggle-param-json").setAttribute("aria-pressed", String(asJson));
    $("baseline-help").textContent = asJson ? "可在 JSON 中填写扩展参数 aux，最多 8 项。" :
      "输出限幅须大于 0，积分限幅可填 0。" + (params.aux?.length ? "已保留 aux，请在 JSON 中核对。" : "");
  }
  function fillParams(params) {
    if (!params || typeof params !== "object" || Array.isArray(params))
      throw Error("参数文件应为 JSON 对象。");
    raw.value = JSON.stringify(params, null, 2);
    showParams(false);
  }
  $("toggle-param-json").onclick = () => {
    try { showParams(raw.hidden); $("project-error").textContent = ""; }
    catch (err) { $("project-error").textContent = err.message; raw.focus(); }
  };
  function checkedParams() {
    const params = readParams();
    for (const [key, title] of Object.entries(paramLabels)) {
      const value = params[key];
      if (!Number.isFinite(value) || (key === "max_out" && value <= 0) || (key === "max_i" && value < 0)) {
        (raw.hidden ? $("baseline-" + key) : raw).focus();
        throw Error(title + (key === "max_out" ? " 必须大于 0。" :
          key === "max_i" ? " 须为非负数。" : " 请输入有效数值。"));
      }
    }
    return params;
  }

  function fill(config) {
    changed();
    $("project-name").value = config.name;
    $("project-model").value = config.model || 1;
    $("project-code").value = config.code;
    fillParams(config.params);
    $("project-confirm").checked = false;
    $("project-error").textContent = "";
    mapFields(config.mapping);
  }
  $("project-model").onchange = () => mapFields(Object.fromEntries(
    [...dlg.querySelectorAll("[data-field]")].map(el => [el.dataset.field, el.value])));
  $("project-edit").onclick = () => {
    if (!state.source) return alert("请先导入日志或选择案例");
    const known = state.meta.binding_verified === true;
    $("project-use-pid").classList.toggle("hidden", !!state.meta.project || known);
    fill(state.meta.project || {name:state.header.scene_name || state.meta.title,
      model:state.header.robot_type, code:known ? state.code : "",
      params:known ? state.meta.buggy_params : {kp:0, ki:0, kd:0, kf:0, max_out:null, max_i:0}});
    dlg.showModal();
  };
  $("project-close").onclick = () => dlg.close();
  $("project-file").onchange = async e => {
    const file = e.target.files[0];
    if (!file) return;
    changed();
    const request = revision;
    try {
      const text = await file.text();
      if (request !== revision) return;
      if (/\.mandomproj$/i.test(file.name)) {
        const config = parseProject(JSON.parse(text)).config;
        // 旧记录的列序号不能复用到新日志。
        fill({...config, mapping:{}});
      } else if (/\.json$/i.test(file.name)) {
        fillParams(JSON.parse(text));
      } else $("project-code").value = text;
      $("project-confirm").checked = false;
    } catch (err) { $("project-error").textContent = err.message; }
    e.target.value = "";
  };
  function parseProject(doc) {
    if (doc.format === "mandomquick/1") throw Error("快速记录没有 C 基线，请从「打开日志 / 工程」载入。");
    if (doc.format !== "mandomproj/1" || !doc.config || !doc.source || !doc.project_hash)
      throw Error("无法识别工程格式或缺少日志与指纹");
    return doc;
  }
  async function bind(doc, valid, binding = false) {
    const result = await fetch("/api/project", {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify(doc)}).then(r => r.json());
    if (!valid()) return;
    if (!result.ok) throw Error(result.error);
    if (apply(result, doc.view, null, binding)) dlg.close();
  }
  async function callWrap(action, formula = "", onSuccess) {
    changed();
    const request = revision;
    try {
      const res = await fetch("/api/wrap_formula", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({action, formula}),
      }).then(r => r.json());
      if (!dlg.open || request !== revision) return;
      if (!res.ok) throw Error(res.error);
      changed();
      $("project-code").value = res.code;
      onSuccess?.();
      $("project-error").textContent = "";
    } catch (err) {
      $("project-error").textContent = err.message;
    }
  }
  $("project-use-pid").onclick = () => {
    changed();
    const fail = msg => { $("project-error").textContent = msg; };
    const mapping = {};
    const fields = ["target", "measure", "rate", "cmd"];
    const channels = fields.map(key => $("qpid-" + key).value);
    if (channels.includes("") || new Set(channels).size !== 4)
      return fail("标准 PID 使用速率微分。请在快速 PID 中分别选择目标、反馈、速率和历史输出四个通道。");
    if ([...document.querySelectorAll(".qpid-params input[type=number]")].some(el =>
      !el.disabled && (!el.value || !el.validity.valid)) || quickParams().max_out <= 0)
      return fail("请先在快速 PID 中填写有效参数，工程 max_out 需按实际输出限幅填写正数。");
    if ($("project-code").value.trim() && !confirm("将替换本窗口中的源码、参数和 PID 通道，继续吗？")) return;
    dlg.querySelectorAll("[data-field]").forEach(el => { mapping[el.dataset.field] = el.value; });
    if (state.header.channels.length)
      channels.forEach((v,i) => { mapping[i === 3 ? "cmd_out" : fields[i]] = Number(v.slice(3)); });
    const params = quickParams();
    callWrap("standard_template", "", () => {
      fillParams(params);
      mapFields(mapping);
    });
  };
  $("project-tpl-formula").onclick = () => callWrap("simple_template");
  $("project-tpl-std").onclick = () => callWrap("standard_template");
  $("project-wrap-formula").onclick = () => callWrap("wrap", $("project-code").value);

  $("project-apply").onclick = async () => {
    const src = state.source, request = revision;
    try {
      if (!$("project-confirm").checked) throw Error("请核对通道和基线，确保源码可信后勾选确认。");
      const params = checkedParams();
      // 如果用户直接粘贴了简洁公式，应用前自动套壳成标准 C99 Mandom_AlgoStep
      let codeText = $("project-code").value;
      if (codeText.trim() && !codeText.includes("Mandom_AlgoStep")) {
        const w = await fetch("/api/wrap_formula", {
          method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({action: "wrap", formula: codeText}),
        }).then(r => r.json());
        if (request !== revision || !dlg.open) return;
        if (!w.ok) throw Error(w.error);
        codeText = w.code;
        $("project-code").value = codeText;
      }
      const mapping = {};
      for (const el of dlg.querySelectorAll("[data-field]")) {
        if (el.value !== "") mapping[el.dataset.field] = Number(el.value);
      }
      const config = {name:$("project-name").value.trim(), model:Number($("project-model").value), mapping,
        code:codeText, params};
      $("project-apply").disabled = true;
      await bind({source:src, config, view:projectView()}, () => dlg.open && src === state.source && request === revision, true);
    } catch (err) { $("project-error").textContent = err.message; }
    finally { $("project-apply").disabled = false; }
  };
  function snapshotView() {
    const {start, span, a, b} = state.scopeWindow;
    return {fork:state.forkIdx, position:state.playIdx, mode:state.simMode, checkpoint:$("chk-use-checkpoint").checked,
      scope:$("sel-replay-scope").value, tab:state.scopeView, channels:state.activeCustomCh, window:{start, span, a, b}};
  }
  // 备注属于这次试验，不纳入源码和参数的基线指纹。
  function projectView() {
    return {...snapshotView(), note:$("quick-note").value};
  }
  $("quick-note").addEventListener("input", () => { $("project-note").value = $("quick-note").value; refreshActions(); });
  $("project-note").addEventListener("input", () => { $("quick-note").value = $("project-note").value; refreshActions(); });

  function download(name, data) {
    const url = URL.createObjectURL(new Blob([JSON.stringify(data)], {type:"application/json"}));
    const a = document.createElement("a");
    a.href = url;
    a.download = name + ".mandomproj";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  $("project-save").onclick = () => {
    const config = state.meta.project;
    const view = projectView();
    // 草稿不参与基线指纹，也不在打开工程时自动应用。
    view.trial = currentTrial() || state.savedTrial || undefined;
    download(config.name, {format:"mandomproj/1", source:state.source, config, project_hash:state.meta.project_hash, view});
    if (view.trial) {
      state.savedTrial = view.trial;
      $("btn-load-trial").classList.remove("hidden");
    }
    state.projectNeedsSave = false;
    state.savedNote = view.note;
    refreshActions();
  };

  const roles = ["target","measure","rate","cmd"];
  const gains = ["kp","ki","kd","kf","maxout","maxi"];
  $("quick-save").onclick = () => {
    if (!state.source) return alert("请先打开日志。");
    const fields = gains.map(key => $("qpid-" + key));
    const invalid = fields.find(el => !el.disabled && (!el.value || !el.validity.valid));
    if (invalid) {
      invalid.focus();
      return alert("请先填写有效的 PID 数值，限幅不能为负数。");
    }
    const pid = {mode:$("qpid-mode").value, mapping:roles.map(key => $("qpid-" + key).value),
      values:fields.map(el => el.disabled ? 0 : el.valueAsNumber), compared:!!state.quickPidResult};
    const name = state.source.filename.replace(/\.[^.]+$/, "");
    download(name + "-快速记录", {format:"mandomquick/1", source:state.source, pid,
      note:$("quick-note").value, view:snapshotView()});
    state.savedNote = $("quick-note").value;
    refreshActions();
  };

  async function openQuick(doc, valid) {
    const {source, pid, view, note} = doc;
    if (!source?.sha256 || typeof source.filename !== "string" || !view || typeof note !== "string" ||
        note.length > 200 || !["position","velocity"].includes(pid?.mode) ||
        !Array.isArray(pid.mapping) || pid.mapping.length !== roles.length ||
        !Array.isArray(pid.values) || pid.values.length !== gains.length ||
        !pid.values.every((v,i) => Number.isFinite(v) && (i < 4 || v >= 0))) throw Error("快速记录格式或参数无效");
    // 与普通日志导入共用只读解析路径，不提交工程配置或执行源码。
    const data = await fetch("/api/upload", {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify(source)}).then(r => r.json());
    if (!valid()) return;
    if (!data.ok) throw Error(data.error);
    if (data.source.sha256 !== source.sha256) throw Error("快速记录的原始日志指纹不一致");
    const channels = data.header.channels || [];
    const choices = channels.length ? channels.map((_,i) => "ch:" + i) : ["target","measure","rate","cmd_out"];
    if (!pid.mapping.every((v,i) => choices.includes(v) || (i >= 2 && v === "")))
      throw Error("快速记录的通道与日志不匹配");
    apply(data, {...view, trial:null}, {pid,note});
  }

  return async (file, valid) => {
    const text = await file.text();
    if (!valid()) return;
    const doc = JSON.parse(text);
    if (doc.format === "mandomquick/1") return openQuick(doc, valid);
    parseProject(doc);
    if (confirm("工程包含本地 C 源码。仅打开可信工程。打开后需手动自检，是否继续？"))
      await bind(doc, valid);
  };
}
