# AI Radar（前沿模型与技术报告监控）

纯 Python 标准库编写（**零第三方依赖**），每小时自动扫描六大 AI 实验室的新模型、System / Model Card、研究论文与开源权重，内置 **30 天自动遗忘机制**（不重推旧文章），支持 **自动中文标题展示**、**杂志刊物风本地可视化看板** 与 **邮件推送**。

## 覆盖厂商与信源（16 个）

| 厂商 | 监控信源 |
| :--- | :--- |
| **OpenAI** | Deployment Safety Hub (System Cards)、News RSS、Release Notes RSS |
| **Anthropic** | News、Research、Research RSS Mirror |
| **Google** | DeepMind Blog RSS、Model Cards / PDF Tech Reports、Google Research Blog RSS |
| **DeepSeek** | API Updates 更新日志、Hugging Face `deepseek-ai` |
| **Qwen（通义千问）** | 官方研究博客 RSS (`qwen.ai/research/rss`)、Hugging Face `Qwen` |
| **字节跳动（Seed）** | Seed 中文官方博客、Seed 技术论文与模型卡、Hugging Face `ByteDance-Seed` |

## 快速开始

### 1. 初始化基线（避免首次运行重复推送历史文章）

```bash
python watcher.py --init
```

### 2. 单次检查

```bash
# JSON 模式（适合自动化工作流 / LLM 翻译后发信）
python watcher.py --check-json

# 干跑预览
python watcher.py --dry-run
```

### 3. 配置邮件推送（可选：独立 SMTP）

1. 将 `.env.example` 复制为 `.env`（`.env` 已被 `.gitignore` 忽略）。
2. 填写 `SMTP_USER`、`SMTP_PASS`（授权码，非登录密码）与 `TO_EMAIL`。
3. 测试发信：

```bash
python watcher.py --test-email
```

### 4. 打开可视化看板

- Windows：双击 `open_dashboard.cmd`
- Linux / macOS / 通用：

```bash
python dashboard.py
```

默认访问 `http://127.0.0.1:8765`，按厂商分栏、首页严格按时间倒序、右上角支持「立即刷新」（不会吞掉待推送的新邮件）。

### 5. 定时运行

- **Windows 计划任务**（每小时静默运行）：
  ```powershell
  pwsh -ExecutionPolicy Bypass -File .\register_task.ps1
  ```
- **Linux Cron**（海外 VPS 推荐）：
  ```cron
  0 * * * * cd /opt/ai-model-watcher && /usr/bin/python3 watcher.py >> cron.log 2>&1
  ```
- **Antigravity Remote Agents 云端托管**：参见 [CLOUD_SETUP.md](./CLOUD_SETUP.md)。

---

## 协议

本项目采用 [MITNC-1.0](LICENSE)（MIT + NO CLAUDE License，source-available 协议）。

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE)
