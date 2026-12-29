// 工程包只保存在用户选择的文件中。打开时不执行代码。
function projectEditor(state, quickParams, currentTrial, apply) {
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
  function fill(config) {
    changed();
    $("project-name").value = config.name;
    $("project-model").value = config.model || 1;
    $("project-code").value = config.code;
    $("project-params").value = JSON.stringify(config.params, null, 2);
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
        const config = parse(text).config;
        // 旧记录的列序号不能复用到新日志。
        fill({...config, mapping:{}});
      } else if (/\.json$/i.test(file.name)) {
        $("project-params").value = JSON.stringify(JSON.parse(text), null, 2);
      } else $("project-code").value = text;
      $("project-confirm").checked = false;
    } catch (err) { $("project-error").textContent = err.message; }
    e.target.value = "";
  };
  function parse(text) {
    const doc = JSON.parse(text);
    if (doc.format !== "mandomproj/1" || !doc.config || !doc.source || !doc.project_hash)
      throw Error("无法识别工程格式或缺少日志与指纹");
    return doc;
  }
  async function bind(doc, valid = () => true) {
    const result = await fetch("/api/project", {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify(doc)}).then(r => r.json());
    if (!valid()) return;
    if (!result.ok) throw Error(result.error);
    apply(result, doc.view);
    dlg.close();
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
      $("project-params").value = JSON.stringify(params, null, 2);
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
        code:codeText, params:JSON.parse($("project-params").value)};
      $("project-apply").disabled = true;
      await bind({source:src, config}, () => dlg.open && src === state.source && request === revision);
    } catch (err) { $("project-error").textContent = err.message; }
    finally { $("project-apply").disabled = false; }
  };
  $("project-save").onclick = () => {
    const config = state.meta.project;
    const {start, span, a:cursorA, b:cursorB} = state.scopeWindow;
    const view = {fork:state.forkIdx, mode:state.simMode, checkpoint:$("chk-use-checkpoint").checked,
      scope:$("sel-replay-scope").value, tab:state.scopeView, channels:state.activeCustomCh, window:{start, span, a:cursorA, b:cursorB}};
    // 草稿不参与基线指纹，也不在打开工程时自动应用。
    view.trial = currentTrial() || state.savedTrial || undefined;
    const data = {format:"mandomproj/1", source:state.source, config, project_hash:state.meta.project_hash, view};
    const url = URL.createObjectURL(new Blob([JSON.stringify(data)], {type:"application/json"}));
    const a = document.createElement("a");
    a.href = url;
    a.download = config.name + ".mandomproj";
    a.click();
    if (view.trial) {
      state.savedTrial = view.trial;
      $("btn-load-trial").classList.remove("hidden");
    }
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  return async (file, valid) => {
    const doc = parse(await file.text());
    if (valid() && confirm("工程包含本地 C 源码。仅打开可信工程。打开后需手动自检，是否继续？"))
      await bind(doc, valid);
  };
}
