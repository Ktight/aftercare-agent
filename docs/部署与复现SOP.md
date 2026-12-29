# 部署、安装源兜底与复现 SOP

本 SOP 面向第一次拿到这个仓库的人，按顺序执行即可跑通。所有步骤默认不使用任何 API key；只有最后「开启真实 DeepSeek」一节需要 key。

---

## 1. 环境要求

1. Python 3.11、3.12 或 3.13（本项目在 Python 3.13 实测）。
2. Node.js 20 或 22（只在修改前端源码、需要重新构建 `web/dist` 时使用；用已构建好的 `web/dist` 跑服务可以不装 Node）。
3. 可选：Docker Desktop（用于容器化部署验收；当前本机 PATH 中没有 docker 命令，容器实跑需在安装了 Docker 的机器上做）。

---

## 2. 依赖安装与镜像兜底策略（重点）

### 2.1 Python 包安装标准流程与备选源顺序

推荐优先级：

1. **首选：阿里云 PyPI 镜像**
   ```bash
   pip install -i https://mirrors.aliyun.com/pypi/simple/ -r requirements.txt
   ```
2. **兜底 1：官方 PyPI**（部分新包刚发布、国内镜像尚未同步时切回官方）
   ```bash
   pip install -i https://pypi.org/simple -r requirements.txt
   ```
3. **兜底 2：清华镜像**（备选，若遇到某包索引异常再切回阿里云或官方）
   ```bash
   pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
   ```

防回溯与防大版本破坏纪律：

1. 正常部署优先用 `requirements.txt` 中已写好上下限约束的列表（例如 `tokenizers>=0.20,<1.0`，避免 1.0 大版本 API 重构）。
2. 如果手上有 `requirements.lock` 且操作系统/ Python 版本一致，可以直接 `pip install -r requirements.lock` 复现完全一致的环境。注意 `requirements.lock` 里不包含本项目自身的可编辑路径引用，装完依赖后还需执行一次 `pip install --no-deps -e .`。
3. **遇到 pip 长时间不动（版本回溯）怎么办**：
   - 先确认不是网络问题：`curl -I https://mirrors.aliyun.com/pypi/simple/fastapi/` 能在 1 秒内返回 `200` 说明网络通，是版本解析在回溯。
   - 换镜像解决不了回溯。正确做法是把导致回溯的 `>=旧版本` 约束放宽（例如直接写包名让 pip 选最新兼容版），或者指定一个明确新版本（如 `fastapi==0.168.4`）。
   - 装完后立即执行 `pip freeze > requirements.lock` 把结果固定下来，下次安装不要重新解析。

### 2.2 前端依赖安装与兜底

1. 标准方式（Windows PowerShell / CMD 正常终端、macOS/Linux、CI、Docker 内）：
   ```bash
   cd web
   npm install --registry=https://registry.npmjs.org
   npm run build
   ```
2. Windows 若每个包请求都卡 20 秒：设置 Node 优先 IPv4 解析：
   - PowerShell：`$env:NODE_OPTIONS = "--dns-result-order=ipv4first"` 后重试 `npm install`。
   - 或临时换源 `--registry=https://registry.npmmirror.com`（注意本机实测 npmmirror 大文件仅 27KB/s，官方 `registry.npmjs.org` 反而快 13 倍，说明慢源不一定快，应实测对比）。
3. 本机特殊兜底（仅当前 WorkBuddy shell 的 PATH/代理异常环境用）：可参考本次验证成功的思路，用 Python `urllib` 请求 `https://registry.npmjs.org/<包名>`（Header 带 `Accept: application/vnd.npm.install-v1+json`）拉元数据，再并发下载 `dist.tarball` 解压到 `node_modules`（去掉 tar 包首层 `package/` 目录），最后用 `node node_modules/vite/bin/vite.js build` 编译。在正常终端里请直接用标准 `npm install`。

---

## 3. 模型权重准备与离线兜底

### 3.1 默认免费本地向量模型（推荐）

1. 默认配置 `EMBEDDING_PROVIDER=local`、`LOCAL_EMBEDDING_BACKEND=onnx`。
2. 首次运行 `python -m aftercare.cli.bootstrap` 或服务启动入库时，若 `data/models/bge-small-zh-v1.5-onnx/` 下缺文件，会自动从魔搭公开仓库下载三个文件（总计约 24.5MB）：
   - `onnx/model_quantized.onnx`（约 24MB）
   - `tokenizer.json`
   - `config.json`
3. 内网/离线机器部署方法：先在能上网的机器跑一遍下载，把 `data/models/bge-small-zh-v1.5-onnx/` 整个目录拷贝到目标机器相同位置即可，运行时无需联网。

### 3.2 向量层兜底链

| 场景 | 环境变量配置 | 说明 |
| --- | --- | --- |
| 默认生产/演示 | `EMBEDDING_PROVIDER=local` | 本地 ONNX bge 模型，免费、免 key、数据不出本机 |
| 无网络且无法下载权重，只想验证业务流程/跑 CI | `EMBEDDING_PROVIDER=mock_hash` | 哈希测试桩，不代表语义检索效果，响应与报告会明示 |
| 已有阿里百炼等向量 key 且允许数据出域 | `EMBEDDING_PROVIDER=remote_api`、`EMBEDDING_BASE_URL`、`EMBEDDING_API_KEY`、`EMBEDDING_MODEL` | 按次计费；入库哈希绑定模型标识，切换后自动重算向量 |

---

## 4. 数据库初始化、测试与服务启动

```bash
# 1. 建表、灌入 4 个演示账号与 67 条虚构订单、导入 12 篇政策/成分文档（约 25 个切片）
python -m aftercare.cli.bootstrap

# 2. 运行离线测试（无 key、零外网）与静态检查
pytest
ruff check src tests scripts

# 3. 若要额外跑本地免费向量模型语义测试
# Git Bash: RUN_ONNX_TESTS=1 pytest tests/unit/test_local_onnx_embedding.py
# PowerShell: $env:RUN_ONNX_TESTS="1"; pytest tests/unit/test_local_onnx_embedding.py

# 4. 运行检索消融评测，输出 reports/retrieval_eval.md
python -m aftercare.cli.run_eval

# 5. 启动一体化服务（API + 前端静态页）
uvicorn aftercare.api.main:app --host 127.0.0.1 --port 8000
```

浏览器访问 `http://localhost:8000`。

---

## 5. Docker 部署（在安装了 Docker 的机器上执行）

```bash
cd aftercare-agent
# 默认 mock 对话 + 免费本地向量模型，不需要 LLM key
# 但容器按生产环境运行，必须先在终端设置独立随机 JWT 密钥
# PowerShell: $env:AUTH_SECRET_KEY="请替换为独立随机密钥"
docker compose up --build -d

# 验证
curl http://localhost:8000/api/health
```

说明：

1. 镜像为多阶段构建：第一阶段用 Node 构建 `web/dist`，第二阶段用 Python 3.13-slim 安装后端依赖、预下载本地 ONNX 模型权重，容器运行时不依赖外网下载模型。
2. 数据（SQLite 业务库、审批断点库）通过 Docker 卷 `aftercare_runtime` 持久化，重启容器不丢审批状态。
3. 若要用真实 DeepSeek 启动容器，在宿主机终端先设置独立的 `AUTH_SECRET_KEY` 与 `LLM_API_KEY`（PowerShell 使用 `$env:AUTH_SECRET_KEY="..."`、`$env:LLM_API_KEY="..."`），再设 `APP_MODE=live` 并执行 `docker compose up -d`。密钥通过环境变量传入容器，不打包进镜像；live 模式拒绝公开默认 JWT 密钥。

---

## 6. 常见故障速查表

| 故障现象 | 最可能原因 | 处理方法 |
| --- | --- | --- |
| 登录后所有接口报 `missing query request` | 旧代码未给 `get_container` 参数写 `: Request`（已修复，若在旧分支遇到） | 更新到最新代码 |
| 向量查询报 `向量维度不一致` | 手动往库里混塞了不同模型的向量且未更新 `combined_hash` | 运行 `python -m aftercare.cli.bootstrap --force-reingest` 全量重建 |
| 审批接口返回 403 | 当前登录账号不是 `boss`（reviewer），或发起人尝试自审 | 切到 `boss` 账号审批 |
| 审批接口返回 409 | 该会话已完成审批，或尚未进入待审批状态 | 重新发起新工单会话 |
| 对话时返回 `409 当前会话有待审批事项` | 待审批挂起时又发了普通聊天消息 | 先在审批卡上批准或拒绝，或新建会话 |
| 提示 `模型出域白名单拦截` | `LLM_BASE_URL` 不在 `ALLOWED_LLM_BASE_URLS` 中 | 确认为官方域名（如 `https://api.deepseek.com`），防把含私密上下文的 prompt 发到未知中转站 |
| 本地 ONNX 模型下载慢 | 默认走魔搭国内源；个别网络波动 | 重跑 `python -m aftercare.cli.bootstrap`，已下载完整的文件不会重复下载 |
