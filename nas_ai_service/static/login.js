const form = document.querySelector('#authForm');
const errorBox = document.querySelector('#authError');
const submitButton = document.querySelector('#submitButton');
const setupTokenField = document.querySelector('#setupTokenField');
let setupMode = false;

async function request(path, options = {}) {
  const response = await fetch(path, {
    credentials: 'same-origin',
    headers: {'Content-Type': 'application/json', ...(options.headers || {})},
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || '请求失败，请稍后重试。');
  return data;
}

async function initialize() {
  try {
    const current = await fetch('/auth/me', {credentials: 'same-origin'});
    if (current.ok) {
      window.location.replace('/admin');
      return;
    }
    const status = await request('/auth/status');
    setupMode = !status.initialized;
    setupTokenField.hidden = !setupMode;
    document.querySelector('#setupToken').required = setupMode;
    if (setupMode) {
      document.querySelector('#formEyebrow').textContent = 'FIRST TIME SETUP';
      document.querySelector('#formTitle').textContent = '创建首个管理员';
      document.querySelector('#formHint').textContent = '填写部署时设置的首次令牌，完成后即可登录。';
      document.querySelector('#password').autocomplete = 'new-password';
      submitButton.textContent = '初始化并进入';
    }
    if (setupMode && !status.setup_token_configured) {
      showError('服务尚未配置首次设置令牌，请先设置 NAS_AI_SETUP_TOKEN 并重启服务。');
      submitButton.disabled = true;
    }
  } catch (error) {
    showError(error.message);
  }
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  errorBox.hidden = true;
  submitButton.disabled = true;
  submitButton.textContent = setupMode ? '正在初始化…' : '正在登录…';
  const payload = {
    username: document.querySelector('#username').value,
    password: document.querySelector('#password').value,
  };
  if (setupMode) payload.setup_token = document.querySelector('#setupToken').value;
  try {
    await request(setupMode ? '/auth/setup' : '/auth/login', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    window.location.replace('/admin');
  } catch (error) {
    showError(error.message);
    submitButton.disabled = false;
    submitButton.textContent = setupMode ? '初始化并进入' : '登录';
  }
});

function showError(message) {
  errorBox.textContent = message;
  errorBox.hidden = false;
}

initialize();
