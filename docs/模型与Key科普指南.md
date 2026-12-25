# 模型与 API Key 科普指南（零基础版，结合本项目讲透）

这份文档回答三个最常被问晕的问题：

1. 项目里到底用了哪几种模型，各自干什么活？
2. 为什么 Embedding（向量模型）优先用免费的本地模型，而对话模型要用 DeepSeek 的 key？
3. API key 到底是什么、去哪申请、怎么给最安全、怎么控制不烧钱？

---

## 1. 三种模型各干什么活（用开餐厅打比方）

把售后 Agent 想象成一家餐厅的售后柜台：

| 模型类型 | 本项目的选型 | 输入是什么 | 输出是什么 | 在柜台里的角色 | 要不要花钱 |
| --- | --- | --- | --- | --- | --- |
| 对话大模型（Chat LLM） | DeepSeek `deepseek-chat`（演示阶段默认用规则模拟） | 一段文字对话、参考资料、可用工具说明 | 一段文字回答，或者「我要调用某个工具」的决定 | 柜台前的接待员：听懂顾客诉求、决定查什么资料、把事实说成人话 | 按 token 计费（DeepSeek 很便宜，百万 token 几元人民币量级，具体以官网实时价格为准） |
| 向量模型（Embedding） | `bge-small-zh-v1.5`（ONNX int8 本地运行） | 一句话或一段文本 | 一串固定长度的数字（本项目 512 个浮点数），叫做「向量」 | 图书管理员：把每句话变成书架上的坐标，意思相近的话坐标就挨得近 | 本地开源模型，**完全免费，不要 key** |
| 重排模型（Reranker，可选） | 默认 `noop` 不重排；可选 `bge-reranker-base` | 「问题 + 一篇候选段落」配对 | 一个相关性分数 | 复核员：粗筛出 20 篇候选后，逐对精排挑出最贴切的 5 篇 | 本地开源模型，免费但增加 CPU 耗时 |

关键理解：

1. **向量模型不会说话**。你给它一句话，它只吐给你 512 个小数，比如 `[0.023, -0.118, ...]`。它的唯一本事是「比较哪两段话意思更像」。所以不能拿向量模型当客服聊天，也不能拿 DeepSeek 当向量模型（DeepSeek 官方 API 主打对话与推理模型，并没有在 `api.deepseek.com` 上提供通用的 embedding 接口）。
2. **BM25 不是模型**。它是传统的关键词概率统计算法（看词频和稀有度），不需要训练、不需要向量、不需要联网。为什么有了向量模型还要 BM25？因为向量模型擅长「意思差不多」（比如「不想要了」对应「退货」），但对「SKU-VC500」「O-US-001」「第 30 天」这种精确编号和数字，关键词匹配（BM25）更稳。两个一起上再融合（混合检索 RRF），就是取长避短。

---

## 2. 向量是怎么算出「意思相近」的（本项目真实实现）

### 2.1 从一句话到 512 个数字

在 `src/aftercare/retrieval/embeddings.py` 的 `LocalOnnxEmbedding` 里做了四步：

1. **切词（Tokenizer）**：把句子切成模型认识的 token 编号，前面加 `[CLS]`、末尾加 `[SEP]`，超过 512 个就截断。
2. **跑神经网络（ONNX Runtime）**：把这些编号送进 `bge-small-zh-v1.5` 网络，得到每个 token 位置的一组特征向量。
3. **均值池化（Mean Pooling）**：一句话有很多个 token，把非填充位置的向量求平均，浓缩成这一句话的一个向量。
4. **L2 归一化（Normalize）**：把这个向量除以自己的长度，让它长度变成 1。归一化之后，算两句话相似度只需要点乘（`cosine_similarity`），结果越接近 `1` 越像，越接近 `0` 越不相关。

我们实测过的真实数字（测试脚本可跑）：

- 问：`US 站退货窗口是多少天`
- 文档 A（US 30 天退货规则）：余弦相似度约 `0.75`
- 文档 C（香蕉种植方法）：余弦相似度约 `0.22`

### 2.2 什么是 int8 量化，为什么我们要用 ONNX 版本

原始 `bge-small-zh-v1.5` 模型用 32 位浮点数（fp32）存参数，权重大约 95MB；而正常安装官方 `sentence-transformers` 库，它会顺带装 PyTorch，Windows 下 PyPI 默认发的是带显卡（CUDA）支持的大包，光这一个依赖就要下载约 2.5GB。

我们做的工程取舍：

1. 选用社区导出的 ONNX 格式（一种跨平台通用的模型计算图格式），用微软开源的 `onnxruntime` 直接跑推理，不需要安装庞大的 PyTorch。
2. 权重选 int8 量化版（把每个参数从 32 位小数压缩成 8 位整数，体积从 95MB 缩到约 24MB），中文语义精度损失很小。
3. 结果：整套本地向量能力只需 `onnxruntime` 加 `tokenizers` 两个轻量包，权重 24MB 从国内魔搭（ModelScope）下载，CPU 上单句话推理约 12 毫秒，数据不出本机、零 API 费用。

### 2.3 模型和数据安全：放在本地还有什么好处

做企业知识库时（也就是你之前问的 FDE 私密知识接入场景），向量模型放本地有一个大优势：**切片文本不用发给第三方向量接口**。如果企业合同、底价文档拿去调云端 embedding API，切片原文就出了企业内网。本地模型意味着入库与检索全程数据不出机器，这在面试里是实打实的加分点。

---

## 3. API Key 到底是什么，去哪申请

### 3.1 一句话定义

API key 就是一串密码（通常以 `sk-` 开头），你每次调用云端大模型接口时，把它放在请求头 `Authorization: Bearer <key>` 里。云平台靠它确认三件事：

1. 你是谁（对应你的开发者账号）；
2. 你有没有权限调这个模型；
3. 这次调用该从谁的账户里扣费。

### 3.2 哪个平台发哪种 key（别拿错）

| 用途 | 平台 | 申请入口 | 本项目对应配置项 | 本项目用不用 |
| --- | --- | --- | --- | --- |
| 对话模型 key（推荐先用这个） | DeepSeek 开放平台 | `https://platform.deepseek.com` 里的 API keys 页 | `LLM_API_KEY`（配合 `LLM_BASE_URL=https://api.deepseek.com`，`LLM_MODEL=deepseek-chat`） | 真实模型模式 `APP_MODE=live` 用它 |
| 备选对话/向量 key（可选） | 阿里云百炼 | `https://bailian.console.aliyun.com` | 对话：`LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1`；向量：`EMBEDDING_PROVIDER=remote_api` + `EMBEDDING_MODEL=text-embedding-v3` + `EMBEDDING_API_KEY` | 备选，本项目默认不需要 |
| WorkBuddy 自身的模型 | WorkBuddy 客户端 | 没有对外暴露给本地 Python 代码直接调用的 key | 无 | 不用 |

### 3.3 为什么 key 绝对不能贴进聊天框或提交到 GitHub

1. key 等于你的钱包密码。贴进聊天框可能被存进会话历史；传上 GitHub（即使是私有库也有泄露风险，公开库更是几分钟内就会被自动化爬虫扫走盗刷）。
2. 正确做法只有两种：
   - 临时用：像 4.2 节那样在你自己的终端里设环境变量 `$env:LLM_API_KEY = "..."`，只对当前终端窗口生效，关窗即失效。
   - 本地长期调：在项目根目录建 `.env` 文件（参考 `.env.example`），项目配置类 `Settings` 会自动读它。`.gitignore` 里已经排除了 `.env`，不会被 Git 追踪提交。
3. 万一 key 泄露了怎么办：不要试图「删掉 Git 提交记录」了事，立刻去 DeepSeek 控制台**作废（删除）这个 key**，重新生成一个新的。旧 key 一旦泄露就应该当作已失效处理。

---

## 4. 对话模型常见参数怎么理解

在 `src/aftercare/graph/model_adapter.py` 的 `LangChainLiveAdapter` 里，你看到这些参数：

1. `temperature=0.2`：控制回答的随机程度，范围一般 0 到 1 或 0 到 2。调低（如 0.1 到 0.2）让模型更守规矩、更少发散，适合售后政策场景；调高容易写出花样但更容易编。
2. `max_tokens`（项目配置 `LLM_MAX_TOKENS`）：模型一次最多输出多少 token。粗略理解，中文 1 个 token 大约是 1 个到 1.5 个汉字（不同分词器不同）。设成 `700` 意味着单次答复最长也不会写出一篇长论文，既防啰嗦又省钱。
3. `timeout` 和 `max_retries`：单次请求最长等 60 秒，失败最多重试 2 次。防止网络抖动导致整个状态机卡死。
4. Function Calling（工具调用）：把 `query_order`、`query_product_sku` 的参数 JSON Schema 告诉模型，模型不直接查数据库，而是回答「我想调用 `query_order`，参数是 `{"order_id": "O-US-001"}`」，由我们的 LangGraph 去执行函数再把结果喂回模型。这就是为什么写工具绝不能放进 `MODEL_TOOLS`：一旦放进模型可见列表，模型就有机会发起调用请求。
5. `with_structured_output`：让模型输出必须符合 `GenerateOutput` 这个 Pydantic 模型的 JSON 结构（比如必须包含 `answer`、`source_tags`、`action_type` 字段），避免模型返回一大段自由文本导致程序解析崩溃。本项目对不兼容 `function_calling` 结构化输出的网关还做了 `json_mode` 兜底。

---

## 5. LangChain 和 LangGraph 在本项目里分别管什么

1. **LangChain 管「积木与接口」**：统一的聊天模型接口（`ChatOpenAI`）、工具装饰器（`@tool`）、消息类型（`HumanMessage`/`AIMessage`/`ToolMessage`）、结构化输出解析。换模型厂商时改的是这一层适配器，业务代码不用重写。
2. **LangGraph 管「流程与状态」**：把 13 个处理步骤画成有向状态图，明确谁走到谁、条件分支怎么分、重试最多几次、在哪里停下来等人审批（`interrupt`）、人批完后从哪里接着跑（Checkpointer 持久化状态）。为什么售后场景非用图状态机不可：因为退款是资金相关流程，「审批通过才执行」必须靠代码图结构保证，不能靠提示词里写一句「请先让主管批准」去赌模型听话。

---

## 6. 补充：DeepSeek 当前型号、思考模式省 token 与「为什么网页看不到扣费」

本章基于 2026-12-25 真实联调结果（`scripts/live_deepseek_smoke.py` 实际调用 6 次跑通）与 DeepSeek 官方文档核对补充。

### 6.1 模型名更新：`deepseek-flash` 与旧别名 `deepseek-chat`

1. DeepSeek 官方当前主推两个模型名：`deepseek-flash`（V4.1-Flash 系列，日常对话、Agent、RAG、工具调用的默认经济之选）与 `deepseek-v4-pro`（复杂推理，价格约为 Flash 的数倍）。
2. 旧模型名 `deepseek-chat` 官方在 2026-04-24 更新日志中曾公告于 2026-07-24 停用（期间映射到 V4-Flash 非思考模式）。实测截至 2026-12-25 `deepseek-chat` 仍能调通（官方保留了兼容路由），但属于旧别名，**项目默认模型已更新为 `deepseek-flash`**，避免以后别名停用时突然报错。

### 6.2 为什么一定要给 `deepseek-flash` 显式关闭思考模式？

官方《思考模式》文档明确写着：DeepSeek 模型「思考模式默认打开，且 effort 默认为 high」。

1. 思考模式开启时，模型会先输出一长串思维链（`reasoning_content`）再给最终答案。**这些思维链也是输出 token，要按输出单价计费**。简单抽取订单号、判断调哪个工具，不需要几千字思考。
2. 思考模式下 `temperature` 参数会被忽略（设置了也不生效）。
3. 官方规定：思考模式下请求如果携带 `tools`，后续多轮必须完整回传历史 `reasoning_content`，否则 API 直接返回 400 报错。
4. 因此本项目在 `LangChainLiveAdapter` 里对 DeepSeek 默认传 `extra_body={"thinking": {"type": "disabled"}}`（如确需思考能力，可通过环境变量 `LLM_THINKING_MODE=enabled` 开启）。

### 6.3 为什么你在开放平台网页上「没看到用量减少」？

以你刚才跑的 6 次冒烟调用为例，有 4 个叠加原因：

1. **扣的钱太少，四舍五入后看不见**：按官方价格（`deepseek-flash` 缓存命中输入每百万 tokens 0.04 到 0.02 元、未命中输入 2 到 1 元、输出 8 到 4 元；高峰时段价格是空闲时段 2 倍），6 次普通调用总费用通常只有 **0.003 到 0.03 元人民币**（约零点几分钱到几分钱）。网页余额一般只显示到小数点后 2 位（如 `10.00`），小数点后第 3 位以下的变动四舍五入后看起来就是 0。
2. **优先扣的是「赠送余额」，不是「充值余额」**：官方扣费规则原文为「当充值余额与赠送余额同时存在时，优先扣减赠送余额」。如果账户里有赠送金，扣费先动 `granted_balance`。只盯「充值余额」那一栏看，它是不会变的。
3. **平台账务有分钟级入账延迟，网页也有缓存**：开放平台的用量明细和费用账单不是毫秒级实时刷新，通常延迟几分钟。若页面一直未手动刷新，看到的也是旧快照。
4. **DeepSeek 聊天 App 与开放平台 API 是两套独立系统**：在 `chat.deepseek.com` 或手机 App 里对话面向普通用户免费，不扣 API 余额；你在 `platform.deepseek.com` 的 API 调用也不会扣 App 的免费次数。此外 DeepSeek 自动开启**上下文缓存**：相同前缀的提示词再次发送时命中缓存，输入部分按很低的缓存命中价计费（仅为未命中价的约 1/50），实际花费比直觉估算更低。

### 6.4 怎么用官方接口精确对账（能看到小数点后多位变化）

DeepSeek 官方提供余额查询接口（比网页显示位数精确）：

```text
GET https://api.deepseek.com/user/balance
Header: Authorization: Bearer <你的API Key>
```

返回 JSON 里三个关键字符串字段：`total_balance`（总可用余额）、`granted_balance`（未过期赠送余额）、`topped_up_balance`（充值余额）。

本项目已做成一键对账脚本 `scripts/deepseek_usage_audit.py`（默认只发 2 次 `max_tokens=50` 的极短请求，总预估费用不到 0.1 分钱）：

1. 运行前打印精确余额，运行后再查一次并用高精度 `Decimal` 做减法；若平台尚未入账，每 5 秒重查一次，最多等约 20 秒。
2. 从每次模型响应同步返回的 `usage` 字段读取**精确 token 数**（含缓存命中 `cache_read_tokens`），按当前高峰/空闲单价自动折算费用，保存到 `reports/deepseek_usage_audit.md`。
3. 安全保护：key 只从本机环境变量读取，绝不打印或写入报告；代码强制校验只向官方域名 `api.deepseek.com` 发送带 key 的请求，防止配错中转站泄露密钥。

在 Windows 终端（你刚才设 key 的那个窗口，若还没关就不用重新设 key）里执行：

```text
$env:LLM_MODEL = "deepseek-flash"
& "C:\Users\20130\.workbuddy\binaries\python\envs\aftercare\Scripts\python.exe" scripts\deepseek_usage_audit.py
```

