# CloudPilot

独立于 MoviePilot 的网盘资源搜索、识别、分类和转存自动化系统。

## 主流程

```text
搜索 → PanSou → 网盘分享结果 → 一键转存 → 自己的网盘目录
```

## 已包含

- Docker Compose 部署
- 手机端网页
- 多用户登录
- PanSou 搜索源
- TMDB 媒体识别、推荐和详情
- 影视资源分类
- CloudResult 标准化
- CloudSaveTask 转存任务
- 推送 Webhook 框架
- 夸克真实转存
- MoviePilot 下载前桥接插件
- 115 / 阿里 / UC / 百度 / 天翼 / PikPak / 迅雷 / 移动云盘 / 123云盘适配器骨架

## 目录

```text
backend/                  CloudPilot 后端
frontend/                 CloudPilot 前端
plugins/CloudPilotBridge/ MoviePilot 侧桥接插件
```

MoviePilot 源码不属于本仓库。CP 与 MP 的协同通过 `plugins/CloudPilotBridge` 插件和 CP API 完成。

## MoviePilot 桥接

CloudPilotBridge 插件在 MoviePilot 下载前事件中调用 CloudPilot 决策接口：

```text
MoviePilot ResourceDownload -> CloudPilotBridge -> CloudPilot
```

支持三种模式：

- CP 优先：CP 转存成功后取消 MP 原下载。
- 并行双轨：CP 转存与 MP 下载同时进行。
- MP 优先：CP 不介入，MP 按原生流程处理。

工作模式可在 MoviePilot 插件配置中修改，也可通过微信菜单中的 `CP优先`、`双轨模式`、`MP优先` 快速切换。

## 启动

复制环境变量示例并修改密码和密钥：

```bash
cp .env.example .env
```

至少需要修改：

```text
CLOUDPILOT_SECRET_KEY
CLOUDPILOT_ADMIN_PASSWORD
```

如果想在 NAS 上本地构建镜像，然后启动：

```bash
docker compose up -d --build
```

也可以直接使用 GitHub Container Registry 发布的镜像：

```bash
docker pull ghcr.io/denghuohhh/cloudpilot:latest
docker compose -f docker-compose.image.yml up -d
```

访问：

```text
http://你的 NAS-IP:8899
```

管理员账号：

```text
CLOUDPILOT_ADMIN_USER
CLOUDPILOT_ADMIN_PASSWORD
```

## 当前限制

除夸克外，其它网盘真实转存接口尚未补全，位置：

```text
backend/app/cloud.py
```

夸克需要在设置页配置 Cookie 和目标目录 FID。其它网盘当前点击“一键转存”会创建任务并调用适配器，适配器返回“真实转存接口待接入”。
