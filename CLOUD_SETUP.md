# 迁移到 Antigravity Remote Agents（云端）指南

本地会话无法直接访问或写入你的 Antigravity Web 云端容器，但这套监控已是纯 Python 标准库（Linux `python3` 直接可跑），按以下 3 步就能迁上云端。

## 方式 A：直接上传文件（最快，1 分钟）

1. 打开 `https://antigravity.google.com`，进入 **Remote Agents** 新建一个项目。
2. 直接上传以下两个文件（上传后会自动放在云端 `/home/antigravity/upload/` 目录）：
   - `watcher.py`（必须）
   - `state.json`（可选，带上可保留当前 76 条活跃记录和中文标题，避免重新初始化）

## 方式 B：关联 GitHub 私有仓库（推荐长期维护）

1. 将本目录推到你的 GitHub 私有仓库（建议 `.gitignore` 忽略 `.env`、`watcher.log`、`.watcher.lock`、`pending_*.json`）。
2. 在 Remote Agents 项目设置中通过 OAuth 绑定该私有仓库。

---

## 在云端创建每小时定时任务

在 Remote Agents 对话框输入 `/automation`（或直接把下面提示词发给云端助手）：

- **频率**：`Hourly`（整点 `0 * * * *`，时区 `Asia/Shanghai`）
- **任务指令（直接复制粘贴；如用 GitHub 仓库请把路径改为仓库目录）**：

```text
你是 OpenAI、Anthropic、Google、DeepSeek、Qwen（通义千问）与字节跳动（ByteDance Seed）的新模型与技术报告监控助手。请按以下最短步骤执行：

1. 检查脚本路径：优先使用 `/home/antigravity/upload/watcher.py`（如在仓库目录则用对应路径），若同目录尚无 `state.json`，先执行一次 `python3 <watcher.py> --init` 建立基线并结束。
2. 执行检查（内置 30 天遗忘机制）：
   `python3 <watcher.py> --check-json`
3. 解析返回的 JSON：
   - 若 `new_count` 为 0（或 `skipped` 为 true）：不要发邮件，仅回复一行 `无新模型或技术报告（checked_at，活跃 total_items 条，本轮遗忘 forgotten_count 条）` 并结束。
   - 若 `new_count > 0`：
     a. 读取同目录 `pending_alert.json` 与 `latest_alert.html`。
     b. 将每条非中文新标题译为准确自然的中文（保留模型型号），写入同目录 `pending_zh.json`（格式 `{"<item_id>": "<中文标题>"}`），并执行 `python3 <watcher.py> --apply-zh <pending_zh.json>`。
     c. 更新 `latest_alert.html`：主标题用中文（下方保留浅色英文原名），每条补一句精炼中文看点，保持纯内联 CSS 卡片风格（禁止 `<style>` 标签）。
     d. 通过 Gmail 发送至 `<你的邮箱地址>`：`gmail mutate send --to "<你的邮箱地址>" --subject "<JSON 中的 subject>" --html --body-file "<latest_alert.html>"`。若受限则改用 `gmail mutate create-draft`。
     e. 仅在发送成功后执行 `python3 <watcher.py> --mark-seen`。
```

## 上线检查清单

1. 在 Remote Agents 里确认 **Gmail 插件**已连接并允许 `gmail mutate send`。
2. 先让云端任务测试运行 1 次确认无报错、能访问 16 个信源。
3. 云端启用成功后，回到本地桌面端把 **`AI 新模型与技术报告 · 每小时监控`** 关闭，避免两边重复发邮件。
