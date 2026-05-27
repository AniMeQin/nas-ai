INDEX_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>NAS AI Knowledge Index</title>
  <style>
    :root {
      color-scheme: light;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: #f6f7f8;
      color: #1f2933;
    }
    body {
      margin: 0;
    }
    main {
      max-width: 1120px;
      margin: 0 auto;
      padding: 28px 18px 48px;
    }
    header {
      display: flex;
      justify-content: space-between;
      gap: 16px;
      align-items: flex-start;
      margin-bottom: 20px;
    }
    h1 {
      font-size: 26px;
      line-height: 1.2;
      margin: 0 0 6px;
    }
    .sub {
      margin: 0;
      color: #607080;
      font-size: 14px;
    }
    .status {
      padding: 8px 12px;
      border: 1px solid #d8dee6;
      background: #fff;
      border-radius: 8px;
      font-size: 13px;
      min-width: 180px;
      text-align: right;
    }
    .header-actions {
      display: flex;
      gap: 8px;
      align-items: center;
      justify-content: flex-end;
      flex-wrap: wrap;
    }
    .nav-link {
      border: 1px solid #cbd3dc;
      background: #fff;
      color: #1f2933;
      border-radius: 6px;
      padding: 8px 12px;
      font-size: 13px;
      text-decoration: none;
      white-space: nowrap;
    }
    section {
      background: #fff;
      border: 1px solid #d8dee6;
      border-radius: 8px;
      padding: 16px;
      margin-top: 14px;
    }
    h2 {
      font-size: 16px;
      margin: 0 0 12px;
    }
    label {
      display: block;
      font-size: 13px;
      color: #405060;
      margin-bottom: 6px;
    }
    input, textarea {
      box-sizing: border-box;
      width: 100%;
      border: 1px solid #cbd3dc;
      border-radius: 6px;
      padding: 10px 11px;
      font: inherit;
      background: #fff;
    }
    textarea {
      resize: vertical;
      min-height: 82px;
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(12, 1fr);
      gap: 12px;
      align-items: end;
    }
    .span-2 { grid-column: span 2; }
    .span-3 { grid-column: span 3; }
    .span-4 { grid-column: span 4; }
    .span-8 { grid-column: span 8; }
    .span-9 { grid-column: span 9; }
    .span-12 { grid-column: span 12; }
    .actions {
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      align-items: center;
    }
    button {
      border: 1px solid #1f6feb;
      background: #1f6feb;
      color: #fff;
      border-radius: 6px;
      padding: 10px 13px;
      font: inherit;
      cursor: pointer;
      white-space: nowrap;
    }
    button.secondary {
      background: #fff;
      color: #1f2933;
      border-color: #cbd3dc;
    }
    button:disabled {
      opacity: .6;
      cursor: wait;
    }
    .hint {
      color: #6b7a8c;
      font-size: 12px;
      margin-top: 8px;
    }
    .result-list {
      display: grid;
      gap: 10px;
      margin-top: 12px;
    }
    article {
      border: 1px solid #e3e8ef;
      border-radius: 8px;
      padding: 12px;
      background: #fbfcfd;
    }
    .path {
      font-size: 13px;
      color: #0b5cad;
      word-break: break-all;
      margin-bottom: 6px;
    }
    .content {
      font-size: 14px;
      line-height: 1.6;
      white-space: pre-wrap;
      word-break: break-word;
      max-height: 280px;
      overflow: auto;
    }
    pre {
      margin: 12px 0 0;
      padding: 12px;
      border-radius: 8px;
      background: #111827;
      color: #e5e7eb;
      overflow: auto;
      max-height: 360px;
    }
    @media (max-width: 760px) {
      header {
        display: block;
      }
      .status {
        text-align: left;
        margin-top: 12px;
      }
      .header-actions {
        justify-content: flex-start;
        margin-top: 12px;
      }
      .span-2, .span-3, .span-4, .span-8, .span-9 {
        grid-column: span 12;
      }
    }
  </style>
</head>
<body>
  <main>
    <header>
      <div>
        <h1>NAS AI Knowledge Index</h1>
        <p class="sub">NAS WebDAV 资料检索、Wiki 编译与 Hermes 查询上下文接口</p>
      </div>
      <div class="header-actions">
        <a class="nav-link" href="/graph">知识图谱</a>
        <div class="status" id="status">未检测</div>
      </div>
    </header>

    <section>
      <h2>访问凭据</h2>
      <div class="grid">
        <div class="span-9">
          <label for="token">Bearer Token</label>
          <input id="token" type="password" autocomplete="off" placeholder="粘贴 /root/nas-ai-api-token 里的 token">
        </div>
        <div class="span-3 actions">
          <button id="saveToken" type="button">保存</button>
          <button class="secondary" id="clearToken" type="button">清除</button>
        </div>
      </div>
      <div class="hint">Token 只保存在当前浏览器 localStorage，不会写回服务器。</div>
    </section>

    <section>
      <h2>资料搜索</h2>
      <div class="grid">
        <div class="span-9">
          <label for="query">关键词</label>
          <input id="query" placeholder="例如：风险管理 框架">
        </div>
        <div class="span-3">
          <label for="limit">结果数</label>
          <input id="limit" type="number" min="1" max="30" value="5">
        </div>
        <div class="span-12 actions">
          <button id="search" type="button">搜索</button>
          <button class="secondary" id="queryContext" type="button">生成 AI 上下文</button>
        </div>
      </div>
      <div class="result-list" id="results"></div>
      <pre id="context" hidden></pre>
    </section>

    <section>
      <h2>Wiki 检索</h2>
      <div class="grid">
        <div class="span-8">
          <label for="wikiQuery">关键词</label>
          <input id="wikiQuery" placeholder="例如：风险管理 框架">
        </div>
        <div class="span-2">
          <label for="wikiLimit">结果数</label>
          <input id="wikiLimit" type="number" min="1" max="30" value="5">
        </div>
        <div class="span-2">
          <label for="wikiStatus">范围</label>
          <input id="wikiStatus" value="published">
        </div>
        <div class="span-12 actions">
          <button id="wikiSearch" type="button">搜索 Wiki</button>
          <button class="secondary" id="wikiQueryContext" type="button">生成 Wiki 上下文</button>
        </div>
      </div>
      <div class="result-list" id="wikiResults"></div>
      <pre id="wikiContext" hidden></pre>
    </section>

    <section>
      <h2>索引管理</h2>
      <div class="grid">
        <div class="span-8">
          <label for="pathPrefix">NAS 子目录</label>
          <input id="pathPrefix" placeholder="例如：KT/AZ服务业务文件夹/二次回复">
        </div>
        <div class="span-2">
          <label for="full">重建方式</label>
          <input id="full" value="true">
        </div>
        <div class="span-2">
          <label for="maxFiles">文件数</label>
          <input id="maxFiles" type="number" min="1" max="200" value="50">
        </div>
        <div class="span-4">
          <label for="publish">发布</label>
          <input id="publish" value="false">
        </div>
        <div class="span-12 actions">
          <button id="reindex" type="button">开始索引</button>
          <button id="compileWiki" type="button">编译 Wiki</button>
          <button class="secondary" id="health" type="button">刷新状态</button>
        </div>
      </div>
      <pre id="adminOutput" hidden></pre>
    </section>

    <section>
      <h2>全量自动同步</h2>
      <div class="actions">
        <button id="autoStatus" type="button">刷新同步状态</button>
        <button id="autoRun" type="button">立即增量同步</button>
        <button class="secondary" id="autoFullRun" type="button">立即全量同步</button>
      </div>
      <div class="hint">按 NAS 顶层目录作为用户/客户根目录，自动发现新文件并发布到 Wiki 与图谱。</div>
      <pre id="autoOutput" hidden></pre>
    </section>
  </main>

  <script>
    const els = {
      status: document.getElementById("status"),
      token: document.getElementById("token"),
      query: document.getElementById("query"),
      limit: document.getElementById("limit"),
      wikiQuery: document.getElementById("wikiQuery"),
      wikiLimit: document.getElementById("wikiLimit"),
      wikiStatus: document.getElementById("wikiStatus"),
      pathPrefix: document.getElementById("pathPrefix"),
      full: document.getElementById("full"),
      maxFiles: document.getElementById("maxFiles"),
      publish: document.getElementById("publish"),
      results: document.getElementById("results"),
      context: document.getElementById("context"),
      wikiResults: document.getElementById("wikiResults"),
      wikiContext: document.getElementById("wikiContext"),
      adminOutput: document.getElementById("adminOutput"),
      autoOutput: document.getElementById("autoOutput")
    };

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

    async function callJson(path, options = {}) {
      const res = await fetch(path, {
        ...options,
        headers: {
          "Content-Type": "application/json",
          ...authHeaders(),
          ...(options.headers || {})
        }
      });
      const text = await res.text();
      let data;
      try {
        data = text ? JSON.parse(text) : {};
      } catch {
        data = { raw: text };
      }
      if (!res.ok) {
        throw new Error(`${res.status}: ${JSON.stringify(data)}`);
      }
      return data;
    }

    async function refreshHealth() {
      const data = await callJson("/health", { method: "GET", headers: {} });
      els.status.textContent = `源 ${data.files} / Wiki ${data.wiki_published || 0} / Staging ${data.wiki_staged || 0}`;
    }

    function setBusy(button, busy) {
      button.disabled = busy;
    }

    function renderResults(items) {
      els.context.hidden = true;
      els.context.textContent = "";
      els.results.innerHTML = "";
      if (!items.length) {
        els.results.innerHTML = "<article>没有命中结果。</article>";
        return;
      }
      for (const item of items) {
        const article = document.createElement("article");
        const path = document.createElement("div");
        path.className = "path";
        path.textContent = `${item.path} #${item.chunk_no}`;
        const content = document.createElement("div");
        content.className = "content";
        content.textContent = item.content;
        article.append(path, content);
        els.results.append(article);
      }
    }

    function renderWikiResults(items) {
      els.wikiContext.hidden = true;
      els.wikiContext.textContent = "";
      els.wikiResults.innerHTML = "";
      if (!items.length) {
        els.wikiResults.innerHTML = "<article>没有命中结果。</article>";
        return;
      }
      for (const item of items) {
        const article = document.createElement("article");
        const path = document.createElement("div");
        path.className = "path";
        path.textContent = `${item.path} / ${item.source_path || item.page_type}`;
        const content = document.createElement("div");
        content.className = "content";
        content.textContent = item.content;
        article.append(path, content);
        els.wikiResults.append(article);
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
      } catch (err) {
        els.adminOutput.hidden = false;
        els.adminOutput.textContent = err.message;
      }
    });

    document.getElementById("clearToken").addEventListener("click", () => {
      localStorage.removeItem("nasAiToken");
      els.token.value = "";
    });

    document.getElementById("health").addEventListener("click", refreshHealth);

    document.getElementById("search").addEventListener("click", async (event) => {
      setBusy(event.target, true);
      try {
        const data = await callJson("/search", {
          method: "POST",
          body: JSON.stringify({ query: els.query.value, limit: Number(els.limit.value || 5) })
        });
        renderResults(data.results || []);
      } catch (err) {
        els.results.innerHTML = `<article>${err.message}</article>`;
      } finally {
        setBusy(event.target, false);
      }
    });

    document.getElementById("queryContext").addEventListener("click", async (event) => {
      setBusy(event.target, true);
      try {
        const data = await callJson("/query", {
          method: "POST",
          body: JSON.stringify({ query: els.query.value, limit: Number(els.limit.value || 5) })
        });
        renderResults(data.results || []);
        els.context.hidden = false;
        els.context.textContent = JSON.stringify({
          question: data.question,
          instruction: data.instruction,
          context: data.context
        }, null, 2);
      } catch (err) {
        els.results.innerHTML = `<article>${err.message}</article>`;
      } finally {
        setBusy(event.target, false);
      }
    });

    document.getElementById("wikiSearch").addEventListener("click", async (event) => {
      setBusy(event.target, true);
      try {
        const data = await callJson("/wiki/search", {
          method: "POST",
          body: JSON.stringify({
            query: els.wikiQuery.value,
            limit: Number(els.wikiLimit.value || 5),
            status: els.wikiStatus.value || "published"
          })
        });
        renderWikiResults(data.results || []);
      } catch (err) {
        els.wikiResults.innerHTML = `<article>${err.message}</article>`;
      } finally {
        setBusy(event.target, false);
      }
    });

    document.getElementById("wikiQueryContext").addEventListener("click", async (event) => {
      setBusy(event.target, true);
      try {
        const data = await callJson("/wiki/query", {
          method: "POST",
          body: JSON.stringify({
            query: els.wikiQuery.value,
            limit: Number(els.wikiLimit.value || 5),
            status: els.wikiStatus.value || "published"
          })
        });
        renderWikiResults(data.results || []);
        els.wikiContext.hidden = false;
        els.wikiContext.textContent = JSON.stringify({
          question: data.question,
          instruction: data.instruction,
          context: data.context
        }, null, 2);
      } catch (err) {
        els.wikiResults.innerHTML = `<article>${err.message}</article>`;
      } finally {
        setBusy(event.target, false);
      }
    });

    document.getElementById("reindex").addEventListener("click", async (event) => {
      setBusy(event.target, true);
      els.adminOutput.hidden = false;
      els.adminOutput.textContent = "索引中...";
      try {
        const params = new URLSearchParams();
        if (els.pathPrefix.value.trim()) params.set("path_prefix", els.pathPrefix.value.trim());
        params.set("full", els.full.value.trim() || "false");
        const data = await callJson(`/admin/reindex?${params.toString()}`, { method: "POST" });
        els.adminOutput.textContent = JSON.stringify(data, null, 2);
        await refreshHealth();
      } catch (err) {
        els.adminOutput.textContent = err.message;
      } finally {
        setBusy(event.target, false);
      }
    });

    document.getElementById("compileWiki").addEventListener("click", async (event) => {
      setBusy(event.target, true);
      els.adminOutput.hidden = false;
      els.adminOutput.textContent = "编译中...";
      try {
        const params = new URLSearchParams();
        if (els.pathPrefix.value.trim()) params.set("path_prefix", els.pathPrefix.value.trim());
        params.set("full", els.full.value.trim() || "false");
        params.set("reindex_first", "true");
        params.set("publish", els.publish.value.trim() || "false");
        params.set("max_files", els.maxFiles.value.trim() || "50");
        const data = await callJson(`/admin/compile?${params.toString()}`, { method: "POST" });
        els.adminOutput.textContent = JSON.stringify(data, null, 2);
        await refreshHealth();
      } catch (err) {
        els.adminOutput.textContent = err.message;
      } finally {
        setBusy(event.target, false);
      }
    });

    async function refreshAutoStatus() {
      const data = await callJson("/admin/auto/status", { method: "GET" });
      els.autoOutput.hidden = false;
      els.autoOutput.textContent = JSON.stringify(data, null, 2);
      return data;
    }

    document.getElementById("autoStatus").addEventListener("click", async (event) => {
      setBusy(event.target, true);
      try {
        await refreshAutoStatus();
      } catch (err) {
        els.autoOutput.hidden = false;
        els.autoOutput.textContent = err.message;
      } finally {
        setBusy(event.target, false);
      }
    });

    document.getElementById("autoRun").addEventListener("click", async (event) => {
      setBusy(event.target, true);
      els.autoOutput.hidden = false;
      els.autoOutput.textContent = "已提交增量同步...";
      try {
        const data = await callJson("/admin/auto/run?full=false", { method: "POST" });
        els.autoOutput.textContent = JSON.stringify(data, null, 2);
      } catch (err) {
        els.autoOutput.textContent = err.message;
      } finally {
        setBusy(event.target, false);
      }
    });

    document.getElementById("autoFullRun").addEventListener("click", async (event) => {
      setBusy(event.target, true);
      els.autoOutput.hidden = false;
      els.autoOutput.textContent = "已提交全量同步...";
      try {
        const data = await callJson("/admin/auto/run?full=true", { method: "POST" });
        els.autoOutput.textContent = JSON.stringify(data, null, 2);
      } catch (err) {
        els.autoOutput.textContent = err.message;
      } finally {
        setBusy(event.target, false);
      }
    });

    refreshHealth().catch(err => {
      els.status.textContent = err.message;
    });
  </script>
</body>
</html>
"""
