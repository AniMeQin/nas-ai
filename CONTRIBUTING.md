# 贡献指南

## 开发环境

支持 Python 3.11、3.12 和 3.13。请使用独立虚拟环境和临时数据目录，不要用真实 NAS、生产数据库或真实模型密钥运行测试。

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

提交前还应执行：

```bash
python -m compileall -q -x '(^|/)\._' nas_ai_service hermes_mcp tests
node --check nas_ai_service/static/login.js
node --check nas_ai_service/static/admin.js
python -m pip check
git diff --check
```

## 变更要求

- 修复缺陷时先增加可复现的回归测试。
- API、数据库、路径和环境变量变更必须保持向后兼容，或提供迁移与回滚方案。
- 不得提交密钥、Token、真实内网地址、客户目录、数据库、日志和生成 Wiki。
- 自动同步、编译和发布变更必须验证重复执行、中断恢复、并发和删除场景。
- 前端必须用安全 DOM API展示用户或后端文本，不得把未转义内容插入 `innerHTML`。

## Pull Request

PR 说明应包含变更目的、风险、验证命令、未覆盖项和必要的回滚方式。重构、依赖更新和功能开发应拆分提交。
