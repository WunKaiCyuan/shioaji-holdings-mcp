# shioaji-holdings-mcp API 文件

Dec 16, 2026 · @温凱全

shioaji-holdings-mcp 是一支 MCP server，主要給 AI 助理（例如 Claude）呼叫，不是給人直接操作的 API。v0.1 提供 6 個唯讀工具，透過 Streamable HTTP 並以 OAuth 驗證。功能介紹請見[軟體介紹](軟體介紹.md)，部署請見[部署文件](部署文件.md)。

## 端點與驗證

所有工具都在同一個 MCP 端點上，以 Streamable HTTP 傳輸，未驗證的請求一律回 `401`。以下為 v0.1 的設計規格，平台確定後補上實際網址。

| 項目 | 值 |
| --- | --- |
| MCP 端點 | `https://<app-name>/mcp` |
| 傳輸 | Streamable HTTP（JSON-RPC 2.0） |
| 驗證 | OAuth 2.1，授權碼 + PKCE（S256），單一使用者 |
| 受保護資源 metadata | `/.well-known/oauth-protected-resource` |
| 授權伺服器 metadata | `/.well-known/oauth-authorization-server` |
| 用戶端註冊 | `/register`（Dynamic Client Registration） |
| 授權頁 | `/authorize`（密碼 + TOTP 驗證碼） |
| 換發 token | `/token`（`application/x-www-form-urlencoded`） |
| 允許的 redirect URI | `https://claude.ai/api/mcp/auth_callback` |
| 允許的來源 IP（`/mcp`） | `160.79.104.0/21`（Anthropic） |

連線流程：

1. Claude 呼叫 `/mcp`，收到 `401` 與 `WWW-Authenticate: Bearer resource_metadata="…/.well-known/oauth-protected-resource"`
2. Claude 讀取 metadata，向 `/register` 註冊後，在你的瀏覽器開啟 `/authorize`
3. 你輸入密碼與 TOTP 驗證碼，授權頁導回 claude.ai 並帶上授權碼
4. Claude 以授權碼與 PKCE verifier 向 `/token` 換取 access token 與 refresh token
5. 之後每次呼叫 `/mcp` 都帶 `Authorization: Bearer <access token>`

## 共通規格

| 項目 | 規格 |
| --- | --- |
| 工具類型 | 全部唯讀，標記 `readOnlyHint: true`；沒有任何下單、改單、刪單工具 |
| `unit` 參數 | `share` 以股為單位（豐存股、零股，預設）；`common` 以張為單位（整股） |
| 日期格式 | 輸入 `YYYY-MM-DD`；回傳的日期格式依永豐原始資料，`YYYY-MM-DD`、`YYYY/MM/DD`、`YYYYMMDD` 都會被正確篩選 |
| 回傳格式 | JSON 物件；永豐的列舉值轉成字串，例如 `direction: "Buy"` |
| 帳號 | 只顯示券商代號與帳號後 3 碼，例如 `9A95-****543`；不回傳身分證字號 |
| 登入時機 | 第一次呼叫工具時登入並啟用憑證，之後重複使用；斷線時自動重新登入 |
| 金額單位 | 新台幣元 |

以下各工具範例中的數字都是示意資料，不是真實帳戶內容。

## get\_status

確認登入、憑證狀態與使用的證券帳戶。沒有參數。

| 回傳欄位 | 型別 | 說明 |
| --- | --- | --- |
| `logged_in` | boolean | 是否已登入永豐 |
| `simulation` | boolean | 是否為模擬環境 |
| `ca_activated` | boolean | 憑證是否已啟用 |
| `stock_account` | string | 遮罩後的證券帳號 |
| `shioaji_version` | string | Shioaji 版本 |
| `note` | string | 提示文字 |

回應範例：

```json
{
  "logged_in": true,
  "simulation": false,
  "ca_activated": true,
  "stock_account": "9A95-****543",
  "shioaji_version": "1.8.1",
  "note": "這個 server 只有查詢功能，沒有任何下單工具。"
}
```

## list\_holdings

列出目前證券庫存與未實現損益。對應 Shioaji `list_positions`。

| 參數 | 型別 | 必填 | 預設 | 說明 |
| --- | --- | --- | --- | --- |
| `unit` | `share` ｜ `common` | 否 | `share` | 數量單位 |

| 回傳欄位 | 型別 | 說明 |
| --- | --- | --- |
| `unit` | string | 查詢使用的單位 |
| `count` | number | 庫存檔數 |
| `positions[].code` | string | 股票代號 |
| `positions[].quantity` | number | 數量（股或張） |
| `positions[].price` | number | 成本均價 |
| `positions[].last_price` | number | 現價 |
| `positions[].pnl` | number | 未實現損益 |
| `positions[].direction` | string | 買賣別，`Buy` 或 `Sell` |

回應範例：

```json
{
  "unit": "share",
  "count": 1,
  "positions": [
    {"id": 0, "code": "2330", "quantity": 30, "price": 1050.0, "last_price": 1100.0, "direction": "Buy", "pnl": 1500}
  ]
}
```

永豐另外回傳的欄位（例如 `yd_quantity`、`cond`）會原樣保留。

## list\_purchase\_records

查詢目前持有部位的逐筆買進紀錄，依日期由舊到新排序，並附彙總。對應 Shioaji `list_positions` 加上每個部位的 `list_position_detail`。賣掉的部分不會出現。

| 參數 | 型別 | 必填 | 預設 | 說明 |
| --- | --- | --- | --- | --- |
| `code` | string | 否 | 全部 | 股票代號，例如 `2330` |
| `start_date` | `YYYY-MM-DD` | 否 | 不限 | 起始日期（含） |
| `end_date` | `YYYY-MM-DD` | 否 | 不限 | 結束日期（含） |
| `unit` | `share` ｜ `common` | 否 | `share` | 數量單位 |

| 回傳欄位 | 型別 | 說明 |
| --- | --- | --- |
| `filters` | object | 本次使用的篩選條件 |
| `summary.records` | number | 筆數 |
| `summary.total_quantity` | number | 總數量 |
| `summary.total_cost_excl_fee` | number | 各筆數量 × 價格的加總，不含手續費 |
| `summary.total_fee` | number | 手續費合計 |
| `summary.avg_price_excl_fee` | number | 總成本 ÷ 總數量，不含手續費；無紀錄時為 `null` |
| `summary.quantity_unit` | string | `股` 或 `張` |
| `records[].date` | string | 成交日期 |
| `records[].code` | string | 股票代號 |
| `records[].quantity` | number | 數量 |
| `records[].price` | number | 成交均價 |
| `records[].fee` | number | 手續費 |
| `records[].dseq` | string | 委託書號 |
| `records[].direction` | string | 買賣別 |

請求範例（`tools/call` 的 `arguments`）：

```json
{"code": "2330", "start_date": "2026-11-01"}
```

回應範例：

```json
{
  "filters": {"code": "2330", "start_date": "2026-11-01", "end_date": null},
  "summary": {
    "records": 2,
    "total_quantity": 7.0,
    "total_cost_excl_fee": 7622.0,
    "total_fee": 2.0,
    "avg_price_excl_fee": 1088.8571,
    "quantity_unit": "股"
  },
  "records": [
    {"date": "2026-11-06", "code": "2330", "quantity": 4, "price": 1080.5, "fee": 1, "dseq": "X1", "direction": "Buy"},
    {"date": "2026-12-08", "code": "2330", "quantity": 3, "price": 1100.0, "fee": 1, "dseq": "X2", "direction": "Buy"}
  ]
}
```

## list\_realized\_profit\_loss

查詢指定期間賣出的已實現損益。對應 Shioaji `list_profit_loss`。

| 參數 | 型別 | 必填 | 預設 | 說明 |
| --- | --- | --- | --- | --- |
| `begin_date` | `YYYY-MM-DD` | 是 | — | 起始日期 |
| `end_date` | `YYYY-MM-DD` | 是 | — | 結束日期 |
| `unit` | `share` ｜ `common` | 否 | `share` | 數量單位 |

| 回傳欄位 | 型別 | 說明 |
| --- | --- | --- |
| `count` | number | 筆數 |
| `total_pnl` | number | 期間損益合計 |
| `records[]` | array | 逐筆已實現損益，含 `code`、`quantity`、`price`、`pnl` 等永豐回傳欄位 |

請求範例：

```json
{"begin_date": "2026-01-01", "end_date": "2026-12-31"}
```

回應範例（期間內沒有賣出）：

```json
{"count": 0, "total_pnl": 0, "records": []}
```

## list\_settlements

查詢近期 T、T+1、T+2 的交割款。對應 Shioaji `list_settlements`，沒有參數。

| 回傳欄位 | 型別 | 說明 |
| --- | --- | --- |
| `settlements[].date` | string | 交割日期 |
| `settlements[].amount` | number | 交割金額 |
| `settlements[].T` | number | 第幾個交割日（0 = T） |

## get\_bank\_balance

查詢交割銀行帳戶餘額。對應 Shioaji `account_balance`，沒有參數。僅支援永豐銀行、分戶帳與 LINE Bank。

| 回傳欄位 | 型別 | 說明 |
| --- | --- | --- |
| `acc_balance` | number | 餘額 |
| `date` | string | 查詢時間 |
| `status` | string | 查詢狀態 |
| `errmsg` | string | 錯誤訊息，正常時為空字串 |

回應範例：

```json
{"acc_balance": 100000, "date": "2026-12-16 09:05:30", "errmsg": ""}
```

## 錯誤訊息

工具執行失敗時以 MCP 工具錯誤回傳（`isError: true`），訊息為繁體中文；驗證失敗則以 HTTP 狀態碼回應。

| 情況 | 回應 | 處理方式 |
| --- | --- | --- |
| 未帶 token 或 token 失效 | HTTP `401` + `WWW-Authenticate` | Claude 會自動重新整理或要求重新登入 |
| 來源 IP 不在允許範圍 | HTTP `403` | 檢查 App Service 存取限制 |
| 缺少環境變數 | `缺少環境變數 <名稱>，請參考 README 設定。` | 在 App Settings 或 Key Vault 補上該變數 |
| 憑證啟用失敗 | `憑證啟用失敗，請檢查 SJ_CA_PATH 路徑與 SJ_CA_PASSWORD。` | 確認 .pfx 與密碼 |
| 找不到證券帳戶 | `登入成功，但找不到證券帳戶。請確認 API Key 對應的帳戶已簽署證券 API。` | 完成證券 API 簽署 |
| 永豐登入被拒 | 永豐回傳的原始錯誤訊息 | 確認 API Key、Secret 與 IP 白名單 |
