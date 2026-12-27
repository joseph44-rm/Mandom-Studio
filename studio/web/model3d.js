/**
 * Mandom-Studio 零依赖轻量化 3D 模型解析与全息回放渲染器
 * - 支持格式：二进制 STL / ASCII STL / Wavefront OBJ
 * - 用途：将机械组导出的简化外壳/连杆模型绑定到黑匣子通道，做“真实历史红车 vs 平行宇宙绿幽灵车”叠影对比
 * - 严格定位：仅作可视化数字孪生回放，不参与物理辨识或 RK4 计算
 */
(() => {
  "use strict";

  const DB_NAME = "MandomStudioModels";
  const STORE_NAME = "meshes";
  const MAX_SHADED_TRIS = 1200;
  const MAX_RENDER_TRIS = 4000;

  function openDB() {
    return new Promise((resolve, reject) => {
      if (typeof indexedDB === "undefined") {
        reject(new Error("当前环境不支持 IndexedDB"));
        return;
      }
      const req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE_NAME)) {
          db.createObjectStore(STORE_NAME);
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error || new Error("打开 IndexedDB 失败"));
    });
  }

  async function dbPut(key, value) {
    try {
      const db = await openDB();
      await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE_NAME, "readwrite");
        tx.objectStore(STORE_NAME).put(value, key);
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      });
      db.close();
    } catch (_) {
      // 忽略隐私模式或存储受限
    }
  }

  async function dbGet(key) {
    try {
      const db = await openDB();
      const val = await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE_NAME, "readonly");
        const req = tx.objectStore(STORE_NAME).get(key);
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
      });
      db.close();
      return val || null;
    } catch (_) {
      return null;
    }
  }

  async function dbDelete(key) {
    try {
      const db = await openDB();
      await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE_NAME, "readwrite");
        tx.objectStore(STORE_NAME).delete(key);
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      });
      db.close();
    } catch (_) {
      // 忽略
    }
  }

  // ==========================================
  // 二进制 / ASCII STL 解析（纯 JS，零依赖）
  // ==========================================
  function parseBinarySTL(buffer) {
    const view = new DataView(buffer);
    if (buffer.byteLength < 84) throw new Error("STL 文件长度不足");
    const count = view.getUint32(80, true);
    const tris = new Float32Array(count * 9);
    let offset = 84;
    let out = 0;
    for (let i = 0; i < count; i++) {
      if (offset + 50 > buffer.byteLength) break;
      // 跳过法向量 (12 bytes)，读取 3 个顶点 (36 bytes)
      for (let v = 0; v < 9; v++) {
        tris[out++] = view.getFloat32(offset + 12 + v * 4, true);
      }
      offset += 50;
    }
    return { tris: tris.subarray(0, out), rawCount: Math.floor(out / 9) };
  }

  function parseAsciiSTL(text) {
    const nums = [];
    const re = /vertex\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)/g;
    let m;
    while ((m = re.exec(text)) !== null) {
      nums.push(parseFloat(m[1]), parseFloat(m[2]), parseFloat(m[3]));
    }
    const usable = Math.floor(nums.length / 9) * 9;
    return { tris: new Float32Array(nums.slice(0, usable)), rawCount: usable / 9 };
  }

  function parseSTL(buffer) {
    if (buffer.byteLength >= 84) {
      const view = new DataView(buffer);
      const count = view.getUint32(80, true);
      const expected = 84 + count * 50;
      if (expected === buffer.byteLength) {
        return parseBinarySTL(buffer);
      }
    }
    const text = new TextDecoder("utf-8", { fatal: false }).decode(buffer);
    if (text.includes("vertex")) {
      return parseAsciiSTL(text);
    }
    if (buffer.byteLength >= 84) {
      return parseBinarySTL(buffer);
    }
    throw new Error("无法识别的 STL 文件格式");
  }

  // ==========================================
  // Wavefront OBJ 解析（支持三角面/四边面/多边形扇形切分）
  // ==========================================
  function parseOBJ(text) {
    const verts = [];
    const out = [];
    const lines = text.split(/\r?\n/);
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i].trim();
      if (!line || line[0] === "#") continue;
      if (line[0] === "v" && (line[1] === " " || line[1] === "\t")) {
        const parts = line.split(/\s+/);
        if (parts.length >= 4) {
          verts.push(parseFloat(parts[1]), parseFloat(parts[2]), parseFloat(parts[3]));
        }
      } else if (line[0] === "f" && (line[1] === " " || line[1] === "\t")) {
        const parts = line.split(/\s+/).slice(1);
        const idxs = [];
        const vCount = verts.length / 3;
        for (let j = 0; j < parts.length; j++) {
          const tok = parts[j].split("/")[0];
          if (!tok) continue;
          let idx = parseInt(tok, 10);
          if (Number.isNaN(idx)) continue;
          idx = idx < 0 ? vCount + idx : idx - 1;
          if (idx >= 0 && idx < vCount) idxs.push(idx);
        }
        for (let j = 1; j + 1 < idxs.length; j++) {
          const a = idxs[0] * 3, b = idxs[j] * 3, c = idxs[j + 1] * 3;
          out.push(
            verts[a], verts[a + 1], verts[a + 2],
            verts[b], verts[b + 1], verts[b + 2],
            verts[c], verts[c + 1], verts[c + 2]
          );
        }
      }
    }
    return { tris: new Float32Array(out), rawCount: out.length / 9 };
  }

  function parseModelFile(filename, buffer) {
    const ext = (filename.split(".").pop() || "").toLowerCase();
    let parsed;
    if (ext === "stl") {
      parsed = parseSTL(buffer);
    } else if (ext === "obj") {
      const text = new TextDecoder("utf-8", { fatal: false }).decode(buffer);
      parsed = parseOBJ(text);
    } else {
      throw new Error("目前仅支持 .stl（二进制/ASCII）和 .obj 格式");
    }
    if (!parsed.rawCount || parsed.rawCount <= 0) {
      throw new Error("模型中未解析到任何有效三角面");
    }
    return buildMeshObject(filename, parsed.tris, parsed.rawCount);
  }

  function buildMeshObject(filename, rawTris, rawCount) {
    // 1. 计算包围盒（用于自动居中 & 统一缩放适配画布）
    let minX = Infinity, minY = Infinity, minZ = Infinity;
    let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
    for (let i = 0; i < rawTris.length; i += 3) {
      const x = rawTris[i], y = rawTris[i + 1], z = rawTris[i + 2];
      if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) continue;
      if (x < minX) minX = x; if (x > maxX) maxX = x;
      if (y < minY) minY = y; if (y > maxY) maxY = y;
      if (z < minZ) minZ = z; if (z > maxZ) maxZ = z;
    }
    const cx = (minX + maxX) * 0.5;
    const cy = (minY + maxY) * 0.5;
    const cz = (minZ + maxZ) * 0.5;
    const span = Math.max(maxX - minX, maxY - minY, maxZ - minZ, 1e-5);
    const invScale = 1.0 / span;

    // 2. 高面数轻量抽样保护（保证 Canvas 60fps 流畅交互）
    const step = rawCount > MAX_RENDER_TRIS ? Math.ceil(rawCount / MAX_RENDER_TRIS) : 1;
    const keptTris = [];
    for (let t = 0; t < rawCount; t += step) {
      const b = t * 9;
      keptTris.push(
        (rawTris[b] - cx) * invScale, (rawTris[b + 1] - cy) * invScale, (rawTris[b + 2] - cz) * invScale,
        (rawTris[b + 3] - cx) * invScale, (rawTris[b + 4] - cy) * invScale, (rawTris[b + 5] - cz) * invScale,
        (rawTris[b + 6] - cx) * invScale, (rawTris[b + 7] - cy) * invScale, (rawTris[b + 8] - cz) * invScale
      );
    }
    const tris = new Float32Array(keptTris);
    const triCount = tris.length / 9;

    // 3. 构建去重边表（仅保留轮廓/显著折边更清晰且提速）
    const edgeSet = new Set();
    const edges = [];
    const qKey = (x, y, z) => `${Math.round(x * 1000)},${Math.round(y * 1000)},${Math.round(z * 1000)}`;
    const addEdge = (ax, ay, az, bx, by, bz) => {
      const k1 = qKey(ax, ay, az);
      const k2 = qKey(bx, by, bz);
      if (k1 === k2) return;
      const key = k1 < k2 ? `${k1}|${k2}` : `${k2}|${k1}`;
      if (edgeSet.has(key)) return;
      edgeSet.add(key);
      edges.push(ax, ay, az, bx, by, bz);
    };
    for (let t = 0; t < triCount; t++) {
      const b = t * 9;
      addEdge(tris[b], tris[b + 1], tris[b + 2], tris[b + 3], tris[b + 4], tris[b + 5]);
      addEdge(tris[b + 3], tris[b + 4], tris[b + 5], tris[b + 6], tris[b + 7], tris[b + 8]);
      addEdge(tris[b + 6], tris[b + 7], tris[b + 8], tris[b], tris[b + 1], tris[b + 2]);
    }

    return {
      filename,
      tris,
      triCount,
      rawCount,
      decimated: step > 1,
      edges: new Float32Array(edges),
      edgeCount: edges.length / 6,
      bounds: { cx, cy, cz, span },
    };
  }

  // 共享归一尺度辅助：若底座与运动件同时存在，可让运动件和底座按各自导出尺度保持合理大小
  function rotateAxis(x, y, z, axis, rad) {
    if (!rad) return [x, y, z];
    const c = Math.cos(rad), s = Math.sin(rad);
    if (axis === "x") return [x, y * c - z * s, y * s + z * c];
    if (axis === "z") return [x * c - y * s, x * s + y * c, z];
    // 默认 Y 轴（Yaw 竖轴）
    return [x * c + z * s, y, -x * s + z * c];
  }

  function valueToRad(val, unit, invert) {
    const v = Number(val || 0) * (invert ? -1 : 1);
    if (unit === "rad") return v;
    if (unit === "ecd") return (v / 8191.0) * Math.PI * 2;
    return (v * Math.PI) / 180.0; // deg
  }

  function renderMeshLayer(ctx, w, h, mesh, opts) {
    const {
      camYaw, camPitch, camZoom,
      partAxis, partRad,
      fillRgba, strokeRgba, lineWidth = 1.0,
      shaded = true, scaleFactor = 1.0, yOffset = 0.0,
    } = opts;

    const cY = Math.cos(camYaw), sY = Math.sin(camYaw);
    const cP = Math.cos(camPitch), sP = Math.sin(camPitch);
    const fov = Math.min(w, h) * 0.92 * camZoom;
    const dist = 2.6;
    const cx = w * 0.5;
    const cy = h * 0.54;

    const project = (x0, y0, z0) => {
      // 1. 关节旋转
      let [x, y, z] = rotateAxis(x0 * scaleFactor, y0 * scaleFactor + yOffset, z0 * scaleFactor, partAxis, partRad);
      // 2. 相机 Yaw（绕 Y）
      const rx = x * cY + z * sY;
      const rz1 = -x * sY + z * cY;
      // 3. 相机 Pitch（绕 X）
      const ry = y * cP - rz1 * sP;
      const rz = y * sP + rz1 * cP;
      const denom = Math.max(0.25, dist + rz);
      const s = fov / denom;
      return [cx + rx * s, cy - ry * s, rz];
    };

    // 半透明面片深度排序渲染（仅在面数 <= MAX_SHADED_TRIS 时启用）
    if (shaded && mesh.triCount <= MAX_SHADED_TRIS) {
      const tris = mesh.tris;
      const drawList = [];
      for (let t = 0; t < mesh.triCount; t++) {
        const b = t * 9;
        const p1 = project(tris[b], tris[b + 1], tris[b + 2]);
        const p2 = project(tris[b + 3], tris[b + 4], tris[b + 5]);
        const p3 = project(tris[b + 6], tris[b + 7], tris[b + 8]);
        const depth = (p1[2] + p2[2] + p3[2]) / 3;
        drawList.push({ p1, p2, p3, depth });
      }
      drawList.sort((a, b) => b.depth - a.depth);
      ctx.fillStyle = fillRgba;
      ctx.strokeStyle = strokeRgba;
      ctx.lineWidth = lineWidth;
      ctx.beginPath();
      for (let i = 0; i < drawList.length; i++) {
        const d = drawList[i];
        ctx.moveTo(d.p1[0], d.p1[1]);
        ctx.lineTo(d.p2[0], d.p2[1]);
        ctx.lineTo(d.p3[0], d.p3[1]);
        ctx.closePath();
      }
      ctx.fill();
      ctx.stroke();
      return;
    }

    // 高效全息线框模式
    const edges = mesh.edges;
    ctx.strokeStyle = strokeRgba;
    ctx.lineWidth = lineWidth;
    ctx.beginPath();
    for (let i = 0; i < edges.length; i += 6) {
      const a = project(edges[i], edges[i + 1], edges[i + 2]);
      const b = project(edges[i + 3], edges[i + 4], edges[i + 5]);
      ctx.moveTo(a[0], a[1]);
      ctx.lineTo(b[0], b[1]);
    }
    ctx.stroke();
  }

  function renderCustomScene(ctx, w, h, scene) {
    const {
      baseMesh, movingMesh, config, cam,
      realVal, simVal, targetVal, hasTarget,
    } = scene;

    // 1. 旋转地面透视网格
    const cY = Math.cos(cam.yaw), sY = Math.sin(cam.yaw);
    const cP = Math.cos(cam.pitch), sP = Math.sin(cam.pitch);
    const fov = Math.min(w, h) * 0.92 * cam.zoom;
    const dist = 2.6;
    const cx = w * 0.5;
    const cy = h * 0.54;
    const projWorld = (x, y, z) => {
      const rx = x * cY + z * sY;
      const rz1 = -x * sY + z * cY;
      const ry = y * cP - rz1 * sP;
      const rz = y * sP + rz1 * cP;
      const s = fov / Math.max(0.25, dist + rz);
      return [cx + rx * s, cy - ry * s];
    };

    ctx.strokeStyle = "rgba(56, 189, 248, 0.12)";
    ctx.lineWidth = 1;
    const gridY = -0.45;
    ctx.beginPath();
    for (let i = -4; i <= 4; i++) {
      const p = i * 0.28;
      const a = projWorld(p, gridY, -1.12);
      const b = projWorld(p, gridY, 1.12);
      ctx.moveTo(a[0], a[1]);
      ctx.lineTo(b[0], b[1]);
      const c = projWorld(-1.12, gridY, p);
      const d = projWorld(1.12, gridY, p);
      ctx.moveTo(c[0], c[1]);
      ctx.lineTo(d[0], d[1]);
    }
    ctx.stroke();

    // 2. 坐标轴提示（极简 RGB：X红 Y绿 Z蓝）
    const axLen = 0.22;
    const orig = projWorld(0, gridY, 0);
    [
      [axLen, 0, 0, "rgba(255,93,108,0.65)", "X"],
      [0, axLen, 0, "rgba(34,211,166,0.65)", "Y"],
      [0, 0, axLen, "rgba(56,189,248,0.65)", "Z"],
    ].forEach(([ax, ay, az, col, lbl]) => {
      const end = projWorld(ax, gridY + ay, az);
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.moveTo(orig[0], orig[1]);
      ctx.lineTo(end[0], end[1]);
      ctx.stroke();
      ctx.fillStyle = col;
      ctx.font = "10px monospace";
      ctx.fillText(lbl, end[0] + 2, end[1] - 2);
    });

    const shaded = config.style !== "wireframe";
    const partAxis = config.axis || "y";
    const unit = config.unit || "deg";
    const invert = Boolean(config.invert);

    // 3. 目标射线（青色）
    if (hasTarget && movingMesh) {
      const tRad = valueToRad(targetVal, unit, invert);
      const [tx, ty, tz] = rotateAxis(0, 0, 0.95, partAxis, tRad);
      const p0 = projWorld(0, 0.05, 0);
      const p1 = projWorld(tx, ty + 0.05, tz);
      ctx.save();
      ctx.strokeStyle = "rgba(56, 189, 248, 0.72)";
      ctx.setLineDash([5, 4]);
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.moveTo(p0[0], p0[1]);
      ctx.lineTo(p1[0], p1[1]);
      ctx.stroke();
      ctx.restore();
    }

    // 4. 固定底座（青灰全息参照）
    if (baseMesh) {
      renderMeshLayer(ctx, w, h, baseMesh, {
        camYaw: cam.yaw, camPitch: cam.pitch, camZoom: cam.zoom,
        partAxis: "y", partRad: 0,
        fillRgba: "rgba(100, 116, 139, 0.10)",
        strokeRgba: "rgba(148, 163, 184, 0.42)",
        lineWidth: 0.9,
        shaded,
        scaleFactor: 1.05,
        yOffset: movingMesh ? -0.18 : 0.0,
      });
    }

    // 5. 运动件：真实历史（半透明红）
    if (movingMesh) {
      const realRad = valueToRad(realVal, unit, invert);
      renderMeshLayer(ctx, w, h, movingMesh, {
        camYaw: cam.yaw, camPitch: cam.pitch, camZoom: cam.zoom,
        partAxis, partRad: realRad,
        fillRgba: "rgba(255, 93, 108, 0.18)",
        strokeRgba: "rgba(255, 93, 108, 0.78)",
        lineWidth: 1.0,
        shaded,
        scaleFactor: 0.92,
        yOffset: baseMesh ? 0.14 : 0.0,
      });

      // 6. 运动件：平行宇宙幽灵车（半透明绿）
      if (simVal !== null && simVal !== undefined) {
        const simRad = valueToRad(simVal, unit, invert);
        renderMeshLayer(ctx, w, h, movingMesh, {
          camYaw: cam.yaw, camPitch: cam.pitch, camZoom: cam.zoom,
          partAxis, partRad: simRad,
          fillRgba: "rgba(34, 211, 166, 0.16)",
          strokeRgba: "rgba(34, 211, 166, 0.85)",
          lineWidth: 1.1,
          shaded,
          scaleFactor: 0.94,
          yOffset: baseMesh ? 0.14 : 0.0,
        });
      }
    }

    // 左上角极简交互提示（避开底部 HUD 数值浮层）
    ctx.fillStyle = "rgba(138, 151, 171, 0.72)";
    ctx.font = "10px system-ui, sans-serif";
    ctx.textAlign = "left";
    ctx.fillText("拖动旋转 · 滚轮缩放 · 双击复位", 10, 16);
  }

  window.MandomModel3D = {
    parseModelFile,
    renderCustomScene,
    dbPut,
    dbGet,
    dbDelete,
    MAX_SHADED_TRIS,
    MAX_RENDER_TRIS,
  };
})();
