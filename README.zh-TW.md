# Telegram Message Migrator

[English](README.md) | 繁體中文

把 Telegram 的群組、頻道和私訊搬到另一個帳號，照片、檔案和相簿也一起帶走。登入兩個帳號、選好聊天室，剩下的交給它慢慢搬。

直接使用 <https://tgmigrate.com>，或用 Docker [自己架一份](#快速開始)。

![選擇要搬的聊天室](docs/images/select-chats.zh-TW.png)

## 你需要這個工具嗎？

- **只是換號碼，新號碼還沒有 Telegram 帳號：** 不需要。Telegram 本身就能[更改帳號的號碼](https://telegram.org/faq#q-how-do-i-change-my-phone-number)，所有內容都會留著。
- **兩個號碼都有帳號，或想同時保留兩個帳號：** 這就是為你做的。聊天室會複製過去，舊帳號維持原樣。
- **只想留一份備份：** Telegram Desktop 可以[把聊天室匯出成檔案](https://telegram.org/blog/export-and-more)。

## 功能

- **一次搬很多聊天室。** 想選幾個都可以，也能全選。它會一個接一個搬，其中一個失敗不會影響其他的；如果是帳號本身出問題，剩下的聊天室會保留，之後再繼續。
- **自動建立目的地。** 預設會替每個聊天室建立同名的私人群組或頻道，也可以搬到「Saved Messages」或現有的聊天室。
- **轉傳或複製。** 轉傳會標示原本是誰寫的；複製不會有「轉傳自」標籤，並保留回覆關係。複製時還可以在訊息開頭寫上作者和原本的日期。兩種方式都會讓相簿維持為同一組。
- **從中斷的地方繼續。** 之後再搬一次，只會傳送新增的訊息。重新啟動後按「繼續」，就會接著搬剩下的聊天室。
- **搬家紀錄。** 可以查看搬了什麼、哪些訊息沒搬成功和原因，也能匯出清單。
- **即時轉發。** 聊天室有新訊息時自動轉發。
- **用 QR code 或手機號碼登入**，支援兩步驟驗證。
- **英文與繁體中文介面。**

搬不走的有：群組成員、原本的日期（每則訊息顯示的是搬家當天的日期，用複製的方式搬，就能把原本的日期寫進訊息內文）、秘密聊天、聯絡人和設定。

### 為什麼這麼慢

短時間內傳送太多訊息的帳號會被 Telegram 限制。這個工具會在每則訊息之間停一下，每天最多傳送 1,500 則：1,000 則大約需要 75 分鐘，10,000 則大約需要 6 天。它會自己繼續搬，Telegram 要求等待時就等待，如果反覆發生就暫停。即使如此，帳號會不會被限制仍由 Telegram 決定，沒有人能保證不會。

## 快速開始

需要 Docker，以及一組在 <https://my.telegram.org> 免費申請的 API 憑證。

```bash
git clone https://github.com/bolin8017/telegram-message-migrator.git
cd telegram-message-migrator
cp .env.example .env
# 編輯 .env，填入 TELEGRAM_API_ID 和 TELEGRAM_API_HASH
docker compose up -d
# 打開 http://localhost:8000
```

程式只開放給這台電腦連線（`127.0.0.1`）。單人模式沒有自己的登入機制，連得到這個連接埠的人，就能讀取並轉發兩個 Telegram 帳號的訊息。要從別台電腦使用，建議用 SSH tunnel：`ssh -L 8000:localhost:8000 你的伺服器`。

## 隱私

- 訊息只會經過伺服器，不會儲存內容。
- 公開網站會儲存：加密後的登入資料，以及每次搬家的設定和訊息編號，避免重複傳送。
- 在設定頁按「刪除我的所有資料」就會全部刪除。連續 7 天沒有造訪，也會自動刪除。

細節請看英文版的 [Security](README.md#security)。

## 更多資訊

以下文件只有英文版：

- [多人模式](README.md#multi-user-mode)與[正式部署](README.md#production-deployment)
- [開發方式](README.md#development)
- [維運手冊](OPERATIONS.md)
- [回報安全漏洞](SECURITY.md)

## 授權

MIT
