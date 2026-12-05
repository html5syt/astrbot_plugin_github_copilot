# GitHub Copilot 接入插件

将 GitHub Copilot 作为独立的大语言模型、决策模型与嵌入模型提供商接入 [AstrBot](https://github.com/AstrBotDevs/AstrBot)。本插件在本地启动一个微型 OpenAI 兼容转发服务，将 AstrBot 的请求转化为 GitHub Copilot CAPI 请求。

> **注意**：本插件需要你拥有一个有效的 GitHub Copilot 订阅，**且不能用于高频请求，否则会被限制请求速率或封号！**

## 特性
- ✅ **本地代理转接**：内置微型 API 服务器，默认监听 `http://127.0.0.1:8089/v1`，支持自定义监听地址、端口与 API Key。
- ✅ **对话与 Responses 接口**：同时支持 `/v1/chat/completions` 与 `/v1/responses`（均支持流式输出、函数调用及多模态）。
- ✅ **Decision 决策模型支持**：新增 `/v1/decisions`（`gpt-6-luna-decisions`）与 `/v1/systemone`（`microsoft-decision-1-1`），原生兼容 AstrBot 的 **OpenAI Decision** 与 **System One Decision** 决策提供商。
- ✅ **嵌入向量模型（Embeddings）**：基于 Copilot CAPI `/embeddings` 接口，原生支持 `text-embedding-3-small`、`text-embedding-3-small-inference`、`text-embedding-ada-002`，并向下兼容旧配置 `text-embedding-3-small-512`（自动映射为 `text-embedding-3-small` + `dimensions=512`）。
- ✅ **自动授权与配额查询**：支持 `/copilot_login`（Device Auth 自动登录）和 `/copilot_usage`（查询订阅类型、配额与按 Token 计费 Credits 使用情况）。

## 支持的本地接口一览

| 本地接口路径 | 对应上游接口 | 适用 AstrBot 提供商类型 | 常用模型示例 |
| :--- | :--- | :--- | :--- |
| `GET /v1/models` | `/models` | 模型列表获取 | 自动返回当前账号可用模型 |
| `POST /v1/chat/completions` | `/chat/completions` | **OpenAI (Chat Completion)** | `gpt-4o`、`gpt-4.1`、`gpt-4o-mini`、`gemini-3.8-flash`、`gemini-4-argon`、`kimi-k3`、`mai-code-2` |
| `POST /v1/responses` | `/responses` | **OpenAI Responses** | `gpt-5.4-nano`、`gpt-5.3-codex`、`gpt-5.6-luna`、`gpt-6-luna`、`gpt-6.1-sol`、`mai-code-1.1-flash`、`albatross` |
| `POST /v1/decisions` | `/v1/decisions` | **OpenAI Decision (`openai_decision`)** | `gpt-6-luna-decisions` |
| `POST /v1/systemone` | `/v1/systemone` | **System One Decision (`system_one_decision`)** | `microsoft-decision-1-1` |
| `POST /v1/embeddings` | `/embeddings` | **OpenAI Embedding (`openai_embedding`)** | `text-embedding-3-small`、`text-embedding-3-small-inference`、`text-embedding-ada-002` |

> 说明：`/v1/responses`、`/v1/decisions`、`/v1/systemone` 同时也兼容不带 `/v1` 前缀的路径（如 `/decisions`、`/systemone`、`/responses`），且若向 `/v1/decisions` 传入 `model: "microsoft-decision-1-1"`，代理会自动路由至上游 `/v1/systemone`。

## 使用方法

### 1. 安装与授权
1. 机器人启动后，插件会自动在后台启动本地转发服务，默认监听 `http://127.0.0.1:8089/v1`，默认 API Key 为 `sk-copilot`。
2. 可在 AstrBot WebUI 的插件管理中修改 `api_host`、`api_port`、`api_key` 或手动填写 `ghu_token`。
3. 若尚未配置 `ghu_token`，请在聊天框向机器人发送 `/copilot_login`，按提示在浏览器完成 GitHub 设备授权。
4. 随时可通过 `/copilot_usage` 查询当前账号订阅状态与额度信息。

### 2. 配置对话模型（Chat Completion / Responses）
- **常规对话模型**：在 AstrBot WebUI -> 模型提供商 -> 新建 **OpenAI (Chat Completion)**，API Base 填写 `http://127.0.0.1:8089/v1`，API Key 填写 `sk-copilot`，模型填写支持 `/chat/completions` 的模型（如 `gpt-4.1`、`gpt-4o`、`gemini-4-argon` 等）。
- **仅支持 `/responses` 的新模型**：对于 `gpt-5.4-nano`、`gpt-5.3-codex`、`gpt-5.6-luna`、`gpt-6-luna`、`gpt-6.1-sol` 等仅支持 `/responses` 端点的模型，请在 AstrBot 中新建 **OpenAI Responses** 提供商，API Base 同样填写 `http://127.0.0.1:8089/v1`，API Key 填写 `sk-copilot`。

### 3. 配置 Decision 决策模型
在 AstrBot WebUI -> 模型提供商 -> 决策模型（Decision Provider）中，可按需选择以下任一模式：

1. **OpenAI Decision 模式（推荐）**：
   - 提供商类型：`openai_decision`（OpenAI Decisions API）
   - API Base：`http://127.0.0.1:8089/v1`（AstrBot 会自动请求 `/v1/decisions`）
   - API Key：`sk-copilot`
   - 模型：`gpt-6-luna-decisions`
   - 支持题型：`predicate`（是非判断）、`choice`（多选）、`score`（多档评分）。

2. **System One Decision 模式**：
   - 提供商类型：`system_one_decision`（System One / Jev）
   - API Base：`http://127.0.0.1:8089/v1`（AstrBot 会自动请求 `/v1/systemone`）
   - API Key：`sk-copilot`
   - 模型：`microsoft-decision-1-1`
   - 支持题型：`noul`（是非判断）、`choice`（多选）、`score`（多档评分）。

### 4. 配置嵌入向量模型（Embedding）
- 在 AstrBot WebUI -> 嵌入模型提供商 -> 新建 **OpenAI Embedding**：
  - API Base：`http://127.0.0.1:8089/v1`
  - API Key：`sk-copilot`
  - 模型：推荐使用 `text-embedding-3-small`（可选 `text-embedding-3-small-inference` 或 `text-embedding-ada-002`）
  - 维度：默认 1536 维；若需要自定义维度（如 512 维），可在 AstrBot 嵌入配置中设置 `embedding_dimensions = 512` 且将 `embedding_dimensions_mode` 设为 `always`，或直接沿用旧模型名 `text-embedding-3-small-512`（插件会自动映射为 `text-embedding-3-small` + `dimensions=512`）。

## 常见问题
- **为什么之前调用 `/v1/embeddings` 报 `HTTP 422: embedding model 'text-embedding-3-small-512' not found`？**
  - GitHub 已下线旧版 `api.github.com/embeddings` 上的 `text-embedding-3-small-512` 模型。新版插件已改为调用 Copilot CAPI `/embeddings` 接口，并兼容自动映射旧模型名。
- **为什么部分新模型在 Chat Completion 下报错 `is not accessible via the /chat/completions endpoint`？**
  - GitHub Copilot 对部分新模型（如 `gpt-5.4-nano`、`gpt-6-luna`、`gpt-6.1-sol`、`gpt-5.3-codex` 等）仅开放了 `/responses` 端点，请在 AstrBot 中改用 **OpenAI Responses** 提供商调用。
