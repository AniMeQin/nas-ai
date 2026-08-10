const state = {
  csrf: '',
  user: null,
  dashboard: null,
  sources: [],
  source: null,
  models: [],
  knowledgeBases: [],
  clients: [],
  jobs: [],
  directory: '',
  directoryOffset: 0,
  expandedEmptyJobGroups: new Set(),
  graph: null,
  graphView: 'visual',
};

const pageMeta = {
  overview: ['SYSTEM OVERVIEW', '概览'],
  guide: ['GET STARTED', '使用指南'],
  source: ['NAS SOURCE', 'NAS 数据源'],
  models: ['MODEL PROFILES', '大模型'],
  knowledge: ['DIRECTORY SCOPES', '知识库'],
  graph: ['KNOWLEDGE RELATIONS', '知识关系图'],
  agents: ['CONTROLLED ACCESS', 'Agent API'],
  browse: ['KNOWLEDGE VIEW', '知识查看'],
  jobs: ['BACKGROUND JOBS', '同步任务'],
  audit: ['SECURITY EVENTS', '操作记录'],
};

async function api(path, options = {}) {
  const method = (options.method || 'GET').toUpperCase();
  const headers = {...(options.headers || {})};
  if (options.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
  if (!['GET', 'HEAD'].includes(method) && state.csrf) headers['X-CSRF-Token'] = state.csrf;
  const response = await fetch(path, {credentials: 'same-origin', ...options, method, headers});
  if (response.status === 401) {
    window.location.replace('/login');
    throw new Error('登录已失效');
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(apiErrorMessage(data.detail, response.status));
  return data;
}

function apiErrorMessage(detail, status) {
  if (typeof detail === 'string' && detail) return detail;
  if (Array.isArray(detail)) {
    const fieldNames = {
      name: '名称',
      slug: 'URL 标识',
      source_id: 'NAS 数据源',
      path_prefix: '目录范围',
    };
    const messages = detail.map((item) => {
      const field = item?.loc?.at?.(-1) || '';
      if (field === 'path_prefix') return '请选择知识库目录。';
      const label = fieldNames[field] || field || '提交内容';
      return `${label}填写不正确`;
    });
    return [...new Set(messages)].join('；');
  }
  return `请求失败（${status}）`;
}

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined && text !== null) element.textContent = String(text);
  return element;
}

function button(text, className, handler) {
  const element = node('button', className, text);
  element.type = 'button';
  element.addEventListener('click', handler);
  return element;
}

function badge(text, tone = '') {
  return node('span', `badge ${tone}`.trim(), text);
}

function sourceConnectionState(source) {
  if (source?.last_status === 'ok') {
    return {key: 'connected', label: '已连接', icon: '✓', tone: 'good'};
  }
  if (source?.last_status === 'error' || source?.last_error) {
    return {key: 'error', label: '异常', icon: '✕', tone: 'bad'};
  }
  return {key: 'untested', label: '未测试', icon: '!', tone: 'warn'};
}

function statusBadge(status) {
  return badge(`${status.icon} ${status.label}`, status.tone);
}

function enabledBadge(enabled, enabledLabel = '已启用', disabledLabel = '已停用') {
  return badge(enabled ? `✓ ${enabledLabel}` : `✕ ${disabledLabel}`, enabled ? 'good' : 'bad');
}

function formatDate(value) {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', {hour12: false});
}

function formatSize(bytes) {
  const value = Number(bytes || 0);
  if (value < 1024) return `${value} B`;
  if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / 1024 ** 2).toFixed(1)} MB`;
}

let toastTimer;
function toast(message, error = false, duration = 4200) {
  const box = document.querySelector('#toast');
  box.textContent = message;
  box.className = `toast${error ? ' error' : ''}`;
  box.hidden = false;
  clearTimeout(toastTimer);
  if (duration > 0) toastTimer = setTimeout(() => { box.hidden = true; }, duration);
}

function showPage(name) {
  document.querySelectorAll('.nav-item').forEach((item) => item.classList.toggle('active', item.dataset.page === name));
  document.querySelectorAll('[data-page-panel]').forEach((item) => item.classList.toggle('active', item.dataset.pagePanel === name));
  const [eyebrow, title] = pageMeta[name];
  document.querySelector('#pageEyebrow').textContent = eyebrow;
  document.querySelector('#pageTitle').textContent = title;
  if (name === 'overview') refreshAll().catch(showError);
  if (name === 'jobs') loadJobs();
  if (name === 'audit') loadAudit();
  if (name === 'browse') loadBrowse();
  if (name === 'graph') loadGraph();
  if (name === 'guide') renderGuide();
}

async function boot() {
  try {
    const auth = await api('/auth/me');
    state.csrf = auth.csrf_token;
    state.user = auth.user;
    document.querySelector('#sidebarUser').textContent = `${auth.user.username} · ${auth.user.role}`;
    document.querySelector('#newClientButton').hidden = auth.user.role !== 'admin';
    bindEvents();
    await refreshAll();
  } catch (error) {
    toast(error.message, true);
  }
}

async function refreshAll() {
  const [dashboard, sources, models, knowledge, clients] = await Promise.all([
    api('/admin/api/dashboard'),
    api('/admin/api/sources'),
    api('/admin/api/models'),
    api('/admin/api/knowledge-bases'),
    api('/admin/api/api-clients'),
  ]);
  state.dashboard = dashboard;
  state.sources = sources.items;
  state.source = state.sources[0] || null;
  state.models = models.items;
  state.knowledgeBases = knowledge.items;
  state.clients = clients.items;
  renderOverview();
  renderSources();
  renderModels();
  renderKnowledgeBases();
  renderClients();
  populateSelectors();
  renderGuide();
}

function bindEvents() {
  document.querySelectorAll('[data-close-dialog]').forEach((item) => item.addEventListener('click', () => document.querySelector(`#${item.dataset.closeDialog}`).close()));
  document.querySelectorAll('.nav-item').forEach((item) => item.addEventListener('click', () => showPage(item.dataset.page)));
  document.querySelectorAll('.jump-button').forEach((item) => item.addEventListener('click', () => showPage(item.dataset.target)));
  document.querySelector('#refreshButton').addEventListener('click', () => refreshAll().then(() => toast('已刷新')).catch(showError));
  document.querySelector('#logoutButton').addEventListener('click', logout);
  document.querySelector('#sourceForm').addEventListener('submit', saveSource);
  document.querySelector('#newSourceButton').addEventListener('click', () => openSource());
  document.querySelector('#sourceForm').elements.source_type.addEventListener('change', toggleSourceFields);
  document.querySelector('#sourceForm').elements.remote_read_mode.addEventListener('change', toggleSourceFields);
  document.querySelector('#newModelButton').addEventListener('click', () => openModel());
  document.querySelector('#modelForm').addEventListener('submit', saveModel);
  document.querySelector('#newKbButton').addEventListener('click', () => openKnowledgeBase());
  document.querySelector('#kbForm').addEventListener('submit', saveKnowledgeBase);
  document.querySelector('#browseDirectoryButton').addEventListener('click', openDirectoryBrowser);
  document.querySelector('#closeDirectoryButton').addEventListener('click', () => document.querySelector('#directoryDialog').close());
  document.querySelector('#directoryUpButton').addEventListener('click', directoryUp);
  document.querySelector('#directoryMoreButton').addEventListener('click', () => loadDirectory(true));
  document.querySelector('#selectDirectoryButton').addEventListener('click', selectDirectory);
  document.querySelector('#newClientButton').addEventListener('click', openClient);
  document.querySelector('#clientForm').addEventListener('submit', saveClient);
  document.querySelector('#closeKeyButton').addEventListener('click', () => document.querySelector('#keyDialog').close());
  document.querySelector('#keyDialog').addEventListener('close', clearGeneratedKey);
  document.querySelector('#copyKeyButton').addEventListener('click', copyGeneratedKey);
  document.querySelector('#browseKb').addEventListener('change', loadBrowse);
  document.querySelector('#failedDocumentsOnly').addEventListener('change', loadBrowse);
  document.querySelector('#loadDocumentsButton').addEventListener('click', loadBrowse);
  document.querySelector('#retryFailedDocumentsButton').addEventListener('click', retryFailedDocuments);
  document.querySelector('#previewSearchForm').addEventListener('submit', previewSearch);
  document.querySelector('#refreshJobsButton').addEventListener('click', loadJobs);
  document.querySelector('#importantJobsOnly').addEventListener('change', renderJobs);
  document.querySelector('#refreshAuditButton').addEventListener('click', loadAudit);
  document.querySelector('#graphKb').addEventListener('change', loadGraph);
  document.querySelector('#refreshGraphButton').addEventListener('click', loadGraph);
  document.querySelector('#graphVisualViewButton').addEventListener('click', () => setGraphView('visual'));
  document.querySelector('#graphTableViewButton').addEventListener('click', () => setGraphView('table'));
  document.querySelector('#guideKb').addEventListener('change', updateGuideAgentConfig);
  document.querySelector('#copyGuideConfigButton').addEventListener('click', copyGuideAgentConfig);
  document.querySelector('#copySkillUrlButton').addEventListener('click', copySkillUrl);
  document.querySelector('#skillManifestUrl').textContent = skillManifestUrl();
}

function renderOverview() {
  const index = state.dashboard.index;
  const counts = state.dashboard.counts;
  const cards = [
    ['当前知识库文档', index.files, `${index.chunks} 个检索片段`],
    ['目录知识库', counts.knowledge_bases, `${counts.enabled_knowledge_bases} 个已启用`],
    ['大模型配置', counts.llm_profiles, state.dashboard.secret_store_ready ? '密钥仓已就绪' : '需要配置服务主密钥'],
    ['Agent API', counts.api_clients, `${counts.enabled_api_clients} 个密钥有效`],
  ];
  const container = document.querySelector('#overviewCards');
  container.replaceChildren(...cards.map(([label, value, note]) => {
    const card = node('article', 'metric-card');
    card.append(node('span', '', label), node('strong', '', value), node('small', '', note));
    return card;
  }));

  const sourceBox = document.querySelector('#overviewSource');
  sourceBox.replaceChildren();
  if (!state.sources.length) {
    sourceBox.className = 'empty-state';
    sourceBox.append(node('p', 'empty-state', '尚未配置 NAS 数据源。'));
  } else {
    sourceBox.className = '';
    const card = node('div', 'compact-list');
    state.sources.slice(0, 5).forEach((source) => {
      const connection = sourceConnectionState(source);
      const row = node('div', 'compact-item source-compact-item');
      const identity = node('div', 'compact-identity');
      identity.append(node('strong', '', source.name), node('span', 'muted', source.source_type.toUpperCase()));
      const actions = node('div', 'compact-actions');
      actions.append(statusBadge(connection));
      if (connection.key !== 'connected') {
        const testButton = button(connection.key === 'untested' ? '点此测试' : '重新测试', 'text-button', () => testSourceConnection(source.id, testButton));
        actions.append(testButton);
      }
      row.append(identity, actions);
      card.append(row);
    });
    sourceBox.append(card);
  }
  const jobs = document.querySelector('#overviewJobs');
  const recent = state.dashboard.recent_jobs || [];
  jobs.replaceChildren(...(recent.length ? recent.slice(0, 5).map((job) => compactRow(
    `#${job.id} · ${job.knowledge_base_name || '已删除知识库'}`,
    `${jobStatusLabel(job.status)} · ${jobResultSummary(job, true)} · ${formatDate(job.started_at || job.created_at)}`,
  )) : [node('p', 'empty-state', '暂无同步任务。')]));

  const steps = setupSteps();
  const flow = document.querySelector('#overviewFlow');
  flow.replaceChildren(...steps.map((step, index) => {
    const item = document.createElement('li');
    item.append(node('span', step.status === 'done' ? 'done' : '', step.status === 'done' ? '✓' : index + 1), document.createTextNode(step.title));
    return item;
  }));
}

function compactRow(left, right) {
  const row = node('div', 'compact-item');
  row.append(node('strong', '', left), node('span', 'muted', right));
  return row;
}

function setupSteps() {
  const counts = state.dashboard?.counts || {};
  const enabledSources = state.sources.filter((item) => item.enabled);
  const hasSource = enabledSources.some((item) => sourceConnectionState(item).key === 'connected');
  const hasUntestedSource = enabledSources.some((item) => sourceConnectionState(item).key === 'untested');
  const hasModel = state.models.some((item) => item.enabled);
  const hasKnowledge = state.knowledgeBases.some((item) => item.enabled);
  const hasIndexedContent = state.knowledgeBases.some((item) => Number(item.stats?.files || 0) > 0);
  const hasAgent = state.clients.some((item) => item.enabled);
  return [
    {
      title: '连接 NAS 数据源',
      detail: hasSource
        ? `${enabledSources.filter((item) => sourceConnectionState(item).key === 'connected').length} 个数据源已连接`
        : (hasUntestedSource ? '数据源已启用但尚未测试，请先确认连接' : '添加本地目录、SMB、WebDAV 或 SFTP 数据源并测试连接'),
      status: hasSource ? 'done' : 'pending',
      target: 'source',
    },
    {
      title: '配置大模型（可选）',
      detail: hasModel ? `${counts.llm_profiles || 0} 个模型配置可用` : '暂时可以使用本地规则，之后再补充模型',
      status: hasModel ? 'done' : 'optional',
      target: 'models',
    },
    {
      title: '创建目录知识库',
      detail: hasKnowledge ? `${counts.enabled_knowledge_bases || 0} 个知识库已启用` : '选择数据源中的子目录，并设置检索与同步策略',
      status: hasKnowledge ? 'done' : 'pending',
      target: 'knowledge',
    },
    {
      title: '完成首次同步',
      detail: hasIndexedContent ? '已经可以检索已索引文档' : '启动同步后，在同步任务中确认索引和 Wiki 结果',
      status: hasIndexedContent ? 'done' : 'pending',
      target: hasKnowledge ? 'jobs' : 'knowledge',
    },
    {
      title: '给 Agent 发放受限密钥',
      detail: hasAgent ? `${counts.enabled_api_clients || 0} 个 Agent 密钥有效` : '为每个 Agent 单独选择知识库和操作权限',
      status: hasAgent ? 'done' : 'pending',
      target: 'agents',
    },
  ];
}

function renderGuide() {
  const steps = setupSteps();
  const checklist = document.querySelector('#guideChecklist');
  checklist.replaceChildren(...steps.map((step, index) => {
    const row = node('div', `guide-step ${step.status}`);
    const marker = node('span', 'guide-step-index', step.status === 'done' ? '✓' : String(index + 1));
    const body = node('div', 'guide-step-body');
    body.append(node('strong', '', step.title), node('span', '', step.detail));
    const action = button(step.status === 'done' ? '查看' : '去配置', 'text-button', () => showPage(step.target));
    row.append(marker, body, action);
    return row;
  }));

  const select = document.querySelector('#guideKb');
  const selected = select.value;
  select.replaceChildren(...(state.knowledgeBases.length
    ? state.knowledgeBases.map((kb) => {
      const option = node('option', '', `${kb.name} · ${kb.slug}`);
      option.value = String(kb.id);
      return option;
    })
    : [Object.assign(node('option', '', '请先创建知识库'), {value: ''})]));
  if (state.knowledgeBases.some((kb) => String(kb.id) === selected)) select.value = selected;
  updateGuideAgentConfig();
}

function updateGuideAgentConfig() {
  const id = Number(document.querySelector('#guideKb').value);
  const kb = state.knowledgeBases.find((item) => item.id === id);
  const slug = kb?.slug || '<knowledge-base-slug>';
  document.querySelector('#guideAgentConfig').textContent = [
    `NAS_AI_BASE_URL=${window.location.origin}`,
    'NAS_AI_AGENT_API_KEY=<paste-agent-api-key>',
    `NAS_AI_KNOWLEDGE_BASE=${slug}`,
    '',
    `POST /api/v1/${slug}/query`,
    '{"query":"检索关键词","question":"用户问题","limit":3,',
    ' "response_mode":"compact","max_context_chars":6000}',
  ].join('\n');
}

async function copyGuideAgentConfig() {
  try {
    await navigator.clipboard.writeText(document.querySelector('#guideAgentConfig').textContent);
    toast('Agent 接入配置已复制。');
  } catch {
    toast('无法自动复制，请手动选中配置。', true);
  }
}

function skillManifestUrl() {
  return new URL('/api/v1/skills/nas-ai-knowledge', window.location.origin).href;
}

async function copySkillUrl() {
  try {
    await navigator.clipboard.writeText(skillManifestUrl());
    toast('Agent 获取地址已复制。');
  } catch {
    toast('无法自动复制，请手动复制接口地址。', true);
  }
}

function renderSources() {
  const list = document.querySelector('#sourceList');
  if (!state.sources.length) {
    list.replaceChildren(node('div', 'panel empty-state', '尚未配置数据源。'));
    return;
  }
  list.replaceChildren(...state.sources.map((source) => {
    const card = node('article', 'item-card');
    const main = node('div', 'item-main');
    const title = node('div', 'item-title');
    const connection = sourceConnectionState(source);
    title.append(node('h3', '', source.name), enabledBadge(source.enabled), statusBadge(connection));
    const location = source.source_type === 'local_mount' ? source.root_path : `${source.endpoint}${source.remote_path ? ` / ${source.remote_path}` : ''}`;
    const remoteMode = source.remote_read_mode === 'mirror' ? '本地镜像' : '只读挂载';
    const syncText = source.source_type === 'local_mount' ? '直接读取' : `${remoteMode} · ${source.sync_interval_seconds / 60} 分钟检查`;
    const meta = node('div', 'item-meta');
    meta.append(
      node('span', '', `协议：${source.source_type.toUpperCase()}`),
      node('span', '', `位置：${location}`),
      node('span', '', `更新：${syncText}`),
      node('span', '', `最近同步：${formatDate(source.last_synced_at)}`),
      node('span', '', `最后测试：${formatDate(source.last_checked_at)}`),
    );
    if (source.last_error) meta.append(node('span', 'text-danger', `失败原因：${source.last_error}`));
    main.append(title, meta);
    const actions = node('div', 'item-actions');
    const testButton = button(connection.key === 'untested' ? '立即测试' : '重新测试', connection.key === 'untested' ? 'attention-button' : 'secondary-button', () => testSourceConnection(source.id, testButton));
    actions.append(
      testButton,
      button('编辑', 'secondary-button', () => openSource(source)),
      button('删除', 'text-button', () => removeSource(source)),
    );
    card.append(main, actions);
    return card;
  }));
}

function openSource(source = null) {
  const form = document.querySelector('#sourceForm');
  form.reset();
  form.elements.id.value = source?.id || '';
  form.elements.name.value = source?.name || '';
  form.elements.source_type.value = source?.source_type || 'local_mount';
  form.elements.remote_read_mode.value = source?.remote_read_mode || 'mount';
  form.elements.root_path.value = (
    source?.source_type === 'local_mount' || source?.remote_read_mode === 'mount'
  ) ? source.root_path : '';
  form.elements.endpoint.value = source?.endpoint || '';
  form.elements.port.value = source?.port || '';
  form.elements.remote_path.value = source?.remote_path || '';
  form.elements.username.value = source?.username || '';
  form.elements.credential.value = '';
  form.elements.cache_path.value = source?.cache_path || '';
  form.elements.sync_interval_seconds.value = source?.sync_interval_seconds || 300;
  form.elements.max_file_mb.value = source?.max_file_mb || 80;
  form.elements.max_extract_chars.value = source?.max_extract_chars || 120000;
  form.elements.exclude_dirs.value = (source?.exclude_dirs || ['#recycle', '@eaDir', 'lost+found']).join(',');
  form.elements.exclude_keywords.value = (source?.exclude_keywords || []).join(',');
  form.elements.read_only_required.checked = source ? source.read_only_required : true;
  form.elements.verify_tls.checked = source ? source.verify_tls : true;
  form.elements.enabled.checked = source ? source.enabled : true;
  document.querySelector('#sourceDialogTitle').textContent = source ? '编辑数据源' : '新增数据源';
  toggleSourceFields();
  document.querySelector('#sourceDialog').showModal();
}

function toggleSourceFields() {
  const form = document.querySelector('#sourceForm');
  const type = form.elements.source_type.value;
  const mode = form.elements.remote_read_mode.value;
  const isRemote = type !== 'local_mount';
  document.querySelectorAll('.local-source-field').forEach((item) => { item.hidden = type !== 'local_mount'; });
  document.querySelectorAll('.remote-source-field').forEach((item) => { item.hidden = !isRemote; });
  document.querySelectorAll('.remote-mount-field').forEach((item) => { item.hidden = !isRemote || mode !== 'mount'; });
  document.querySelectorAll('.remote-mirror-field').forEach((item) => { item.hidden = !isRemote || mode !== 'mirror'; });
  document.querySelectorAll('.source-root-field, .read-only-field').forEach((item) => {
    item.hidden = isRemote && mode !== 'mount';
  });
  form.elements.root_path.required = !isRemote || mode === 'mount';
}

async function saveSource(event) {
  event.preventDefault();
  const form = event.currentTarget;
  if (!form.reportValidity()) return;
  const id = form.elements.id.value;
  const payload = {
    name: form.elements.name.value.trim(),
    source_type: form.elements.source_type.value,
    remote_read_mode: form.elements.remote_read_mode.value,
    root_path: form.elements.root_path.value.trim(),
    endpoint: form.elements.endpoint.value.trim(),
    port: form.elements.port.value ? Number(form.elements.port.value) : null,
    remote_path: form.elements.remote_path.value.trim(),
    username: form.elements.username.value.trim(),
    credential: form.elements.credential.value,
    cache_path: form.elements.cache_path.value.trim(),
    sync_interval_seconds: Number(form.elements.sync_interval_seconds.value),
    verify_tls: form.elements.verify_tls.checked,
    max_file_mb: Number(form.elements.max_file_mb.value),
    max_extract_chars: Number(form.elements.max_extract_chars.value),
    exclude_dirs: splitCsv(form.elements.exclude_dirs.value),
    exclude_keywords: splitCsv(form.elements.exclude_keywords.value),
    read_only_required: form.elements.read_only_required.checked,
    enabled: form.elements.enabled.checked,
  };
  try {
    await api(id ? `/admin/api/sources/${id}` : '/admin/api/sources', {method: id ? 'PUT' : 'POST', body: JSON.stringify(payload)});
    document.querySelector('#sourceDialog').close();
    toast('数据源已保存，建议继续测试连接。');
    await refreshAll();
  } catch (error) { showError(error); }
}

async function testSourceConnection(id, testButton) {
  const originalLabel = testButton.textContent;
  testButton.disabled = true;
  testButton.textContent = '测试中…';
  toast('正在测试 NAS 连接，请稍候。', false, 0);
  try {
    const result = await api(`/admin/api/sources/${id}/test`, {method: 'POST'});
    const writableWarning = result.check.warning ? ` ${result.check.warning}` : '';
    const count = result.check.top_level_directories ?? result.check.items_visible ?? 0;
    toast(result.ok ? `NAS 连接成功，已读取 ${count} 个项目。${writableWarning}` : (result.error || 'NAS 连接失败。'), !result.ok, 12000);
    await refreshAll();
  } catch (error) {
    toast(error.message || String(error), true, 12000);
  } finally {
    testButton.disabled = false;
    testButton.textContent = originalLabel;
  }
}

async function removeSource(source) {
  if (!window.confirm(`删除数据源“${source.name}”？已关联知识库时系统会拒绝删除。`)) return;
  try {
    await api(`/admin/api/sources/${source.id}`, {method: 'DELETE'});
    await refreshAll();
    toast('数据源已删除。');
  } catch (error) { showError(error); }
}

function renderModels() {
  const list = document.querySelector('#modelList');
  if (!state.models.length) {
    list.replaceChildren(node('div', 'panel empty-state', '暂无模型配置。可以先使用本地规则，之后再补充模型。'));
    return;
  }
  list.replaceChildren(...state.models.map((profile) => {
    const card = node('article', 'item-card');
    const main = node('div', 'item-main');
    const title = node('div', 'item-title');
    const connectionStatus = {ok: '正常', error: '失败'}[profile.last_status] || '未测试';
    title.append(
      node('h3', '', profile.name),
      profile.enabled && profile.api_mode !== 'disabled'
        ? enabledBadge(true)
        : badge('! 本地规则', 'warn'),
    );
    const meta = node('div', 'item-meta');
    meta.append(node('span', '', `类型：${profile.api_mode}`), node('span', '', `认证：${profile.auth_mode}`), node('span', '', `模型：${profile.model || '—'}`), node('span', '', `凭据：${profile.auth_mode === 'none' ? '无需凭据' : (profile.has_credential ? '已保存' : '未设置')}`), node('span', '', `连接：${connectionStatus}`));
    main.append(title, meta);
    const actions = node('div', 'item-actions');
    actions.append(button('测试', 'secondary-button', () => testModel(profile.id)), button('编辑', 'secondary-button', () => openModel(profile)), button('删除', 'text-button', () => removeModel(profile.id)));
    card.append(main, actions);
    return card;
  }));
}

function openModel(profile = null) {
  const form = document.querySelector('#modelForm');
  form.reset();
  form.elements.id.value = profile?.id || '';
  form.elements.name.value = profile?.name || '';
  form.elements.api_mode.value = profile?.api_mode || 'chat_completions';
  form.elements.auth_mode.value = profile?.auth_mode || 'api_key';
  form.elements.base_url.value = profile?.base_url || '';
  form.elements.model.value = profile?.model || '';
  form.elements.api_key.value = '';
  form.elements.timeout_seconds.value = profile?.timeout_seconds || 60;
  form.elements.max_input_chars.value = profile?.max_input_chars || 9000;
  form.elements.enabled.checked = profile ? profile.enabled : true;
  document.querySelector('#modelDialogTitle').textContent = profile ? '编辑模型' : '新增模型';
  document.querySelector('#modelDialog').showModal();
}

async function saveModel(event) {
  event.preventDefault();
  const form = event.currentTarget;
  if (!form.reportValidity()) return;
  const id = form.elements.id.value;
  const apiMode = form.elements.api_mode.value;
  const baseUrl = form.elements.base_url.value.trim();
  const model = form.elements.model.value.trim();
  const loweredBaseUrl = baseUrl.toLowerCase();
  if ((loweredBaseUrl.includes('/anthropic') || loweredBaseUrl.endsWith('/messages')) && apiMode !== 'anthropic_messages') {
    toast('这个地址使用 Anthropic 协议，请把接口类型改为 Anthropic Messages。', true);
    return;
  }
  if (loweredBaseUrl.includes('minimax') && model && !model.toLowerCase().startsWith('minimax-')) {
    toast('MiniMax 模型需要填写完整 ID，例如 MiniMax-M3，不能只填 M3。', true);
    return;
  }
  const payload = {
    name: form.elements.name.value.trim(), api_mode: apiMode, auth_mode: form.elements.auth_mode.value,
    base_url: baseUrl, model,
    api_key: form.elements.api_key.value, timeout_seconds: Number(form.elements.timeout_seconds.value),
    max_input_chars: Number(form.elements.max_input_chars.value), enabled: form.elements.enabled.checked,
  };
  try {
    await api(id ? `/admin/api/models/${id}` : '/admin/api/models', {method: id ? 'PUT' : 'POST', body: JSON.stringify(payload)});
    document.querySelector('#modelDialog').close();
    await refreshAll();
    toast('模型配置已保存。');
  } catch (error) { showError(error); }
}

async function testModel(id) {
  toast('正在请求模型，请稍候…');
  try {
    const result = await api(`/admin/api/models/${id}/test`, {method: 'POST'});
    toast(result.message, !result.ok);
    await refreshAll();
  } catch (error) { showError(error); }
}

async function removeModel(id) {
  if (!window.confirm('确定删除这个模型配置？已关联的知识库将改用本地规则。')) return;
  try {
    await api(`/admin/api/models/${id}`, {method: 'DELETE'});
    await refreshAll();
    toast('模型配置已删除。');
  } catch (error) { showError(error); }
}

function renderKnowledgeBases() {
  const list = document.querySelector('#kbList');
  if (!state.knowledgeBases.length) {
    list.replaceChildren(node('div', 'panel empty-state', '暂无知识库。请先连接 NAS，再按目录创建。'));
    return;
  }
  list.replaceChildren(...state.knowledgeBases.map((kb) => {
    const activeJob = (state.dashboard?.recent_jobs || []).find(
      (job) => job.knowledge_base_id === kb.id && ['queued', 'running'].includes(job.status),
    );
    const card = node('article', 'item-card');
    const main = node('div', 'item-main');
    const title = node('div', 'item-title');
    title.append(node('h3', '', kb.name), enabledBadge(kb.enabled));
    const meta = node('div', 'item-meta');
    meta.append(node('span', '', `数据源：${kb.source_name}`), node('span', '', `目录：${kb.path_prefix}`), node('span', '', `API：/api/v1/${kb.slug}`), node('span', '', `文档：${kb.stats?.files || 0}`), node('span', '', `Wiki：${kb.stats?.wiki_published || 0}`));
    if (kb.stats?.failures) meta.append(node('span', 'text-danger', `抽取失败：${kb.stats.failures}`));
    meta.append(node('span', '', `自动同步：${kb.auto_sync ? '已开启' : '手动'}`), node('span', '', `模型：${kb.llm_profile_name || '本地规则'}`));
    main.append(title, meta);
    const actions = node('div', 'item-actions');
    const syncButton = button(activeJob ? '同步中…' : '同步', 'primary-button', () => syncKb(kb.id));
    syncButton.disabled = Boolean(activeJob);
    if (activeJob) syncButton.title = `同步任务 #${activeJob.id} 正在运行`;
    actions.append(syncButton);
    if (kb.stats?.failures) actions.append(button('查看失败', 'secondary-button', () => openFailedDocuments(kb.id)));
    actions.append(button('查看', 'secondary-button', () => {
      document.querySelector('#browseKb').value = String(kb.id);
      document.querySelector('#failedDocumentsOnly').checked = false;
      showPage('browse');
    }), button('图谱', 'secondary-button', () => { document.querySelector('#graphKb').value = String(kb.id); showPage('graph'); }), button('编辑', 'secondary-button', () => openKnowledgeBase(kb)), button('删除', 'text-button', () => removeKb(kb.id)));
    card.append(main, actions);
    return card;
  }));
}

function openKnowledgeBase(kb = null) {
  if (!state.sources.length) { toast('请先配置 NAS 数据源。', true); showPage('source'); return; }
  populateSelectors();
  const form = document.querySelector('#kbForm');
  form.reset();
  form.elements.id.value = kb?.id || '';
  form.elements.name.value = kb?.name || '';
  form.elements.slug.value = kb?.slug || '';
  form.elements.source_id.value = String(kb?.source_id || state.sources[0].id);
  form.elements.path_prefix.value = kb?.path_prefix || '';
  form.elements.llm_profile_id.value = kb?.llm_profile_id ? String(kb.llm_profile_id) : '';
  form.elements.retrieval_mode.value = kb?.retrieval_mode || 'wiki_first';
  form.elements.published_only.checked = kb ? kb.published_only : true;
  form.elements.auto_sync.checked = kb ? kb.auto_sync : true;
  form.elements.enabled.checked = kb ? kb.enabled : true;
  document.querySelector('#kbDialogTitle').textContent = kb ? '编辑知识库' : '创建知识库';
  document.querySelector('#kbDialog').showModal();
}

async function saveKnowledgeBase(event) {
  event.preventDefault();
  const form = event.currentTarget;
  if (!form.reportValidity()) return;
  if (!form.elements.path_prefix.value.trim()) {
    toast('请先选择知识库目录。', true);
    return;
  }
  const id = form.elements.id.value;
  const payload = {
    name: form.elements.name.value.trim(), slug: form.elements.slug.value.trim(),
    source_id: Number(form.elements.source_id.value), path_prefix: form.elements.path_prefix.value,
    llm_profile_id: form.elements.llm_profile_id.value ? Number(form.elements.llm_profile_id.value) : null,
    retrieval_mode: form.elements.retrieval_mode.value, published_only: form.elements.published_only.checked,
    enabled: form.elements.enabled.checked, auto_sync: form.elements.auto_sync.checked,
  };
  try {
    await api(id ? `/admin/api/knowledge-bases/${id}` : '/admin/api/knowledge-bases', {method: id ? 'PUT' : 'POST', body: JSON.stringify(payload)});
    document.querySelector('#kbDialog').close();
    await refreshAll();
    toast('知识库已保存。现在可以执行首次同步。');
  } catch (error) { showError(error); }
}

async function syncKb(id) {
  try {
    const result = await api(`/admin/api/knowledge-bases/${id}/sync`, {method: 'POST'});
    await refreshAll();
    toast(result.job.already_running
      ? `同步任务 #${result.job.id} 正在运行，已为你打开进度。`
      : `同步任务 #${result.job.id} 已启动。`);
    showPage('jobs');
  } catch (error) { showError(error); }
}

function openFailedDocuments(id) {
  document.querySelector('#browseKb').value = String(id);
  document.querySelector('#failedDocumentsOnly').checked = true;
  showPage('browse');
}

async function retryFailedDocuments() {
  const id = Number(document.querySelector('#browseKb').value);
  if (!id) return;
  try {
    const result = await api(`/admin/api/knowledge-bases/${id}/sync?retry_failed=true`, {method: 'POST'});
    toast(result.job.already_running
      ? `同步任务 #${result.job.id} 正在运行，请稍后再重试失败文件。`
      : `失败文件重试任务 #${result.job.id} 已启动。`);
    await refreshAll();
    showPage('jobs');
  } catch (error) { showError(error); }
}

async function removeKb(id) {
  if (!window.confirm('删除知识库配置？原始 NAS 文件不会被删除，但相关 Agent 权限会失效。')) return;
  try {
    await api(`/admin/api/knowledge-bases/${id}`, {method: 'DELETE'});
    await refreshAll();
    toast('知识库配置已删除。');
  } catch (error) { showError(error); }
}

async function openDirectoryBrowser() {
  state.directory = document.querySelector('#kbForm').elements.path_prefix.value || '';
  state.directoryOffset = 0;
  document.querySelector('#directoryDialog').showModal();
  await loadDirectory();
}

async function loadDirectory(append = false) {
  const list = document.querySelector('#directoryList');
  const moreButton = document.querySelector('#directoryMoreButton');
  if (!append) {
    state.directoryOffset = 0;
    list.replaceChildren(node('p', 'empty-state', '正在读取目录…'));
  }
  moreButton.hidden = true;
  moreButton.disabled = true;
  document.querySelector('#currentDirectory').textContent = state.directory ? `/${state.directory}` : '/';
  document.querySelector('#directoryUpButton').disabled = !state.directory;
  document.querySelector('#selectDirectoryButton').disabled = !state.directory;
  try {
    const sourceId = Number(document.querySelector('#kbForm').elements.source_id.value);
    const result = await api(`/admin/api/sources/${sourceId}/tree?path=${encodeURIComponent(state.directory)}&offset=${state.directoryOffset}`);
    const entries = result.items.map((item) => {
      const entry = button(`📁  ${item.name}`, 'directory-item', () => {
        state.directory = item.path;
        state.directoryOffset = 0;
        loadDirectory();
      });
      return entry;
    });
    if (append) {
      list.append(...entries);
    } else {
      list.replaceChildren(...(entries.length ? entries : [node('p', 'empty-state', '当前目录没有可选子目录。')]));
    }
    state.directoryOffset = Number(result.next_offset || state.directoryOffset + entries.length);
    moreButton.hidden = !result.has_more;
    moreButton.disabled = !result.has_more;
  } catch (error) {
    const errorBox = node('div', 'directory-error');
    errorBox.append(
      node('strong', '', '目录读取失败'),
      node('p', '', directoryErrorMessage(error.message)),
    );
    list.replaceChildren(errorBox);
    moreButton.hidden = true;
  }
}

function directoryErrorMessage(message) {
  if (message === 'directory not found') return '所选目录不存在或尚未同步，请返回重新选择。';
  if (message === 'Failed to fetch') return '无法连接 NAS AI 服务，请刷新页面后重试。';
  return message || '暂时无法读取该目录，请检查数据源连接后重试。';
}

function directoryUp() {
  const parts = state.directory.split('/').filter(Boolean);
  parts.pop();
  state.directory = parts.join('/');
  state.directoryOffset = 0;
  loadDirectory();
}

function selectDirectory() {
  if (!state.directory) return;
  document.querySelector('#kbForm').elements.path_prefix.value = state.directory;
  document.querySelector('#directoryDialog').close();
}

function renderClients() {
  const list = document.querySelector('#clientList');
  if (!state.clients.length) {
    list.replaceChildren(node('div', 'panel empty-state', '暂无 Agent API 密钥。'));
    return;
  }
  list.replaceChildren(...state.clients.map((client) => {
    const card = node('article', 'item-card');
    const main = node('div', 'item-main');
    const title = node('div', 'item-title');
    title.append(node('h3', '', client.name), enabledBadge(client.enabled, '有效', '已停用'));
    const scopeText = client.scopes.map((scope) => `${scope.knowledge_base_name}（${scope.permissions.join('/')}）`).join('；') || '无权限';
    const meta = node('div', 'item-meta');
    meta.append(
      node('span', '', `前缀：nasai_${client.key_prefix}`),
      node('span', '', `范围：${scopeText}`),
      node('span', '', `限速：${client.rate_limit_per_minute}/分钟`),
      node('span', '', `最后使用：${formatDate(client.last_used_at)}`),
      node('span', '', client.key_retrievable ? '密钥：已加密保留' : '密钥：历史记录仅保存摘要'),
    );
    main.append(title, meta);
    const actions = node('div', 'item-actions');
    if (state.user?.role === 'admin') {
      if (client.key_retrievable) {
        actions.append(button('查看密钥', 'secondary-button', () => viewClientKey(client)));
      }
      actions.append(
        button(client.enabled ? '停用' : '启用', 'secondary-button', () => toggleClient(client.id, !client.enabled)),
        button('轮换密钥', 'secondary-button', () => rotateClient(client)),
      );
    }
    card.append(main, actions);
    return card;
  }));
}

function openClient() {
  if (!state.knowledgeBases.length) { toast('请先创建至少一个知识库。', true); showPage('knowledge'); return; }
  const form = document.querySelector('#clientForm');
  form.reset();
  const scopes = document.querySelector('#clientScopes');
  scopes.replaceChildren(...state.knowledgeBases.filter((kb) => kb.enabled).map((kb) => {
    const item = node('div', 'scope-item');
    const title = node('label', 'scope-title');
    const enabled = document.createElement('input');
    enabled.type = 'checkbox'; enabled.dataset.kbId = String(kb.id); enabled.className = 'scope-enabled';
    title.append(enabled, node('span', '', `${kb.name} · ${kb.path_prefix}`));
    const permissions = node('div', 'permission-row');
    [['search', '检索'], ['query', '上下文'], ['graph', '图谱'], ['status', '状态/文档']].forEach(([value, label]) => {
      const wrapper = document.createElement('label');
      const box = document.createElement('input');
      box.type = 'checkbox'; box.value = value; box.checked = value !== 'graph'; box.className = 'scope-permission';
      wrapper.append(box, document.createTextNode(label));
      permissions.append(wrapper);
    });
    item.append(title, permissions);
    return item;
  }));
  document.querySelector('#clientDialog').showModal();
}

async function saveClient(event) {
  event.preventDefault();
  const form = event.currentTarget;
  if (!form.reportValidity()) return;
  const scopes = [...document.querySelectorAll('.scope-item')].filter((item) => item.querySelector('.scope-enabled').checked).map((item) => ({
    knowledge_base_id: Number(item.querySelector('.scope-enabled').dataset.kbId),
    permissions: [...item.querySelectorAll('.scope-permission:checked')].map((box) => box.value),
  }));
  if (!scopes.length || scopes.some((scope) => !scope.permissions.length)) { toast('请至少选择一个知识库和一项权限。', true); return; }
  const expiry = form.elements.expires_at.value;
  const payload = {name: form.elements.name.value.trim(), rate_limit_per_minute: Number(form.elements.rate_limit_per_minute.value), expires_at: expiry ? new Date(expiry).toISOString() : null, scopes};
  try {
    const result = await api('/admin/api/api-clients', {method: 'POST', body: JSON.stringify(payload)});
    document.querySelector('#clientDialog').close();
    showGeneratedKey(result.api_key, result.client);
    await refreshAll();
  } catch (error) { showError(error); }
}

async function toggleClient(id, enabled) {
  try {
    await api(`/admin/api/api-clients/${id}/enabled`, {method: 'POST', body: JSON.stringify({enabled})});
    await refreshAll();
    toast(enabled ? 'API 密钥已启用。' : 'API 密钥已立即停用。');
  } catch (error) { showError(error); }
}

async function rotateClient(client) {
  if (!window.confirm(`轮换“${client.name}”的密钥？旧密钥会立即失效。`)) return;
  try {
    const result = await api(`/admin/api/api-clients/${client.id}/rotate`, {method: 'POST'});
    showGeneratedKey(result.api_key, result.client);
    await refreshAll();
  } catch (error) { showError(error); }
}

async function viewClientKey(client) {
  try {
    const result = await api(`/admin/api/api-clients/${client.id}/key`);
    if (!result.available) {
      toast('该历史密钥只保存了摘要，无法恢复原值；轮换后可加密保留新密钥。', true, 8000);
      return;
    }
    showGeneratedKey(result.api_key, client, 'stored');
  } catch (error) { showError(error); }
}

function showGeneratedKey(key, client, mode = 'created') {
  const stored = mode === 'stored';
  document.querySelector('#keyDialogEyebrow').textContent = stored ? 'ADMIN ONLY' : 'ENCRYPTED SECRET';
  document.querySelector('#keyDialogTitle').textContent = stored ? '查看 API 密钥' : 'API 密钥已生成';
  document.querySelector('#keyDialogNote').textContent = stored
    ? '该密钥仅对管理员显示，已使用服务主密钥加密保留。复制后请勿发到聊天、日志或提交到 Git。'
    : '密钥已使用服务主密钥加密保留，管理员之后仍可在后台查看。请只保存到 Agent 的 Secret 配置。';
  document.querySelector('#generatedKey').textContent = key;
  const firstScope = client.scopes[0];
  document.querySelector('#apiExample').textContent = firstScope ? `${window.location.origin}/api/v1/${firstScope.slug}/search` : `${window.location.origin}/api/v1/knowledge-bases`;
  document.querySelector('#keyDialog').showModal();
}

function clearGeneratedKey() {
  document.querySelector('#generatedKey').textContent = '';
  document.querySelector('#apiExample').textContent = '';
  document.querySelector('#keyDialogEyebrow').textContent = 'ENCRYPTED SECRET';
  document.querySelector('#keyDialogTitle').textContent = 'API 密钥';
  document.querySelector('#keyDialogNote').textContent = '';
}

async function copyGeneratedKey() {
  try {
    await navigator.clipboard.writeText(document.querySelector('#generatedKey').textContent);
    toast('密钥已复制。');
  } catch { toast('无法自动复制，请手动选中保存。', true); }
}

function populateSelectors() {
  const sourceSelect = document.querySelector('#kbForm').elements.source_id;
  const currentSource = sourceSelect.value;
  sourceSelect.replaceChildren();
  state.sources.filter((item) => item.enabled).forEach((source) => {
    const option = node('option', '', `${source.name} · ${source.source_type.toUpperCase()}`);
    option.value = String(source.id);
    sourceSelect.append(option);
  });
  if (currentSource) sourceSelect.value = currentSource;

  const modelSelect = document.querySelector('#kbForm').elements.llm_profile_id;
  const currentModel = modelSelect.value;
  const none = node('option', '', '不使用模型（本地规则）'); none.value = '';
  modelSelect.replaceChildren(none, ...state.models.filter((item) => item.enabled).map((profile) => { const option = node('option', '', profile.name); option.value = String(profile.id); return option; }));
  modelSelect.value = currentModel;

  const browse = document.querySelector('#browseKb');
  const currentKb = browse.value;
  browse.replaceChildren(...state.knowledgeBases.map((kb) => { const option = node('option', '', kb.name); option.value = String(kb.id); return option; }));
  if (state.knowledgeBases.some((kb) => String(kb.id) === currentKb)) browse.value = currentKb;

  const graph = document.querySelector('#graphKb');
  const currentGraphKb = graph.value;
  graph.replaceChildren(...state.knowledgeBases.map((kb) => { const option = node('option', '', kb.name); option.value = String(kb.id); return option; }));
  if (state.knowledgeBases.some((kb) => String(kb.id) === currentGraphKb)) graph.value = currentGraphKb;
}

async function loadGraph() {
  const id = Number(document.querySelector('#graphKb').value);
  const canvas = document.querySelector('#graphCanvas');
  const table = document.querySelector('#graphTable');
  const empty = document.querySelector('#graphEmpty');
  const statsBox = document.querySelector('#graphStats');
  if (!id) {
    state.graph = null;
    canvas.setAttribute('hidden', '');
    table.setAttribute('hidden', '');
    empty.hidden = false;
    empty.textContent = '请先创建知识库。';
    statsBox.replaceChildren();
    return;
  }
  empty.hidden = false;
  empty.textContent = '正在读取知识关系…';
  canvas.setAttribute('hidden', '');
  table.setAttribute('hidden', '');
  try {
    const graph = await api(`/admin/api/knowledge-bases/${id}/graph`);
    state.graph = graph;
    const stats = graph.stats || {};
    const values = [['文档节点', stats.pages || 0], ['主题节点', stats.topics || 0], ['关系', stats.edges || 0], ['文档关联', stats.related_edges || 0]];
    statsBox.replaceChildren(...values.map(([label, value]) => { const card = node('article', 'metric-card'); card.append(node('span', '', label), node('strong', '', value)); return card; }));
    if (!graph.nodes?.length) {
      empty.textContent = '当前没有可显示的关系。请先同步知识库并确认 Wiki 已发布。';
      return;
    }
    renderGraph(graph);
    renderGraphTable(graph);
    empty.hidden = true;
    setGraphView(state.graphView);
  } catch (error) {
    state.graph = null;
    empty.textContent = error.message;
  }
}

function setGraphView(view) {
  state.graphView = view === 'table' ? 'table' : 'visual';
  const visualButton = document.querySelector('#graphVisualViewButton');
  const tableButton = document.querySelector('#graphTableViewButton');
  const canvas = document.querySelector('#graphCanvas');
  const table = document.querySelector('#graphTable');
  const hasGraph = Boolean(state.graph?.nodes?.length);
  visualButton.classList.toggle('active', state.graphView === 'visual');
  tableButton.classList.toggle('active', state.graphView === 'table');
  visualButton.setAttribute('aria-pressed', String(state.graphView === 'visual'));
  tableButton.setAttribute('aria-pressed', String(state.graphView === 'table'));
  canvas.toggleAttribute('hidden', !hasGraph || state.graphView !== 'visual');
  table.toggleAttribute('hidden', !hasGraph || state.graphView !== 'table');
}

function renderGraph(graph) {
  const svg = document.querySelector('#graphCanvas');
  const namespace = 'http://www.w3.org/2000/svg';
  svg.replaceChildren();
  const nodes = graph.nodes.slice(0, 100);
  const positions = new Map();
  const pageNodes = nodes.filter((item) => item.type === 'page');
  const topicNodes = nodes.filter((item) => item.type !== 'page');
  pageNodes.forEach((item, index) => positions.set(item.id, graphPosition(index, pageNodes.length, 330, 500, 310)));
  topicNodes.forEach((item, index) => positions.set(item.id, graphPosition(index, topicNodes.length, 190, 500, 310)));
  graph.edges.slice(0, 180).forEach((edge) => {
    const left = positions.get(edge.source); const right = positions.get(edge.target);
    if (!left || !right) return;
    const line = document.createElementNS(namespace, 'line');
    line.setAttribute('x1', left.x); line.setAttribute('y1', left.y); line.setAttribute('x2', right.x); line.setAttribute('y2', right.y);
    line.setAttribute('class', `graph-edge ${edge.type === 'related' ? 'related' : ''}`);
    svg.append(line);
  });
  nodes.forEach((item) => {
    const point = positions.get(item.id);
    const group = document.createElementNS(namespace, 'g');
    group.setAttribute('class', `graph-node ${item.type}`);
    const circle = document.createElementNS(namespace, 'circle');
    circle.setAttribute('cx', point.x); circle.setAttribute('cy', point.y); circle.setAttribute('r', item.type === 'page' ? '11' : '9');
    const title = document.createElementNS(namespace, 'title'); title.textContent = `${item.label}${item.source_path ? `\n${item.source_path}` : ''}`;
    circle.append(title);
    const label = document.createElementNS(namespace, 'text');
    label.setAttribute('x', point.x + 14); label.setAttribute('y', point.y + 4); label.textContent = String(item.label || '').slice(0, 22);
    group.append(circle, label); svg.append(group);
  });
}

function renderGraphTable(graph) {
  const rows = document.querySelector('#graphTableRows');
  const nodes = new Map((graph.nodes || []).map((item) => [item.id, item]));
  const pages = (graph.nodes || []).filter((item) => item.type === 'page').slice(0, 100);
  const topicsByPage = new Map(pages.map((item) => [item.id, []]));
  const relatedByPage = new Map(pages.map((item) => [item.id, []]));
  (graph.edges || []).forEach((edge) => {
    if (edge.type === 'mentions' && topicsByPage.has(edge.source)) {
      const topic = nodes.get(edge.target);
      topicsByPage.get(edge.source).push(topic?.label || edge.label || '—');
      return;
    }
    if (edge.type !== 'related') return;
    const left = nodes.get(edge.source);
    const right = nodes.get(edge.target);
    if (left && right && relatedByPage.has(left.id)) {
      relatedByPage.get(left.id).push(`${right.label}${edge.label ? `（${edge.label}）` : ''}`);
    }
    if (left && right && relatedByPage.has(right.id)) {
      relatedByPage.get(right.id).push(`${left.label}${edge.label ? `（${edge.label}）` : ''}`);
    }
  });
  rows.replaceChildren(...pages.map((page) => {
    const row = document.createElement('tr');
    [
      page.label || '—',
      page.source_path || page.path || '—',
      topicsByPage.get(page.id).join('、') || '—',
      relatedByPage.get(page.id).join('；') || '—',
    ].forEach((value) => row.append(node('td', '', value)));
    return row;
  }));
  if (!pages.length) {
    const row = document.createElement('tr');
    const cell = node('td', 'empty-state', '当前没有文档关系。');
    cell.colSpan = 4;
    row.append(cell);
    rows.append(row);
  }
}

function graphPosition(index, count, radius, centerX, centerY) {
  const angle = (Math.PI * 2 * index) / Math.max(1, count) - Math.PI / 2;
  return {x: centerX + Math.cos(angle) * radius, y: centerY + Math.sin(angle) * Math.min(radius, 260)};
}

async function loadBrowse() {
  const browseSelect = document.querySelector('#browseKb');
  const selectedId = browseSelect.value;
  try {
    const knowledge = await api('/admin/api/knowledge-bases');
    state.knowledgeBases = knowledge.items;
    populateSelectors();
    if (state.knowledgeBases.some((item) => String(item.id) === selectedId)) browseSelect.value = selectedId;
  } catch (error) {
    showError(error);
  }
  const id = Number(browseSelect.value);
  const kb = state.knowledgeBases.find((item) => item.id === id);
  const statsBox = document.querySelector('#browseStats');
  const docsBox = document.querySelector('#documentList');
  if (!kb) {
    statsBox.replaceChildren(); docsBox.replaceChildren(node('p', 'empty-state', '请先创建知识库。')); return;
  }
  const stats = kb.stats || {};
  const values = [['文档', stats.files || 0], ['检索片段', stats.chunks || 0], ['已发布 Wiki', stats.wiki_published || 0], ['待生成', stats.pending_files || 0], ['失败', stats.failures || 0]];
  statsBox.replaceChildren(...values.map(([label, value]) => { const card = node('article', 'metric-card'); card.append(node('span', '', label), node('strong', '', value)); return card; }));
  const failuresOnly = document.querySelector('#failedDocumentsOnly').checked;
  const retryButton = document.querySelector('#retryFailedDocumentsButton');
  retryButton.disabled = !stats.failures;
  retryButton.title = stats.failures ? `重新尝试 ${stats.failures} 个失败文件` : '当前没有抽取失败文件';
  docsBox.replaceChildren(node('p', 'empty-state', '正在读取文档…'));
  try {
    const result = await api(`/admin/api/knowledge-bases/${id}/documents?page_size=100&failures_only=${failuresOnly}`);
    docsBox.replaceChildren(...(result.items.length ? result.items.map((item) => {
      const row = node('div', `document-item${item.error ? ' error' : ''}`);
      row.append(node('strong', '', item.path));
      if (item.error) row.append(node('span', 'document-error', `抽取失败：${item.error}`));
      row.append(node('span', '', `${formatSize(item.size)} · ${item.error ? '等待处理' : (item.wiki_published ? 'Wiki 已发布' : 'Wiki 待生成')} · 最后尝试 ${formatDate(item.indexed_at)}`));
      return row;
    }) : [node('p', 'empty-state', failuresOnly ? '当前没有抽取失败文件。' : '该目录尚未索引文档，请先执行同步。')]));
  } catch (error) { docsBox.replaceChildren(node('p', 'form-error', error.message)); }
}

async function previewSearch(event) {
  event.preventDefault();
  const id = Number(document.querySelector('#browseKb').value);
  const query = document.querySelector('#previewQuery').value.trim();
  const box = document.querySelector('#searchResults');
  if (!id || !query) return;
  box.replaceChildren(node('p', 'empty-state', '正在检索…'));
  try {
    const result = await api(`/admin/api/knowledge-bases/${id}/search`, {method: 'POST', body: JSON.stringify({query, limit: 8})});
    box.replaceChildren(...(result.results.length ? result.results.map((item) => {
      const row = node('div', 'search-item');
      const path = item.source_kind === 'wiki' ? (item.source_path || item.path) : item.path;
      row.append(node('strong', '', `${item.source_kind === 'wiki' ? 'Wiki' : '原文'} · ${path}`), node('p', '', item.content));
      return row;
    }) : [node('p', 'empty-state', '当前目录内没有匹配结果。')]));
  } catch (error) { box.replaceChildren(node('p', 'form-error', error.message)); }
}

function jobMetrics(job) {
  const index = job.progress?.index || {};
  const compile = job.progress?.compile || {};
  return {
    indexed: Number(index.indexed || 0),
    deleted: Number(index.deleted || 0),
    failed: Number(index.failed || 0),
    deferredFailed: Number(index.deferred_failed || 0),
    published: Number(compile.pages_published || 0),
    staged: Number(compile.pages_staged || 0),
    pending: Number(job.progress?.remaining_pending || 0),
    existingFailures: Number(job.progress?.failures?.count || 0),
  };
}

function jobHasChangeOrFailure(job) {
  const metrics = jobMetrics(job);
  return Boolean(
    job.error
    || ['failed', 'completed_with_warnings', 'running', 'queued'].includes(job.status)
    || metrics.indexed
    || metrics.deleted
    || metrics.failed
    || metrics.deferredFailed
    || metrics.published
    || metrics.staged
    || metrics.pending
    || metrics.existingFailures
  );
}

function isEmptySyncJob(job) {
  return job.status === 'completed' && Boolean(job.progress?.compile) && !jobHasChangeOrFailure(job);
}

function jobResultSummary(job, compact = false) {
  if (job.error) return compact ? '失败' : `失败：${job.error}`;
  const index = job.progress?.index;
  const compile = job.progress?.compile;
  if (!compile) return job.progress?.stage || '等待中';
  const metrics = jobMetrics(job);
  const primary = compact
    ? `索引 ${metrics.indexed} / 发布 ${metrics.published}`
    : `索引 ${metrics.indexed}，发布 ${metrics.published}`;
  const details = [];
  if (metrics.deleted) details.push(`删除 ${metrics.deleted}`);
  if (metrics.failed) details.push(`本轮抽取失败 ${metrics.failed}`);
  if (metrics.deferredFailed) details.push(`暂不重试 ${metrics.deferredFailed}`);
  if (metrics.pending) details.push(`仍待生成 ${metrics.pending}`);
  if (metrics.existingFailures) {
    const firstFailure = job.progress?.failures?.items?.[0];
    details.push(`现有失败 ${metrics.existingFailures}${compact || !firstFailure ? '' : `：${firstFailure.path || ''} ${firstFailure.error || ''}`}`);
  }
  return [primary, ...details].join(compact ? ' / ' : '；');
}

function jobStatusBadge(status) {
  const display = {
    completed: {icon: '✓', label: '完成', tone: 'good'},
    completed_with_warnings: {icon: '!', label: '完成（有警告）', tone: 'warn'},
    failed: {icon: '✕', label: '失败', tone: 'bad'},
    running: {icon: '↻', label: '运行中', tone: 'info'},
    queued: {icon: '…', label: '排队中', tone: ''},
  }[status] || {icon: '•', label: status, tone: ''};
  return statusBadge(display);
}

function groupJobs(jobs) {
  const groups = [];
  let index = 0;
  while (index < jobs.length) {
    const job = jobs[index];
    if (!isEmptySyncJob(job)) {
      groups.push({type: 'job', job});
      index += 1;
      continue;
    }
    const emptyJobs = [job];
    let cursor = index + 1;
    while (
      cursor < jobs.length
      && isEmptySyncJob(jobs[cursor])
      && jobs[cursor].knowledge_base_id === job.knowledge_base_id
      && jobs[cursor].knowledge_base_name === job.knowledge_base_name
      && jobs[cursor].mode === job.mode
    ) {
      emptyJobs.push(jobs[cursor]);
      cursor += 1;
    }
    if (emptyJobs.length === 1) groups.push({type: 'job', job});
    else groups.push({type: 'empty-group', jobs: emptyJobs});
    index = cursor;
  }
  return groups;
}

function renderJobRow(job, extraClass = '') {
  const row = document.createElement('tr');
  if (extraClass) row.className = extraClass;
  [
    node('td', '', `#${job.id}`),
    node('td', '', job.knowledge_base_name || '已删除'),
    node('td', '', job.mode === 'full' ? '全量' : '增量'),
  ].forEach((cell) => row.append(cell));
  const statusCell = document.createElement('td');
  statusCell.append(jobStatusBadge(job.status));
  row.append(
    statusCell,
    node('td', '', formatDate(job.started_at || job.created_at)),
    node('td', 'job-result', jobResultSummary(job)),
  );
  return row;
}

function renderEmptyJobGroup(group) {
  const jobs = group.jobs;
  const newest = jobs[0];
  const oldest = jobs.at(-1);
  const groupKey = `${newest.id}-${oldest.id}`;
  const expanded = state.expandedEmptyJobGroups.has(groupKey);
  const row = document.createElement('tr');
  row.className = 'job-empty-group';
  const firstId = Math.min(...jobs.map((item) => item.id));
  const lastId = Math.max(...jobs.map((item) => item.id));
  [
    node('td', '', `#${firstId}–#${lastId}`),
    node('td', '', newest.knowledge_base_name || '已删除'),
    node('td', '', newest.mode === 'full' ? '全量' : '增量'),
  ].forEach((cell) => row.append(cell));
  const statusCell = document.createElement('td');
  statusCell.append(badge('— 无变化', 'neutral'));
  const timeText = `${formatDate(oldest.started_at || oldest.created_at)} 至 ${formatDate(newest.started_at || newest.created_at)}`;
  const resultCell = node('td', 'job-result');
  resultCell.append(
    document.createTextNode(`共 ${jobs.length} 次，索引 0，发布 0 `),
    button(expanded ? '收起' : `展开 ${jobs.length} 次`, 'text-button', () => {
      if (expanded) state.expandedEmptyJobGroups.delete(groupKey);
      else state.expandedEmptyJobGroups.add(groupKey);
      renderJobs();
    }),
  );
  row.append(statusCell, node('td', '', timeText), resultCell);
  return [row, ...(expanded ? jobs.map((job) => renderJobRow(job, 'job-empty-detail')) : [])];
}

function renderJobs() {
  const rows = document.querySelector('#jobRows');
  const importantOnly = document.querySelector('#importantJobsOnly').checked;
  const visibleJobs = importantOnly ? state.jobs.filter(jobHasChangeOrFailure) : state.jobs;
  const grouped = groupJobs(visibleJobs);
  const rendered = grouped.flatMap((group) => group.type === 'empty-group' ? renderEmptyJobGroup(group) : [renderJobRow(group.job)]);
  rows.replaceChildren(...rendered);
  if (!rendered.length) {
    const row = document.createElement('tr');
    const message = state.jobs.length ? '当前没有有变更或失败的任务。' : '暂无同步任务。';
    const cell = node('td', 'empty-state', message);
    cell.colSpan = 6;
    row.append(cell);
    rows.append(row);
  }
  const hiddenCount = state.jobs.length - visibleJobs.length;
  const groupedEmptyCount = grouped
    .filter((item) => item.type === 'empty-group')
    .reduce((total, item) => total + item.jobs.length, 0);
  const collapsedEmptyCount = grouped
    .filter((item) => item.type === 'empty-group' && !state.expandedEmptyJobGroups.has(`${item.jobs[0].id}-${item.jobs.at(-1).id}`))
    .reduce((total, item) => total + item.jobs.length, 0);
  document.querySelector('#jobFilterSummary').textContent = importantOnly
    ? `显示 ${visibleJobs.length} 条重点任务，已隐藏 ${hiddenCount} 条无变化任务。`
    : (collapsedEmptyCount
      ? `共 ${state.jobs.length} 条任务，其中 ${collapsedEmptyCount} 条连续无变化任务已折叠。`
      : (groupedEmptyCount ? `共 ${state.jobs.length} 条任务，其中 ${groupedEmptyCount} 条连续无变化任务已展开。` : `共 ${state.jobs.length} 条任务。`));
}

async function loadJobs() {
  try {
    const result = await api('/admin/api/jobs');
    state.jobs = result.items;
    if (state.dashboard) state.dashboard.recent_jobs = result.items.slice(0, 10);
    renderJobs();
  } catch (error) { showError(error); }
}

async function loadAudit() {
  try {
    const result = await api('/admin/api/audit');
    const rows = document.querySelector('#auditRows');
    rows.replaceChildren(...result.items.map((event) => {
      const tr = document.createElement('tr');
      [formatDate(event.created_at), `${event.actor_type}${event.actor_id ? ` #${event.actor_id}` : ''}`, event.action, `${event.target_type || '—'}${event.target_id ? ` #${event.target_id}` : ''}`, event.result].forEach((value) => tr.append(node('td', '', value)));
      return tr;
    }));
  } catch (error) { showError(error); }
}

async function logout() {
  try { await api('/auth/logout', {method: 'POST'}); } finally { window.location.replace('/login'); }
}

function splitCsv(value) { return value.split(',').map((item) => item.trim()).filter(Boolean); }
function showError(error) { toast(error.message || String(error), true); }

function jobStatusLabel(status) {
  return {completed_with_warnings: '完成（有警告）', completed: '完成', failed: '失败', running: '运行中', queued: '排队中'}[status] || status;
}

boot();
