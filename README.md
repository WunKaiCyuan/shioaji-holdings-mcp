# shioaji-holdings-mcp

唯讀 MCP server，讓 Claude 等 AI 助理查詢永豐金證券的庫存與豐存股買進紀錄。

> 開發中（v0.1）：6 個查詢工具已完成，登入驗證、`/setup` 設定頁與 Deploy to Azure 一鍵部署尚未完成。

## 文件

- [軟體介紹](docs/軟體介紹.md)：功能、使用範例、限制與架構
- [API 文件](docs/API文件.md)：每個工具的參數與回傳格式
- [部署文件](docs/部署文件.md)：部署到 Azure App Service 免費方案

## 本機開發

```bash
uv sync
cp .env.example .env               # 填入永豐金鑰與憑證路徑
uv run shioaji-holdings-mcp        # 啟動 HTTP server：http://localhost:8000/mcp
python -I tests/test_tools.py      # 用假資料測試工具邏輯
```

## 安全

- 程式裡沒有任何下單、改單、刪單的功能
- 永豐 API Key 請只開「帳務」權限並設定 IP 白名單
- `.env` 與憑證檔已列在 `.gitignore`，請勿提交

本專案非永豐金證券官方產品。
