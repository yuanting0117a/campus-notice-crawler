# 興大校園情報站與爬蟲

自動整理國立中興大學學生可能用得到的公告、獎助學金、職涯／實習、國際交流、宿舍與系所資訊，並提供 9015／9015A 公車官方時刻表。獎學金來源另納入國立嘉義大學與國立高雄師範大學的獎助學金公告，並以 `school_scope` 區分各校校內限定與校外（不限學校）獎助學金，網站只會把校內限定獎學金顯示給該校學生。

## 網站

https://yuanting0117a.github.io/campus-notice-crawler/

## 整合後的新角色（階段 5）

四個專案綜合在一起後，Personal Life OS 是主殼，本 repo 是**情報模組**：
爬蟲本體與每小時排程留在這裡不搬家，輸出的公開 JSON（`data/*.json`）
供主殼今日頁唯讀顯示最新公告與重要公告；本站保留為免登入的公開入口
（獎學金個人比對、9015 時刻表）。個人比對條件只存在使用者瀏覽器，
不進 repo、不上傳。所有爬取皆為唯讀讀取公開頁面，不登入、不修改校網。
本站是否封存，等主殼情報功能對等驗收後再由使用者決定（清單見主殼
`docs/INTEGRATION.md`）；在此之前不轉址、不退役。

## 蒐集來源

### 校園資訊（國立中興大學）

- 中興大學校級最新公告：https://www.nchu.edu.tw/news/id/index
- 生涯發展中心、實習與就業：https://www.osa.nchu.edu.tw/osa/cdc/sys/modules/tadnews/index.php
- 國際事務處、交換與海外活動：https://oia.nchu.edu.tw/index.php/zh/
- 宿舍公告：https://www.osa.nchu.edu.tw/osa/dorm/sys/
- 電機系公告：https://www.ee.nchu.edu.tw/wb_announcement01.asp?cno=0&pageno=1&url=11
- 教務處選課與學籍：https://oaa.nchu.edu.tw/course-news
- 圖書館活動：https://cal.lib.nchu.edu.tw/
- 自主學習活動：https://selfstudy.nchu.edu.tw/
- 研習暨演講活動：https://psfcost.nchu.edu.tw/registration/index/actlist.jsp

### 獎助學金（三校）

- 國立中興大學學務處獎助學金：https://www.osa.nchu.edu.tw/osa/laa/sys/modules/osa_scholarship/index.html
  （含校內獎助學金、各系所公告與校外獎助學金）
- 國立嘉義大學學務處生活輔導組獎助學金：https://website.ncyu.edu.tw/life/Subject?nodeId=55082
  （含嘉大校內獎助學金與校外獎助學金；另輔以部分學院／系所公告頁）
- 國立高雄師範大學獎助學金系統：https://sso.nknu.edu.tw/OSA/Scholarship/ScholarshipS.aspx
  （輔以高師大校園公告：https://news.nknu.edu.tw/nknu_News/lastNewsList.aspx?cat=CAMPUS ）

### 交通

- 9015／9015A 官方時刻表：https://www.taiwanbus.tw/eBUSPage/
- 台中客運公告：https://www.tcbus.com.tw/
- 台中市公車即時動態：https://citybus.taichung.gov.tw/

## 功能

- 校園新消息：校級公告、學生活動、實習、交換、宿舍與電機系公告；可依公告來源篩選與關鍵字搜尋。
- 我的獎學金：依使用者自行設定的就讀學校、學制、年級、科系及其他條件進行初步比對；個人條件只存在瀏覽器本機（localStorage），不上傳。校內限定獎學金（`school_scope` 為 `nchu`／`ncyu`／`nknu`）只顯示給該校學生，校外獎學金（`external`）顯示給所有人；可開啟「只看可能符合」隱藏已判定不符合／已截止的公告。
- 9015／9015A：讀取官方時刻表，保留路線、方向、發車時間、行駛日、客運業者與備註；官方以圖片公告時直接顯示原始時刻表圖片，避免錯誤轉錄。
- 保留官方來源、詳細頁、報名連結與附件；網站只開啟 http／https／mailto 連結。
- 任一資料檔載入失敗時，網站只降級該分區並顯示提示，其他分頁仍可使用；更新時間以台北時間（Asia/Taipei）顯示。
- GitHub Actions 每小時更新資料並部署網站；來源讀取失敗時盡可能保留前次成功資料（見「Fail-safe 行為」）。

## 本機執行

需求：Python 3.12（或相容版本）。

```bash
pip install -r requirements.txt
python main.py          # 爬取各來源並更新 data/*.json
```

注意：`python main.py` 會實際連線到上述學校與客運業者網站讀取公開頁面。請勿高頻率重複執行；爬蟲本身已內建請求間隔、有限次重試與退避。所有請求皆為唯讀讀取，不會登入或修改任何校網系統。

只想預覽網站（不爬取）時，網站以相對路徑讀取 `./data/*.json`，需比照部署流程組裝 `dist/` 後再開本機伺服器：

```bash
mkdir -p dist/data
cp site/index.html site/favicon.svg dist/
cp data/activities.json data/scholarships_1.json data/scholarships_2.json \
   data/run_status.json data/transit_9015.json dist/data/
python -m http.server 8000 --directory dist
# 開啟 http://localhost:8000/
```

離線檢查（不連網，CI 的 PR 驗證也跑這些）：

```bash
python -m compileall -q .
python -m unittest discover -s tests -v   # 若有 tests/ 目錄
```

## 資料檔案與 Schema

| 檔案 | 內容 |
| --- | --- |
| `data/activities.json` | 校園公告與活動 |
| `data/scholarships_1.json`、`data/scholarships_2.json` | 獎學金資料分片（合併後為完整清單） |
| `data/transit_9015.json` | 9015／9015A 官方時刻表與客運公告 |
| `data/run_status.json` | 最近一次爬取各來源的狀態 |

`activities.json` 與獎學金分片的頂層結構相同：

```json
{
  "schema_version": 1,
  "updated_at": "2026-12-13T00:06:22+00:00",
  "timezone": "Asia/Taipei",
  "policy": "不去重；來源失敗時保留上次成功資料；原文優先於摘要。",
  "sources": [
    { "source": "來源名稱", "status": "ok", "checked_at": "…", "count": 10,
      "records": [ { } ] }
  ]
}
```

- `sources[].status`：`ok`（正常）、`partial`（部分取得）、`empty`（本輪 0 筆）、`error`（抓取失敗）、`stale`（本輪失敗，保留前次成功資料）。
- 公告 record 主要欄位：`source`、`title`、`url`、`full_text`、`summary`、`dates_found`、`registration_links`、`attachments`、`linked_pages`、`last_checked`。
- 獎學金 record 另有：`school_scope`（`nchu`／`ncyu`／`nknu`＝該校在校生限定，`external`＝校外、不限學校）、`deadline_date`（ISO 日期，可能為空＝期限待確認）、`deadline_text`、`eligible_grades`、`eligible_departments`、`categories`、`low_income_condition`、`eligibility_reason`、`official_listing_url`、`detail_url`。
- `transit_9015.json` 主要欄位：`source_url`、`updated_at`、`routes[]`（`route`、`direction`、`trips[]` 含 `time`／`days`／`operator`／`notes`）、`notices[]`（客運公告標題、連結、內文與時刻表圖片）、`timetable_status`（如 `ok`／`image_only`）。
- `run_status.json`：`run_at`（UTC ISO 時間，網站顯示時轉台北時間）與 `events`／`scholarships`／`transit` 各來源的 `status`、`count`、`error`、`warnings`。

欄位可能隨來源新增而擴充；前端對缺少的欄位一律容錯處理，新增欄位不應破壞既有顯示。

## Fail-safe 行為

- 單一來源本輪抓取失敗（`error`）、回傳 0 筆（`empty`）或筆數異常驟降（`partial`）時，保留該來源前次成功資料並在狀態中標示，不讓既有公告／獎學金整批消失。
- 公車時刻表抓不到班次時保留前次成功班表，不以空資料覆蓋。
- 資料檔以原子方式寫入（先寫暫存檔再取代），中途失敗不會留下損壞的 JSON。
- 網站端各資料檔獨立載入：單檔失敗只影響對應分區並顯示錯誤提示，不會整站空白。
- 全部來源皆失敗時，排程工作會以失敗狀態結束（Actions 顯示紅色），避免「看似成功、實則無資料」。

## CI

- `push` 到 `main`、每小時排程與手動觸發：爬取資料、commit `data/` 變更並部署 GitHub Pages。
- `pull_request`：只跑唯讀驗證（Python compileall、網站內嵌 JS `node --check`、離線單元測試），不爬取、不部署。

## 注意

資格比對是依公告文字進行初步整理；未明確的條件會標示待確認。申請資格、班次與異動仍以學校及客運業者最新公告為準。本 repo 未附授權條款；公告內容版權屬各原發布單位，引用請回溯官方來源連結。
