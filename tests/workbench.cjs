// Run from the repo root. Only the browser test needs Playwright.
const { chromium } = require("playwright");
const { spawn } = require("node:child_process");
const assert = require("node:assert/strict");
const { once } = require("node:events");

async function main() {
  const server = spawn(process.env.MS_PY || "python3", ["-u", "-c",
    'import sys;sys.path.insert(0,"studio");import server;s=server.create_server(port=0);print(s.server_address[1]);s.serve_forever()'
  ], { windowsHide:true, stdio:["ignore", "pipe", "inherit"] });
  let browser;
  try {
    const port = parseInt(await Promise.race([
      once(server.stdout, "data").then(([chunk]) => chunk.toString()),
      once(server, "exit").then(() => { throw Error("server exited"); }),
    ]), 10);
    browser = await chromium.launch({ channel: process.env.BROWSER_CHANNEL, headless:true });
    const p = await browser.newPage({ viewport:{width:1440, height:900} });
    const errors = [];
    p.on("pageerror", e => { errors.push(e.message); console.error(e); });
    let reopenProject = false, cancelDiscard = false;
    let discarded = 0;
    p.on("dialog", async d => {
      if (cancelDiscard && d.type() === "confirm" && d.message().includes("未保存")) {
        discarded++;
        return d.dismiss();
      }
      if (reopenProject && d.type() === "confirm" && d.message().includes("仅打开可信工程")) {
        reopenProject = false;
        return d.accept();
      }
      errors.push(d.message());
      await d.dismiss();
    });
    p.setDefaultTimeout(10000);
    await p.goto("http://127.0.0.1:" + port);
    await p.click("#btn-enter-studio");
    await p.waitForSelector("#scope-legend span");
    await p.click('#scope-tabs [data-view="output"]');
    assert.match(await p.innerText("#scope-legend"), /真实输出.*P 项.*I 项.*D 项/s);
    const fits = id => p.locator(id).evaluate(e => e.scrollWidth <= e.clientWidth + 1);
    assert(await fits("#event-chips"));
    for (const width of [1024, 768]) {
      await p.setViewportSize({width, height:768});
      assert(await fits(".workspace"));
      assert(!await p.locator(".panel-3d").isVisible());
      await p.click("#btn-narrow-3d");
      assert(await p.locator(".panel-3d").isVisible());
      await p.click("#btn-narrow-3d");
    }
    await p.setViewportSize({width:1366, height:768});
    const columns = ["target", "measure", "gyro", "out", ...Array.from({length:28}, (_,i) => "C"+i)];
    async function openCSV(name, timed = true) {
      const rows = [columns, ...Array.from({length:80}, (_,i) => columns.map((_,j) => i+j))];
      const csv = rows.map((row,i) => (timed ? (i ? (i-1)*1000 : "t_us") + "," : "") + row.join(",")).join("\n");
      await p.setInputFiles("#file-input", {name, mimeType:"text/csv", buffer:Buffer.from(csv)});
      if (!timed) await p.fill("#csv-hz","1000");
      await p.click('#csv-dialog button[value="ok"]');
      await p.waitForFunction(n => document.getElementById("scene-title").textContent.includes(n), name);
    }
    const brokenTime = Buffer.from("t_ms,target,measure\n0,1,2\n0,3,4\n5,5,6");
    await p.setInputFiles("#file-input", {name:"time.csv", mimeType:"text/csv", buffer:brokenTime});
    await p.waitForSelector("#csv-dialog[open]");
    assert.match(await p.innerText("#csv-estimate"), /时间重复/);
    await p.click('#csv-dialog button[value="ok"]');
    await p.waitForFunction(() => document.getElementById("csv-error").textContent.includes("第 3 行"));
    await p.check("#csv-fixed");
    await p.fill("#csv-hz", "200");
    assert.match(await p.innerText("#csv-estimate"), /每帧 5 ms/);
    await p.click('#csv-dialog button[value="ok"]');
    await p.waitForFunction(() => document.querySelector("#log-settings").textContent.includes("200 Hz"));
    assert.equal(await p.locator("#qpid-target option").count(), 2);
    await openCSV("test.csv");
    assert.equal(await p.getAttribute("#page-studio","data-layout"), "quick");
    assert.equal(await p.inputValue("#qpid-cmd"), "ch:3");
    await p.click("#scope-stack");
    const wrap = p.locator("#scope-wrap");
    await p.waitForFunction(() => document.querySelector("#canvas-scope").clientHeight > 1000);
    await wrap.hover();
    await p.mouse.wheel(0, 1600);
    await p.waitForFunction(() => document.getElementById("scope-wrap").scrollTop > 0);
    assert(await wrap.evaluate(e => e.scrollHeight >= 32 * 38));
    await p.click("#scope-stack");
    await p.click("#btn-qpid-run");
    await p.waitForSelector("#btn-qpid-clear:visible");
    assert.match(await p.innerText("#scope-legend"), /快速 PID 输出/);
    await p.click("#btn-qpid-peak");
    assert.match(await p.innerText("#telemetry-bar"), /79\.000 ms/);
    assert.match(await p.innerText("#scope-legend"), /真实输出.*快速 PID 输出/s);
    const getCsv = p.waitForEvent("download");
    await p.click("#btn-qpid-export");
    const exported = require("node:fs").readFileSync(await (await getCsv).path(), "utf8").trim().split(/\r?\n/);
    assert.equal(exported.length, 81);
    assert.deepEqual(exported[80].split(",").slice(0,7), ["79000","79","80","81","82","-1","-83"]);
    await p.click("#btn-qpid-clear");
    assert(!await p.isVisible("#btn-qpid-export"));
    assert.doesNotMatch(await p.innerText("#scope-legend"), /快速 PID 输出/);
    let calls = 0;
    p.on("request", req => { if (req.url().endsWith("/api/quick_pid")) calls++; });
    await p.check("#qpid-live");
    await p.locator("#slide-kp").evaluate(el => {
      for (let i = 1; i <= 30; i++) {
        el.value = i / 20;
        el.dispatchEvent(new Event("input"));
      }
    });
    await p.waitForSelector("#btn-qpid-clear:visible");
    assert.equal(calls, 1);
    assert.equal(await p.inputValue("#qpid-kp"), "1.5");
    assert.match(await p.innerText("#telemetry-bar"), /试算/);
    assert.match(await p.locator("#sample-select option:checked").innerText(), /test.csv/);
    await p.uncheck("#qpid-live");
    await p.fill("#qpid-kp", "3");
    assert.doesNotMatch(await p.innerText("#scope-legend"), /快速 PID 输出/);
    await p.selectOption("#qpid-mode", "velocity");
    assert(await p.isDisabled("#slide-ki"));
    await p.click("#log-settings");
    await p.selectOption("#log-source", "fixed");
    await p.fill("#log-hz","250");
    await p.locator("#log-names input").first().fill("新目标");
    await p.click("#log-apply");
    await p.waitForSelector("#log-dialog:not([open])", {state:"attached"});
    assert.match(await p.innerText("#log-settings"), /250 Hz/);
    assert.match(await p.innerText("#custom-ch-bar"), /新目标/);
    assert.equal(await p.inputValue("#qpid-kp"), "3");
    await p.click("#log-settings");
    await p.selectOption("#log-source", "original");
    await p.click("#log-apply");
    await p.waitForFunction(() => document.querySelector("#log-settings").textContent.includes("1000 Hz"));
    // Keep an old request in flight across a dataset change, then release it last.
    let release;
    const blocked = new Promise(resolve => { release = resolve; });
    const intercepted = p.waitForRequest("**/api/quick_pid");
    await p.route("**/api/quick_pid", async route => {
      const response = await route.fetch();
      await blocked;
      await route.fulfill({response});
    }, {times:1});
    await p.click("#btn-qpid-run");
    await intercepted;
    await openCSV("fixed.csv", false);
    const done = p.waitForResponse(res => res.url().endsWith("/api/quick_pid"));
    release();
    await (await done).finished();
    await p.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.doesNotMatch(await p.innerText("#scope-legend"), /快速 PID 输出/);
    assert.equal(await p.inputValue("#qpid-kp"), "1");
    assert(!await p.isChecked("#qpid-live"));
    assert(!await p.isDisabled("#slide-ki"));
    await p.click("#log-settings");
    await p.fill("#log-hz", "500");
    await p.click("#log-apply");
    await p.waitForFunction(() => document.querySelector("#log-settings").textContent.includes("500 Hz"));
    // 同一辆车连续导入无表头日志。不同布局禁用复用，选择复用时不继承参数或代码。
    async function bare(name, csv) {
      await p.setInputFiles("#file-input", {name, mimeType:"text/csv", buffer:Buffer.from(csv)});
      await p.waitForSelector("#csv-dialog[open]");
    }
    await bare("A.csv", "1,2,3,4\n2,3,4,5");
    assert(!await p.isVisible("#csv-reuse"));
    await p.fill("#csv-hz","500");
    await p.click('#csv-dialog button[value="ok"]');
    await p.waitForFunction(() => document.querySelector("#scene-title").textContent.includes("A.csv"));
    await p.click("#log-settings");
    await p.locator("#log-names input").first().fill("目标角");
    await p.click("#log-apply");
    await p.waitForSelector("#log-dialog:not([open])", {state:"attached"});
    await p.selectOption("#qpid-rate", "ch:2");
    await p.selectOption("#qpid-cmd", "ch:3");
    await p.fill("#qpid-kp", "4.5");
    await bare("B.csv", "1,3,5,7\n2,4,6,8");
    assert(!await p.isChecked("#csv-reuse"));
    assert.equal(await p.inputValue("#csv-hz"), "");
    await p.check("#csv-reuse");
    assert.equal(await p.inputValue("#csv-hz"), "500");
    await p.click('#csv-dialog button[value="ok"]');
    await p.waitForFunction(() => document.querySelector("#scene-title").textContent.includes("B.csv"));
    assert.equal(await p.inputValue("#qpid-cmd"), "ch:3");
    assert.equal(await p.inputValue("#qpid-rate"), "ch:2");
    assert.equal(await p.inputValue("#qpid-kp"), "1");
    assert.match(await p.innerText("#custom-ch-bar"), /目标角/);
    await bare("C.csv", "1,2,3\n2,3,4");
    assert(!await p.isVisible("#csv-reuse"));
    await p.click("#csv-cancel");
    await p.click("#project-edit");
    assert.equal(await p.inputValue("#project-code"), "");
    await p.click("#project-use-pid");
    assert.match(await p.innerText("#project-error"), /max_out/);
    await p.click("#project-close");
    await p.click('#layout-toggle [data-layout="full"]');
    assert(await p.locator(".panel-3d").isVisible());
    await p.click("#rail-home-logo");
    await p.click("#btn-demo-pid");
    await p.waitForSelector('#page-studio[data-layout="quick"].active');
    assert.match(await p.innerText("#robot-badge"), /200 Hz/);
    await p.click("#btn-qpid-est");
    await p.waitForFunction(() => document.querySelector("#qpid-kp").value === "2");
    assert.equal(await p.inputValue("#qpid-kd"), "0.1");
    await p.click("#btn-qpid-run");
    await p.waitForSelector("#btn-qpid-clear:visible");
    assert.match(await p.innerText("#qpid-result"), /1200 帧.*RMSE=0，/);
    await p.fill("#quick-note", "空载，第一次测试");
    await p.click("#btn-qpid-focus");
    await p.click("#btn-step-fwd");
    const quickSave = p.waitForEvent("download");
    await p.click("#quick-save");
    const quickDoc = require("node:fs").readFileSync(await (await quickSave).path());
    const quickData = JSON.parse(quickDoc);
    assert.equal(quickData.format, "mandomquick/1");
    assert(!quickData.config && !quickData.view.trial);
    await p.reload();
    await p.setInputFiles("#home-file-input", {name:"quick.mandomproj", mimeType:"application/json", buffer:quickDoc});
    await p.waitForSelector("#btn-qpid-clear:visible");
    assert.equal(await p.inputValue("#quick-note"), "空载，第一次测试");
    assert.match(await p.innerText("#telemetry-bar"), /5\.000 ms/);
    assert.equal(await p.inputValue("#qpid-kp"), "2");
    assert.match(await p.innerText("#qpid-result"), /1200 帧.*RMSE=0，/);
    assert(!await p.isVisible("#project-save"));
    await p.setInputFiles("#file-input", {name:"other.csv", mimeType:"text/csv", buffer:Buffer.from("a,b\\n1,2\\n3,4")});
    await p.waitForSelector("#csv-dialog[open]");
    await p.keyboard.press("Escape");
    await p.waitForSelector("#csv-dialog:not([open])", {state:"attached"});
    assert(await p.isVisible("#btn-qpid-clear"));
    await p.click("#project-edit");
    await p.click("#project-use-pid");
    await p.waitForFunction(() => document.querySelector("#project-code").value.includes("Mandom_AlgoStep"));
    assert.equal(JSON.parse(await p.inputValue("#project-params")).kp, 2);
    await p.check("#project-confirm");
    const candidate = JSON.parse(await p.inputValue("#project-params"));
    assert.equal(await p.inputValue("#baseline-kp"), "2");
    await p.fill("#baseline-max_out", "0");
    assert(!await p.isChecked("#project-confirm"));
    await p.check("#project-confirm");
    await p.click("#project-apply");
    assert.match(await p.innerText("#project-error"), /max_out.*大于/);
    await p.click("#toggle-param-json");
    await p.fill("#project-params", "{");
    await p.click("#toggle-param-json");
    assert.match(await p.innerText("#project-error"), /JSON/);
    assert(await p.isVisible("#project-params"));
    await p.fill("#project-params", JSON.stringify({...candidate, aux:[0.125]}));
    await p.click("#toggle-param-json");
    await p.fill("#baseline-kp", "2.1");
    assert.deepEqual(JSON.parse(await p.inputValue("#project-params")), {...candidate,kp:2.1,aux:[0.125]});
    await p.fill("#baseline-kp", "2");
    await p.check("#project-confirm");
    await p.fill("#project-name", "PID练习");
    assert(!await p.isChecked("#project-confirm"));
    await p.check("#project-confirm");
    await p.click("#project-apply");
    await p.waitForSelector("#project-save:visible");
    assert.equal(await p.inputValue("#project-note"), "空载，第一次测试");
    assert.match(await p.innerText("#telemetry-bar"), /t=0\.005s/);
    await p.fill("#project-note", "空载，5 ms 开始复查");
    assert.equal(await p.inputValue("#quick-note"), "空载，5 ms 开始复查");
    assert.match(await p.innerText("#hud-overlay"), /视觉:未记录/);
    assert(await p.isDisabled("#btn-run-sim"));
    p.setDefaultTimeout(30000);
    await p.click("#btn-verify-replay");
    await p.waitForSelector("#btn-run-sim:enabled");
    assert.match(await p.innerText("#consistency-card"), /基线自检.*通过/);
    await p.click("#btn-open-sweep");
    assert(await p.isDisabled("#btn-exec-sweep"));
    await p.click("#sweep-move");
    assert.match(await p.innerText("#sweep-window"), /前 600 帧/);
    await p.click("#btn-exec-sweep");
    await p.waitForSelector("#sweep-results button");
    assert.equal(await p.locator("#sweep-results button").count(), 9);
    await p.locator("#sweep-results button").first().click();
    await p.waitForSelector("#metrics-grid > *");
    await p.fill("#val-kp", "99");
    assert(await p.isDisabled("#btn-run-sim"));
    assert(await p.isDisabled("#project-save"));
    await p.fill("#val-kp", "2.137");
    cancelDiscard = true;
    await p.click("#btn-load-buggy");
    assert.equal(await p.inputValue("#val-kp"), "2.137");
    assert.match(await p.innerText("#project-save"), /\*/);
    const sample = await p.locator("#sample-select option").nth(1).getAttribute("value");
    const blockedSwap = p.waitForEvent("dialog", {predicate:d=>d.message().includes("未保存")});
    await p.selectOption("#sample-select", sample);
    await blockedSwap;
    assert.equal(discarded, 2);
    cancelDiscard = false;
    assert.equal(await p.inputValue("#sample-select"), "");
    assert.equal(await p.inputValue("#val-kp"), "2.137");
    const saving = p.waitForEvent("download");
    await p.click("#project-save");
    const saved = require("node:fs").readFileSync(await (await saving).path());
    const doc = JSON.parse(saved);
    assert.equal(await p.innerText("#project-save"), "保存工程");
    assert.equal(doc.config.params.kp, 2);
    assert.deepEqual(doc.config.params.aux, [0.125]);
    assert.equal(doc.view.trial.values.kp, 2.137);
    assert.equal(doc.view.fork, 600);
    assert.equal(doc.view.note, "空载，5 ms 开始复查");
    assert(!("note" in doc.config));
    await p.reload();
    reopenProject = true;
    await p.setInputFiles("#home-file-input", {name:"trial.mandomproj", mimeType:"application/json", buffer:saved});
    await p.waitForSelector("#btn-load-trial");
    assert.equal(await p.inputValue("#project-note"), "空载，5 ms 开始复查");
    assert.equal(await p.inputValue("#val-kp"), "2");
    assert(await p.isDisabled("#btn-run-sim"));
    await p.click("#btn-load-trial");
    assert.equal(await p.inputValue("#val-kp"), "2.137");
    await p.click("#btn-verify-replay");
    await p.waitForSelector("#btn-run-sim:enabled");
    assert.equal(await p.inputValue("#val-kp"), "2.137");
    await p.click("#btn-load-buggy");
    assert.equal(await p.inputValue("#val-kp"), "2");
    // 浏览器侧模拟串口状态，不打开测试机上的任何设备。
    let capture = {ok:true, mode:"mxpt", running:false, pyserial_available:true, latest_seq_id:0};
    const ports = [{device:"COM3",description:"蓝牙",usb:false}];
    await p.route("**/api/capture/ports", r => r.fulfill({json:{
      ok:true, pyserial_available:true, ports}}));
    await p.route("**/api/capture/status", r => r.fulfill({json:capture}));
    await p.route("**/api/capture/start", r => {
      const req = r.request().postDataJSON();
      capture = {...capture, ...req, status:"receiving", running:true,
        latest_values:[1.5,2,3,4], channel_names:req.names, received_packets:400,
        rejected_frames:0, bytes_rx:8000, last_valid_age_ms:50};
      return r.fulfill({json:capture});
    });
    await p.route("**/api/capture/stop", r => {
      capture = {...capture, running:false, status:"completed"};
      return r.fulfill({json:capture});
    });
    await p.click('.rail-btn[data-page="capture"]');
    await p.waitForSelector('#cap-port option[value="COM3"]', {state:"attached"});
    assert.equal(await p.inputValue("#cap-port"), "");
    assert(await p.isDisabled("#btn-cap-start"));
    ports.push({device:"mock",description:"loop",usb:true});
    await p.click("#btn-cap-refresh");
    await p.waitForFunction(() => document.querySelector("#cap-port").value === "mock");
    assert.equal(capture.running, false);
    for (const mode of ["firewater", "justfloat", "mxpt"]) {
      await p.selectOption("#cap-mode", mode);
      assert.equal(await p.locator("#cap-hz").isVisible(), mode !== "mxpt");
      assert.equal(await p.locator("#cap-auto-save").isVisible(), mode === "mxpt");
    }
    await p.selectOption("#cap-mode", "justfloat");
    await p.click("#cap-pid");
    await p.fill("#cap-baud", "115200");
    assert.match(await p.innerText("#cap-budget"), /超出波特率/);
    await p.fill("#cap-baud", "1000000");
    await p.fill("#cap-hz", "200");
    await p.click("#btn-cap-start");
    await p.waitForSelector("#cap-values strong");
    assert.equal(capture.baudrate, 1000000);
    assert.deepEqual(capture.names, ["target","measure","gyro","out"]);
    assert.match(await p.innerText("#cap-values"), /target.*1\.5/s);
    assert(await p.isDisabled("#cap-names"));
    capture.last_valid_age_ms = 3500;
    await p.waitForFunction(() => document.querySelector("#cap-live-hint").textContent.includes("停更"));
    await p.click("#btn-cap-stop");
    await p.waitForSelector("#cap-mode:enabled");
    ports[1] = {device:"COM12",description:"other",usb:true};
    await p.click("#btn-cap-refresh");
    await p.waitForFunction(() => document.querySelector("#cap-port").value === "");
    assert(await p.isDisabled("#btn-cap-start"));
    await p.reload();
    await p.click("#btn-go-capture");
    assert.equal(await p.inputValue("#cap-mode"), "justfloat");
    assert.equal(await p.inputValue("#cap-hz"), "200");
    assert.equal(await p.inputValue("#cap-names"), "target,measure,gyro,out");
    assert.deepEqual(errors, []);
    console.log("PASS workbench");
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
}
main().catch(e => { console.error(e); process.exitCode = 1; });
