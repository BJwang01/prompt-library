# 安全政策

## 报告安全问题

请不要在公开 Issue、Discussion 或 Pull Request 中披露以下内容：

- API Key、Token、Cookie、密码或其他凭据；
- 可利用的漏洞细节、私密数据、`data/library.db`、馆藏正文或本地环境路径。

请使用本仓库 GitHub 的 **Security → Report a vulnerability** 私下向维护者 [@BJwang01](https://github.com/BJwang01) 报告，并尽量提供：

1. 受影响的版本、文件或接口；
2. 复现步骤及影响范围；
3. 如果可能，给出最小修复建议。

## 密钥与本地数据

本项目不会在仓库中保存 API Key。界面中配置的密钥只保存在本机的 `data/library.db`（已被 `.gitignore` 排除），也可以通过环境变量提供；不要把 `data/`、`library.db`、`.env` 或任何真实密钥上传到 GitHub、Issue、PR 或公开演示中。

维护者会尽快确认报告并在修复后说明影响。请不要对生产或他人系统进行未授权的扫描、利用或数据访问。
