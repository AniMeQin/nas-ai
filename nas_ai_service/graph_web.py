GRAPH_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>NAS AI Knowledge Graph</title>
  <style>
    :root {
      color-scheme: light;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: #f5f6f7;
      color: #1f2933;
    }
    body { margin: 0; }
    main {
      max-width: 1280px;
      margin: 0 auto;
      padding: 24px 18px 40px;
    }
    header {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 16px;
      margin-bottom: 16px;
    }
    h1 {
      font-size: 24px;
      line-height: 1.2;
      margin: 0 0 6px;
    }
    .sub {
      margin: 0;
      color: #607080;
      font-size: 14px;
    }
    .nav {
      display: flex;
      gap: 8px;
      align-items: center;
      flex-wrap: wrap;
      justify-content: flex-end;
    }
    a.nav-link, button {
      border: 1px solid #1f6feb;
      background: #1f6feb;
      color: #fff;
      border-radius: 6px;
      padding: 9px 12px;
      font: inherit;
      cursor: pointer;
      text-decoration: none;
      white-space: nowrap;
    }
    button.secondary, a.nav-link.secondary {
      background: #fff;
      color: #1f2933;
      border-color: #cbd3dc;
    }
    button:disabled {
      opacity: .6;
      cursor: wait;
    }
    section {
      background: #fff;
      border: 1px solid #d8dee6;
      border-radius: 8px;
      padding: 14px;
      margin-top: 12px;
    }
    label {
      display: block;
      font-size: 13px;
      color: #405060;
      margin-bottom: 6px;
    }
    input {
      box-sizing: border-box;
      width: 100%;
      border: 1px solid #cbd3dc;
      border-radius: 6px;
      padding: 9px 10px;
      font: inherit;
      background: #fff;
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(12, 1fr);
      gap: 10px;
      align-items: end;
    }
    .span-2 { grid-column: span 2; }
    .span-3 { grid-column: span 3; }
    .span-4 { grid-column: span 4; }
    .span-6 { grid-column: span 6; }
    .span-12 { grid-column: span 12; }
    .actions {
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      align-items: center;
    }
    .workspace {
      display: grid;
      grid-template-columns: minmax(0, 1fr) 320px;
      gap: 12px;
      align-items: stretch;
    }
    .canvas-wrap {
      position: relative;
      height: 680px;
      min-height: 420px;
      background: #f9fafb;
      border: 1px solid #d8dee6;
      border-radius: 8px;
      overflow: hidden;
    }
    svg {
      width: 100%;
      height: 100%;
      display: block;
      cursor: grab;
    }
    svg:active { cursor: grabbing; }
    .legend {
      position: absolute;
      left: 12px;
      top: 12px;
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      background: rgba(255, 255, 255, .92);
      border: 1px solid #d8dee6;
      border-radius: 8px;
      padding: 8px 10px;
      font-size: 12px;
    }
    .dot {
      display: inline-block;
      width: 9px;
      height: 9px;
      border-radius: 999px;
      margin-right: 5px;
      vertical-align: -1px;
    }
    .page-dot { background: #1f6feb; }
    .topic-dot { background: #d97706; }
    .related-dot { background: #6b7280; }
    aside {
      background: #fff;
      border: 1px solid #d8dee6;
      border-radius: 8px;
      padding: 14px;
      min-height: 420px;
      max-height: 680px;
      overflow: auto;
    }
    aside h2 {
      font-size: 16px;
      margin: 0 0 10px;
    }
    .stats {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 8px;
      margin-bottom: 12px;
    }
    .stat {
      background: #f7f8fa;
      border: 1px solid #e3e8ef;
      border-radius: 8px;
      padding: 8px;
    }
    .stat strong {
      display: block;
      font-size: 18px;
      line-height: 1.2;
    }
    .stat span {
      font-size: 12px;
      color: #607080;
    }
    .detail {
      font-size: 13px;
      line-height: 1.55;
      word-break: break-word;
      white-space: pre-wrap;
    }
    .node-label {
      paint-order: stroke;
      stroke: #fff;
      stroke-width: 4px;
      stroke-linejoin: round;
      font-size: 12px;
      pointer-events: none;
    }
    .edge-label {
      fill: #6b7280;
      font-size: 10px;
      pointer-events: none;
    }
    @media (max-width: 900px) {
      header { display: block; }
      .nav { justify-content: flex-start; margin-top: 12px; }
      .workspace { grid-template-columns: 1fr; }
      .canvas-wrap { height: 560px; }
      .span-2, .span-3, .span-4, .span-6 {
        grid-column: span 12;
      }
    }
  </style>
</head>
<body>
  <main>
    <header>
      <div>
        <h1>NAS AI Knowledge Graph</h1>
        <p class="sub">Wiki 页面、主题标签与共享主题关系</p>
      </div>
      <div class="nav">
        <a class="nav-link secondary" href="/">检索</a>
        <button id="reload" type="button">刷新图谱</button>
      </div>
    </header>

    <section>
      <div class="grid">
        <div class="span-4">
          <label for="token">Bearer Token</label>
          <input id="token" type="password" autocomplete="off">
        </div>
        <div class="span-4">
          <label for="pathPrefix">NAS 子目录</label>
          <input id="pathPrefix" placeholder="team-docs/runbooks">
        </div>
        <div class="span-2">
          <label for="status">范围</label>
          <input id="status" value="published">
        </div>
        <div class="span-2">
          <label for="maxPages">页面数</label>
          <input id="maxPages" type="number" min="1" max="200" value="80">
        </div>
        <div class="span-12 actions">
          <button id="saveToken" class="secondary" type="button">保存 Token</button>
          <button id="clearToken" class="secondary" type="button">清除 Token</button>
        </div>
      </div>
    </section>

    <section class="workspace">
      <div class="canvas-wrap">
        <svg id="graph" viewBox="0 0 960 640" aria-label="knowledge graph"></svg>
        <div class="legend">
          <span><i class="dot page-dot"></i>Wiki 页</span>
          <span><i class="dot topic-dot"></i>主题</span>
          <span><i class="dot related-dot"></i>共享主题</span>
        </div>
      </div>
      <aside>
        <h2>当前图谱</h2>
        <div class="stats">
          <div class="stat"><strong id="pageCount">0</strong><span>页面</span></div>
          <div class="stat"><strong id="topicCount">0</strong><span>主题</span></div>
          <div class="stat"><strong id="edgeCount">0</strong><span>关系</span></div>
        </div>
        <div class="detail" id="detail">未加载</div>
      </aside>
    </section>
  </main>

  <script>
    const els = {
      token: document.getElementById("token"),
      pathPrefix: document.getElementById("pathPrefix"),
      status: document.getElementById("status"),
      maxPages: document.getElementById("maxPages"),
      graph: document.getElementById("graph"),
      detail: document.getElementById("detail"),
      pageCount: document.getElementById("pageCount"),
      topicCount: document.getElementById("topicCount"),
      edgeCount: document.getElementById("edgeCount")
    };
    const W = 960;
    const H = 640;
    let simulation = null;
    let selectedId = null;
    els.token.value = localStorage.getItem("nasAiToken") || "";

    function sanitizeToken(value) {
      return String(value || "")
        .replace(/[\\u200B-\\u200D\\uFEFF]/g, "")
        .replace(/[“”]/g, '"')
        .replace(/[‘’]/g, "'")
        .trim()
        .replace(/^Bearer\\s+/i, "")
        .replace(/^["']|["']$/g, "")
        .trim();
    }

    function authHeaders() {
      const token = sanitizeToken(els.token.value);
      if (token && !/^[\\x20-\\x7E]+$/.test(token)) {
        throw new Error("Token 含有非 ASCII 字符，请清除后只粘贴纯 token，不要带中文说明或中文引号。");
      }
      els.token.value = token;
      return token ? { Authorization: `Bearer ${token}` } : {};
    }

    async function callJson(path) {
      const res = await fetch(path, { headers: { ...authHeaders() } });
      const text = await res.text();
      let data;
      try { data = text ? JSON.parse(text) : {}; } catch { data = { raw: text }; }
      if (!res.ok) throw new Error(`${res.status}: ${JSON.stringify(data)}`);
      return data;
    }

    function nodeRadius(node) {
      if (node.type === "topic") return Math.min(18, 7 + Math.sqrt(node.count || 1) * 2.2);
      return 11;
    }

    function nodeColor(node) {
      return node.type === "topic" ? "#d97706" : "#1f6feb";
    }

    function edgeColor(edge) {
      return edge.type === "related" ? "#6b7280" : "#c9d2df";
    }

    function shortLabel(value, max = 18) {
      const text = String(value || "");
      return text.length > max ? `${text.slice(0, max)}...` : text;
    }

    function detailForNode(node, edges) {
      const related = edges
        .filter(edge => edge.source === node.id || edge.target === node.id)
        .slice(0, 12)
        .map(edge => `- ${edge.type}: ${edge.label || ""}`)
        .join("\\n");
      return [
        node.label,
        "",
        `type: ${node.type}`,
        node.path ? `path: ${node.path}` : "",
        node.source_path ? `source: ${node.source_path}` : "",
        node.count ? `count: ${node.count}` : "",
        "",
        related || "没有关联边"
      ].filter(Boolean).join("\\n");
    }

    function initPositions(nodes) {
      const pageNodes = nodes.filter(node => node.type === "page");
      const topicNodes = nodes.filter(node => node.type === "topic");
      pageNodes.forEach((node, idx) => {
        const angle = (idx / Math.max(1, pageNodes.length)) * Math.PI * 2;
        node.x = W / 2 + Math.cos(angle) * 220;
        node.y = H / 2 + Math.sin(angle) * 170;
      });
      topicNodes.forEach((node, idx) => {
        const angle = (idx / Math.max(1, topicNodes.length)) * Math.PI * 2;
        node.x = W / 2 + Math.cos(angle) * 90;
        node.y = H / 2 + Math.sin(angle) * 70;
      });
    }

    function tick(nodes, edges, byId) {
      for (const edge of edges) {
        const source = byId.get(edge.source);
        const target = byId.get(edge.target);
        if (!source || !target) continue;
        const dx = target.x - source.x;
        const dy = target.y - source.y;
        const dist = Math.max(1, Math.sqrt(dx * dx + dy * dy));
        const desired = edge.type === "related" ? 150 : 95;
        const force = (dist - desired) * 0.008 * Math.min(edge.weight || 1, 4);
        const fx = (dx / dist) * force;
        const fy = (dy / dist) * force;
        if (!source.fixed) { source.x += fx; source.y += fy; }
        if (!target.fixed) { target.x -= fx; target.y -= fy; }
      }
      for (let i = 0; i < nodes.length; i++) {
        for (let j = i + 1; j < nodes.length; j++) {
          const a = nodes[i];
          const b = nodes[j];
          const dx = b.x - a.x;
          const dy = b.y - a.y;
          const distSq = Math.max(25, dx * dx + dy * dy);
          const force = 900 / distSq;
          const dist = Math.sqrt(distSq);
          const fx = (dx / dist) * force;
          const fy = (dy / dist) * force;
          if (!a.fixed) { a.x -= fx; a.y -= fy; }
          if (!b.fixed) { b.x += fx; b.y += fy; }
        }
      }
      for (const node of nodes) {
        if (!node.fixed) {
          node.x += (W / 2 - node.x) * 0.004;
          node.y += (H / 2 - node.y) * 0.004;
        }
        const r = nodeRadius(node) + 8;
        node.x = Math.max(r, Math.min(W - r, node.x));
        node.y = Math.max(r, Math.min(H - r, node.y));
      }
    }

    function render(data) {
      if (simulation) cancelAnimationFrame(simulation);
      const nodes = (data.nodes || []).map(node => ({ ...node }));
      const edges = (data.edges || []).map(edge => ({ ...edge }));
      const byId = new Map(nodes.map(node => [node.id, node]));
      initPositions(nodes);
      els.pageCount.textContent = data.stats?.pages || 0;
      els.topicCount.textContent = data.stats?.topics || 0;
      els.edgeCount.textContent = data.stats?.edges || 0;
      els.detail.textContent = `status: ${data.status}\\npath_prefix: ${data.path_prefix || "(all)"}\\n`;

      const svg = els.graph;
      svg.innerHTML = "";
      const edgeLayer = document.createElementNS("http://www.w3.org/2000/svg", "g");
      const nodeLayer = document.createElementNS("http://www.w3.org/2000/svg", "g");
      svg.append(edgeLayer, nodeLayer);

      const edgeEls = edges.map(edge => {
        const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
        line.setAttribute("stroke", edgeColor(edge));
        line.setAttribute("stroke-width", String(edge.type === "related" ? Math.min(5, 1 + edge.weight) : 1.2));
        line.setAttribute("stroke-opacity", edge.type === "related" ? ".55" : ".34");
        edgeLayer.append(line);
        return line;
      });

      const nodeGroups = nodes.map(node => {
        const group = document.createElementNS("http://www.w3.org/2000/svg", "g");
        group.style.cursor = "pointer";
        const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
        circle.setAttribute("r", String(nodeRadius(node)));
        circle.setAttribute("fill", nodeColor(node));
        circle.setAttribute("stroke", "#fff");
        circle.setAttribute("stroke-width", "2");
        const label = document.createElementNS("http://www.w3.org/2000/svg", "text");
        label.setAttribute("class", "node-label");
        label.setAttribute("x", String(nodeRadius(node) + 5));
        label.setAttribute("y", "4");
        label.setAttribute("fill", "#1f2933");
        label.textContent = shortLabel(node.label, node.type === "topic" ? 12 : 20);
        group.append(circle, label);
        group.addEventListener("click", () => {
          selectedId = node.id;
          els.detail.textContent = detailForNode(node, edges);
          updateSelection();
        });
        group.addEventListener("pointerdown", event => {
          node.fixed = true;
          group.setPointerCapture(event.pointerId);
        });
        group.addEventListener("pointermove", event => {
          if (!node.fixed) return;
          const point = svg.createSVGPoint();
          point.x = event.clientX;
          point.y = event.clientY;
          const cursor = point.matrixTransform(svg.getScreenCTM().inverse());
          node.x = cursor.x;
          node.y = cursor.y;
        });
        group.addEventListener("pointerup", event => {
          node.fixed = false;
          group.releasePointerCapture(event.pointerId);
        });
        nodeLayer.append(group);
        return { group, circle, label, node };
      });

      function updateSelection() {
        for (const item of nodeGroups) {
          item.circle.setAttribute("stroke", item.node.id === selectedId ? "#111827" : "#fff");
          item.circle.setAttribute("stroke-width", item.node.id === selectedId ? "3" : "2");
        }
      }

      function draw() {
        edges.forEach((edge, idx) => {
          const source = byId.get(edge.source);
          const target = byId.get(edge.target);
          if (!source || !target) return;
          edgeEls[idx].setAttribute("x1", source.x);
          edgeEls[idx].setAttribute("y1", source.y);
          edgeEls[idx].setAttribute("x2", target.x);
          edgeEls[idx].setAttribute("y2", target.y);
        });
        for (const item of nodeGroups) {
          item.group.setAttribute("transform", `translate(${item.node.x},${item.node.y})`);
        }
      }

      let remaining = 700;
      function loop() {
        if (remaining-- > 0) tick(nodes, edges, byId);
        draw();
        simulation = requestAnimationFrame(loop);
      }
      loop();
    }

    async function loadGraph() {
      document.getElementById("reload").disabled = true;
      els.detail.textContent = "加载中...";
      try {
        const params = new URLSearchParams();
        params.set("status", els.status.value.trim() || "published");
        params.set("max_pages", els.maxPages.value.trim() || "80");
        params.set("max_topics", "80");
        if (els.pathPrefix.value.trim()) params.set("path_prefix", els.pathPrefix.value.trim());
        const data = await callJson(`/wiki/graph?${params.toString()}`);
        render(data);
      } catch (err) {
        els.detail.textContent = err.message;
      } finally {
        document.getElementById("reload").disabled = false;
      }
    }

    document.getElementById("saveToken").addEventListener("click", () => {
      try {
        const token = sanitizeToken(els.token.value);
        if (token && !/^[\\x20-\\x7E]+$/.test(token)) {
          throw new Error("Token 含有非 ASCII 字符，请只粘贴纯 token。");
        }
        els.token.value = token;
        localStorage.setItem("nasAiToken", token);
        els.detail.textContent = "Token 已保存。";
      } catch (err) {
        els.detail.textContent = err.message;
      }
    });
    document.getElementById("clearToken").addEventListener("click", () => {
      localStorage.removeItem("nasAiToken");
      els.token.value = "";
    });
    document.getElementById("reload").addEventListener("click", loadGraph);
    loadGraph();
  </script>
</body>
</html>
"""
