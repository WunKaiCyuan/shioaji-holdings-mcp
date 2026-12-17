# shioaji-holdings-mcp

唯讀 MCP server，讓 Claude 等 AI 助理查詢永豐金證券的庫存與豐存股買進紀錄。

> 開發中（v0.1）：查詢工具、登入驗證（密碼 + 手機驗證碼）與 `/setup` 設定頁已完成；Deploy to Azure 一鍵部署已加入，但還沒在 Azure 上實際部署過，也還沒用真實永豐帳號測試。

## 一鍵部署

[![Deploy to Azure](https://aka.ms/deploytoazurebutton)](https://portal.azure.com/#create/Microsoft.Template/uri/https%3A%2F%2Fraw.githubusercontent.com%2FWunKaiCyuan%2Fshioaji-holdings-mcp%2Fmain%2Fazuredeploy.json)

點按鈕後填 App 名稱和登入密碼即可，詳細步驟請見[部署文件](docs/部署文件.md)。

## 文件

- [軟體介紹](docs/軟體介紹.md)：功能、使用範例、限制與架構
- [API 文件](docs/API文件.md)：每個工具的參數與回傳格式
- [部署文件](docs/部署文件.md)：部署到 Azure App Service 免費方案

## 本機開發

```bash
uv sync
cp .env.example .env               # 設定初始登入密碼
uv run shioaji-holdings-mcp        # 啟動 server：http://localhost:8000/mcp
```

啟動後開啟 http://localhost:8000/setup ，用初始密碼登入，填入永豐金鑰、上傳憑證並綁定手機驗證碼。

測試（不需要永豐帳號）：

```bash
uv run python -I tests/test_tools.py   # 工具邏輯
uv run python -I tests/test_e2e.py     # 設定頁、OAuth 登入與工具呼叫的完整流程
```

## 安全

- 程式裡沒有任何下單、改單、刪單的功能
- 永豐 API Key 請只開「帳務」權限並設定 IP 白名單
- 登入需要密碼加手機驗證碼，連續失敗 5 次會鎖定 15 分鐘
- `.env`、憑證檔與 `data/` 已列在 `.gitignore`，請勿提交

本專案非永豐金證券官方產品。
