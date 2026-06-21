# CloudPilot Bridge for MoviePilot

MoviePilot 插件：在 MoviePilot 准备下载资源前调用 CloudPilot 决策接口，让 CP 与 MP 按统一工作模式协同。

## 功能

- 下载前请求 CloudPilot：`POST /api/mp/decision/download`
- CP 优先模式：CloudPilot 返回 `handled=true` 且 `cancel_mp=true` 时，中止 MoviePilot 原下载流程，并可发送 MP 通知
- 并行双轨模式：CloudPilot 可同时转存，但不取消 MoviePilot 原下载流程
- MP 优先模式：插件不介入，MoviePilot 按原生流程下载
- CloudPilot 返回 `handled=false` 或请求异常：MoviePilot 继续原流程
- 插件详情页展示：
  - 桥接状态
  - 最近动作
  - MP 与 CP 交互记录，按接管、双轨、放行、异常、测试分类
- 插件 API：
  - `GET|POST /api/v1/plugin/CloudPilotBridge/test`
  - `GET /api/v1/plugin/CloudPilotBridge/records`
  - `GET /api/v1/plugin/CloudPilotBridge/records?action=download-handled`
  - `POST /api/v1/plugin/CloudPilotBridge/clear`

## 配置

- CloudPilot 地址：例如 `http://192.168.10.252:8899`
- CloudPilot 桥接密钥：必须和 CP 设置页中的 `MP 桥接密钥` 一致
- 工作模式：
  - CP 优先模式：CP 成功后阻止 MP 下载
  - 并行双轨模式：CP 转存与 MP 下载同时执行
  - MP 优先模式：CP 不介入
- 安全兜底策略：多选下拉
  - CP 异常时执行 MP
  - CP 超时时执行 MP
  - 只有转存成功才取消 MP 下载
- 请求超时：默认 30 秒
- 保留记录条数：默认 80 条

插件 API 使用 MoviePilot 的 API Token 鉴权，可通过 `X-API-KEY` 请求头或 `apikey` 查询参数调用。
