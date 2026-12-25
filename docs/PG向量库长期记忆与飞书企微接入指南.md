# 向量库 / PostgreSQL / 飞书与企微 SSO / 跨会话长期记忆 接入与切换完整指南

本指南对应你提出的 4 个升级问题，外加「必须跑公网吗、服务器过期怎么办、能不能推 GitHub」的部署说明。
文档里的每一项都会明确标注：**已经在本机真实跑通的** vs **代码已完成并离线测试通过、但需要外部资源做联调的**。

---

## 一、专用向量数据库：已接入 Chroma 和 pgvector 两种（默认就是 Chroma）

### 1.1 现在默认用的就是专用向量库 Chroma（本机已真实跑通）

你电脑上当前跑的代码，默认稠密向量索引已经不再是 SQLite 内存余弦，而是 **ChromaDB 向量数据库**（`chromadb` 本地嵌入式 `PersistentClient`，向量持久化在磁盘目录，不是演示内存）。

1. **默认运行配置**：`VECTOR_STORE_BACKEND=chroma`（见 `src/aftercare/infra/settings.py`）。
2. **向量数据存哪**：关系数据库默认路径是 `data/runtime/aftercare.db` 时，Chroma 向量文件存放在同目录下的 `data/runtime/aftercare_chroma/` 文件夹中（Chroma 内部使用自己的本地存储引擎）。订单、工单、用户、审计日志等业务表仍在关系库 `aftercare.db` 里，BM25 稀疏索引基于关系库文本元数据构建。
3. **向量怎么算**：Chroma 初始化时传了 `embedding_function=None`（关闭 Chroma 自带的默认模型，避免它自己去外网下载英文小模型），向量全部来自我们的**免费本地 ONNX `bge-small-zh-v1.5`**（512 维），余弦距离空间 `hnsw:space="cosine"`。
4. **实测验证结果**：
   - Chroma 后端专项测试（`tests/unit/test_chroma_vector_backend.py`）已通过：真实向量持久化跨实例重读、切换后端自动补写、Chroma 稠密与混合检索 ACL 零泄漏、本地真实 ONNX 向量在 Chroma 上的语义检索全部通过。
   - 基于 Chroma 的 28 条检索消融报告已重新生成并写入 `reports/retrieval_eval.md`（报告里明确写了「稠密向量索引后端：`chroma`」）：正式配置 Recall@5 = 1.0、MRR@5 = 0.9643、跨站点混入率 0.00%（小样本 12 篇政策/25 切片，可一条命令复算）。

### 1.2 三种向量后端怎么切（环境变量即可，不用改代码）

| `VECTOR_STORE_BACKEND` 值 | 是什么 | 要不要 Docker | 适合什么时候用 |
| --- | --- | --- | --- |
| `chroma`（当前默认） | 专业向量库 ChromaDB，向量存本地独立向量索引文件 | 不需要 | 本地开发、简历演示、不想装数据库软件但想写「使用了专用向量数据库 Chroma」 |
| `pgvector` | PostgreSQL + `pgvector` 扩展，向量作为数据库 `vector` 列参与 SQL 查询 | 需要 PostgreSQL 服务（可用 Docker 一键起） | 企业项目标准架构，想在简历写「PostgreSQL + pgvector 向量检索」 |
| `sqlite` | SQLite 存 JSON 向量 + 内存余弦排序 | 不需要 | 只用于离线单元测试和 CI 快速管道测试（`tests/conftest.py` 已默认用它） |

切换示例（PowerShell 终端里，在启动服务前设置）：

```powershell
$env:VECTOR_STORE_BACKEND = "chroma"   # 或 pgvector（需同时把 DB_BACKEND 设为 postgres）
```

切换后端无需手动清库：入库时除了比对「正文 + 权限 + 模型」组合哈希，还会检查「该文档在当前向量后端里是否真的有向量」，发现缺向量会自动重算补入。

### 1.3 权限过滤在两种专用向量库里怎么做（面试问细节时照实讲）

- **Chroma**：
  1. 下推到 Chroma 原生 `where` 的预过滤条件：租户 `tenant_id`、密级上限 `classification <= clearance`、状态 `status='active'`、生效日期 `effective_ts <= 今天`（把 `YYYY-MM-DD` 转成 `YYYYMMDD` 整数，因为 Chroma 的 `$lte` 只支持数值）、站点 `site in [当前站点, ALL]`、文档类型 `doc_type`。
  2. 角色白名单和部门白名单在向量库里存为 JSON 数组字符串，Chroma 不支持对 JSON 数组直接做「包含某元素」的等价查询，因此我们在**候选池过采样后、`top_k` 截断返回前**用项目统一的 `is_chunk_allowed` 做精确复核。最终返回给用户的结果里**没有一条越权文档**（已有测试专门验证财务和客服互不串数据）。
- **pgvector**：所有权限条件（含角色/部门的 `jsonb_array_elements_text` 查询）和生效日期、状态全部拼进 SQL 的 `WHERE` 子句，在 `ORDER BY 向量余弦距离 LIMIT top_k` **之前**由数据库完成过滤，是最彻底的 SQL 级预过滤（有离线测试专门验证 `WHERE` 段包含全部条件且位于 `ORDER BY` 之前）。

---

## 二、切换 PostgreSQL：你需要手动建库建表吗？不需要，代码自动完成

### 2.1 回答「我需要怎么样才能让项目能切 pgsql，创建新库表吗」

**你不需要手写任何 SQL，也不用提前手动建表。** 程序启动时会自动完成以下全部事情（代码在 `src/aftercare/infra/db.py` 的 `init_tables` 和 `src/aftercare/graph/builder.py`）：

1. **自动建库（如果需要）**：先用你给的 `DATABASE_URL` 解析出主机、端口、账号、密码和目标库名，连接同一个 PostgreSQL 实例的维护库（`postgres` 或 `template1`）查 `pg_database`，如果目标库不存在就自动执行 `CREATE DATABASE`（库名严格只允许字母数字下划线，防止 SQL 注入；账号需要有 CREATEDB 权限，Docker 官方镜像的 `postgres` 超级管理员账号天然有）。
2. **自动建向量扩展**：执行 `CREATE EXTENSION IF NOT EXISTS vector`（仅当启用 pgvector 时若扩展不存在才报错提示）。
3. **自动建全部业务表（10 张）**：`users`、`chunks`、`doc_hashes`、`quarantine_log`、`orders`、`products`、`tickets`、`threads_meta`、`memories`、`request_logs`，全部使用 `CREATE TABLE IF NOT EXISTS` 与 `CREATE INDEX IF NOT EXISTS`，自增主键自动改用 PG 的 `BIGSERIAL`。
4. **老库自动补列**：自动执行 `ALTER TABLE users ADD COLUMN IF NOT EXISTS sso_provider ...` 等列迁移，老库升级不会报列不存在。
5. **自动建 LangGraph 审批断点表**：切换到 PG 后，状态机 Checkpointer 自动切换为 `langgraph-checkpoint-postgres` 的 `PostgresSaver` 并执行 `saver.setup()`，自动创建审批挂起所需的 checkpoint 表。
6. **自动灌种子数据**：自动写入 4 个演示账号、67 条订单、3 个 SKU 和知识库向量（全部幂等，重启多次不会重复）。

### 2.2 启用方式 A：Docker Compose 一键起 PG + 应用（最省事，推荐）

前提是你电脑装了 Docker Desktop（当前这台电脑没装 Docker，所以本机还没实跑过 PG 服务）。我已经写好了叠加配置文件 `docker-compose.postgres.yml`（内置官方 `pgvector/pgvector:pg16` 镜像，自带 `vector` 扩展，自带健康检查，**等 PG 健康检查通过后应用容器才启动**，避免应用连不上空库）。

在装有 Docker 的电脑上，项目根目录执行一条命令：

```bash
docker compose -f docker-compose.yml -f docker-compose.postgres.yml up --build -d
```

这个命令会自动做到：启动 `postgres` 容器并自动创建 `aftercare` 库 → 应用启动检测到 `DB_BACKEND=postgres` → 自动建 `vector` 扩展、全部表、断点表、种子数据 → 默认稠密向量后端使用 `pgvector`。浏览器打开 `http://localhost:8000` 即可。

停止并清理（注意 `down -v` 会删 PG 数据卷，普通重启用 `docker compose ... down` 不带 `-v`）：

```bash
docker compose -f docker-compose.yml -f docker-compose.postgres.yml down
```

### 2.3 启用方式 B：本机直接安装 Windows 版 PostgreSQL + pgvector（不用 Docker）

如果你在本机用安装包装好了 PostgreSQL（并确保装了 pgvector 扩展），只需在启动前在 PowerShell 设三个环境变量：

```powershell
cd D:\repj_exec\aftercare-agent
$py = "C:\Users\20130\.workbuddy\binaries\python\envs\aftercare\Scripts\python.exe"

$env:DB_BACKEND = "postgres"
$env:DATABASE_URL = "postgresql://postgres:你的Postgres密码@127.0.0.1:5432/aftercare"
$env:VECTOR_STORE_BACKEND = "pgvector"   # 也可以用本地 Chroma：改为 "chroma" 就是「关系库用 PG，向量库用 Chroma」

# 手动跑一次初始化查看日志（也可以直接启动 uvicorn，启动时会自动执行同样的初始化）
& $py -m aftercare.cli.bootstrap

# 启动服务（此时关系表、向量表、审批断点表全部在 PG 里）
$env:APP_MODE = "mock"
$env:EMBEDDING_PROVIDER = "local"
& $py -m uvicorn aftercare.api.main:app --host 127.0.0.1 --port 8002
```

浏览器打开 `http://localhost:8002`，操作后可以用数据库客户端连 `aftercare` 库查看 `tickets`、`memories` 表里的数据确实落进了 PostgreSQL。

**注意一个格式细节**：`DATABASE_URL` 要写 `postgresql://用户:密码@主机:5432/库名`（psycopg 驱动格式），**不要**写成 SQLAlchemy 专用的 `postgresql+psycopg://` 开头。

### 2.4 诚实状态说明：PG 目前验证到哪一步

- **已完成并通过离线测试**（`tests/unit/test_postgres_layer_offline.py`）：PG 版建表 DDL（无 SQLite 自增语法、10 张表齐全）、PG 版 ACL `jsonb` 权限 SQL、psycopg 包装器 `?` 转 `%s` 与行取值兼容（`row[0]` 和 `row['列名']` 都支持）、危险库名注入拦截、`pgvector` SQL 权限预过滤全部位于 `ORDER BY/LIMIT` 之前。PG 模式下 `PostgresSaver` 的构造参数也按官方库源码核对过（`autocommit=True, row_factory=dict_row`）。
- **尚未在本机连真实 PG 服务端跑过**：因为这台电脑目前既没装 Docker 也没装 PostgreSQL 服务端（命令行均无）。你装好任意一个后执行上面 2.2 或 2.3 节命令，如果遇到连接或权限报错，把终端报错发给我，我帮你排通。简历里在未实跑前请写「设计了 PostgreSQL + pgvector 存储适配与自动建表脚本」，等你实跑通过后再写成「已完成 PG 联调验证」。

---

## 三、接个人的飞书或企业微信：可以，代码两个都写好了

### 3.1 先说结论：个人本地演示优先飞书，企微有硬门槛

不需要公网云服务器。飞书官方文档示例代码里的回调地址写的就是本地地址 `http://localhost:8080/callback`，个人在本地完全可以用 `http://localhost:8000/api/auth/feishu/callback` 做授权回调。

| 平台 | 个人能不能接 | 代码状态 | 回调能不能用 localhost | 核心限制 |
| --- | --- | --- | --- | --- |
| 飞书（推荐） | **可以**。个人免费注册飞书后，可以免费创建一个属于自己的「团队/企业」组织（你就是管理员），无需公司营业执照 | **已完成实现 + 离线安全测试全过**（按官方最新 v3 token 接口 + PKCE） | **可以**（官方示例使用本地回调地址；若你的账号后台强制要求 HTTPS，用免费内网穿透临时域名即可，不用买云服务器） | 应用需发布一个小版本并在自己的组织里审核通过（你自己就是管理员，点一下通过即可） |
| 企业微信 | 理论上可以，但很折腾 | **已完成实现 + 离线安全测试全过**（标准企微扫码登录链路） | **不可以**。企微强制要求配置已归属验证的「可信域名」，localhost 过不了验证 | 1）官方技术支持明确「不支持跨企业扫码」，只能你企业通讯录里的成员扫；2）需要自备域名或内网穿透域名，把企微给的归属验证文件放到该域名根目录完成验证。个人演示不建议首选 |

### 3.2 飞书个人接入：照着这 7 步做，登录页就会自动多出飞书登录按钮

前端做了智能显示：只有后端检测到环境变量里配好了飞书凭证，登录页才会显示「使用飞书账号登录」按钮；没配置时不会显示一个点了报错的坏按钮。

1. **建组织（已有飞书组织可跳过）**：下载/登录飞书客户端，个人可以免费「创建团队/企业」（起个名字比如「个人学习测试组」，规模选个人/小微团队），你就成了这个组织的主管理员。
2. **建应用**：浏览器打开飞书开发者后台 `https://open.feishu.cn/app`，点击「创建企业自建应用」，名称随意（如「售后助手演示」），所属组织选你刚建的组织。
3. **拿凭证**：进入应用详情页 → 左侧「凭证与基础信息」，复制 `App ID`（形如 `cli_xxxxxxxx`）和 `App Secret`（保存在你自己手里）。
4. **配回调地址**：左侧「开发配置 → 安全设置」→ 找到「重定向 URL」，添加并保存：
   ```
   http://localhost:8000/api/auth/feishu/callback
   ```
   （注意：如果你准备用 8001 或其他端口启动后端，这里要和 `FEISHU_REDIRECT_URI` 保持完全一致。）
5. **发布应用（关键，不发布授权会报「应用未安装/未启用」）**：
   - 在「应用功能 → 网页」里把「网页」能力开启（网页地址先填 `http://localhost:8000`）。
   - 权限方面：我们代码默认 `FEISHU_SCOPE` 留空，不传额外权限参数，规避官方文档说的「传了后台未申请的 scope 报 20027」问题。用 `user_info` 接口读取基础身份信息即可。
   - 左侧「应用发布 → 版本管理与发布」→ 创建版本（版本号填 `1.0.0`）→ 提交发布。回到飞书客户端里的「管理后台/应用审核」，你会看到一条待审批申请，**你自己点「通过」**。
6. **在你自己的 PowerShell 终端设置环境变量并启动**（Secret 只在终端设置，不要发聊天框、不要写进代码）：

   ```powershell
   cd D:\repj_exec\aftercare-agent
   $py = "C:\Users\20130\.workbuddy\binaries\python\envs\aftercare\Scripts\python.exe"

   $env:FEISHU_APP_ID = "cli_你的AppID"
   $env:FEISHU_APP_SECRET = "你的AppSecret"
   $env:FEISHU_REDIRECT_URI = "http://localhost:8000/api/auth/feishu/callback"
   # 向量用免费本地模型 + Chroma，对话先用 mock 方便你免费试登录：
   $env:EMBEDDING_PROVIDER = "local"
   $env:VECTOR_STORE_BACKEND = "chroma"
   $env:APP_MODE = "mock"

   & $py -m uvicorn aftercare.api.main:app --host 127.0.0.1 --port 8000
   ```
   如果 8000 端口被我后台的服务占着，把这条命令最后的端口改成 `8001`，同时第 4 步回调地址和上面 `FEISHU_REDIRECT_URI` 也同步改成 `http://localhost:8001/api/auth/feishu/callback`。

7. **浏览器登录与给自己提权**：
   - 浏览器打开 `http://localhost:8000`（或你选的端口），登录卡片底部会出现蓝色「使用飞书账号登录」按钮。
   - 点击后跳转到飞书官方授权页，扫码或确认授权，会自动跳回我们的工作台并登录成功。
   - **安全设定（第一次登录权限很小是故意设计的）**：首次飞书登录的用户会在本地 `users` 表自动建档，默认角色 `agent_staff`、密级 `clearance=0`（只能看公开 L0 文档）。就算你的飞书昵称叫「老板」，也拿不到审批权限。想把你自己的飞书账号提权为「主管 reviewer + 可看 L2」，在另一个 PowerShell 窗口执行下面这条本地提权命令（执行完退出登录重新用飞书登录一次即可）：

   ```powershell
   & "C:\Users\20130\.workbuddy\binaries\python\envs\aftercare\Scripts\python.exe" -c "from aftercare.infra.db import get_conn; conn_ctx = get_conn(); conn = conn_ctx.__enter__(); conn.execute(\"UPDATE users SET role='reviewer', dept='service', clearance=2 WHERE sso_provider='feishu'\"); conn_ctx.__exit__(None, None, None); print('已将飞书绑定账号提权为 reviewer 主管')"
   ```

### 3.3 飞书 SSO 的安全实现细节（面试可讲）

- **最新官方接口**：授权页 `https://accounts.feishu.cn/open-apis/authen/v1/authorize`，换 token 用官方当前最新的 **v3 端点** `https://accounts.feishu.cn/oauth/v3/token`（旧教程常见的 v1/v2 token 接口官方已标历史版本），并强制携带 **PKCE（S256）** 校验码，防授权码被截获换 token。
- **防 CSRF 与防重放**：每次登录生成高强度随机 `state` 存服务端内存（10 分钟过期），回调时核对并**立即从内存删除**（同一个 state 只能用一次，测试里专门验证了重放第二次返回拒绝）。
- **权限映射铁律**：飞书只用来拿稳定身份标识（优先 `union_id`，兜底 `open_id`）。用户的 `role`、`dept`、`clearance` 一律查我们自己数据库的 `users` 表，前端和第三方昵称都无法指定权限。
- **密钥保护**：`App Secret` 只在后端服务端发给飞书官方 token 接口，从不拼进浏览器跳转 URL、从不写入日志、异常报错也不含 Secret（有单测专门断言 HTTP 报错时 Secret 不泄漏）。`/user_info` 调用只拿一次性换到的 `user_access_token`。

### 3.4 企业微信怎么配（如果你确实想走企微）

代码接口已经写好（`WECOM_CORPID`、`WECOM_SECRET`、`WECOM_AGENTID`、`WECOM_REDIRECT_URI`），配置环境变量后登录页会出现「使用企业微信扫码登录」。但请注意前面说的两个前提：
1. 你需要登录企业微信管理后台 `https://work.weixin.qq.com/`（可个人免费创建一个企业，你自己是成员），创建一个「自建应用」，拿到企业 ID（我的企业 → 企业信息底部的企业 ID）和应用 Secret、AgentId。
2. 你需要一个**可通过公网访问的域名或内网穿透域名**（不需要买云服务器，免费内网穿透工具生成的临时二级域名通常也可以，但要验证企微是否接受临时域名后缀），在企微应用的「网页授权及 JS-SDK」可信域名里配置该域名，并把企微下载的 `WW_verify_xxxx.txt` 校验文件通过本服务根路径提供出来（如果你要用企微穿透测试，告诉我你的临时域名，我可以帮你加一个读取本地校验文件的路由）。
3. 因为只有你企业通讯录里的成员能扫码，别人拿他个人的企业微信扫你的码是登不进去的。因此建议简历和演示都用飞书或账号密码 JWT 即可。

---

## 四、跨会话长期记忆：你说要补是对的，但必须防「拿旧记忆当今天的钱」

### 4.1 概念校准（先对齐，再补实现）

- 你说「跨会话长期记忆是 Agent 应该有的能力」这个方向对，简历里写「具备跨会话记忆管理」也确实比没有要强（很多 Agent JD 明确要求记忆机制）。
- 唯一需要加约束的是：**售后涉及钱的场景，长期记忆只能当「历史参考」，绝不能当「当前事实」**。否则顾客上个月退过 100 元，这个月订单已超期，模型可能因为记得「上次给他退了 100」而承诺退 100，造成资损。这就是设计文档里强调过的「快照过期」风险。

### 4.2 我们这次实现的跨会话记忆方案（已上线并在浏览器实测截图）

1. **记什么（白名单，不乱记）**：
   - `order_history`（订单历史快照）：每次订单咨询完结后，自动记录该用户针对该订单的最新历史交互结论，包含历史日期、当时订单状态、当时规则核算金额、当时审批状态（`approved`/`rejected`/`not_required`）、历史工单号和审批人。同一用户对同一订单只保留 1 条合并记忆（自动更新不重复堆积），最多保留最近 8 条。
   - `preference`（显式表达偏好）：仅当用户明确说「以后先报金额 / 以后简洁点 / 以后用英文」等表达偏好时才记录，且入库前先经过 `redact_pii` 脱敏。
   - **绝不记录**：被安全红线拦截的对话、还在追问缺少订单号/站点的未完成对话、PII 原文。
2. **谁能看、谁能删**：每条记忆都绑定 `owner_user_id`（本系统用户 ID）和 `tenant_id`。
   - 接口：`GET /api/memory` 只看自己的；`DELETE /api/memory/{memory_id}` 只能删自己的，删别人的返回 404（专门测试验证了隔离）。
   - 前端界面：工作台右栏底部新增了「跨会话长期记忆（仅本账号可见）」面板，列出所有记忆，提供「刷新」和「删除此条记忆」按钮。
3. **防快照过期的三重保护（这是面试亮点）**：
   - 第一重（数据优先级保护）：审批结论（`approved`/`rejected`）的记忆优先级高于纯查询（`not_required`）。用户后来只是问一句「上次怎样了」，不会把宝贵的「已批准工单号」记录覆盖成 `not_required`（这个 bug 在我看截图时发现并当场修掉，已加测试锁死）。
   - 第二重（Prompt 强约束）：注入给大模型的记忆块明确标注为「历史快照仅供参考，订单当前状态、可退金额一律以上方规则引擎事实摘要和已核实订单事实为准，严禁把记忆里的旧金额当本次退款金额」。
   - 第三重（行为兜底）：历史回忆类回答强制 `action_type = "REPLY_ONLY"`（只回答不建单），绝不因回忆历史而重复创建退款工单。
4. **实测证明**：
   - 自动化测试验证：alice 审批通过订单 `O-US-001`（金额 34.99）后，把数据库里该订单状态改成 `REFUNDED`（已退款）。在新会话里问退款，系统依然按实时订单状态算出 `eligible=False`、金额 `0.00`，不会采信记忆里的旧 `34.99`！
   - 真实浏览器验证（`reports/screenshots/09_cross_session_memory_panel.png`）：在同一浏览器里开启一个全新会话问「我上次 O-US-001 的退款后来怎么样了？」，左侧回答准确说出了上次生成的工单号和 `approved` 历史审批结果，右侧记忆面板同步展示了同一条 `approved` 记录，且列出了本次实时查到的订单状态。

### 4.3 开关与存储位置

- 记忆数据存放在关系库的 `memories` 表（用 SQLite 就存在 `aftercare.db` 里，切到 PostgreSQL 就自动建在 PG 里，两边通用）。
- 如果想关掉跨会话记忆对比测试，启动前设置 `$env:LONG_TERM_MEMORY_ENABLED = "false"` 即可，无需改代码。

---

## 五、必须跑公网吗？服务器过期怎么办？推到 GitHub 呢？

1. **完全不依赖公网服务器**：后端、前端静态页、数据库、Chroma 向量库、本地 ONNX 向量模型全部跑在你自己的 Windows 电脑上（`127.0.0.1`）。你的云服务器到期停机，对本地运行、本地演示**没有任何影响**。
2. **推到 GitHub 完全可以，而且推荐**：用途是「代码托管 + 自动测试 CI 绿标 + README 作品集展示」。三点说明：
   - **安全性**：`.gitignore` 已经屏蔽了 `.env`、任何 API key、`data/models/` 下的模型权重、`data/runtime/` 下的数据库文件和 Chroma 持久化文件。推 GitHub 前我也会复查一遍暂存区。模型权重（24MB）不入库，别人 clone 后首次启动会自动从魔搭公开源下载，README 有写。
   - **GitHub Pages 不能跑后端**：免费 GitHub Pages 只托管 HTML/JS 静态文件，跑不了 FastAPI 和 LangGraph。所以面试官打开 GitHub 仓库时，看到的是你的 README、代码、架构图、测试报告和截图，不是一个点开就能聊天的在线网站。
   - **面试官不想装环境怎么看效果？两个零服务器方案**：
     1. **README 顶部放真实运行截图和演示视频**：我们已经在 `reports/screenshots/` 有 10 张真实 Chrome 操作截图，也可以把截图串成 1 分钟演示 GIF/MP4 放到仓库里，GitHub 页面直接可见、可播放，永不过期、零费用。
     2. **GitHub Actions CI 绿标**：推上去后 GitHub 自带的云端测试跑完即销毁，不需要你买服务器，README 贴一个 CI passing 徽章就能证明项目代码在干净环境能自动跑通测试。
3. **如果将来真的想要一个「点开就能玩的在线链接」**：再临时部署到免费/按量平台（例如 Hugging Face Spaces 免费 Docker CPU 空间，支持 FastAPI，向量用 SQLite/Chroma 即可；免费实例久不用会休眠、本地数据非持久盘重启会重置，所以适合短期演示不适合长期存数据）。这属于可选项，当前阶段完全没必要为此续费你的云服务器。
