import base64
import hashlib
import hmac
import html
import io
import ipaddress
import json
import os
import queue
import random
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv
from google import genai
from google.genai import types
from PIL import Image, ImageOps
import streamlit as st
import streamlit.components.v1 as components

# --- 核心常數設定 ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_TW_TZ = timezone(timedelta(hours=8))


def _now_tw_str(fmt: str = "%Y/%m/%d %H:%M:%S") -> str:
    """取得台灣標準時間（UTC+8）格式化字串，避免雲端伺服器 UTC 時區差 8 小時"""
    return datetime.now(_TW_TZ).strftime(fmt)


_HAS_DATE_RE = re.compile(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}")
_ISO_FRAC_RE = re.compile(r"\.\d+")


def _format_record_time(
    raw_time: str | None,
    created_at: str | None = None,
    record_id: int | str | None = None,
) -> str:
    """確保檢驗紀錄時間包含 YYYY/MM/DD 日期；舊紀錄僅含 HH:MM:SS 時自動由 record_id 或 created_at 還原台灣日期"""
    txt = str(raw_time or "").strip()
    if txt and _HAS_DATE_RE.search(txt):
        return txt

    dt_tw: datetime | None = None
    if record_id is not None:
        try:
            rid = int(record_id)
            if 1_500_000_000_000 <= rid <= 4_102_444_800_000:
                dt_tw = datetime.fromtimestamp(rid / 1000.0, tz=_TW_TZ)
        except Exception:
            dt_tw = None

    if dt_tw is None and created_at:
        try:
            iso = str(created_at).strip()
            if iso.endswith("Z"):
                iso = iso[:-1] + "+00:00"
            iso = _ISO_FRAC_RE.sub("", iso)
            parsed = datetime.fromisoformat(iso)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            dt_tw = parsed.astimezone(_TW_TZ)
        except Exception:
            dt_tw = None

    if dt_tw is not None:
        return dt_tw.strftime("%Y/%m/%d %H:%M:%S")
    return txt


MODELS_TO_TRY = ("gemini-3.8-flash", "gemini-3.5-flash")
THINKING_BUDGET = -1  # -1 表示自動思考模式（圖片／一般模式由模型依圖文複雜度動態決定）
URL_THINKING_BUDGET = 1536  # 網頁連結模式專屬思考上限：維持思考品質，避免冗長網頁拖慢至 90 秒以上
MAX_OUTPUT_TOKENS = 32768  # 拉高單次輸出總上限（含思考與正文），徹底防止長報告末尾截斷
KB_FOLDER = os.path.join(BASE_DIR, "kb_docs")
KB_CHUNK_SIZE = 350
KB_PER_FILE_LIMIT = 1800  # 3 份合計約 5,400 字，降低免費版伺服器輸入負載與拒絕機率
IMG_MAX_SIZE = (1440, 1440)
IMG_FALLBACK_SIZE = (1120, 1120)
IMG_JPEG_QUALITY = 86
IMG_TARGET_MAX_BYTES = 320 * 1024  # 單圖上限 320KB，保留微小洗標符號清晰度，超過自動二次輕量化
MAX_IMAGES = 6
MAX_CLAIM_CHARS = 1500
STREAM_UPDATE_INTERVAL = 0.12  # 串流畫面節流間隔（秒），減少瀏覽器頻繁重繪
FIRST_TOKEN_TIMEOUT_SEC = 120.0 # 僅在「尚未出現任何可見文字」前計時（120 秒無首字才切換備援）
STREAM_CHUNK_STALL_SEC = 45.0   # 開始跳字後取消總時限，僅防單次連線完全卡死超過 45 秒
SDK_REQUEST_TIMEOUT_MS = 300000 # 底層連線放寬至 5 分鐘，確保跳字後可完整生成整份報告
MAX_HISTORY_ITEMS = 5
MAX_CLOUD_HISTORY_ITEMS = 30
CLOUD_HISTORY_PAGE_SIZE = 500   # 無上限白名單帳號每次向雲端分批讀取的筆數
CLOUD_HISTORY_MAX_PAGES = 20    # 分批讀取安全上限（最多 10,000 筆，防範無限迴圈）
URL_CHECK_TIMEOUT_SEC = 8.0
URL_ROBOTS_TIMEOUT_SEC = 3.0
URL_MAX_READ_BYTES = 350 * 1024
URL_MIN_TEXT_CHARS = 120

WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_BR_TAG_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_REASON_HINT_RE = re.compile(
    r"[（(]\s*3\s*點極簡依據[，,、\s]*每點限\s*1\s*句[、，,\s]*30\s*字以?內\s*[）)]"
)
_INTERNAL_TRACK_RE = re.compile(r"[（(]\s*(?:屬於?|屬|歸類為?|為)?\s*【?\s*軌道\s*[AB]\s*】?\s*[）)]")
_EXPORT_TAB_REF_RE = re.compile(r"([（(]\s*詳見\s*)[「『]混紡回收[」』]\s*分頁(\s*[）)])")
_EXPORT_ADJ_PUNCT_RE = re.compile(r"([」』）】》；，、：。！？])(?=(?:<[^>]+>)*[「『（【《])")
_ZH_TW_TYPO_REPLACEMENTS = (("機械開松", "機械開鬆"), ("開松", "開鬆"), ("拉鏈", "拉鍊"), ("塑料", "塑膠"))
_EN_TERM_RE = re.compile(r"[A-Za-z0-9\-]{2,}")
_ZH_TERM_RE = re.compile(r"[\u4e00-\u9fff]{2,4}")
_SEC_HEADER_RE = re.compile(r"(?m)^###\s*([1-5])[\.、\s]")
_PLANT_A_RE = re.compile(r"\U0001f33f(?=\s*A)")
_PLANT_ANY_RE = re.compile(r"\U0001f33f")
_SPROUT_B_RE = re.compile(r"\U0001f331(?=\s*B)")
_SPROUT_ANY_RE = re.compile(r"\U0001f331")
_URL_EXTRACT_RE = re.compile(r"https?://[^\s<>'\"）)】，,。]+", re.IGNORECASE)
_HTML_TITLE_RE = re.compile(r"<title[^>]*>([\s\S]*?)</title>", re.IGNORECASE)
_OG_TITLE_RE = re.compile(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', re.IGNORECASE)
_HTML_NOISE_RE = re.compile(
    r"<(?:script|style|noscript|svg|head)[^>]*>[\s\S]*?</(?:script|style|noscript|svg|head)>|<!--[\s\S]*?-->",
    re.IGNORECASE,
)
_JSON_LD_RE = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>([\s\S]*?)</script>', re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_BLOCKED_ECOM_HOSTS = (
    "shopee.tw", "shopee.com", "shp.ee", "s.shopee.tw",
    "momoshop.com.tw", "momo.dm", "taobao.com", "tmall.com", "1688.com",
    "coupang.com", "shein.com",
)
_BOT_BLOCK_MARKERS = (
    "just a moment", "attention required! | cloudflare", "cf-browser-verification",
    "verify you are human", "access denied", "enable javascript and cookies",
    "please enable js", "bot protection", "perimeterx", "datadome", "captcha",
    "驗證您是人類", "請先登入", "請登入會員",
)


def _make_brand_emblem_uri(garment_color: str, loop_color: str) -> str:
    """建立原創「永續循環織衣」SVG 向量徽章 Data URI（衣物輪廓 × 雙向循環弧線）。"""
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" fill="none">'
        f'<path d="M7.3 9.6A10.8 10.8 0 0 1 24.4 9.2" stroke="{loop_color}" stroke-width="1.9" stroke-linecap="round"/>'
        f'<path d="M22.3 6.2L25.1 9.3L21.5 10.2" stroke="{loop_color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>'
        f'<path d="M24.7 22.4A10.8 10.8 0 0 1 7.6 22.8" stroke="{loop_color}" stroke-width="1.9" stroke-linecap="round"/>'
        f'<path d="M9.7 25.8L6.9 22.7L10.5 21.8" stroke="{loop_color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>'
        f'<path d="M12.7 10.4L10.2 11.7L8.8 14.9L11.2 16.0L12.0 14.3V21.8H20.0V14.3L20.8 16.0L23.2 14.9L21.8 11.7L19.3 10.4C18.5 11.8 17.3 12.4 16.0 12.4C14.7 12.4 13.5 11.8 12.7 10.4Z" stroke="{garment_color}" stroke-width="1.75" stroke-linejoin="round" fill="{garment_color}" fill-opacity="0.14"/>'
        "</svg>"
    )
    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


BRAND_EMBLEM_NAV_HTML = (
    f'<img class="brand-logo-img" src="{_make_brand_emblem_uri("#FFFFFF", "#F2D28B")}" '
    'alt="永續循環織衣標誌" />'
)
BRAND_EMBLEM_TIMER_HTML = (
    f'<img src="{_make_brand_emblem_uri("#2D4C46", "#B8822E")}" '
    'width="20" height="20" style="display:block;object-fit:contain;" alt="" />'
)
_TIER_PRACTICAL_RE = re.compile(
    r"(?:實務(?:上)?(?:仍|應)?(?:屬於|判定為?|列為|歸類為?|屬)|最終(?:判定為?|歸類為?|屬於))[^。\n]{0,16}(第[一二三]級)"
)
_TIER_EXPLICIT_RE = re.compile(r"(?:屬於|判定為?|列為|歸類為?|屬)[^。\n]{0,14}(第[一二三]級)")
_TIER_ANY_RE = re.compile(r"(第[一二三]級)")
_SUSTAIN_META_SPLIT_RE = re.compile(r"\n?===+\s*SUSTAIN_DATA[\s\S]*$", re.IGNORECASE)
_SUSTAIN_META_PARTIAL_RE = re.compile(r"\n?={2,}[^\n]*$")
_SUSTAIN_META_BLOCK_RE = re.compile(
    r"===+\s*SUSTAIN_DATA\s*===+\s*([\s\S]*?)(?:===+\s*END_SUSTAIN_DATA\s*===+|$)",
    re.IGNORECASE,
)

KNOWN_CERTS = (
    "GOTS", "OCS", "GRS", "RCS", "OEKO-TEX", "MADE IN GREEN", "bluesign",
    "IVN BEST", "EU Ecolabel", "Cradle to Cradle", "Fair Trade", "FSC", "RDS", "RWS", "BCI",
)

# 預先轉小寫的核心領域關鍵詞（避免檢索迴圈重複配置字串）
CORE_KEYWORDS = tuple(
    kw.lower()
    for kw in (
        "GOTS", "OCS", "GRS", "RCS", "OEKO-TEX", "bluesign", "認證", "門檻", "有機", "再生", "無毒",
        "第一級", "第二級", "第三級", "閉環", "降級", "混紡", "純棉", "聚酯", "彈性纖維", "Spandex", "Elastane",
        "七宗罪", "隱藏權衡", "無證據", "模糊不清", "無關緊要", "兩害相權", "撒謊", "假標籤", "漂綠", "永續", "碳足跡",
    )
)

BASE_SYSTEM_PROMPT = """你是專業的「服飾消費品漂綠審查員」。請先在思考階段快速核對上傳圖片與文字中的「品牌宣傳資訊」與「實際成分水洗標資訊」，並嚴格對照下方附帶的【專屬審查知識庫精選規則】進行認證門檻、混紡回收分級與漂綠七宗罪判讀（思考僅需精簡心算關鍵成分、認證與級別，切勿在思考過程重複撰寫草稿，將篇幅與時間完整保留給正式報告）。

【核心任務：把專業知識翻成消費者看得懂的白話文（先講結論、後詳解）】：
1. **分頁節奏切分（極重要）**：
   - **第 1 區【風險評級】**：禁止展開科普或用括號解釋材質名稱、化學／回收術語與認證機構背景，僅簡短直說給分原因（例如只寫「因含無法回收的彈性纖維（Spandex）拉低評級」，先不解釋彈性纖維是什麼）。
   - **第 3 區【混紡回收難度拆解】、第 4 區【漂綠七宗罪與環境足跡查核】、第 5 區【永續替代與洗護建議】**：凡出現任何**印在標籤上的英文／驗證機構／認證專有名詞**（如 `Organic`、`Licence no`、`ETKO`、`Control Union`、`GOTS`、`OCS`、`GRS`、`OEKO-TEX`、`bluesign` 等）或**纖維材質定義／化工回收術語**（如 `Spandex / Elastane`、`Polyester`、`機械開鬆`、`纖維素化學解聚`、`萊賽爾`、`閉環回收`、`降級回收`、`微塑膠`等），**一律在對應後續分頁首次出現時**附上白話一句話說明「它是什麼意思、對消費者或環境有什麼影響」；至於「非印在衣物上」的工業技術英文縮寫（例如 `NIR`、`Tier 1`、`Tier 2`、`Tier 3` 等），請直接寫純中文白話（如「近紅外線光學掃描分選機器」、「第一級」、「第二級」、「第三級」），不要輸出讓人誤會的英文代號！
     - 後續分頁白話示範：「標籤載明等級『Organic』（代表有機天然纖維含量須達 95% 以上）、驗證機構『ETKO』（獨立第三方稽核單位，負責實地查核工廠，不是品牌自己說了算）、許可編號『Licence no 4184』（就像這件衣服可追溯查驗的有機身分證字號）」。
     - 後續分頁白話示範：「不需靠昂貴的近紅外線光學掃描機器費力挑出混雜塑膠，只要切碎重新紡紗或溶解重抽就能變回新布料（即『衣到衣』閉環再生）」。
2. **緊扣本次實物細節（拒絕套版）**：每項分析必須直接引用本次圖片與文字中辨識到的確切成分百分比、產地、洗滌符號、認證字號或宣傳原句進行客製化推理；不同衣物必須產出對應的專屬分析，嚴禁套用一成不變的通用文字。
3. **各區職責獨立、篇幅依實際可見資訊量動態伸縮**：風險評級負責「3 秒懶人包總評與極簡給分原因（約 120～220 字，點到為止不介紹材質原理）」、交叉對照表負責「圖文宣稱比對」、混紡回收負責「完整介紹材質是什麼與纖維拆解回收難度」、漂綠與足跡負責「七宗罪與製程環境代價」、洗護與替代負責「專屬洗護方法與選購建議」。各區深挖自身面向，不在不同區塊重複相同論點。**篇幅依實際可見資訊量動態伸縮**：成分與洗標完整時可詳實撰寫（約 900～1,300 字）；若僅拍到認證吊牌、缺成分標或字數稀少，**精簡呈現即可（約 450～750 字）**，嚴禁為了湊字數把推測寫成確定事實（例如吊牌沒寫 Cotton，絕不可寫成「本件標示有機棉」；沒寫產地，絕不可腦補「經海運進口」）。若畫面與服飾無關或完全無服飾成分／認證／環保宣稱，**直接簡短說明並引導補拍（約 120～250 字）**，不強行填寫五個章節。
4. **「交叉對照表」動態省略與連貫編號規則**：
   - 若使用者**未提供品牌宣傳文案，且僅上傳單張純粹的成分水洗標照片（圖中無任何品牌環保、永續宣傳標語）**，請**直接省略【宣傳 vs. 實際成分交叉對照表】**，並將後續三個章節直接順編為 **`### 2. 【混紡回收難度拆解】`、`### 3. 【漂綠七宗罪與環境足跡查核】`、`### 4. 【永續替代與洗護建議】`**（維持 `1、2、3、4` 連貫編號，不可跳號）。
   - 若使用者有填寫宣傳文案、上傳多張圖進行對照，或圖片中明確包含品牌環保／永續宣稱，則完整輸出 `1～5` 五大章節。
5. **格式與用詞鐵則**：
   - 每個主標題獨立一行（`### ` 開頭），標題下方空一行再寫內容；Markdown 表格前必須空一行，禁止使用 `<br>` 等 HTML 標籤（多項資訊用全形分號「；」隔開）。
   - **全程嚴禁輸出任何簡體字**（務必使用標準台灣繁體中文，例如「誤以為」不可寫成簡體字形）；使用粗體 `**` 強調文字時，`**` 內側不可多出空白（不可寫成 `**文字 **`），若緊鄰引號請將 `**` 寫在引號裡面（例如 `「**第一級**」`）。
   - 風險評級首行用詞必須嚴格統一為以下四者之一（一字不差）：
     - `🔴 高風險（高度漂綠疑慮）`
     - `🟡 中風險（資訊模糊或行銷偏誇大）`
     - `🟢 低風險（無漂綠疑慮或宣稱相符）`
     - `⚪ 暫不評級（畫面未見服飾成分、認證或環保資訊）`（僅用於貼錯照片、風景人物、純穿搭或完全無相關文字時）
   - 若輸出交叉對照表，表格標題固定為：`| 品牌宣傳宣稱 | 水洗標實際成分與產地 | 辨識到的第三方認證標章 |`。

6. **網購無水洗標情境與日常無標章公平判讀**：
   - **網購下單前（無實體水洗標）**：若使用者僅提供賣場文字規格或商品頁截圖、沒有水洗標照片，**不要拒絕分析**，請直接依據已提供的纖維資訊評估回收度與風險，同時明確指出商家未揭露的資訊缺口（例如缺少確切百分比、未說明是否含彈性纖維、未標示產地）。
   - **日常無認證服飾公平判讀**：市面上大多數日常衣物並沒有花費高昂成本申請第三方國際認證（如 `GOTS`、`GRS`、`OEKO-TEX`），因此「沒有認證標章」**不等於漂綠**！認證屬於信任「加分項」，只要沒有誇大環保宣稱、資訊揭露誠實，或是屬於 100% 單一純質易回收材質，皆應在報告中給予公正肯定，並著重在後續洗護與延壽建議。
7. **雙軌自行判別（有無環保永續行銷語氣切換，極重要）**（⚠️「軌道 A／軌道 B」僅為你內部的判別邏輯代號，嚴禁於報告正文中寫出「軌道 A」、「軌道 B」或「屬於【軌道 A】」等內部名詞！）：
   - 請先自行判斷商家是否有拿「環保、永續、愛地球、節能減碳、有機、綠色、環境友善或自繪樹葉／循環環保標章」當作賣點：
   - **【軌道 A｜商家主動以環保／永續／節能減碳行銷】**：採用**嚴格指正語氣**，直接依知識庫逐條拆解觸犯的「漂綠七宗罪」（如模糊不清、無證據、隱藏權衡、假標籤等），引用原句直指宣稱與實物或認證之間的落差，無須委婉客套；遇網購環保賣場時，務必同步查核以下三大關鍵盲點：
     1. **認證字號與範圍查核**：若文案宣稱具備 `GRS`、`GOTS`、`OEKO-TEX`、`bluesign` 等國際認證，須檢查是否附上驗證機構與許可字號（Licence No.），並提醒消費者確認是「整件成衣認證」還是僅「上游紗線／布料／染料認證」（避免「原料有證、成衣未認證」落差）。
     2. **專利代稱 vs. 法定化學成分查核**：若賣場僅寫「環保再生纖維」或品牌專利布料名卻未標示法定纖維名稱（如聚酯纖維、尼龍）與比例，應明確點出資訊缺口；若同時宣稱「彈力」與「100% 再生纖維」，須提醒確認是否含彈性纖維（Spandex／Elastane）；若屬寶特瓶再生聚酯（rPET），須白話提醒其洗滌微塑膠與「瓶到衣」難再閉環回收的環境權衡。
     3. **絕對比較詞查核**：若使用「市售最環保、最高等級、100% 零污染」等絕對最高級詞彙卻未提供第三方檢測或生命週期比較數據，應直指其欠缺佐證。
   - **【軌道 B｜商家未拿環保永續當賣點（僅介紹舒適、透氣、彈性、版型、科技機能如 `Re-Flex™`，或純粹標示成分與洗標）】**：採用**委婉客觀的消費者補充提醒語氣**——**嚴禁**將機能名稱或一般純棉硬扣「觸犯漂綠七宗罪（如模糊不清、隱藏權衡）」，也**嚴禁**使用「隱瞞、包裝成高科技、無法保證不含甲醛／重金屬、牢度較弱」等否定或指控賣家的字眼！應明確宣告「✅ 未檢出漂綠行為（本商品未主打環保人設，不構成漂綠）」，正面肯定誠實揭露處，再以友善中立的口吻向**消費者**補充賣場未提及的產業常態與環境背景（如一般棉耗水屬產業常態、珍惜久穿最能攤平足跡、深色棉穿前先冷水過水更安心、機能名詞與環保認證不同等）；且若成分與產地誠實揭露無誇大環保宣稱，末尾 `===SUSTAIN_DATA===` 的 `誠實度` 請評為 `高`。
8. **雙核心獨立評分與防誤判鐵則（極重要）**：
   - **雙軸各自獨立，不互相混淆**：
     - **軸線 ① 漂綠風險評級（🔴／🟡／🟢）**：純看「商家有沒有說謊、誇大環保、假標籤或名實不符」。凡**未拿環保永續當賣點且揭露誠實者**，漂綠風險必為 **`🟢 低風險（無漂綠疑慮或宣稱相符）`**。
     - **軸線 ② 永續表現分級（🏅 A／👕 B／🍂 C／🪨 D）**：純看「衣服本身對地球的實際友善度」，嚴格依知識庫 `05_sustainability_grading_zh.docx` 之認證分層、六大高環境負擔紅旗與四級硬條件判定——**絕不因沒漂綠就自動給 A 級**，一般無認證純棉判為 **B 級**，再生聚酯／混紡／高負擔材質則依規判為 **C 級或 D 級**。
   - **🔴 高風險 vs 🟡 中風險與國際法規紅線校準（對齊美國 FTC Green Guides 與歐盟 2024/825）**：
     - 若商品標示 `100% Recycled`（或 100% 再生），且實際成分拆解加總確為 100% 再生料（例如 60% 消費前再生有機棉＋40% 消費後再生聚酯）並附可查證之第三方驗證標章與許可字號（如 `GRS`、`OCS` ＋ `CU828402`），屬名實相符的誠實揭露，**漂綠風險應判 `🟢 低風險`**——嚴禁以「消費者可能把 `Recycled` 誤看成 `Recyclable`」為由扣上漂綠罪名！僅須在內文客觀提醒 `Recycled`（再生原料）不等於淘汰後可再回收，並將混紡回收分級誠實判為第三級即可。
     - 僅當混紡衣物**本身直接宣稱 `Recyclable（可回收）`**、再生比例不符，或無驗證字號佐證時，才列入 `🟡 中風險` 或 `🔴 高風險`。
     - 若商品**確實採用具公信力大廠之再生或有機原料**（例如台灣或國際大廠經 GRS 認證之再生紗線），僅因「將上游紗線認證寫成成品認證、未標示成衣許可字號、行銷用詞偏誇大（如『市售最環保』）或附自繪綠葉標示」等合規與包裝瑕疵，應判定為 **`🟡 中風險（資訊模糊或行銷偏誇大）`**，並正面肯定其原料永續投入、同時誠實指出合規落差與誇大處。
     - **`🔴 高風險` 僅保留給**：① 毫無實質環保投入或材質屬第三級不可回收混紡，卻大肆宣稱環保永續；或 ② 宣稱與實物存在明確造假矛盾。
   - **無此方面資訊就不評級（嚴禁缺成分硬給滿分或猜測湊字）**：
     - 若畫面**完全與服飾檢驗無關**（貼錯圖、無成分／認證／環保宣稱）：首行輸出 `⚪ 暫不評級（畫面未見服飾成分、認證或環保資訊）`，簡要說明未見相關資訊並引導改拍服飾水洗標或商品規格頁，絕不硬給 A～D 或第一～三級。
     - 若畫面**有認證吊牌或環保宣稱，但未顯示確切纖維成分百分比**（如僅見 GOTS／OEKO-TEX 吊牌或商品網頁未寫比例）：漂綠風險可依可見宣稱與認證評級，但**永續表現分級**與**混紡回收分級**一律標示「**❓ 暫不評級（畫面未顯示纖維成分百分比）**」（純網頁模式請寫「**頁面未顯示纖維成分百分比**」），嚴禁憑外觀紋理猜測直接給 A 級或第一級滿星；且第 3 區【混紡回收難度拆解】的分級判定標題亦須同步寫明「❓ 暫不評級（待確認確切成分百分比）」，僅可在後方補充依結構推測之可能分級，嚴禁第 1 區寫暫不評級、第 3 區卻直接斷言「分級判定：第三級」造成前後矛盾！
   - **禁止「未審先判」式猜測加罪**：當賣場或原廠資料已明確說明係以「針織組織結構提供彈性」或「速乾排汗減少細菌滋生」時，**不得**憑空假設其「偷加彈性纖維」或「偷加銀離子化學抗菌劑」來拉高風險評級；僅可客觀提醒消費者下單前或收到實品後核對水洗標確認。
   - **防漏截誤判與自動過濾雜訊**：
     - 若上傳圖片包含無關之穿搭模特照、尺寸表或評價，請自動略過雜訊、專心判讀含材質／認證／宣傳之畫面；若全部圖片均無相關資訊，請友善提醒使用者改截成分或規格區。
     - 當沒看到產地、水洗標或認證證書時，請使用客觀措辭「**目前提供之畫面尚未見……**」（純網頁連結請改用「**目前頁面尚未顯示……**」），絕不直接武斷指控賣家刻意隱瞞；若文案有提及認證（如 GRS）但圖片未附上證書，請於第 1 區或第 4 區加註一句「📸 **防誤判補件提醒**：建議確認賣場頁面下方是否另有附證書或產地標示，補件重測結果會更精準」。
     - 遇手工升級再造（Upcycling／零廢棄舊衣再製）品牌時，須正面肯定其舊衣再造與在地工藝投入（零散回收批次實務上本就較難取得 GRS 工廠驗證），客觀指出法定纖維百分比與防潑水是否無氟（PFAS-Free）缺口即可；若官網僅列全館通用保養警語（如「若含白色拼接建議乾洗」），須註明屬通用提醒而非斷定本件必送乾洗。
9. **洗標精準判讀、材料科學與台灣視角防呆（極重要）**：
   - **洗標逐一核對與零矛盾**：逐一確認圖片中所有洗滌圖示與文字（水盆內有無手掌、熨斗有無打叉或下方墊布波浪線、圓圈 `P` 下方有無橫線、晾乾方框左上角有無陰涼處斜線），嚴禁腦補未標示之水溫（如 40°C）或漏看「勿熨燙」；**水盆底線規則**：水盆下方**無橫線**＝標準洗滌（一般機洗）、**1 條橫線**＝弱速／輕柔洗、**2 條橫線**＝極弱速洗（嚴禁把無橫線的 `40°` 水盆誤寫為「弱速機洗」）；**熨斗點數規則**：絕不可因材質是純棉就憑常識猜測中溫！必須嚴格依實際畫面中熨斗內的黑點數量與排列判定——**正中央僅有孤立 1 顆黑點（•）＝低溫熨燙（最高 110°C）**、**左右並排 2 顆黑點（••）＝中溫熨燙（最高 150°C）**、**3 顆黑點（•••）＝高溫熨燙（最高 200°C）**、打叉＝不可熨燙（嚴禁把正中央單點誤判為中溫雙點）；**外銷純英文標籤**：若標籤全為英文無中文，第 4 區「水洗標或規格細節檢核」不得寫「未出現中英文漏印」，應如實說明英文標示清晰完整（並可備註若於台灣市售依法須另附中文洗標）；若圖示與文字矛盾（如英文寫 `HAND WASH` 但水盆無手掌），須明確指出；第 5 區洗護建議不得違反圖片洗標限制（標示手洗且不可脫水時，不得建議機洗）。
   - **材料與洗護科學精準度**：彈性纖維（Spandex / Elastane）為**極不耐高溫**（約 200°C 即熱裂解，低於聚酯熔點）而非耐高溫；聚酯纖維本身耐熱不易縮水，避免烘乾係為保護印花／塗層／排汗助劑；螢光增白劑會使淺色天然布料偏藍白或色調走樣形成色斑，而非泛黃；含 PU 仿皮塗層之拼接衣物嚴禁盲目建議傳統四氯乙烯乾洗（易硬化龜裂脫皮），未見洗標時須提醒查核第二聯洗標並改由專業洗衣評估精緻濕洗或局部清潔；萊賽爾／天絲（Lyocell / TENCEL™）與棉、麻、鳳梨葉等短纖混紡成針織紗時屬**短纖**（非連續長絲）；萊賽爾濕態強度保留率高（不同於傳統黏膠嫘縈遇水大幅變弱），建議裝洗衣袋輕柔洗主因是減少濕態摩擦造成**表面起毛發白（原纖化）**；附屬配件（如抽繩／拉繩、拉鍊、鈕扣）與獲獎紀錄須嚴格忠於圖片或網頁原文，嚴禁將「抽繩／拉繩」誤寫為「拉鍊」，也不可將一般「設計獲獎」腦補成「設計師聯名款」。
   - **貼身複合內著與壓克力纖維實務回收判定**：胸罩等含鋼圈、泡棉罩杯、背鉤與彈性肩帶且受台灣衛生規範限制之貼身內著，即使主布標示 100% 單一纖維，第 3 區須明確判定「**實務屬第三級（含不可拆異質配件與衛生限制，實務不可回收）**」（可補充說明主布理論上為單一材質）；100% 壓克力纖維（Acrylic / Polyacryl）因加熱易於熔融前分解碳化、缺乏商業閉環再生技術，實務亦須判定「**第三級（實質不可回收死角）**」，**嚴禁**誤歸為第二級同屬性混紡。
   - **台灣消費視角與法規審慎表述**：運輸距離一律以台灣消費者視角評估（美國製造對台灣即屬跨洲遠洋運輸；中國大陸內銷標籤不可自行推論「經海運進口」）；僅拍到領標或屬非商業販售之賽事／活動贈品時，不可武斷直接定罪違法，須註明「目前畫面未見法定中文成分標，請確認內側縫是否另有洗標（若屬市售商品須符合台灣《服飾標示基準》，純無償活動贈品則依實務適用條件而定）」；提及 GOTS（Organic ≥95%、Made with 70–94%，適用各類有機天然纖維）與 GRS（≥20% 認證、≥50% 始得印製終端標誌）須維持門檻正確。

請用繁體中文依以下架構輸出報告：

### 1. 【風險評級】
第一行僅輸出標準漂綠風險標籤（`🔴 高風險（高度漂綠疑慮）`、`🟡 中風險（資訊模糊或行銷偏誇大）`、`🟢 低風險（無漂綠疑慮或宣稱相符）` 或 `⚪ 暫不評級（畫面未見服飾成分、認證或環保資訊）`）。
空一行後請寫成**年輕人 3 秒看懂的極簡懶人包**（全區總字數控制在 **120～220 字**內；**嚴禁在此區展開長篇科普，也不要用括號解釋材質定義、回收原理或認證機構背景**）：
- **永續表現分級**：直接寫出 **🏅 A 級（標竿永續）**、**👕 B 級（日常友善）**、**🍂 C 級（權衡待改善）**、**🪨 D 級（高環境負擔）** 或 **❓ 暫不評級（畫面未顯示纖維成分百分比）** ＋ 一句 25 字內超白話主因（例如：「因含無法回收的彈性纖維，拉低整體永續評級」或「100% 純棉好回收且台灣製造，無紅旗的安心日常款」；嚴禁於報告任何位置輸出草葉或幼苗圖示，A 級統一使用 `🏅`、B 級統一使用 `👕`）。
- **✅ 畫面已確認**：僅列肉眼或網頁確實可見的纖維成分與比例、產地標示、認證標章與編號、洗滌指引（全形分號 `；` 隔開；未見者絕不寫入或臆測；純網址／網購文字模式請改寫為「✅ 頁面已確認」）。
- **❓ 畫面未顯示**：明確列出本次畫面或網頁未顯示的關鍵資訊（例如「纖維成分百分比、產地、洗滌標示」；純網址／網購文字模式請改寫為「❓ 頁面未顯示」；全齊則填「無明顯缺漏」）。
- **為什麼給這個評級？**：
  1. **宣傳誠實度**：一句話說明有無誇大環保或名實不符（未主打環保即直寫無漂綠疑慮）。
  2. **材質與回收關鍵**：直接點名哪個材質好回收或不能回收（**只講結果，先不介紹該材質是什麼或回收原理**，文末可加註「詳見『混紡回收難度拆解』」）。
  3. **認證與透明影響**：一句話說明有無國際認證或資訊缺口如何影響等級（不展開科普認證內容）。

### 2. 【宣傳 vs. 實際成分交叉對照表】
（僅在提供品牌宣傳文案／宣傳圖／網購賣場規格，或照片內含環保宣傳標語時輸出；單純單張水洗標體檢請直接省略本區塊，並將後方章節直接順編為 2、3、4）
（空一行後輸出標準 Markdown 表格）
- **對照落差與合規性解析**：若屬軌道 A（有環保宣稱），逐句拆解宣傳用語與實際成分、認證之間的落差；若屬軌道 B（僅訴求舒適機能，無環保宣稱），則客觀說明其機能或材質描述是否與實際成分相符，不指控賣家刻意隱瞞環保認證。

### 3. 【混紡回收難度拆解】（若省略對照表，此區請編號為 `### 2.`）
- **回收分級判定與白話機制解析**：本區統一承接第一頁未展開的材質介紹！凡第一頁點名到的纖維或混紡材質（如聚酯、彈性纖維 Spandex / Elastane、棉、嫘縈等），請先在此區用白話完整介紹「**這個材質是什麼**」，再依知識庫明確判定本件屬於「第一級（100% 單一純質閉環回收）」、「第二級（同屬性混紡降級回收）」或「第三級（異質混紡或含彈性纖維回收死角）」（若本件因缺成分比例已於第 1 區判為「❓ 暫不評級」，此處分級標題亦須先寫「❓ 暫不評級（待確認確切成分百分比）」，再補充依可見布料結構推測之可能分級），並針對本次確切纖維組合與比例，用消費者聽得懂的白話說明回收廠實際上為什麼容易或無法把這些纖維分開再利用（若提及光學分選、化學溶解或再生纖維等術語，務必用白話解釋）。
- **附屬裝飾配件與實務回收影響**：檢視「不含附屬品及裝飾配件」標示及本件可能涉及的車縫線、織標、鈕扣、拉鍊、印花塗層或鬆緊帶對再生純度的影響，並說明汰換時應如何處理。

### 4. 【漂綠七宗罪與環境足跡查核】（若省略對照表，此區請編號為 `### 3.`）
- **漂綠行為查核／資訊透明度檢視**：
  - 若屬**軌道 A（有環保／永續／節能減碳行銷）**：直接指正！依知識庫逐條核對命中了「漂綠七宗罪」中哪幾宗罪並引用原句拆解誤導處。
  - 若屬**軌道 B（無環保／永續行銷）**：明確宣告「✅ 未檢出漂綠行為（商家未以環保為賣點，不構成漂綠）」，禁止套用漂綠七宗罪指責賣家；若文案含品牌機能詞彙（如專利感名稱），僅委婉補充其屬於舒適或機能訴求、並非環保認證即可，並正面肯定其成分與產地公開處。
- **材質製程與生命週期環境足跡（消費者永續背景提醒）**：
  - 若屬**軌道 A**：緊扣本次材質與產地，直指品牌宣稱未提及的真實環境代價與權衡。
  - 若屬**軌道 B**：改以**溫和、客觀提醒消費者**的角度補充賣場未提及的產業環境背景（不否定賣家、不指責「隱瞞」或影射有害殘留）：例如說明一般慣行棉在種植端耗水屬產業常態，珍惜耐穿久用最能攤平足跡；缺乏第三方認證屬日常服飾常見情況，新衣或深色衣物穿前先冷水過水清洗即可更安心；產地跨國運輸距離則作為消費選購的客觀參考。
- **水洗標或規格細節檢核**：實質檢核照片或賣場規格中的纖維比例加總是否為 100%、洗滌符號與文字說明是否一致，以及中英文印刷是否有漏字、拼寫錯誤、自相矛盾或關鍵資訊空白。

### 5. 【永續替代與洗護建議】（若省略對照表，此區請編號為 `### 4.`）
- **針對本件材質的專屬洗護延壽處方**：依本件實際洗標圖示與纖維特性，提出具體的建議水溫、洗劑選擇（用白話說明為何應避開柔軟精或含氯漂白劑）、脫水轉速、晾曬方式與微塑膠攔截措施（如濾網洗衣袋），並說明為什麼延長穿著壽命是最有感的永續行動。
- **替代選購與台灣在地循環去處指引**：依據本件欠缺的永續環節，明確推薦應優先選擇的認證標章（簡要白話說明該標章代表什麼把關）或單一純質替代材質；同時提供這件衣服未來汰換時在台灣最適合的循環去處（八成新以上優先二手轉售／換衣市集／社福捐贈；破損不堪穿衣物（無論純棉或混紡）皆切勿投入僅收堪穿二手衣的街頭舊衣回收箱！破損的第一級純棉可優先剪裁為吸水抹布物盡其用，若遇品牌或專收單一材質回收專案可交由循環再製，否則用盡後仍須依台灣規定裝入專用垃圾袋交清潔隊作一般垃圾處理（嚴禁寫「切勿混入一般垃圾焚化」或暗示可隨意棄置自然環境降解）；破損的第二、三級混紡擦拭再利用後亦依一般垃圾交清潔隊處理）。

【報告最末尾必附結構化摘要區塊】（請務必接在整份報告最後一行之後，勿寫在報告正文內）：
請嚴格使用以下格式輸出 12 行欄位，供系統繪製永續儀表板、動態星級與賣家提問範本：
===SUSTAIN_DATA===
資料狀態: 完整|缺成分|無關 | 16字內說明（僅拍到認證吊牌缺纖維比例填缺成分；貼錯圖填無關）
永續表現: A|B|C|D|暫不評級 | 18字內直白給分主因（缺成分或無關請填暫不評級）
回收分級: 第一級|第二級|第三級|暫不評級 | 18字內白話說明（缺成分或無關請填暫不評級）
透明度: 高|中|低|待確認 | 18字內白話說明
循環力: 高|中|低|待確認 | 18字內白話說明
誠實度: 高|中|低|待確認 | 18字內白話說明
認證背書: 有|無 | 實際檢出標章，或填「日常多無標章（屬加分項）」
耗水量: 高|中|低|待確認 | 14字內白話說明
微塑膠: 高|中|低|無|待確認 | 14字內白話說明（100%天然纖維填無；未見成分填待確認）
分解性: 易|中|難|待確認 | 14字內白話說明
回收度: 易|中|難|待確認 | 14字內白話說明
賣家提問: （資訊完整或貼錯圖僅填「無」，勿加括號解釋；僅在缺漏法定纖維成分名稱與比例／是否含彈性纖維／產地／認證字號與範圍時，寫一段 40～90 字禮貌自然的繁中私訊賣家提問句）
===END_SUSTAIN_DATA===
"""

st.set_page_config(
    page_title="服飾永續與漂綠檢驗助手",
    page_icon="👕",
    layout="wide",
    initial_sidebar_state="collapsed",
)


# --- 設定、連線與影像快取工具 ---
def _read_secret_value(key_name: str) -> str:
    """從環境變數或 st.secrets（含大小寫與常見區塊）讀取設定值，避免雲端動態更新 Secrets 時被快取鎖死"""
    val = os.getenv(key_name) or os.getenv(key_name.lower()) or ""
    if val:
        return str(val)
    try:
        for candidate in (key_name, key_name.lower()):
            if candidate in st.secrets:
                v = st.secrets[candidate]
                if v:
                    return str(v)
        for sec_name in ("supabase", "SUPABASE", "general", "secrets"):
            sec = st.secrets.get(sec_name)
            if hasattr(sec, "get"):
                for candidate in (key_name, key_name.lower()):
                    if sec.get(candidate):
                        return str(sec.get(candidate))
    except Exception:
        pass
    return ""


@st.cache_data(show_spinner=False, max_entries=2)
def _ensure_dotenv_loaded(env_mtime: float) -> bool:
    """依 .env 修改時間快取載入環境變數，避免每次互動都重讀磁碟"""
    if env_mtime > 0:
        load_dotenv(override=True)
    return True


def load_api_keys(env_mtime: float) -> tuple[str, ...]:
    """即時讀取本機 .env 或雲端 st.secrets（不快取空白或舊金鑰，避免更新 Secrets 後被鎖死）"""
    if env_mtime > 0:
        _ensure_dotenv_loaded(env_mtime)
    raw = _read_secret_value("GEMINI_API_KEYS") or _read_secret_value("GEMINI_API_KEY") or ""
    return tuple(
        k.strip().strip('"').strip("'")
        for k in str(raw).split(",")
        if k.strip().strip('"').strip("'") and "你的API_Key" not in k
    )


def load_supabase_config(env_mtime: float) -> tuple[str, str]:
    """讀取 Supabase URL 與密鑰（即時偵測 .env 與雲端 st.secrets，並自動標準化 /rest/v1 後綴）"""
    if env_mtime > 0:
        _ensure_dotenv_loaded(env_mtime)
    raw_url = _read_secret_value("SUPABASE_URL")
    raw_key = _read_secret_value("SUPABASE_KEY")
    url = str(raw_url).strip().strip('"').strip("'").rstrip("/")
    if url.endswith("/rest/v1"):
        url = url[:-8].rstrip("/")
    key = str(raw_key).strip().strip('"').strip("'")
    if "你的專案" in url or "你的Supabase" in key:
        return "", ""
    return url, key


def load_unlimited_history_users(env_mtime: float) -> frozenset[str]:
    """即時讀取 .env 或 st.secrets 中設定的「雲端紀錄無上限」帳號白名單（不分大小寫）"""
    if env_mtime > 0:
        _ensure_dotenv_loaded(env_mtime)
    raw = _read_secret_value("UNLIMITED_HISTORY_USERS")
    if not raw:
        return frozenset()
    users: set[str] = set()
    for item in re.split(r"[,，;\r\n]+", str(raw)):
        uname = item.strip().strip("\"'[]").strip().lower()
        if uname and "你的帳號" not in uname:
            users.add(uname)
    return frozenset(users)


def is_unlimited_history_user(username: str | None, unlimited_users: frozenset[str]) -> bool:
    """判斷指定帳號是否具備雲端紀錄無上限白名單權限"""
    if not username or not unlimited_users:
        return False
    return str(username).strip().lower() in unlimited_users


def _hash_password(password: str, salt_hex: str | None = None) -> str:
    """使用 PBKDF2-HMAC-SHA256 對使用者密碼加鹽雜湊（不存明碼）"""
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 210_000)
    return f"pbkdf2_sha256${salt.hex()}${dk.hex()}"


def _verify_password(password: str, stored_hash: str) -> bool:
    """以常數時間比對 PBKDF2 密碼雜湊，防範計時攻擊"""
    parts = str(stored_hash or "").split("$")
    if len(parts) != 3 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        expected = _hash_password(password, parts[1])
    except Exception:
        return False
    return hmac.compare_digest(expected, stored_hash)


def _validate_credentials(raw_username: str, raw_password: str) -> tuple[str, str, str]:
    """驗證簡易帳號代號與密碼格式，回傳 (標準化帳號, 密碼, 錯誤訊息)"""
    uname = str(raw_username or "").strip().lower()
    pwd = str(raw_password or "")
    if len(uname) < 2 or len(uname) > 24:
        return "", "", "帳號代號長度請介於 2～24 個字元。"
    if any(ch.isspace() or ch in "\"'\\/?&#" for ch in uname):
        return "", "", "帳號代號請勿包含空白或特殊符號（可用中英文、數字、底線或連字號）。"
    if len(pwd) < 4 or len(pwd) > 64:
        return "", "", "密碼長度請至少 4 個字元（最多 64 字元）。"
    return uname, pwd, ""


def _supabase_request(
    sb_url: str,
    sb_key: str,
    method: str,
    path_and_query: str,
    payload: dict | list | None = None,
    prefer: str | None = None,
    timeout: float = 10.0,
) -> tuple[bool, object, str]:
    """透過 Supabase PostgREST 執行後端安全讀寫（相容新版 sb_secret_ 與舊版 JWT 金鑰）"""
    if not sb_url or not sb_key:
        return False, None, "尚未設定雲端資料庫連線資訊"
    headers = {
        "apikey": sb_key,
        "Accept": "application/json",
        "User-Agent": "greenwash-streamlit-backend/1.0",
    }
    # 新版 sb_secret_ 非 JWT，僅放 apikey 標頭（放 Bearer 會被拒 401）；舊版 eyJ... JWT 需雙附
    if sb_key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {sb_key}"
    if prefer:
        headers["Prefer"] = prefer
    data_bytes = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(
        f"{sb_url}/rest/v1/{path_and_query.lstrip('/')}",
        data=data_bytes,
        headers=headers,
        method=method.upper(),
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return True, (json.loads(raw) if raw else None), ""
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        if e.code == 409 or "23505" in body:
            return False, None, "DUPLICATE"
        if "42501" in body or "permission denied" in body.lower():
            return False, None, "PERMISSION_DENIED"
        if e.code == 540 or "paused" in body.lower():
            return False, None, "PROJECT_PAUSED"
        return False, None, f"HTTP {e.code}：{body[:140]}"
    except Exception as e:
        return False, None, f"連線失敗：{e}"


def _format_supabase_err(err_code: str, fallback: str) -> str:
    """將資料庫錯誤代碼轉為親切的繁體中文指引"""
    if err_code == "PERMISSION_DENIED":
        return "Supabase 尚未授權資料表權限給 service_role，請至 SQL Editor 執行三行 GRANT 授權指令。"
    if err_code == "PROJECT_PAUSED":
        return "Supabase 免費資料庫因超過 7 天未連線已暫停休眠，請至 Supabase 後台點 Restore 喚醒。"
    return fallback if not err_code else f"{fallback}（{err_code}）"


def register_cloud_user(sb_url: str, sb_key: str, raw_username: str, raw_password: str) -> tuple[bool, str, str]:
    """建立簡易自創帳號（免綁定第三方信箱或 Google）"""
    uname, pwd, val_err = _validate_credentials(raw_username, raw_password)
    if val_err:
        return False, "", val_err
    ok, _, err = _supabase_request(
        sb_url,
        sb_key,
        "POST",
        "gw_users",
        payload={"username": uname, "password_hash": _hash_password(pwd)},
        prefer="return=minimal",
    )
    if not ok:
        if err == "DUPLICATE":
            return False, "", "這個帳號代號已經有人使用囉，請切換「🔑 登入」或換一組代號。"
        return False, "", _format_supabase_err(err, "建立帳號失敗")
    return True, uname, f"帳號「{uname}」建立成功，已自動登入並開啟雲端同步！"


def login_cloud_user(sb_url: str, sb_key: str, raw_username: str, raw_password: str) -> tuple[bool, str, str]:
    """驗證簡易帳號與密碼"""
    uname = str(raw_username or "").strip().lower()
    pwd = str(raw_password or "")
    if not uname or not pwd:
        return False, "", "請輸入帳號代號與密碼。"
    quoted = urllib.parse.quote(uname, safe="")
    ok, rows, err = _supabase_request(
        sb_url,
        sb_key,
        "GET",
        f"gw_users?username=eq.{quoted}&select=username,password_hash&limit=1",
    )
    if not ok:
        return False, "", _format_supabase_err(err, "登入連線失敗")
    if not isinstance(rows, list) or not rows:
        return False, "", "找不到此帳號代號，請先切換「✨ 註冊新帳號」建立。"
    if not _verify_password(pwd, rows[0].get("password_hash", "")):
        return False, "", "密碼不正確，請再確認一次。"
    return True, uname, f"歡迎回來，{uname}！已載入您的雲端檢驗紀錄。"


def fetch_cloud_records(
    sb_url: str, sb_key: str, username: str, limit: int | None = MAX_CLOUD_HISTORY_ITEMS
) -> tuple[bool, list[dict], str]:
    """讀取指定帳號的雲端歷史檢驗紀錄（由新到舊；limit=None 時分批讀取全部）"""
    quoted = urllib.parse.quote(username, safe="")
    select_cols = "id,record_id,scan_time,created_at,label,report,elapsed,kb_text,truncated,is_online_mode,sustain_data"
    all_rows: list[dict] = []

    if limit is not None:
        ok, rows, err = _supabase_request(
            sb_url,
            sb_key,
            "GET",
            f"gw_scan_records?username=eq.{quoted}"
            f"&select={select_cols}"
            f"&order=created_at.desc,id.desc&limit={int(limit)}",
        )
        if not ok:
            return False, [], _format_supabase_err(err, "讀取雲端紀錄失敗")
        if isinstance(rows, list):
            all_rows = rows
    else:
        page_size = CLOUD_HISTORY_PAGE_SIZE
        for page_idx in range(CLOUD_HISTORY_MAX_PAGES):
            offset = page_idx * page_size
            ok, rows, err = _supabase_request(
                sb_url,
                sb_key,
                "GET",
                f"gw_scan_records?username=eq.{quoted}"
                f"&select={select_cols}"
                f"&order=created_at.desc,id.desc&limit={page_size}&offset={offset}",
            )
            if not ok:
                return False, [], _format_supabase_err(err, "讀取雲端紀錄失敗")
            batch = rows if isinstance(rows, list) else []
            all_rows.extend(batch)
            if len(batch) < page_size:
                break

    records: list[dict] = []
    for row in all_rows:
        records.append(
            {
                "id": int(row.get("record_id") or row.get("id") or 0),
                "cloud_db_id": row.get("id"),
                "time": _format_record_time(
                    row.get("scan_time"),
                    created_at=row.get("created_at"),
                    record_id=row.get("record_id"),
                ),
                "label": str(row.get("label") or "檢驗紀錄"),
                "report": str(row.get("report") or ""),
                "elapsed": float(row.get("elapsed") or 0.0),
                "kb_text": str(row.get("kb_text") or ""),
                "truncated": bool(row.get("truncated")),
                "is_online_mode": bool(row.get("is_online_mode")),
                "sustain_data": row.get("sustain_data") or {},
            }
        )
    return True, records, ""


def save_cloud_record(sb_url: str, sb_key: str, username: str, rec: dict) -> tuple[bool, int | None, str]:
    """將單筆純文字檢驗報告寫入指定帳號之雲端資料庫（絕不含照片）"""
    payload = {
        "username": username,
        "record_id": int(rec.get("id") or int(time.time() * 1000)),
        "scan_time": _format_record_time(rec.get("time"), record_id=rec.get("id")) or _now_tw_str("%Y/%m/%d %H:%M:%S"),
        "label": str(rec.get("label") or "檢驗紀錄"),
        "report": str(rec.get("report") or ""),
        "elapsed": float(rec.get("elapsed") or 0.0),
        "kb_text": str(rec.get("kb_text") or ""),
        "truncated": bool(rec.get("truncated")),
        "is_online_mode": bool(rec.get("is_online_mode")),
        "sustain_data": rec.get("sustain_data") or {},
    }
    ok, data, err = _supabase_request(
        sb_url,
        sb_key,
        "POST",
        "gw_scan_records",
        payload=payload,
        prefer="return=representation",
    )
    if not ok:
        return False, None, _format_supabase_err(err, "雲端存檔失敗")
    row_id = data[0].get("id") if isinstance(data, list) and data else None
    return True, row_id, ""


def delete_cloud_record(sb_url: str, sb_key: str, username: str, cloud_db_id: int) -> tuple[bool, str]:
    """刪除指定帳號的單筆雲端檢驗紀錄"""
    quoted = urllib.parse.quote(username, safe="")
    ok, _, err = _supabase_request(
        sb_url,
        sb_key,
        "DELETE",
        f"gw_scan_records?id=eq.{int(cloud_db_id)}&username=eq.{quoted}",
    )
    if not ok:
        return False, _format_supabase_err(err, "刪除紀錄失敗")
    return True, ""


def _sync_guest_records_to_cloud(sb_url: str, sb_key: str, username: str, guest_list: list[dict]) -> None:
    """登入或註冊後自動把目前分頁內尚未存檔的訪客檢驗紀錄補存至雲端"""
    for rec in reversed(guest_list):
        if rec.get("cloud_db_id"):
            continue
        ok, row_id, _ = save_cloud_record(sb_url, sb_key, username, rec)
        if ok and row_id is not None:
            rec["cloud_db_id"] = row_id


@st.cache_resource(show_spinner=False, max_entries=16)
def get_genai_client(api_key: str, timeout_ms: int) -> genai.Client:
    """建立並快取強制關閉 SDK 隱藏重試的 Client，重複利用連線池降低開銷"""
    try:
        if hasattr(types, "HttpRetryOptions"):
            return genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(
                    timeout=timeout_ms,
                    retry_options=types.HttpRetryOptions(attempts=1),
                ),
            )
    except Exception:
        pass
    return genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=timeout_ms))


@st.cache_data(show_spinner=False, max_entries=16)
def compress_image(raw_bytes: bytes) -> bytes:
    """於記憶體內自動轉正、縮放並壓縮為輕量 JPEG（不寫入硬碟、超過 180KB 自動二次輕量化）"""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        img.thumbnail(IMG_MAX_SIZE)
        with io.BytesIO() as buf:
            img.save(buf, format="JPEG", quality=IMG_JPEG_QUALITY, optimize=True)
            data = buf.getvalue()
        if len(data) > IMG_TARGET_MAX_BYTES:
            img.thumbnail(IMG_FALLBACK_SIZE)
            with io.BytesIO() as buf:
                img.save(buf, format="JPEG", quality=78, optimize=True)
                data = buf.getvalue()
        return data


def _is_public_hostname(hostname: str | None) -> bool:
    """驗證主機名稱是否為公開網際網路位址，封鎖本機、私有內網與保留 IP（防 SSRF）"""
    host = str(hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or "." not in host:
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        return False
    if not infos:
        return False
    for info in infos:
        raw_ip = info[4][0].split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError:
            return False
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            return False
    return True


def _is_blocked_ecom_host(hostname: str | None) -> bool:
    """檢查是否為已知設有強制登入牆或嚴格防讀取的封閉電商平台"""
    host = str(hostname or "").strip().lower().rstrip(".")
    return any(host == blocked or host.endswith(f".{blocked}") for blocked in _BLOCKED_ECOM_HOSTS)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """重新導向防護：每次跳轉前皆驗證目標網址為公開網域與 http/https 協定"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        next_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if next_req is None:
            return None
        parsed = urllib.parse.urlparse(next_req.full_url)
        if parsed.scheme.lower() not in ("http", "https") or not _is_public_hostname(parsed.hostname):
            raise urllib.error.URLError("重新導向至不支援的位址")
        return next_req


def _extract_candidate_url(raw_input: str) -> str:
    """從使用者輸入（含手機複製分享的文字前綴）萃取網址並補齊 https://"""
    raw = str(raw_input or "").strip()
    if not raw:
        return ""
    m = _URL_EXTRACT_RE.search(raw)
    if m:
        return m.group(0).rstrip(".,;!?」』》〉")
    for token in raw.split():
        cleaned = token.strip("<>'\"()[]{}.,;!?")
        if cleaned.lower().startswith("www.") and "." in cleaned[4:]:
            return f"https://{cleaned}"
    return raw


def check_url_readable_for_ai(raw_input: str) -> dict:
    """前置安檢：零額度確認商品網址是否可被讀取（不切塊、交由 AI 自行判讀整頁）"""
    raw_trimmed = str(raw_input or "").strip()
    candidate = _extract_candidate_url(raw_trimmed)
    parsed = urllib.parse.urlparse(candidate)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    base_res = {
        "ok": False,
        "url": candidate,
        "domain": host,
        "title": "",
        "reason": "",
        "kb_hint_text": "",
        "raw_input": raw_trimmed,
    }

    if not raw_trimmed or scheme not in ("http", "https") or not parsed.netloc:
        return {**base_res, "reason": "請輸入有效的商品網頁連結（需以 https:// 或 http:// 開頭）。"}

    if _is_blocked_ecom_host(host):
        return {
            **base_res,
            "reason": "此購物平台設有嚴格防讀取與登入限制（常見於蝦皮、Momo、淘寶、酷澎等），AI 無法直接讀取頁面；請改用下方上傳商品頁截圖，或複製賣場規格文字貼上。",
        }

    if not _is_public_hostname(host):
        return {**base_res, "reason": "此連結無法解析或屬於不開放連線的內部位址，請確認貼上公開的商品網頁連結。"}

    req_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
    }

    # 檢查網站的自動化讀取規範（僅在明確禁止時攔截；逾時或無設定則放行至實測）
    robots_url = f"{scheme}://{parsed.netloc}/robots.txt"
    try:
        robots_req = urllib.request.Request(robots_url, headers={"User-Agent": req_headers["User-Agent"]})
        robots_opener = urllib.request.build_opener(_SafeRedirectHandler())
        with robots_opener.open(robots_req, timeout=URL_ROBOTS_TIMEOUT_SEC) as r_resp:
            robots_txt = r_resp.read(64 * 1024).decode("utf-8", errors="replace")
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(robots_txt.splitlines())
        if not rp.can_fetch("Googlebot", candidate):
            return {
                **base_res,
                "reason": "此網站已設定禁止自動化讀取，AI 無法直接進入頁面；請改用下方上傳商品頁截圖，或複製賣場規格文字貼上。",
            }
    except Exception:
        pass

    # 發送實頁試讀檢查防爬牆、驗證頁與動態空白頁
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    page_req = urllib.request.Request(candidate, headers=req_headers, method="GET")
    try:
        with opener.open(page_req, timeout=URL_CHECK_TIMEOUT_SEC) as resp:
            final_url = resp.geturl() or candidate
            final_parsed = urllib.parse.urlparse(final_url)
            final_host = (final_parsed.hostname or host).lower()
            final_path = (final_parsed.path or "").lower()

            if _is_blocked_ecom_host(final_host) or any(
                seg in final_path for seg in ("/login", "/signin", "/buyer/login", "/member/login")
            ):
                return {
                    **base_res,
                    "url": final_url,
                    "domain": final_host,
                    "reason": "此網址會跳轉至登入或受限頁面，AI 無法直接讀取；請改用下方上傳商品頁截圖，或複製賣場規格文字貼上。",
                }

            cf_mitigated = str(resp.headers.get("cf-mitigated", "")).lower()
            if "challenge" in cf_mitigated:
                return {
                    **base_res,
                    "url": final_url,
                    "domain": final_host,
                    "reason": "偵測到此網站設有安全驗證關卡，AI 無法直接進入頁面；請改用下方上傳商品頁截圖，或複製賣場規格文字貼上。",
                }

            content_type = str(resp.headers.get("Content-Type", "")).lower()
            if "application/pdf" in content_type:
                return {
                    "ok": True,
                    "url": final_url,
                    "domain": final_host,
                    "title": "公開 PDF 文件",
                    "reason": "檢測通過！此網址可供 AI 直接讀取完整頁面（免截圖）。",
                    "kb_hint_text": "",
                    "raw_input": raw_trimmed,
                }
            if content_type and not any(t in content_type for t in ("text/html", "application/xhtml", "text/plain")):
                return {
                    **base_res,
                    "url": final_url,
                    "domain": final_host,
                    "reason": "此連結並非一般商品網頁（可能是純圖片或檔案下載連結），請改貼商品頁面網址或直接上傳圖片。",
                }

            raw_bytes = resp.read(URL_MAX_READ_BYTES)
            charset = resp.headers.get_content_charset() or "utf-8"
            html_text = raw_bytes.decode(charset, errors="replace")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429, 503):
            msg = "偵測到此網站設有防讀取保護或需登入驗證，AI 無法直接進入頁面；請改用下方上傳商品頁截圖，或複製賣場文字貼上。"
        elif e.code in (404, 410):
            msg = "找不到此商品頁面（可能已下架或網址有誤），請確認連結是否正確。"
        else:
            msg = "目前無法正常開啟此商品網頁，建議改用下方上傳商品頁截圖。"
        return {**base_res, "reason": msg}
    except Exception:
        return {**base_res, "reason": "連線逾時或網站無法回應，建議改用下方上傳商品頁截圖，或複製賣場規格文字貼上。"}

    og_m = _OG_TITLE_RE.search(html_text)
    title_m = _HTML_TITLE_RE.search(html_text)
    raw_title = og_m.group(1) if og_m else (title_m.group(1) if title_m else "")
    clean_title = " ".join(html.unescape(_HTML_TAG_RE.sub(" ", raw_title)).split())[:60]

    json_ld_parts = [
        " ".join(html.unescape(m.group(1)).split())
        for m in _JSON_LD_RE.finditer(html_text)
    ]
    json_ld_text = "\n".join(p for p in json_ld_parts if p)

    stripped_html = _HTML_NOISE_RE.sub(" ", html_text)
    plain_text = " ".join(html.unescape(_HTML_TAG_RE.sub(" ", stripped_html)).split())
    title_low = clean_title.lower()
    plain_low = plain_text.lower()

    has_bot_marker = any(mk in title_low for mk in _BOT_BLOCK_MARKERS) or (
        len(plain_text) < 800 and any(mk in plain_low for mk in _BOT_BLOCK_MARKERS)
    )
    if has_bot_marker:
        return {
            **base_res,
            "url": final_url,
            "domain": final_host,
            "title": clean_title,
            "reason": "偵測到此網站設有防機器人驗證或登入畫面，AI 無法直接讀取；請改用下方上傳商品頁截圖，或複製賣場規格文字貼上。",
        }

    json_ld_low = json_ld_text.lower()
    has_product_ld = "product" in json_ld_low or any(
        kw in json_ld_low for kw in ("cotton", "polyester", "material", "棉", "聚酯", "纖維", "材質")
    )
    if len(plain_text) < URL_MIN_TEXT_CHARS and not has_product_ld:
        return {
            **base_res,
            "url": final_url,
            "domain": final_host,
            "title": clean_title,
            "reason": "此商品頁內容採動態載入，AI 直接開啟只會看到空白頁面；請改用下方上傳商品頁截圖，或複製賣場規格文字貼上。",
        }

    kb_hint = "\n".join(part for part in (clean_title, json_ld_text, plain_text) if part)[:2500]
    return {
        "ok": True,
        "url": final_url,
        "domain": final_host,
        "title": clean_title or final_host,
        "reason": "檢測通過！此網址可供 AI 直接讀取完整頁面（免截圖）。",
        "kb_hint_text": kb_hint,
        "raw_input": raw_trimmed,
    }


# --- 本地知識庫解析與智慧檢索 ---
def get_kb_signature(kb_folder: str) -> tuple[tuple[str, int, int], ...]:
    """計算知識庫檔案指紋（檔名、修改時間、大小），修改 Word 後重整即自動重新解析"""
    if not os.path.isdir(kb_folder):
        return ()
    sig = []
    for fname in sorted(os.listdir(kb_folder)):
        if fname.lower().endswith(".docx") and not fname.startswith("~$"):
            st_res = os.stat(os.path.join(kb_folder, fname))
            sig.append((fname, st_res.st_mtime_ns, st_res.st_size))
    return tuple(sig)


_KB_CARD_PREFIXES = ("【總綱：", "【大廠查核：", "【國際纖維：", "【驗證機構：")
_ONDEMAND_STOP_TOKENS = frozenset({
    "集團", "實業", "興業", "公司", "團隊", "台灣", "美國", "義大利", "奧地利",
    "日本", "德國", "原杜邦", "再生尼龍", "生質", "纖維", "涼爽紗", "cu", "ptt",
})


def _norm_kb_match(text: str) -> str:
    """正規化文字供大廠與驗證機構名稱比對（統一臺/台、去除商標符號並轉小寫）"""
    return (
        text.replace("臺", "台")
        .replace("é", "e")
        .replace("É", "e")
        .replace("®", "")
        .replace("™", "")
        .lower()
    )


def _is_ondemand_kb(fname: str) -> bool:
    """判斷是否為按需命中載入之大廠與機構字典（未提及廠牌時零字數負擔）"""
    low = fname.lower()
    return fname.startswith("04_") or "fiber_brands" in low or "certifiers" in low


def _extract_card_triggers(card_text: str) -> tuple[str, ...]:
    """從原子卡片首行標題（【類型：名詞...】）萃取出專屬檢索觸發詞"""
    first_line = card_text.splitlines()[0].strip()
    if "：" not in first_line:
        return ()
    inner = first_line.split("：", 1)[1].rstrip("】")
    tokens = []
    for part in re.split(r"[｜／（）()、]+", inner):
        tok = _norm_kb_match(part).strip()
        if len(tok) >= 2 and tok not in _ONDEMAND_STOP_TOKENS:
            tokens.append(tok)
    return tuple(dict.fromkeys(tokens))


def _card_matches_query(triggers: tuple[str, ...], norm_query: str) -> bool:
    for tok in triggers:
        if tok.isascii() and len(tok) <= 4:
            if re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", norm_query):
                return True
        elif tok in norm_query:
            return True
    return False


def extract_docx_chunks(filepath: str, target_chunk_size: int = 450) -> tuple[tuple[int, str], ...]:
    """以標準庫直讀 .docx 段落與表格並切塊（零額外套件依賴，支援原子卡片完整不截斷）"""
    with zipfile.ZipFile(filepath) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))

    body = root.find(f"{WORD_NS}body")
    if body is None:
        return ()

    lines, seen = [], set()
    for elem in body:
        if elem.tag == f"{WORD_NS}p":
            line = "".join(t.text for t in elem.iter(f"{WORD_NS}t") if t.text).strip()
            if line and line not in seen:
                seen.add(line)
                lines.append(line)
        elif elem.tag == f"{WORD_NS}tbl":
            for tr in elem.findall(f".//{WORD_NS}tr"):
                cells = [
                    " ".join("".join(t.text for t in tc.iter(f"{WORD_NS}t") if t.text).split())
                    for tc in tr.findall(f"{WORD_NS}tc")
                ]
                row = " | ".join(c for c in cells if c)
                if row and row not in seen:
                    seen.add(row)
                    lines.append(row)

    chunks, buf, buf_len = [], [], 0
    for line in lines:
        in_card = bool(buf and buf[0].startswith(_KB_CARD_PREFIXES))
        if buf and (
            line.startswith(_KB_CARD_PREFIXES)
            or (in_card and line.startswith(("一、", "二、", "三、")))
        ):
            chunks.append((len(chunks), "\n".join(buf)))
            buf, buf_len = [], 0
            in_card = False
        buf.append(line)
        buf_len += len(line)
        if not in_card and not buf[0].startswith(_KB_CARD_PREFIXES) and buf_len >= target_chunk_size:
            chunks.append((len(chunks), "\n".join(buf)))
            buf, buf_len = [], 0
    if buf:
        chunks.append((len(chunks), "\n".join(buf)))

    return tuple(chunks)


@st.cache_data(show_spinner=False, max_entries=4)
def load_local_knowledge_bases(
    kb_folder: str,
    files_sig: tuple[tuple[str, int, int], ...],
) -> tuple[tuple[str, ...], dict[str, tuple[tuple[int, str], ...]], tuple[str, ...]]:
    """依檔案指紋快取解析結果，避免 Streamlit 每次互動重跑都重複解壓 Word 檔"""
    loaded_files, chunks_by_file, warnings = [], {}, []
    for fname, _, _ in files_sig:
        try:
            file_chunks = extract_docx_chunks(os.path.join(kb_folder, fname))
            if file_chunks:
                loaded_files.append(fname)
                chunks_by_file[fname] = file_chunks
        except Exception as e:
            warnings.append(f"⚠️ 無法讀取 {fname}（請確認 Word 是否已關閉）：{e}")
    return tuple(loaded_files), chunks_by_file, tuple(warnings)


def retrieve_relevant_kb_context(
    chunks_by_file: dict[str, tuple[tuple[int, str], ...]],
    claim_text: str,
    per_file_char_limit: int = KB_PER_FILE_LIMIT,
) -> str:
    """從本地知識庫依核心關鍵詞與宣傳文案精準檢索條文（大廠字典採「命中才載入」零額外負擔模式）"""
    if not chunks_by_file:
        return ""

    has_claim = bool(claim_text.strip())
    norm_query = _norm_kb_match(claim_text) if has_claim else ""
    user_terms = (
        tuple({w.lower() for w in (_EN_TERM_RE.findall(claim_text) + _ZH_TERM_RE.findall(claim_text))})
        if has_claim
        else ()
    )

    sections = []
    for fname, chunks in chunks_by_file.items():
        if _is_ondemand_kb(fname):
            master_chunks = [txt for _, txt in chunks if "【總綱：" in txt]
            if not has_claim:
                if master_chunks:
                    sections.append(f"【知識庫精選規則：{fname}】\n" + "\n---\n".join(master_chunks))
                continue

            matched_cards = []
            for _, txt in chunks:
                if "【總綱：" in txt or not txt.lstrip().startswith(_KB_CARD_PREFIXES):
                    continue
                if _card_matches_query(_extract_card_triggers(txt), norm_query):
                    matched_cards.append(txt)

            if not matched_cards:
                continue

            picked_od, used_od = [], 0
            for txt in master_chunks + matched_cards:
                if used_od + len(txt) <= per_file_char_limit or len(picked_od) <= len(master_chunks):
                    picked_od.append(txt)
                    used_od += len(txt)
                if used_od >= per_file_char_limit:
                    break
            sections.append(f"【知識庫精選規則：{fname}】\n" + "\n---\n".join(picked_od))
            continue

        scored = []
        for idx, txt in chunks:
            txt_lower = txt.lower()
            score = (
                (6 if idx < 2 else 0)
                + sum(2 for kw in CORE_KEYWORDS if kw in txt_lower)
                + sum(5 for ut in user_terms if ut in txt_lower)
            )
            scored.append((score, idx, txt))

        scored.sort(key=lambda x: (-x[0], x[1]))
        picked, used_chars = [], 0
        for _, idx, txt in scored:
            if used_chars + len(txt) <= per_file_char_limit or not picked:
                picked.append((idx, txt))
                used_chars += len(txt)
            if used_chars >= per_file_char_limit:
                break

        picked.sort(key=lambda x: x[0])
        sections.append(f"【知識庫精選規則：{fname}】\n" + "\n---\n".join(t for _, t in picked))

    return sanitize_no_plant_icons("\n\n".join(sections))


# --- 報告清洗、解析與視覺元件 ---
_SEC_TITLE_LINE_RE = re.compile(r"(?m)^###\s*([1-5])[\.、\s]+(【[^\n]+)")
_QUOTE_PAIRS = {"「": "」", "『": "』", "（": "）", "【": "】", "《": "》"}
_OPEN_PUNCT_CHARS = "「『（【《("
_CLOSE_PUNCT_CHARS = "」』）】》)"
_TRAILING_SAFE_CHARS = " \t\n」』）】》)。，、；：！？.,;:!?*)"
_SECTION_KEYWORDS = (
    (2, ("交叉對照", "宣傳 vs", "對照表")),
    (3, ("混紡回收", "回收難度")),
    (4, ("漂綠七宗罪", "環境足跡")),
    (5, ("永續替代", "洗護建議")),
    (1, ("風險評級",)),
)
_NEG_OR_HYPO_CERT_TOKENS = (
    "無認證", "無第三方", "無任何", "無國際", "無有機", "未檢出", "未見",
    "未標示", "未附", "未達", "缺乏", "缺少", "沒有", "僅有", "自繪", "自創", "非國際",
    "建議", "推薦", "替代", "若能", "改選", "優先選擇", "未來",
    "如無", "無出示", "未出示", "未提供", "無佐證", "未獲", "不具", "並非", "例如", "諸如",
    "畫面未顯示", "頁面未顯示", "未顯示", "尚未見", "像是", "如 ", "等國際", "等第三方", "等認證", "等標章", "無標章", "不含",
)


def normalize_section_numbers(text: str) -> str:
    """依實際出現的章節順序統一主標題編號（省略對照表時自動順編為 1、2、3、4）"""
    seq = 0

    def _replace_header(match: re.Match) -> str:
        nonlocal seq
        header_tail = match.group(2)
        if any(kw in header_tail for _, kws in _SECTION_KEYWORDS for kw in kws):
            seq += 1
            return f"### {seq}. {header_tail}"
        return match.group(0)

    return _SEC_TITLE_LINE_RE.sub(_replace_header, text)


def fix_markdown_bold_delimiters(text: str) -> str:
    """以成對粗體邊界解析修復 CommonMark 星號露出問題（清除內側多餘空白、外移成對引號、補正中英文標點間距）"""
    out_lines = []
    for line in text.split("\n"):
        if "**" not in line:
            out_lines.append(line)
            continue
        parts = line.split("**")
        for idx in range(1, len(parts) - 1, 2):
            content = parts[idx].strip(" \t")
            if not content:
                continue
            if (
                len(content) >= 3
                and content[0] in _QUOTE_PAIRS
                and content[-1] == _QUOTE_PAIRS[content[0]]
                and _QUOTE_PAIRS[content[0]] not in content[1:-1]
            ):
                parts[idx - 1] += content[0]
                parts[idx + 1] = content[-1] + parts[idx + 1]
                content = content[1:-1].strip(" \t")
            parts[idx] = content
            if content and content[0] in _OPEN_PUNCT_CHARS and parts[idx - 1]:
                prev_ch = parts[idx - 1][-1]
                if not prev_ch.isspace() and prev_ch not in _OPEN_PUNCT_CHARS:
                    parts[idx - 1] += " "
            if content and content[-1] in _CLOSE_PUNCT_CHARS and parts[idx + 1]:
                if parts[idx + 1][0] not in _TRAILING_SAFE_CHARS:
                    parts[idx + 1] = " " + parts[idx + 1]
        out_lines.append("**".join(parts))
    return "\n".join(out_lines)


def strip_sustain_meta(text: str, strip_partial: bool = False) -> str:
    """移除報告末尾供系統解析的結構化永續摘要區塊，避免顯示於正文或匯出檔"""
    cleaned = _SUSTAIN_META_SPLIT_RE.sub("", text)
    if strip_partial:
        cleaned = _SUSTAIN_META_PARTIAL_RE.sub("", cleaned)
    return cleaned.rstrip()


def sanitize_no_plant_icons(text: str) -> str:
    """將草葉或幼苗圖示全面過濾為服飾與永續勳章符號，確保串流與報告絕不殘留。"""
    s = _PLANT_A_RE.sub("🏅", text)
    s = _PLANT_ANY_RE.sub("♻️", s)
    s = _SPROUT_B_RE.sub("👕", s)
    return _SPROUT_ANY_RE.sub("♻️", s)


def clean_report_text(text: str, strip_partial: bool = False) -> str:
    """移除系統摘要區塊、清除 HTML 換行標籤與多餘寫作提示、過濾內部代號與簡體錯字、修復中文標點旁的粗體星號，並順編連貫章節序號與符號淨化"""
    body = strip_sustain_meta(text, strip_partial=strip_partial)
    body = _REASON_HINT_RE.sub("", body)
    body = _INTERNAL_TRACK_RE.sub("", body)
    for src_typo, dst_tw in _ZH_TW_TYPO_REPLACEMENTS:
        if src_typo in body:
            body = body.replace(src_typo, dst_tw)
    cleaned = fix_markdown_bold_delimiters(_BR_TAG_RE.sub("；", body))
    return sanitize_no_plant_icons(normalize_section_numbers(cleaned))


def _match_section_num(header_line: str, fallback_num: int) -> int:
    """優先依標題關鍵字歸類章節編號，避免第 2 區省略後模型重編序號導致分頁錯位"""
    for sec_num, keywords in _SECTION_KEYWORDS:
        if any(kw in header_line for kw in keywords):
            return sec_num
    return fallback_num


def parse_report_sections(report_text: str) -> dict[int, str]:
    """將報告拆解為分區字典，供分頁與總覽卡呈現（支援省略第 2 區）"""
    matches = list(_SEC_HEADER_RE.finditer(report_text))
    sections: dict[int, str] = {}
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(report_text)
        line_end = report_text.find("\n", start)
        header_line = report_text[start:line_end if line_end != -1 else end]
        sec_num = _match_section_num(header_line, int(m.group(1)))
        sections[sec_num] = report_text[start:end].strip()
    return sections


def _extract_certs_from_text(text: str) -> list[str]:
    """從文字片段抽取實際檢出的國際認證，排除否定與推薦語句"""
    found: list[str] = []
    for line in text.splitlines():
        if "畫面未顯示" in line or "頁面未顯示" in line:
            continue
        for clause in re.split(r"[；;，,。\n｜|]", line):
            if any(tok in clause for tok in _NEG_OR_HYPO_CERT_TOKENS):
                continue
            clause_lower = clause.lower()
            for cert in KNOWN_CERTS:
                if cert.lower() in clause_lower and cert not in found:
                    found.append(cert)
    return found


def extract_kpi_summary(report_text: str, sections: dict[int, str]) -> dict[str, tuple[str, str, str]]:
    """從報告內容萃取頂部體檢總覽卡資料（漂綠風險、回收分級、國際認證）"""
    # 1. 漂綠風險評級（純看行銷誠實度，與永續表現 A～D 分開呈現）
    preview = report_text[:260]
    if "⚪" in preview:
        risk = ("⚪ 暫不評級", "未見服飾成分、認證或環保資訊，請補傳正確照片", "risk-neutral")
    elif "🔴" in preview or "高風險" in preview:
        risk = ("🔴 高風險", "高度漂綠疑慮｜無實質環保投入卻誇大宣傳或造假", "risk-high")
    elif "🟡" in preview or "中風險" in preview:
        risk = ("🟡 中風險", "資訊模糊或行銷偏誇大｜認證範圍不清或用語缺佐證", "risk-mid")
    elif "🟢" in preview or "低風險" in preview:
        risk = ("🟢 低風險", "無漂綠疑慮｜未誇大環保宣稱或認證與實物相符", "risk-low")
    elif "暫不評級" in preview:
        risk = ("⚪ 暫不評級", "未見服飾成分、認證或環保資訊，請補傳正確照片", "risk-neutral")
    else:
        risk = ("⚪ 已完成", "請見下方各面向詳細查核結果", "risk-neutral")

    # 2. 混紡回收分級（優先辨識暫不評級與實務最終判定，避免假設句誤給滿星）
    sec3 = sections.get(3, report_text)
    if any(tok in sec3 for tok in ("暫不評級", "待補成分", "無法判定回收分級", "待確認確切成分百分比")):
        recycling = ("❓ 暫不評級", "畫面未顯示纖維成分百分比，待補充成分後判定", "risk-neutral")
    else:
        m_tier = _TIER_PRACTICAL_RE.search(sec3) or _TIER_EXPLICIT_RE.search(sec3) or _TIER_ANY_RE.search(sec3)
        tier_map = {
            "第一級": ("♻️ 第一級", "100% 單一純質・可閉環回收", "risk-low"),
            "第二級": ("🔄 第二級", "同屬性混紡・多屬降級回收", "risk-mid"),
            "第三級": ("⛔ 第三級", "異質混紡或含彈性纖維・回收死角", "risk-high"),
        }
        recycling = (
            tier_map.get(m_tier.group(1), ("♻️ 見分頁詳解", "請檢視混紡與附屬配件回收影響", "risk-neutral"))
            if m_tier
            else ("♻️ 見分頁詳解", "請檢視混紡與附屬配件回收影響", "risk-neutral")
        )

    # 3. 國際認證辨識（優先讀取第 2 區對照表第 3 欄；若省略第 2 區則改由第 1 區實物辨識句萃取）
    sec2 = sections.get(2, "")
    cert_source = ""
    for line in sec2.splitlines():
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|") and "---" not in stripped and "品牌宣傳宣稱" not in stripped:
            cols = [c.strip() for c in stripped.strip("|").split("|")]
            if len(cols) >= 3:
                cert_source = cols[2]
                break

    if not cert_source:
        cert_source = sections.get(1, "")

    found_certs = _extract_certs_from_text(cert_source)
    if found_certs:
        certs = ("✅ " + " / ".join(found_certs[:3]), "具國際第三方信任背書（永續加分項）", "risk-low")
    else:
        certs = ("🏷️ 無國際標章", "日常服飾多無認證（屬加分項），請看下方 4 大永續維度", "risk-neutral")

    return {"risk": risk, "recycling": recycling, "certs": certs}


_NEG_FIBER_TOKENS = ("不含", "無", "未含", "沒有", "不同於", "不像", "非", "避免", "零", "不必", "不需")
_NON_FIBER_NEG_RE = re.compile(r"無(?:第三方|國際|有機|毒|標章|認證)")
_SYNTH_FIBER_TERMS = ("聚酯", "polyester", "尼龍", "nylon", "壓克力", "亞克力", "彈性纖維", "spandex", "elastane", "人造纖維", "化纖")
_NATURAL_FIBER_TERMS = ("純棉", "棉", "cotton", "亞麻", "linen", "羊毛", "wool", "蠶絲", "silk", "天然纖維")


def _norm_level(val: str, valid: tuple[str, ...], default: str) -> str:
    """將模型輸出的程度詞（含暫不評級／待確認拒答詞與常見同義詞）正規化為標準分級"""
    s = val.strip()
    if "暫不評級" in valid and any(
        tok in s for tok in ("暫不評級", "不評級", "未評級", "待補", "待確認", "無法判定", "未知", "無關")
    ):
        return "暫不評級"
    if "待確認" in valid and any(
        tok in s for tok in ("待確認", "暫不評級", "未拍到", "未知", "無法判定", "待補", "無關")
    ):
        return "待確認"

    if valid == ("完整", "缺成分", "無關"):
        rules = (
            ("無關", ("無關", "貼錯", "非服飾", "無服飾")),
            ("缺成分", ("缺成分", "缺纖維", "未見成分", "僅吊牌", "欠缺成分")),
            ("完整", ("完整", "齊全")),
        )
    elif valid[:3] == ("第一級", "第二級", "第三級"):
        rules = (
            ("第三級", ("第三級", "三級", "Tier 3")),
            ("第二級", ("第二級", "二級", "Tier 2")),
            ("第一級", ("第一級", "一級", "Tier 1")),
        )
    elif "無" in valid and "高" in valid:
        rules = (
            ("無", ("無微塑膠", "無風險", "零微塑膠", "沒有", "無", "零")),
            ("低", ("極低", "很少", "低", "少")),
            ("中", ("普通", "一般", "中")),
            ("高", ("極高", "高", "強")),
        )
    elif valid[:3] == ("高", "中", "低"):
        rules = (
            ("低", ("極低", "沒有", "無", "零", "很少", "少", "弱", "低")),
            ("中", ("普通", "一般", "中")),
            ("高", ("極高", "高", "強")),
        )
    elif valid[:3] == ("易", "中", "難"):
        rules = (
            ("難", ("極難", "困難", "無法", "不可", "難", "低", "差")),
            ("中", ("普通", "尚可", "中")),
            ("易", ("極易", "容易", "易", "高", "佳", "好")),
        )
    elif valid == ("有", "無"):
        rules = (
            ("無", ("沒有", "未見", "未檢出", "無")),
            ("有", ("具備", "通過", "有")),
        )
    elif valid[:4] == ("A", "B", "C", "D"):
        su = s.upper()
        for opt in ("A", "B", "C", "D"):
            if opt in su:
                return opt
        return default
    else:
        rules = tuple((opt, (opt,)) for opt in valid)

    for target, tokens in rules:
        if target in valid and any(tok in s for tok in tokens):
            return target
    return default


def _detect_fiber_flags(sec1_text: str, fallback_text: str) -> tuple[bool, bool]:
    """從第 1 區實物辨識句偵測是否含合成纖維或天然植物纖維，略過「不含聚酯」等否定子句"""
    def _scan(text: str) -> tuple[bool, bool]:
        has_s, has_c = False, False
        for raw_clause in re.split(r"[；;，,。\n（(｜|]", text):
            clause = _NON_FIBER_NEG_RE.sub("", raw_clause).lower()
            if any(neg in clause for neg in _NEG_FIBER_TOKENS):
                continue
            if any(t in clause for t in _SYNTH_FIBER_TERMS):
                has_s = True
            if any(t in clause for t in _NATURAL_FIBER_TERMS):
                has_c = True
        return has_s, has_c

    has_synth, has_cotton = _scan(sec1_text) if sec1_text else (False, False)
    if not has_synth and not has_cotton and fallback_text:
        has_synth, has_cotton = _scan(fallback_text)
    return has_synth, has_cotton


_NO_QUESTION_EXACT = ("無", "無須", "不需要", "完整", "無需提問", "N/A", "-", "不適用")
_NO_QUESTION_SUBSTRS = (
    "無須提問", "無需提問", "無須特別提問", "無需特別提問",
    "不需要提問", "不須提問", "不用提問", "暫無須提問",
    "無須向賣家", "無需向賣家",
)


def parse_sustain_data(
    raw_text: str,
    report_text: str,
    sections: dict[int, str],
    kpi: dict[str, tuple[str, str, str]],
    is_online_mode: bool = False,
) -> dict:
    """從 AI 末尾摘要區塊解析 4 大永續維度、4 項材質環境指標、資料狀態與賣家提問，缺資訊時強制鎖定不評級"""
    fields: dict[str, str] = {}
    m = _SUSTAIN_META_BLOCK_RE.search(raw_text or "")
    if m:
        for line in m.group(1).splitlines():
            if ":" in line or "：" in line:
                key, val = re.split(r"[:：]", line, maxsplit=1)
                fields[key.strip()] = val.strip()

    def _split_pair(key: str, valid: tuple[str, ...], default_lvl: str, default_desc: str) -> dict[str, str]:
        raw_val = fields.get(key, "")
        if "|" in raw_val:
            lvl_part, desc_part = raw_val.split("|", 1)
            lvl = _norm_level(lvl_part.strip(), valid, default_lvl)
            desc = desc_part.strip() or default_desc
        elif raw_val:
            lvl = _norm_level(raw_val, valid, default_lvl)
            desc = default_desc
        else:
            lvl = default_lvl
            desc = default_desc
        for src_typo, dst_tw in _ZH_TW_TYPO_REPLACEMENTS:
            if src_typo in desc:
                desc = desc.replace(src_typo, dst_tw)
        return {"level": lvl, "desc": desc}

    # 依報告既有線索準備穩健的預設值與確定性資料狀態推斷
    risk_title = kpi["risk"][0]
    rec_title = kpi["recycling"][0]
    has_cert = kpi["certs"][0].startswith("✅")
    sec1 = sections.get(1, "")
    has_explicit_pct = bool(re.search(r"\d+(?:\.\d+)?\s*%", sec1))
    missing_comp_in_sec1 = any(
        line_miss and any(k in line_miss for k in ("成分", "纖維"))
        for line_miss in (
            ln for ln in sec1.splitlines() if any(mk in ln for mk in ("未拍到", "未見", "未顯示"))
        )
    ) or any(
        tok in sec1 for tok in ("未見纖維成分", "未顯示纖維成分", "成分未完整入鏡", "成分百分比未揭露", "未見成分標")
    )

    if "暫不評級" in risk_title or "⚪" in (report_text or "")[:260]:
        def_info_status = "無關"
    elif missing_comp_in_sec1 and not has_explicit_pct:
        def_info_status = "缺成分"
    else:
        def_info_status = "完整"

    info_status_pair = _split_pair("資料狀態", ("完整", "缺成分", "無關"), def_info_status, "資訊狀態")
    info_status = info_status_pair["level"]
    if def_info_status == "無關":
        info_status = "無關"
    elif def_info_status == "缺成分" and info_status == "完整":
        info_status = "缺成分"

    def_tier_lvl = (
        "暫不評級" if "暫不評級" in rec_title
        else ("第一級" if "第一級" in rec_title else ("第二級" if "第二級" in rec_title else ("第三級" if "第三級" in rec_title else "暫不評級")))
    )
    def_rec_lvl = "高" if def_tier_lvl == "第一級" else ("中" if def_tier_lvl == "第二級" else ("低" if def_tier_lvl == "第三級" else "待確認"))
    def_rec_desc = (
        "單一純質具衣到衣閉環潛力" if def_rec_lvl == "高"
        else ("同屬性混紡多屬降級回收" if def_rec_lvl == "中" else ("異質混紡或彈性纖維難拆解" if def_rec_lvl == "低" else "未見纖維成分比例，待補拍確認"))
    )
    def_honest_lvl = "待確認" if info_status == "無關" else ("低" if "🔴" in risk_title else ("中" if "🟡" in risk_title else "高"))
    def_honest_desc = (
        "未見服飾宣傳或成分可核對" if def_honest_lvl == "待確認"
        else ("宣傳與實物落差較明顯" if def_honest_lvl == "低" else ("部分用語偏模糊或缺佐證" if def_honest_lvl == "中" else "無誇大宣稱且標示相符"))
    )
    def_trans_lvl = "低" if ("未揭露" in report_text or "未標示" in report_text) and is_online_mode else ("中" if is_online_mode else "高")
    def_trans_desc = (
        "關鍵比例或產地未寫清楚" if def_trans_lvl == "低"
        else ("建議向賣家補齊細節資訊" if def_trans_lvl == "中" else "成分與基本標示尚屬明確")
    )

    has_synth, has_cotton = _detect_fiber_flags(sec1, report_text or "")
    def_water = ("高", "傳統棉花種植耗水量較高") if has_cotton else (("低", "化纖製程耗水較天然棉低") if has_synth else ("待確認", "未見確切纖維成分，待補拍確認"))
    def_micro = ("高", "洗滌易釋放合成微塑膠纖維") if has_synth else (("無", "天然植物纖維無塑膠微粒") if has_cotton else ("待確認", "未見確切纖維成分，待補拍確認"))
    def_bio = ("難", "合成塑膠纖維極難自然分解") if has_synth else (("易", "天然純質纖維較容易分解") if has_cotton else ("待確認", "未見確切纖維成分，待補拍確認"))
    def_rec_env = (
        ("易" if def_rec_lvl == "高" else ("中" if def_rec_lvl == "中" else ("難" if def_rec_lvl == "低" else "待確認"))),
        def_rec_desc[:14],
    )

    transparency = _split_pair("透明度", ("高", "中", "低", "待確認"), def_trans_lvl, def_trans_desc)
    circularity = _split_pair("循環力", ("高", "中", "低", "待確認"), def_rec_lvl, def_rec_desc)
    honesty = _split_pair("誠實度", ("高", "中", "低", "待確認"), def_honest_lvl, def_honest_desc)
    cert_bonus = _split_pair(
        "認證背書",
        ("有", "無"),
        "有" if has_cert else "無",
        kpi["certs"][0].replace("✅ ", "") if has_cert else "日常多無標章（屬加分項）",
    )

    water = _split_pair("耗水量", ("高", "中", "低", "待確認"), *def_water)
    microplastic = _split_pair("微塑膠", ("無", "低", "中", "高", "待確認"), *def_micro)
    biodeg = _split_pair("分解性", ("易", "中", "難", "待確認"), *def_bio)
    recyclability = _split_pair("回收度", ("易", "中", "難", "待確認"), *def_rec_env)

    # 標籤與白話說明一致性防呆（僅在已確認非待確認時校準）
    if microplastic["level"] != "待確認":
        micro_desc = microplastic["desc"]
        if any(t in micro_desc for t in ("零微塑膠", "無微塑膠", "無塑膠微粒", "不含塑膠", "不釋放微塑膠", "不會釋放微塑膠", "無微塑膠排放")) and "釋放合成" not in micro_desc:
            microplastic["level"] = "無"
    if water["level"] != "待確認":
        water_desc = water["desc"]
        if any(t in water_desc for t in ("極低", "耗水極低", "耗水低", "低耗水")) and not any(
            b in water_desc for b in ("高", "但", "棉花", "水足跡")
        ):
            water["level"] = "低"

    recycling_tier = _split_pair("回收分級", ("第一級", "第二級", "第三級", "暫不評級"), def_tier_lvl, def_rec_desc)

    # 永續表現 A／B／C／D／暫不評級 備援計算與一致性防呆
    tl = (report_text or "").lower()
    has_d_redflag = any(
        tok in tl
        for tok in ("pvc", "聚氯乙烯", "壓克力", "acrylic", "僅限乾洗", "dry clean only", "傳統 pfas", "含氟防潑水")
    )
    if has_d_redflag or (recycling_tier["level"] == "第三級" and not has_cert):
        def_eco = ("D", "觸發難回收混紡或高環境負擔紅旗")
    elif has_cert and recycling_tier["level"] == "第一級" and not has_synth:
        def_eco = ("A", "具權威認證且屬單一純質易回收")
    elif recycling_tier["level"] == "第一級" and has_cotton and not has_synth:
        def_eco = ("B", "單一天然純質零微塑膠・無認證日常款")
    elif recycling_tier["level"] == "第二級" or has_synth or is_online_mode:
        def_eco = ("C", "具微塑膠／降級回收或資訊揭露權衡")
    else:
        def_eco = ("B", "無高負擔紅旗之日常基礎材質")

    eco_grade = _split_pair("永續表現", ("A", "B", "C", "D", "暫不評級"), *def_eco)
    if eco_grade["level"] == "A" and cert_bonus["level"] != "有":
        eco_grade = {
            "level": "B",
            "desc": eco_grade["desc"] if "認證" not in eco_grade["desc"] else "單一純質友善，缺全面性認證屬日常款",
        }

    # 程式端硬防呆：缺成分或無關時，強制鎖定不評級，杜絕腦補評分
    if info_status == "無關":
        eco_grade = {
            "level": "暫不評級",
            "desc": "頁面未顯示服飾相關資訊，暫不評級" if is_online_mode else "畫面未顯示服飾相關資訊，暫不評級",
        }
        recycling_tier = {
            "level": "暫不評級",
            "desc": "頁面未見服飾成分資訊，請改貼商品規格頁" if is_online_mode else "未見服飾成分資訊，請改傳水洗標或規格",
        }
        transparency = {"level": "待確認", "desc": "未偵測到服飾標籤或商品規格"}
        circularity = {"level": "待確認", "desc": "未見材質資訊，無法評估循環力"}
        honesty = {"level": "待確認", "desc": "未見品牌宣傳與成分可核對"}
        unrated_env = {"level": "待確認", "desc": "未見服飾成分資訊，暫不評估"}
        water = dict(unrated_env)
        microplastic = dict(unrated_env)
        biodeg = dict(unrated_env)
        recyclability = dict(unrated_env)
    elif info_status == "缺成分":
        if is_online_mode:
            eco_grade = {"level": "暫不評級", "desc": "頁面未顯示纖維成分百分比，確認成分後評級"}
            recycling_tier = {"level": "暫不評級", "desc": "頁面未顯示纖維成分比例，確認成分即可判定"}
            circularity = {"level": "待確認", "desc": "頁面未顯示纖維比例，確認成分後評估"}
            missing_env = {"level": "待確認", "desc": "頁面未顯示成分標，待向賣家確認"}
        else:
            eco_grade = {"level": "暫不評級", "desc": "畫面未顯示纖維成分百分比，補拍水洗標後評級"}
            recycling_tier = {"level": "暫不評級", "desc": "畫面未顯示纖維成分比例，補拍內側水洗標即可判定"}
            circularity = {"level": "待確認", "desc": "缺纖維成分比例，補拍水洗標後評估"}
            missing_env = {"level": "待確認", "desc": "未見纖維成分標，待補拍水洗標確認"}
        water = dict(missing_env)
        microplastic = dict(missing_env)
        biodeg = dict(missing_env)
        recyclability = dict(missing_env)

    raw_seller_q = fields.get("賣家提問", "").strip()
    cleaned_q = raw_seller_q.strip("（）() ")
    explicit_no_q = bool(cleaned_q) and (
        cleaned_q in _NO_QUESTION_EXACT or any(tok in cleaned_q for tok in _NO_QUESTION_SUBSTRS)
    )
    if info_status == "無關" or explicit_no_q:
        seller_q = ""
    elif cleaned_q:
        seller_q = raw_seller_q
    elif is_online_mode or transparency["level"] == "低" or info_status == "缺成分":
        seller_q = (
            "您好，想向您確認這件商品的完整材質與產地資訊：請問確切的纖維成分百分比是多少？"
            "是否有含彈性纖維（如 Spandex／Lycra）？另外請問產地以及是否具備相關環保或無毒認證呢？謝謝您！"
        )
    else:
        seller_q = ""

    return {
        "info_status": info_status,
        "eco_grade": eco_grade,
        "recycling_tier": recycling_tier,
        "dims": {
            "transparency": transparency,
            "circularity": circularity,
            "honesty": honesty,
            "cert_bonus": cert_bonus,
        },
        "env": {
            "water": water,
            "microplastic": microplastic,
            "biodeg": biodeg,
            "recyclability": recyclability,
        },
        "seller_question": seller_q,
    }


def sync_kpi_with_sustain_data(
    kpi: dict[str, tuple[str, str, str]],
    sdata: dict | None,
) -> dict[str, tuple[str, str, str]]:
    """以結構化 sustain_data 同步校準頂部 KPI 卡片，防止正文假設句誤觸發滿分或誤判"""
    synced = dict(kpi)
    info_status = str((sdata or {}).get("info_status") or "完整")
    rec_tier = (sdata or {}).get("recycling_tier") or {}
    rec_lvl = str(rec_tier.get("level") or "")
    rec_desc = str(rec_tier.get("desc") or "").strip()

    if info_status == "無關":
        synced["risk"] = ("⚪ 暫不評級", "未見服飾成分、認證或環保資訊，請補傳正確照片", "risk-neutral")
        synced["recycling"] = ("❓ 暫不評級", "未見服飾成分資訊，請改傳水洗標或吊牌", "risk-neutral")
    elif rec_lvl == "暫不評級" or info_status == "缺成分":
        synced["recycling"] = (
            "❓ 暫不評級",
            rec_desc or "畫面未顯示纖維成分百分比，待補充成分後判定",
            "risk-neutral",
        )
    elif rec_lvl == "第一級":
        synced["recycling"] = ("♻️ 第一級", "100% 單一純質・可閉環回收", "risk-low")
    elif rec_lvl == "第二級":
        synced["recycling"] = ("🔄 第二級", "同屬性混紡・多屬降級回收", "risk-mid")
    elif rec_lvl == "第三級":
        synced["recycling"] = ("⛔ 第三級", "異質混紡或含彈性纖維・回收死角", "risk-high")

    cert_bonus = ((sdata or {}).get("dims") or {}).get("cert_bonus") or {}
    cert_lvl = str(cert_bonus.get("level") or "")
    cert_desc = str(cert_bonus.get("desc") or "").strip()
    if info_status == "無關" or cert_lvl == "無":
        synced["certs"] = ("🏷️ 無國際標章", "日常服飾多無認證（屬加分項），請看下方 4 大永續維度", "risk-neutral")
    elif cert_lvl == "有" and not synced["certs"][0].startswith("✅") and cert_desc:
        synced["certs"] = ("✅ " + cert_desc, "具國際第三方信任背書（永續加分項）", "risk-low")
    return synced


def compute_star_rating(
    kpi: dict[str, tuple[str, str, str]],
    sdata: dict | None = None,
    is_online_mode: bool = False,
) -> dict:
    """依漂綠風險(3★)、永續表現(4★)、混紡回收(3★)計算動態星級，資訊缺漏時改採暫評或暫不評級"""
    info_status = str((sdata or {}).get("info_status") or "完整")
    risk_title = kpi["risk"][0]
    if info_status == "無關" or "⚪" in risk_title or "暫不評級" in risk_title:
        risk_stars: int | None = None
    elif "🟢" in risk_title or "低風險" in risk_title:
        risk_stars = 3
    elif "🟡" in risk_title or "中風險" in risk_title:
        risk_stars = 2
    elif "🔴" in risk_title or "高風險" in risk_title:
        risk_stars = 1
    else:
        risk_stars = None

    eco_level = (sdata or {}).get("eco_grade", {}).get("level", "B")
    eco_stars = {"A": 4, "B": 3, "C": 2, "D": 1}.get(str(eco_level).upper(), None)

    rec_title = kpi["recycling"][0]
    if "暫不評級" in rec_title:
        rec_stars: int | None = None
    elif "第一級" in rec_title:
        rec_stars = 3
    elif "第二級" in rec_title:
        rec_stars = 2
    elif "第三級" in rec_title:
        rec_stars = 1
    else:
        rec_stars = None

    parts = [(risk_stars, 3), (eco_stars, 4), (rec_stars, 3)]
    total_stars = sum(val for val, _ in parts if val is not None)
    rated_max = sum(mx for val, mx in parts if val is not None)
    is_unrated = rated_max == 0
    is_partial = 0 < rated_max < 10

    cert_title = kpi["certs"][0]
    cert_bonus_lvl = (sdata or {}).get("dims", {}).get("cert_bonus", {}).get("level", "")
    if sdata is not None and cert_bonus_lvl == "無":
        is_certified = False
        cert_names = ""
    else:
        is_certified = bool(cert_title.startswith("✅") or cert_bonus_lvl == "有")
        if cert_title.startswith("✅"):
            cert_names = cert_title.replace("✅ ", "", 1).strip()
        elif is_certified:
            cert_names = str((sdata or {}).get("dims", {}).get("cert_bonus", {}).get("desc", "")).strip()
        else:
            cert_names = ""

    if is_unrated:
        verdict = "未偵測到服飾資訊・暫不評級"
    elif is_partial:
        verdict = (
            "部分暫評・確認完整纖維成分解鎖 10 顆星"
            if is_online_mode
            else "部分暫評・補拍水洗標成分解鎖完整 10 顆星"
        )
    else:
        ratio = total_stars / max(1, rated_max)
        if ratio >= 0.9:
            verdict = "標竿級永續首選" if is_certified else "極佳永續與透明表現"
        elif ratio >= 0.75:
            verdict = "表現優秀・安心日常之選"
        elif ratio >= 0.6:
            verdict = "表現中等・部分細節可再留意"
        elif ratio >= 0.45:
            verdict = "偏多環境或行銷權衡・建議審慎評估"
        else:
            verdict = "高風險／高負擔・建議優先尋找替代款"

    return {
        "risk_stars": risk_stars,
        "eco_stars": eco_stars,
        "rec_stars": rec_stars,
        "total_stars": total_stars,
        "max_stars": rated_max,
        "is_unrated": is_unrated,
        "is_partial": is_partial,
        "is_certified": is_certified,
        "cert_names": cert_names,
        "verdict": verdict,
    }


def _render_star_row_html(
    filled: int | None,
    total: int,
    is_certified: bool,
    size: str = "sm",
) -> str:
    """渲染純內嵌向量星級列（具國際認證時升級為璀璨金黃星＋閃耀光暈，無認證為沉穩霧金星）"""
    sz_cls = "sz-lg" if size == "lg" else "sz-sm"
    rad_cls = "is-cert-mode" if is_certified else "is-std-mode"
    stars_buf: list[str] = []
    for idx in range(total):
        is_on = filled is not None and idx < filled
        if is_on:
            state_cls = "is-filled is-radiant" if is_certified else "is-filled is-standard"
            shine_path = (
                '<path class="gw-star-shine" d="M12 2.9l2.45 5.15 5.45.72-4.05 3.8.98 5.43L12 15.35V2.9z"/>'
                if is_certified
                else ""
            )
        else:
            state_cls = "is-empty"
            shine_path = ""
        stars_buf.append(
            f'<span class="gw-star {sz_cls} {state_cls}" style="--si:{idx}" aria-hidden="true">'
            '<svg viewBox="0 0 24 24" width="100%" height="100%" focusable="false">'
            '<path class="gw-star-body" d="M12 2.4l2.92 6.08 6.68.88-4.88 4.66 1.22 6.64L12 17.46l-5.94 3.2 1.22-6.64L2.4 9.36l6.68-.88L12 2.4z"/>'
            f"{shine_path}"
            "</svg></span>"
        )
    return f'<span class="gw-stars {sz_cls} {rad_cls}">{"".join(stars_buf)}</span>'


def render_star_summary_banner(star_info: dict) -> None:
    """渲染報告最上方的動態星級綜合評分橫幅卡（含國際認證璀璨金星特效與缺資訊暫不評級狀態）"""
    is_cert = bool(star_info.get("is_certified"))
    is_unrated = bool(star_info.get("is_unrated"))
    is_partial = bool(star_info.get("is_partial"))
    total_s = int(star_info.get("total_stars", 0))
    max_s = int(star_info.get("max_stars", 10))
    cert_names = str(star_info.get("cert_names", "")).strip()

    banner_cls = "star-summary-banner gw-spotlight is-certified" if is_cert else "star-summary-banner gw-spotlight"
    if is_cert:
        badge_text = f"✨ 國際認證璀璨金星加持｜{cert_names}" if cert_names else "✨ 國際認證璀璨金星加持"
        badge_cls = "star-cert-badge is-radiant"
    else:
        badge_text = "未偵測到服飾資訊" if is_unrated else "一般星級顯示・無國際認證不扣分"
        badge_cls = "star-cert-badge is-standard"

    r_txt = f"{star_info['risk_stars']}/3★" if star_info.get("risk_stars") is not None else ("未評級" if is_unrated else "暫不評級")
    e_txt = f"{star_info['eco_stars']}/4★" if star_info.get("eco_stars") is not None else ("未評級" if is_unrated else "暫不評級")
    c_txt = f"{star_info['rec_stars']}/3★" if star_info.get("rec_stars") is not None else ("未評級" if is_unrated else "暫不評級")

    if is_unrated:
        score_html = '<div class="star-score-num">暫不評級</div>'
        stars_wrap_html = ""
    elif is_partial:
        stars_html = _render_star_row_html(total_s, max_s, is_cert, size="lg")
        score_html = f'<div class="star-score-num">暫評 {total_s} <span class="star-score-max">/ {max_s} 顆星</span></div>'
        stars_wrap_html = f'<div class="star-banner-stars">{stars_html}</div>'
    else:
        stars_html = _render_star_row_html(total_s, max_s, is_cert, size="lg")
        score_html = f'<div class="star-score-num">{total_s} <span class="star-score-max">/ {max_s} 顆星</span></div>'
        stars_wrap_html = f'<div class="star-banner-stars">{stars_html}</div>'

    banner_html = (
        f'<div class="{banner_cls}">'
        '<div class="star-banner-top">'
        '<span class="star-banner-kicker">⭐ 綜合永續總評</span>'
        f'<span class="{badge_cls}">{html.escape(badge_text)}</span>'
        "</div>"
        '<div class="star-banner-main">'
        f"{score_html}"
        f"{stars_wrap_html}"
        f'<span class="star-verdict-pill">{html.escape(str(star_info.get("verdict", "")))}</span>'
        "</div>"
        '<div class="star-sub-pills">'
        f'<span class="star-sub-pill">🛡️ 漂綠風險 {html.escape(r_txt)}</span>'
        f'<span class="star-sub-pill">🌿 永續表現 {html.escape(e_txt)}</span>'
        f'<span class="star-sub-pill">♻️ 混紡回收 {html.escape(c_txt)}</span>'
        "</div>"
        "</div>"
    )
    st.markdown(banner_html, unsafe_allow_html=True)


def render_kpi_cards(
    kpi: dict[str, tuple[str, str, str]],
    sdata: dict | None = None,
    star_info: dict | None = None,
) -> None:
    """渲染報告頂部的 4 張視覺化體檢總覽卡（含漂綠 3★、永續 4★、回收 3★、暫不評級與璀璨金星標記）"""
    s_info = star_info or compute_star_rating(kpi, sdata)
    is_cert = bool(s_info["is_certified"])
    eco = (sdata or {}).get("eco_grade", {"level": "B", "desc": "依材質與認證綜合評估"})
    eco_map = {
        "A": ("🏅 A 級｜標竿永續", eco["desc"], "risk-low"),
        "B": ("👕 B 級｜日常友善", eco["desc"], "risk-b"),
        "C": ("🍂 C 級｜權衡待改善", eco["desc"], "risk-mid"),
        "D": ("🪨 D 級｜高環境負擔", eco["desc"], "risk-high"),
        "暫不評級": ("❓ 暫不評級", eco["desc"], "risk-neutral"),
    }
    eco_card = eco_map.get(eco.get("level", "B"), ("👕 B 級｜日常友善", eco["desc"], "risk-b"))

    def _star_line(filled: int | None, total: int) -> str:
        if filled is None:
            return '<div class="kpi-star-line"><span class="kpi-cert-fx is-standard">暫不評級（資訊不足）</span></div>'
        row = _render_star_row_html(filled, total, is_cert, size="sm")
        num_txt = f"{filled} / {total} 顆星"
        return f'<div class="kpi-star-line">{row}<span class="kpi-star-num">{html.escape(num_txt)}</span></div>'

    cert_fx_html = (
        ""
        if is_cert
        else '<div class="kpi-star-line"><span class="kpi-cert-fx is-standard">一般星級（無標章不扣分）</span></div>'
    )

    cards = [
        ("漂綠風險評級", *kpi["risk"], _star_line(s_info["risk_stars"], 3), ""),
        ("永續表現分級", *eco_card, _star_line(s_info["eco_stars"], 4), ""),
        ("混紡回收分級", *kpi["recycling"], _star_line(s_info["rec_stars"], 3), ""),
        ("國際認證（加分項）", *kpi["certs"], cert_fx_html, "is-cert-gold" if is_cert else ""),
    ]
    cards_html = "".join(
        f'<div class="kpi-card gw-spotlight {style_cls} {extra_cls}">'
        f'<div class="kpi-label">{html.escape(label)}</div>'
        f'<div class="kpi-value">{html.escape(value)}</div>'
        f"{mid_html}"
        f'<div class="kpi-desc">{html.escape(desc)}</div>'
        "</div>"
        for label, value, desc, style_cls, mid_html, extra_cls in cards
    )
    st.markdown(f'<div class="h-kpi-track">{cards_html}</div>', unsafe_allow_html=True)


def render_sustain_dimensions(sdata: dict) -> None:
    """渲染 4 大永續體檢維度橫向列，平衡日常無認證服飾之評價"""
    dims = sdata["dims"]
    level_cls_3 = {"高": "lvl-good", "中": "lvl-mid", "低": "lvl-bad", "待確認": "lvl-neutral"}
    items = [
        ("🔍 資訊透明度", dims["transparency"]["level"], dims["transparency"]["desc"], level_cls_3.get(dims["transparency"]["level"], "lvl-mid")),
        ("♻️ 材質循環力", dims["circularity"]["level"], dims["circularity"]["desc"], level_cls_3.get(dims["circularity"]["level"], "lvl-mid")),
        ("🛡️ 誠實無漂綠", dims["honesty"]["level"], dims["honesty"]["desc"], level_cls_3.get(dims["honesty"]["level"], "lvl-mid")),
        (
            "🏅 認證加分項",
            "已獲背書" if dims["cert_bonus"]["level"] == "有" else "無標章・加分項",
            dims["cert_bonus"]["desc"],
            "lvl-good" if dims["cert_bonus"]["level"] == "有" else "lvl-neutral",
        ),
    ]
    st.markdown("<div class='section-mini-title'>♻️ 4 大永續體檢維度</div>", unsafe_allow_html=True)
    dims_html = "".join(
        f'<div class="dim-card gw-spotlight">'
        f'<div class="dim-head">'
        f'<span class="dim-title">{html.escape(title)}</span>'
        f'<span class="dim-badge {cls}">{html.escape(badge)}</span>'
        f"</div>"
        f'<div class="dim-desc">{html.escape(desc)}</div>'
        f"</div>"
        for title, badge, desc, cls in items
    )
    st.markdown(f'<div class="h-dim-track">{dims_html}</div>', unsafe_allow_html=True)


def render_seller_question_box(sdata: dict, is_online_mode: bool) -> None:
    """顯示一鍵複製私訊賣家提問範本，協助網購缺少水洗標時推動資訊透明"""
    q_text = sdata.get("seller_question", "")
    if q_text:
        st.markdown(
            """
            <div class="seller-box gw-spotlight">
                <div class="seller-box-title">💬 商家標示不夠清楚？一鍵複製私訊賣家提問範本</div>
                <div class="seller-box-sub">點選下方區塊右上角的複製圖示，貼到賣場聊聊或客服詢問，用消費提問促進資訊透明：</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        st.code(q_text, language=None)
    elif is_online_mode:
        st.caption("✅ 本次提供的商品材質與資訊揭露已算完整，暫無須額外向賣家追問。")


def render_env_impact_bars(sdata: dict) -> None:
    """於漂綠與足跡分頁頂部顯示 4 項材質環境指標視覺進度條"""
    env = sdata["env"]
    # 耗水量與微塑膠：越低越友善(綠)；分解性與回收度：越易越友善(綠)
    specs = [
        ("💧 耗水程度", env["water"], {"低": ("lvl-good", 30), "中": ("lvl-mid", 65), "高": ("lvl-bad", 100), "待確認": ("lvl-neutral", 15)}),
        ("🫧 微塑膠風險", env["microplastic"], {"無": ("lvl-good", 12), "低": ("lvl-good", 30), "中": ("lvl-mid", 65), "高": ("lvl-bad", 100), "待確認": ("lvl-neutral", 15)}),
        ("🍂 自然分解性", env["biodeg"], {"易": ("lvl-good", 95), "中": ("lvl-mid", 60), "難": ("lvl-bad", 28), "待確認": ("lvl-neutral", 15)}),
        ("♻️ 循環回收度", env["recyclability"], {"易": ("lvl-good", 95), "中": ("lvl-mid", 60), "難": ("lvl-bad", 28), "待確認": ("lvl-neutral", 15)}),
    ]
    st.markdown("<div class='section-mini-title'>🌍 材質環境足跡速覽</div>", unsafe_allow_html=True)
    cols = st.columns(4)
    for col, (title, item, style_map) in zip(cols, specs):
        lvl = item["level"]
        cls, pct = style_map.get(lvl, ("lvl-mid", 60))
        col.markdown(
            f"""
            <div class="env-card gw-spotlight">
                <div class="dim-head">
                    <span class="env-title">{html.escape(title)}</span>
                    <span class="dim-badge {cls}">{html.escape(lvl)}</span>
                </div>
                <div class="env-bar-bg"><div class="env-bar-fill {cls}" style="width:{pct}%"></div></div>
                <div class="dim-desc">{html.escape(item["desc"])}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)


def _render_export_star_svg_row(
    filled: int | None,
    total: int,
    is_certified: bool,
    px: int = 20,
) -> str:
    """產生專供 html2canvas 穩定繪製的內嵌靜態向量星級列（行內屬性著色、無 CSS 濾鏡）"""
    stars: list[str] = []
    for idx in range(total):
        is_on = filled is not None and idx < filled
        if is_on and is_certified:
            body_attr = 'fill="#F6BA1E" stroke="#C27605" stroke-width="1.05" stroke-linejoin="round"'
            shine = '<path d="M12 2.9l2.45 5.15 5.45.72-4.05 3.8.98 5.43L12 15.35V2.9z" fill="#FFF8CC" fill-opacity="0.84"/>'
        elif is_on:
            body_attr = 'fill="#A89472" stroke="#806D4E" stroke-width="1.1" stroke-linejoin="round"'
            shine = ""
        elif is_certified:
            body_attr = 'fill="rgba(205,152,32,0.18)" stroke="rgba(198,140,18,0.32)" stroke-width="1" stroke-linejoin="round"'
            shine = ""
        else:
            body_attr = 'fill="rgba(42,49,56,0.13)" stroke="rgba(42,49,56,0.18)" stroke-width="1" stroke-linejoin="round"'
            shine = ""
        stars.append(
            f'<svg width="{px}" height="{px}" viewBox="0 0 24 24" style="display:inline-block;vertical-align:middle;flex-shrink:0;">'
            f'<path d="M12 2.4l2.92 6.08 6.68.88-4.88 4.66 1.22 6.64L12 17.46l-5.94 3.2 1.22-6.64L2.4 9.36l6.68-.88L12 2.4z" {body_attr}/>'
            f"{shine}</svg>"
        )
    gap = "4px" if px >= 18 else "2px"
    return f'<span style="display:inline-flex;align-items:center;gap:{gap};vertical-align:middle;">{"".join(stars)}</span>'


def _md_inline_to_export_html(text: str) -> str:
    """安全轉換單行 Markdown 行內語法（先抽離反引號程式碼為佔位符，再解析跨過行內碼的粗體並還原）"""
    code_tokens: list[str] = []

    def _stash_code(m: re.Match) -> str:
        idx = len(code_tokens)
        code_tokens.append(f'<code class="exp-code">{html.escape(m.group(1), quote=False)}</code>')
        return f"\x00CODE{idx}\x00"

    stashed = re.sub(r"`([^`]+)`", _stash_code, text)
    esc = html.escape(stashed, quote=False)
    esc = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", esc)
    for idx, code_html in enumerate(code_tokens):
        esc = esc.replace(f"\x00CODE{idx}\x00", code_html)
    esc = _EXPORT_ADJ_PUNCT_RE.sub(r'\1<span class="exp-punc-sep"></span>', esc)
    return esc


def _markdown_report_to_export_html(md_text: str) -> str:
    """純 Python 將報告 Markdown 轉為排版整齊的靜態 HTML（支援標題、表格、多層清單與分隔線）"""
    lines = (md_text or "").splitlines()
    buf: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        raw = lines[i]
        stripped = raw.strip()
        if not stripped:
            i += 1
            continue
        if re.match(r"^(?:---|___|\*\*\*)$", stripped):
            buf.append('<hr class="exp-hr" />')
            i += 1
            continue
        m_h = re.match(r"^(#{2,4})\s+(.+)$", stripped)
        if m_h:
            lvl = len(m_h.group(1))
            tag = f"h{lvl}"
            buf.append(f'<{tag} class="exp-{tag}">{_md_inline_to_export_html(m_h.group(2))}</{tag}>')
            i += 1
            continue
        # Markdown 表格
        if stripped.startswith("|") and stripped.endswith("|") and i + 1 < n:
            next_s = lines[i + 1].strip()
            if next_s.startswith("|") and re.match(r"^\|[\s:\-\|]+\|$", next_s):
                headers = [c.strip() for c in stripped.strip("|").split("|")]
                ths = "".join(f"<th>{_md_inline_to_export_html(h)}</th>" for h in headers)
                rows_html: list[str] = []
                i += 2
                while i < n:
                    rs = lines[i].strip()
                    if not (rs.startswith("|") and rs.endswith("|")):
                        break
                    cols = [c.strip() for c in rs.strip("|").split("|")]
                    while len(cols) < len(headers):
                        cols.append("")
                    tds = "".join(f"<td>{_md_inline_to_export_html(c)}</td>" for c in cols[: len(headers)])
                    rows_html.append(f"<tr>{tds}</tr>")
                    i += 1
                buf.append(
                    f'<table class="exp-table"><thead><tr>{ths}</tr></thead>'
                    f'<tbody>{"".join(rows_html)}</tbody></table>'
                )
                continue
        # 有序清單
        m_ol = re.match(r"^(\s*)(\d+)\.\s+(.+)$", raw)
        if m_ol:
            indent_cls = " is-sub" if len(m_ol.group(1)) >= 2 else ""
            num = html.escape(m_ol.group(2))
            buf.append(
                f'<div class="exp-list-row{indent_cls}">'
                f'<span class="exp-list-num">{num}.</span>'
                f'<div class="exp-list-body">{_md_inline_to_export_html(m_ol.group(3))}</div>'
                f"</div>"
            )
            i += 1
            continue
        # 無序清單
        m_ul = re.match(r"^(\s*)[-*•]\s+(.+)$", raw)
        if m_ul:
            indent_cls = " is-sub" if len(m_ul.group(1)) >= 2 else ""
            buf.append(
                f'<div class="exp-list-row{indent_cls}">'
                f'<span class="exp-list-dot">•</span>'
                f'<div class="exp-list-body">{_md_inline_to_export_html(m_ul.group(2))}</div>'
                f"</div>"
            )
            i += 1
            continue
        # 一般段落（合併連續非空純文字行）
        para_lines = [stripped]
        i += 1
        while i < n:
            nxt = lines[i]
            nxt_s = nxt.strip()
            if (
                not nxt_s
                or re.match(r"^(?:---|___|\*\*\*|#{2,4}\s)", nxt_s)
                or (nxt_s.startswith("|") and nxt_s.endswith("|"))
                or re.match(r"^\s*(?:\d+\.|[-*•])\s+", nxt)
            ):
                break
            para_lines.append(nxt_s)
            i += 1
        buf.append(f'<p class="exp-p">{"<br/>".join(_md_inline_to_export_html(x) for x in para_lines)}</p>')
    return "\n".join(buf)


def build_full_markdown_export(
    record: dict,
    report_text: str,
    kpi: dict[str, tuple[str, str, str]],
    sdata: dict,
    star_info: dict,
) -> str:
    """組合包含分析時間、10 顆星總評、4 張 KPI、4 大永續維度、4 項環境足跡與報告正文的完整 Markdown 檔"""
    elapsed = float(record.get("elapsed") or 0.0)
    scan_time = _format_record_time(record.get("time"), record_id=record.get("id"))
    is_unrated = bool(star_info.get("is_unrated"))
    is_partial = bool(star_info.get("is_partial"))
    total_s = int(star_info.get("total_stars", 0))
    max_s = int(star_info.get("max_stars", 10))
    is_cert = bool(star_info.get("is_certified"))
    cert_names = str(star_info.get("cert_names", "")).strip()
    cert_note = (
        f"✨ 國際認證璀璨金星加持｜{cert_names}" if (is_cert and cert_names)
        else ("✨ 國際認證璀璨金星加持" if is_cert else ("未偵測到服飾資訊" if is_unrated else "一般星級顯示・無國際認證不扣分"))
    )
    r_txt = f"{star_info['risk_stars']}/3★" if star_info.get("risk_stars") is not None else ("未評級" if is_unrated else "暫不評級")
    e_txt = f"{star_info['eco_stars']}/4★" if star_info.get("eco_stars") is not None else ("未評級" if is_unrated else "暫不評級")
    c_txt = f"{star_info['rec_stars']}/3★" if star_info.get("rec_stars") is not None else ("未評級" if is_unrated else "暫不評級")

    eco = (sdata or {}).get("eco_grade", {"level": "B", "desc": "依材質與認證綜合評估"})
    eco_labels = {
        "A": "🏅 A 級｜標竿永續",
        "B": "👕 B 級｜日常友善",
        "C": "🍂 C 級｜權衡待改善",
        "D": "🪨 D 級｜高環境負擔",
        "暫不評級": "❓ 暫不評級",
    }
    eco_title = eco_labels.get(str(eco.get("level", "B")).upper(), "👕 B 級｜日常友善")

    dims = (sdata or {}).get("dims", {})
    env = (sdata or {}).get("env", {})

    status_line = (
        f"ℹ️ **未偵測到服飾成分或認證資訊（暫不評級・耗時 {elapsed:.1f} 秒）**"
        if is_unrated
        else f"✅ **分析完成（總耗時 {elapsed:.1f} 秒）**"
    )
    star_summary_str = (
        "暫不評級"
        if is_unrated
        else (f"暫評 {total_s} / {max_s} 顆星" if is_partial else f"{total_s} / {max_s} 顆星")
    )

    lines = [
        "# 🌿 服飾永續與漂綠檢驗完整報告",
        "",
        status_line + (f"｜檢驗時間：`{scan_time}`" if scan_time else ""),
    ]
    if record.get("source_url"):
        src_label = record.get("source_url_title") or urllib.parse.urlparse(record["source_url"]).netloc
        lines.append(f"🌐 **直接讀取商品網頁**：{src_label}")

    lines.extend([
        "",
        "## ⭐ 綜合永續總評",
        f"- **綜合星級**：**{star_summary_str}**（{star_info.get('verdict', '')}）",
        f"- **認證加分狀態**：{cert_note}",
        f"- **分項星數**：🛡️ 漂綠風險 {r_txt}｜🌿 永續表現 {e_txt}｜♻️ 混紡回收 {c_txt}",
        "",
        "## 📋 4 項體檢總覽卡",
        f"- **漂綠風險評級**：{kpi['risk'][0]}（{r_txt}）— {kpi['risk'][1]}",
        f"- **永續表現分級**：{eco_title}（{e_txt}）— {eco.get('desc', '')}",
        f"- **混紡回收分級**：{kpi['recycling'][0]}（{c_txt}）— {kpi['recycling'][1]}",
        f"- **國際認證（加分項）**：{kpi['certs'][0]} — {kpi['certs'][1]}",
        "",
        "## ♻️ 4 大永續體檢維度",
        f"- **🔍 資訊透明度**：`{dims.get('transparency', {}).get('level', '高')}` — {dims.get('transparency', {}).get('desc', '')}",
        f"- **♻️ 材質循環力**：`{dims.get('circularity', {}).get('level', '中')}` — {dims.get('circularity', {}).get('desc', '')}",
        f"- **🛡️ 誠實無漂綠**：`{dims.get('honesty', {}).get('level', '高')}` — {dims.get('honesty', {}).get('desc', '')}",
        f"- **🏅 認證加分項**：`{'已獲背書' if dims.get('cert_bonus', {}).get('level') == '有' else '無標章・加分項'}` — {dims.get('cert_bonus', {}).get('desc', '')}",
        "",
        "## 🌍 材質環境足跡速覽",
        f"- **💧 耗水程度**：`{env.get('water', {}).get('level', '中')}` — {env.get('water', {}).get('desc', '')}",
        f"- **🫧 微塑膠風險**：`{env.get('microplastic', {}).get('level', '中')}` — {env.get('microplastic', {}).get('desc', '')}",
        f"- **🍂 自然分解性**：`{env.get('biodeg', {}).get('level', '中')}` — {env.get('biodeg', {}).get('desc', '')}",
        f"- **♻️ 循環回收度**：`{env.get('recyclability', {}).get('level', '中')}` — {env.get('recyclability', {}).get('desc', '')}",
        "",
        "---",
        "",
        _EXPORT_TAB_REF_RE.sub(r"\1下方「混紡回收難度拆解」\2", report_text).strip(),
    ])
    seller_q = str((sdata or {}).get("seller_question") or "").strip()
    if seller_q:
        lines.extend([
            "",
            "---",
            "",
            "### 💬 建議私訊賣家提問範本",
            "",
            f"> {seller_q}",
        ])
    return "\n".join(lines).strip() + "\n"


def _build_export_poster_html(
    record: dict,
    report_text: str,
    kpi: dict[str, tuple[str, str, str]],
    sdata: dict,
    star_info: dict,
) -> str:
    """組合與畫面風格一致、從「分析完成」至「完整報告」的 1040px 寬版靜態海報 HTML（不含評分說明按鈕）"""
    elapsed = float(record.get("elapsed") or 0.0)
    scan_time = _format_record_time(record.get("time"), record_id=record.get("id"))
    is_cert = bool(star_info.get("is_certified"))
    is_unrated = bool(star_info.get("is_unrated"))
    is_partial = bool(star_info.get("is_partial"))
    total_s = int(star_info.get("total_stars", 0))
    max_s = int(star_info.get("max_stars", 10))
    cert_names = str(star_info.get("cert_names", "")).strip()
    badge_text = (
        f"✨ 國際認證璀璨金星加持｜{cert_names}" if (is_cert and cert_names)
        else ("✨ 國際認證璀璨金星加持" if is_cert else ("未偵測到服飾資訊" if is_unrated else "一般星級顯示・無國際認證不扣分"))
    )
    r_txt = f"{star_info['risk_stars']}/3★" if star_info.get("risk_stars") is not None else ("未評級" if is_unrated else "暫不評級")
    e_txt = f"{star_info['eco_stars']}/4★" if star_info.get("eco_stars") is not None else ("未評級" if is_unrated else "暫不評級")
    c_txt = f"{star_info['rec_stars']}/3★" if star_info.get("rec_stars") is not None else ("未評級" if is_unrated else "暫不評級")

    if is_unrated:
        poster_score_html = '<div class="exp-score-num">暫不評級</div>'
        poster_stars_html = ""
    elif is_partial:
        banner_stars = _render_export_star_svg_row(total_s, max_s, is_cert, px=22)
        poster_score_html = f'<div class="exp-score-num">暫評 {total_s} <span class="exp-score-max">/ {max_s} 顆星</span></div>'
        poster_stars_html = f"<div>{banner_stars}</div>"
    else:
        banner_stars = _render_export_star_svg_row(total_s, max_s, is_cert, px=22)
        poster_score_html = f'<div class="exp-score-num">{total_s} <span class="exp-score-max">/ {max_s} 顆星</span></div>'
        poster_stars_html = f"<div>{banner_stars}</div>"

    eco = (sdata or {}).get("eco_grade", {"level": "B", "desc": "依材質與認證綜合評估"})
    eco_map = {
        "A": ("🏅 A 級｜標竿永續", eco.get("desc", ""), "risk-low"),
        "B": ("👕 B 級｜日常友善", eco.get("desc", ""), "risk-b"),
        "C": ("🍂 C 級｜權衡待改善", eco.get("desc", ""), "risk-mid"),
        "D": ("🪨 D 級｜高環境負擔", eco.get("desc", ""), "risk-high"),
        "暫不評級": ("❓ 暫不評級", eco.get("desc", ""), "risk-neutral"),
    }
    eco_card = eco_map.get(str(eco.get("level", "B")).upper(), ("👕 B 級｜日常友善", eco.get("desc", ""), "risk-b"))

    def _kpi_star_line(filled: int | None, total: int) -> str:
        if filled is None:
            return '<div class="exp-kpi-stars"><span class="exp-cert-fx is-standard">暫不評級（資訊不足）</span></div>'
        row = _render_export_star_svg_row(filled, total, is_cert, px=15)
        num_txt = f"{filled} / {total} 顆星"
        return f'<div class="exp-kpi-stars">{row}<span class="exp-kpi-star-num">{html.escape(num_txt)}</span></div>'

    cert_fx = (
        ""
        if is_cert
        else '<div class="exp-kpi-stars"><span class="exp-cert-fx is-standard">一般星級（無標章不扣分）</span></div>'
    )

    kpi_cards_spec = [
        ("漂綠風險評級", *kpi["risk"], _kpi_star_line(star_info["risk_stars"], 3), ""),
        ("永續表現分級", *eco_card, _kpi_star_line(star_info["eco_stars"], 4), ""),
        ("混紡回收分級", *kpi["recycling"], _kpi_star_line(star_info["rec_stars"], 3), ""),
        ("國際認證（加分項）", *kpi["certs"], cert_fx, "is-cert-gold" if is_cert else ""),
    ]
    kpi_html = "".join(
        f'<div class="exp-kpi-card {style_cls} {extra_cls}">'
        f'<div class="exp-kpi-label">{html.escape(label)}</div>'
        f'<div class="exp-kpi-val">{html.escape(val)}</div>'
        f"{mid_html}"
        f'<div class="exp-kpi-desc">{html.escape(desc)}</div>'
        f"</div>"
        for label, val, desc, style_cls, mid_html, extra_cls in kpi_cards_spec
    )

    dims = (sdata or {}).get("dims", {})
    lvl_cls_3 = {"高": "lvl-good", "中": "lvl-mid", "低": "lvl-bad", "待確認": "lvl-neutral"}
    dim_specs = [
        ("🔍 資訊透明度", dims.get("transparency", {}).get("level", "高"), dims.get("transparency", {}).get("desc", ""), lvl_cls_3.get(dims.get("transparency", {}).get("level", "高"), "lvl-mid")),
        ("♻️ 材質循環力", dims.get("circularity", {}).get("level", "中"), dims.get("circularity", {}).get("desc", ""), lvl_cls_3.get(dims.get("circularity", {}).get("level", "中"), "lvl-mid")),
        ("🛡️ 誠實無漂綠", dims.get("honesty", {}).get("level", "高"), dims.get("honesty", {}).get("desc", ""), lvl_cls_3.get(dims.get("honesty", {}).get("level", "高"), "lvl-mid")),
        (
            "🏅 認證加分項",
            "已獲背書" if dims.get("cert_bonus", {}).get("level") == "有" else "無標章・加分項",
            dims.get("cert_bonus", {}).get("desc", ""),
            "lvl-good" if dims.get("cert_bonus", {}).get("level") == "有" else "lvl-neutral",
        ),
    ]
    dims_html = "".join(
        f'<div class="exp-dim-card">'
        f'<div class="exp-dim-head"><span class="exp-dim-title">{html.escape(t)}</span>'
        f'<span class="exp-badge {c}">{html.escape(b)}</span></div>'
        f'<div class="exp-dim-desc">{html.escape(d)}</div>'
        f"</div>"
        for t, b, d, c in dim_specs
    )

    env = (sdata or {}).get("env", {})
    env_specs = [
        ("💧 耗水程度", env.get("water", {"level": "中", "desc": ""}), {"低": ("lvl-good", 30), "中": ("lvl-mid", 65), "高": ("lvl-bad", 100), "待確認": ("lvl-neutral", 15)}),
        ("🫧 微塑膠風險", env.get("microplastic", {"level": "中", "desc": ""}), {"無": ("lvl-good", 12), "低": ("lvl-good", 30), "中": ("lvl-mid", 65), "高": ("lvl-bad", 100), "待確認": ("lvl-neutral", 15)}),
        ("🍂 自然分解性", env.get("biodeg", {"level": "中", "desc": ""}), {"易": ("lvl-good", 95), "中": ("lvl-mid", 60), "難": ("lvl-bad", 28), "待確認": ("lvl-neutral", 15)}),
        ("♻️ 循環回收度", env.get("recyclability", {"level": "中", "desc": ""}), {"易": ("lvl-good", 95), "中": ("lvl-mid", 60), "難": ("lvl-bad", 28), "待確認": ("lvl-neutral", 15)}),
    ]
    env_html_parts: list[str] = []
    for title, item, style_map in env_specs:
        lvl = str(item.get("level", "中"))
        cls, pct = style_map.get(lvl, ("lvl-mid", 60))
        env_html_parts.append(
            f'<div class="exp-dim-card">'
            f'<div class="exp-dim-head"><span class="exp-dim-title">{html.escape(title)}</span>'
            f'<span class="exp-badge {cls}">{html.escape(lvl)}</span></div>'
            f'<div class="exp-bar-bg"><div class="exp-bar-fill {cls}" style="width:{pct}%"></div></div>'
            f'<div class="exp-dim-desc">{html.escape(str(item.get("desc", "")))}</div>'
            f"</div>"
        )

    src_html = ""
    if record.get("source_url"):
        src_label = record.get("source_url_title") or urllib.parse.urlparse(record["source_url"]).netloc
        src_html = f'<div class="exp-source-line">🌐 本次已直接讀取商品網頁分析：{html.escape(str(src_label))}</div>'

    trunc_html = ""
    if record.get("truncated"):
        trunc_html = '<div class="exp-trunc-line">⚠️ 本次報告內容較長，末尾可能受限於單次輸出上限而略微截斷。</div>'

    seller_q = str((sdata or {}).get("seller_question") or "").strip()
    seller_html = ""
    if seller_q:
        seller_html = (
            '<div class="exp-seller-box">'
            '<div class="exp-seller-title">💬 商家標示不夠清楚？建議私訊賣家提問範本</div>'
            f'<div class="exp-seller-text">{html.escape(seller_q)}</div>'
            "</div>"
        )

    export_report_text = _EXPORT_TAB_REF_RE.sub(r"\1下方「混紡回收難度拆解」\2", report_text)
    report_body_html = _markdown_report_to_export_html(export_report_text)
    banner_cls = "exp-star-banner is-certified" if is_cert else "exp-star-banner"
    badge_cls = "exp-cert-badge is-radiant" if is_cert else "exp-cert-badge is-standard"
    time_badge = f'<span class="exp-time-pill">檢驗時間 {html.escape(scan_time)}</span>' if scan_time else ""
    status_bar_text = (
        f'ℹ️ 未偵測到服飾成分或認證資訊（暫不評級・耗時 <strong>{elapsed:.1f}</strong> 秒）'
        if is_unrated
        else f'✅ 分析完成（總耗時 <strong>{elapsed:.1f}</strong> 秒）'
    )

    return f"""
    <div class="exp-wrap">
      <div class="exp-status-bar">
        <div class="exp-status-left">{status_bar_text}</div>
        {time_badge}
      </div>
      {src_html}
      {trunc_html}
      <div class="{banner_cls}">
        <div class="exp-banner-top">
          <span class="exp-kicker">⭐ 綜合永續總評</span>
          <span class="{badge_cls}">{html.escape(badge_text)}</span>
        </div>
        <div class="exp-banner-main">
          {poster_score_html}
          {poster_stars_html}
          <span class="exp-verdict">{html.escape(str(star_info.get("verdict", "")))}</span>
        </div>
        <div class="exp-sub-pills">
          <span class="exp-sub-pill">🛡️ 漂綠風險 {html.escape(r_txt)}</span>
          <span class="exp-sub-pill">🌿 永續表現 {html.escape(e_txt)}</span>
          <span class="exp-sub-pill">♻️ 混紡回收 {html.escape(c_txt)}</span>
        </div>
      </div>

      <div class="exp-kpi-grid">{kpi_html}</div>

      <div class="exp-sec-title">♻️ 4 大永續體檢維度</div>
      <div class="exp-4grid">{dims_html}</div>

      <div class="exp-sec-title">🌍 材質環境足跡速覽</div>
      <div class="exp-4grid">{"".join(env_html_parts)}</div>

      <div class="exp-report-card">
        {report_body_html}
        {seller_html}
      </div>

      <div class="exp-footer">🌿 服飾永續與漂綠檢驗助手・完整檢驗長圖報告</div>
    </div>
    """


def render_report_png_export_button(
    record: dict,
    report_text: str,
    kpi: dict[str, tuple[str, str, str]],
    sdata: dict,
    star_info: dict,
) -> None:
    """渲染純前端高畫質長截圖匯出按鈕（將分析完成狀態、評分卡片、永續維度、足跡條與完整報告一鍵存成 PNG）"""
    poster_inner = _build_export_poster_html(record, report_text, kpi, sdata, star_info)
    file_ts = re.sub(r"[^0-9]", "", _format_record_time(record.get("time"), record_id=record.get("id"))) or _now_tw_str("%Y%m%d%H%M%S")
    png_filename_js = json.dumps(f"服飾永續檢驗報告_{file_ts}.png", ensure_ascii=False)
    rec_uid = re.sub(r"[^0-9a-zA-Z_-]", "", str(record.get("id", "0")))
    btn_id = f"gwPngBtn_{rec_uid}"
    poster_id = f"gwExportPoster_{rec_uid}"

    export_doc = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8" />
<style>
  html, body {{
    margin: 0; padding: 0; background: transparent; overflow: hidden;
    font-family: -apple-system, BlinkMacSystemFont, "Noto Sans TC", "Microsoft JhengHei", "Segoe UI", sans-serif;
  }}
  .exp-btn-wrap {{
    width: 100%; display: flex; flex-direction: column; gap: 4px;
  }}
  .exp-btn {{
    width: 100%; height: 42px; box-sizing: border-box;
    border-radius: 999px;
    border: 1px solid rgba(74, 111, 104, 0.36);
    background: linear-gradient(135deg, #2C524B 0%, #3E6B62 100%);
    color: #FFFFFF; font-size: 14px; font-weight: 700; letter-spacing: .2px;
    cursor: pointer; display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    transition: opacity .15s ease, transform .12s ease;
  }}
  .exp-btn:hover:not(:disabled) {{ opacity: .94; transform: translateY(-1px); }}
  .exp-btn:disabled {{ opacity: .72; cursor: wait; }}
  .exp-btn.is-ok {{ background: linear-gradient(135deg, #274E45 0%, #36695D 100%); }}
  .exp-btn.is-err {{ background: #842C2C; border-color: #842C2C; }}

  /* 離屏 1040px 寬版報告海報（無 backdrop-filter，確保 html2canvas 清晰穩定） */
  #{poster_id} {{
    position: absolute; left: -99999px; top: 0; width: 1040px; box-sizing: border-box;
    background: #EFECE5; color: #1F262E; padding: 26px 28px 22px;
    font-family: -apple-system, BlinkMacSystemFont, "Noto Sans TC", "Microsoft JhengHei", "Segoe UI", sans-serif;
    font-kerning: none;
    font-feature-settings: "kern" 0, "halt" 0, "palt" 0, "chws" 0;
  }}
  .exp-punc-sep {{
    display: inline-block; width: 1px; height: 1px; overflow: hidden; vertical-align: baseline;
  }}
  .exp-wrap {{ width: 100%; box-sizing: border-box; }}
  .exp-status-bar {{
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    background: #F4F1EA; border: 1px solid rgba(74, 111, 104, 0.34); border-radius: 12px;
    padding: 12px 16px; margin-bottom: 12px; font-size: 15px; color: #222830;
  }}
  .exp-time-pill {{
    font-size: 12px; font-weight: 600; color: #4B5660;
    background: rgba(42, 49, 56, 0.07); padding: 4px 10px; border-radius: 999px;
  }}
  .exp-source-line, .exp-trunc-line {{
    font-size: 12.5px; color: #4B5660; margin: -4px 0 10px 4px;
  }}
  .exp-trunc-line {{ color: #8A5300; }}

  .exp-star-banner {{
    background: #FAF8F4; border: 1px solid rgba(42, 49, 56, 0.13);
    border-radius: 15px; padding: 16px 20px; margin-bottom: 12px;
  }}
  .exp-star-banner.is-certified {{
    background: linear-gradient(135deg, #FFF9DF 0%, #F7ECC6 100%);
    border: 1.5px solid rgba(218, 162, 38, 0.58);
  }}
  .exp-banner-top {{
    display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px;
  }}
  .exp-kicker {{ font-size: 13px; font-weight: 700; color: #4B5660; letter-spacing: .5px; }}
  .exp-cert-badge {{
    font-size: 12px; font-weight: 700; padding: 3px 10px; border-radius: 999px;
  }}
  .exp-cert-badge.is-radiant {{
    background: #FFE79B; color: #744500; border: 1px solid rgba(204, 138, 12, 0.48);
  }}
  .exp-cert-badge.is-standard {{
    background: rgba(42, 49, 56, 0.07); color: #5A646E; border: 1px solid rgba(42, 49, 56, 0.12);
  }}
  .exp-banner-main {{
    display: flex; align-items: center; gap: 14px; flex-wrap: wrap; margin-bottom: 10px;
  }}
  .exp-score-num {{ font-size: 25px; font-weight: 800; color: #1F262E; line-height: 1.1; }}
  .exp-star-banner.is-certified .exp-score-num {{ color: #7B4D00; }}
  .exp-score-max {{ font-size: 14px; font-weight: 600; color: #5A646E; }}
  .exp-verdict {{
    font-size: 13px; font-weight: 700; padding: 4px 12px; border-radius: 999px;
    background: #FFFFFF; color: #274E45; border: 1px solid rgba(39, 78, 69, 0.22);
  }}
  .exp-star-banner.is-certified .exp-verdict {{
    color: #744500; border-color: rgba(206, 142, 16, 0.40);
  }}
  .exp-sub-pills {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
  .exp-sub-pill {{
    font-size: 12px; font-weight: 600; color: #3E4752; padding: 3px 10px;
    border-radius: 999px; background: rgba(255, 255, 255, 0.85); border: 1px solid rgba(42, 49, 56, 0.10);
  }}

  .exp-kpi-grid {{
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 14px;
  }}
  .exp-kpi-card {{
    background: #FAF8F4; border: 1px solid rgba(42, 49, 56, 0.12);
    border-top: 3px solid rgba(100, 112, 124, 0.38); border-radius: 13px; padding: 13px 14px;
    box-sizing: border-box;
  }}
  .exp-kpi-card.risk-high {{ border-top-color: rgba(196, 68, 68, 0.78); }}
  .exp-kpi-card.risk-mid {{ border-top-color: rgba(198, 136, 42, 0.80); }}
  .exp-kpi-card.risk-b {{ border-top-color: rgba(68, 128, 116, 0.78); }}
  .exp-kpi-card.risk-low {{ border-top-color: rgba(52, 118, 96, 0.82); }}
  .exp-kpi-card.is-cert-gold {{
    background: #FFF9E4; border-color: rgba(218, 162, 38, 0.45); border-top-color: #D89412;
  }}
  .exp-kpi-label {{ font-size: 12px; font-weight: 700; color: #5A646E; margin-bottom: 5px; }}
  .exp-kpi-val {{ font-size: 17px; font-weight: 800; color: #1F262E; margin-bottom: 6px; line-height: 1.25; }}
  .exp-kpi-stars {{ display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 7px; }}
  .exp-kpi-star-num {{ font-size: 12px; font-weight: 700; color: #4B5660; }}
  .exp-cert-fx {{ font-size: 11.5px; font-weight: 700; padding: 2px 8px; border-radius: 999px; }}
  .exp-cert-fx.is-radiant {{ background: #FFE79B; color: #744500; }}
  .exp-cert-fx.is-standard {{ background: rgba(42, 49, 56, 0.07); color: #5A646E; }}
  .exp-kpi-desc {{ font-size: 12px; line-height: 1.48; color: #3E4752; }}

  .exp-sec-title {{
    font-size: 13.5px; font-weight: 700; color: #323A43; margin: 12px 0 8px; letter-spacing: .3px;
  }}
  .exp-4grid {{
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px;
  }}
  .exp-dim-card {{
    background: #FAF8F4; border: 1px solid rgba(42, 49, 56, 0.11);
    border-radius: 12px; padding: 12px 13px; box-sizing: border-box;
  }}
  .exp-dim-head {{
    display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 6px;
  }}
  .exp-dim-title {{ font-size: 13px; font-weight: 700; color: #1F262E; }}
  .exp-badge {{
    font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 999px; white-space: nowrap;
  }}
  .exp-badge.lvl-good {{ background: #DCEBE5; color: #274E45; border: 1px solid rgba(39, 78, 69, 0.22); }}
  .exp-badge.lvl-mid {{ background: #F6EAD1; color: #7C5314; border: 1px solid rgba(124, 83, 20, 0.22); }}
  .exp-badge.lvl-bad {{ background: #F5DCDC; color: #842C2C; border: 1px solid rgba(132, 44, 44, 0.22); }}
  .exp-badge.lvl-neutral {{ background: #E2E5E9; color: #3E4752; border: 1px solid rgba(62, 71, 82, 0.18); }}
  .exp-dim-desc {{ font-size: 12.2px; line-height: 1.46; color: #3E4752; }}
  .exp-bar-bg {{
    background: rgba(42, 49, 56, 0.10); height: 7px; border-radius: 999px; overflow: hidden; margin: 5px 0 7px;
  }}
  .exp-bar-fill {{ height: 100%; border-radius: 999px; }}
  .exp-bar-fill.lvl-good {{ background: #4B7D73; }}
  .exp-bar-fill.lvl-mid {{ background: #D1983D; }}
  .exp-bar-fill.lvl-bad {{ background: #C44E4E; }}
  .exp-bar-fill.lvl-neutral {{ background: #B8BFC6; }}

  .exp-report-card {{
    background: #FAF8F4; border: 1px solid rgba(42, 49, 56, 0.12);
    border-radius: 15px; padding: 20px 24px; margin-top: 10px;
  }}
  .exp-h2 {{ font-size: 18px; font-weight: 800; color: #1F262E; margin: 16px 0 8px; }}
  .exp-h3 {{
    font-size: 16.5px; font-weight: 800; color: #1F262E;
    margin: 18px 0 10px; padding-bottom: 6px; border-bottom: 1px solid rgba(42, 49, 56, 0.10);
  }}
  .exp-h3:first-child {{ margin-top: 2px; }}
  .exp-h4 {{ font-size: 14.5px; font-weight: 700; color: #274E45; margin: 12px 0 6px; }}
  .exp-hr {{ border: none; border-top: 1px solid rgba(42, 49, 56, 0.11); margin: 14px 0; }}
  .exp-p {{ font-size: 14px; line-height: 1.7; color: #3E4752; margin: 7px 0; }}
  .exp-p strong, .exp-list-body strong, .exp-table td strong {{ color: #1F262E; }}
  .exp-code {{
    display: inline-block; line-height: 1.35; vertical-align: baseline; max-width: 100%;
    background: #E2E5E8; color: #2C524B; border: 1px solid rgba(42, 49, 56, 0.12);
    border-radius: 5px; padding: 1px 6px; font-size: 13px;
    font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  }}
  .exp-list-row {{
    display: flex; align-items: flex-start; gap: 8px; margin: 5px 0;
    font-size: 14px; line-height: 1.68; color: #3E4752;
  }}
  .exp-list-row.is-sub {{ margin-left: 22px; }}
  .exp-list-num, .exp-list-dot {{
    flex-shrink: 0; font-weight: 700; color: #2C524B; min-width: 16px;
  }}
  .exp-list-body {{ flex: 1; min-width: 0; }}
  .exp-table {{
    width: 100%; border-collapse: collapse; margin: 10px 0 14px;
    background: #F4F3EF; border: 1px solid rgba(42, 49, 56, 0.12); font-size: 13.5px;
  }}
  .exp-table th {{
    background: #E4E6E8; color: #1F262E; font-weight: 700; text-align: left;
    padding: 9px 11px; border-bottom: 1px solid rgba(42, 49, 56, 0.14);
  }}
  .exp-table td {{
    padding: 9px 11px; border-top: 1px solid rgba(42, 49, 56, 0.09);
    color: #3E4752; line-height: 1.55; vertical-align: top;
  }}
  .exp-seller-box {{
    margin-top: 16px; background: #F1F5F3; border: 1px solid rgba(74, 111, 104, 0.28);
    border-left: 4px solid #4A6F68; border-radius: 10px; padding: 12px 14px;
  }}
  .exp-seller-title {{ font-size: 13.5px; font-weight: 700; color: #2C524B; margin-bottom: 5px; }}
  .exp-seller-text {{ font-size: 13.5px; line-height: 1.6; color: #1F262E; }}
  .exp-footer {{
    text-align: center; font-size: 12px; color: #5A646E; margin-top: 14px; letter-spacing: .3px;
  }}
</style>
</head>
<body>
  <div class="exp-btn-wrap">
    <button id="{btn_id}" type="button" class="exp-btn">🖼️ 下載完整報告長圖 (.png)</button>
  </div>
  <div id="{poster_id}">{poster_inner}</div>
  <script>
    (function() {{
      const btn = document.getElementById("{btn_id}");
      const posterId = "{poster_id}";
      const fileName = {png_filename_js};
      const cdns = [
        "https://cdn.jsdelivr.net/npm/html2canvas@1.4.1/dist/html2canvas.min.js",
        "https://unpkg.com/html2canvas@1.4.1/dist/html2canvas.min.js",
        "https://cdnjs.cloudflare.com/ajax/libs/html2canvas/1.4.1/html2canvas.min.js"
      ];
      function loadHtml2Canvas() {{
        if (window.html2canvas) return Promise.resolve(window.html2canvas);
        return new Promise((resolve, reject) => {{
          let idx = 0;
          function tryNext() {{
            if (idx >= cdns.length) {{
              reject(new Error("無法載入長圖繪製元件"));
              return;
            }}
            const s = document.createElement("script");
            s.src = cdns[idx++];
            s.async = true;
            s.onload = () => window.html2canvas ? resolve(window.html2canvas) : tryNext();
            s.onerror = () => tryNext();
            document.head.appendChild(s);
          }}
          tryNext();
        }});
      }}
      btn.addEventListener("click", async () => {{
        btn.disabled = true;
        btn.classList.remove("is-ok", "is-err");
        btn.textContent = "⏳ 正在產生高畫質長圖...";
        try {{
          const h2c = await loadHtml2Canvas();
          const el = document.getElementById(posterId);
          const h = Math.max(el.scrollHeight, el.offsetHeight, 600);
          const scale = h > 6500 ? 1.5 : 2;
          const canvas = await h2c(el, {{
            scale: scale,
            width: 1040,
            height: h,
            windowWidth: 1040,
            windowHeight: h,
            scrollX: 0,
            scrollY: 0,
            x: 0,
            y: 0,
            backgroundColor: "#EFECE5",
            useCORS: true,
            logging: false,
            onclone: (doc) => {{
              const n = doc.getElementById(posterId);
              if (n) {{
                n.style.position = "relative";
                n.style.left = "0px";
                n.style.top = "0px";
              }}
            }}
          }});
          const blob = await new Promise((res) => canvas.toBlob(res, "image/png"));
          if (!blob) throw new Error("圖片編碼失敗");
          const url = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = url;
          a.download = fileName;
          document.body.appendChild(a);
          a.click();
          a.remove();
          setTimeout(() => URL.revokeObjectURL(url), 5000);
          btn.classList.add("is-ok");
          btn.textContent = "✅ 長圖已下載（再次點擊可重存）";
        }} catch (err) {{
          btn.classList.add("is-err");
          btn.textContent = "⚠️ 無法產生長圖（請改用右側 .md 下載）";
        }} finally {{
          btn.disabled = false;
        }}
      }});
    }})();
  </script>
</body>
</html>"""
    components.html(export_doc, height=56, scrolling=False)


_st_fragment = getattr(st, "fragment", lambda fn: fn)


@_st_fragment
def render_wear_longevity_calculator(record_id: int) -> None:
    """呈現單次穿著成本（CPW）與延長穿著壽命永續計算器"""
    with st.container(border=True):
        st.markdown("#### ⏳ 穿久更永續：單次穿著成本（CPW）計算器")
        c1, c2 = st.columns(2)
        price = c1.number_input(
            "預計入手價格（NT$）",
            min_value=50,
            max_value=50000,
            value=690,
            step=50,
            key=f"cpw_price_{record_id}",
        )
        wears = c2.slider(
            "預計會穿幾次？",
            min_value=1,
            max_value=120,
            value=30,
            key=f"cpw_wears_{record_id}",
        )
        cpw = price / wears
        if wears < 10:
            tier_msg = "⚠️ 低於 10 次較容易淪為衝動快時尚，建議多想一下搭配度再決定。"
            tier_cls = "risk-high"
        elif wears < 30:
            tier_msg = "🟡 距離國際永續倡議「#30Wears（至少穿 30 次）」還差一點，再多穿幾次就回本了！"
            tier_cls = "risk-mid"
        elif wears < 60:
            tier_msg = "🟢 已達成「#30Wears」永續門檻！每多穿一次都在攤薄這件衣服的環境足跡。"
            tier_cls = "risk-low"
        else:
            tier_msg = "👕 超高實穿率！把衣服穿到淋漓盡致，就是對地球最實際、最省錢的減碳行動。"
            tier_cls = "risk-low"

        st.markdown(
            f"""
            <div class="cpw-result gw-spotlight {tier_cls}">
                <div class="cpw-main">單次穿著成本：<strong>NT$ {cpw:,.1f} / 次</strong>（共穿 {wears} 次）</div>
                <div class="cpw-sub">{html.escape(tier_msg)}</div>
                <div class="cpw-tip">💡 英國永續服飾研究（WRAP）指出，將衣物穿著壽命延長約 9 個月，即可減少約 20%～30% 的碳、水與廢棄物足跡；冷水洗與自然陰乾是最有效的延壽習慣。</div>
            </div>
            """,
            unsafe_allow_html=True,
        )


def render_taiwan_disposal_guide(kpi: dict[str, tuple[str, str, str]]) -> None:
    """依本件混紡回收分級，呈現台灣在地舊衣淘汰與循環去處指引"""
    rec_val = kpi["recycling"][0]
    is_tier1 = "第一級" in rec_val
    is_tier23 = "第二級" in rec_val or "第三級" in rec_val

    with st.expander("🇹🇼 台灣在地淘汰與舊衣循環去處指引", expanded=True):
        c1, c2, c3 = st.columns(3)
        c1.markdown(
            """
            <div class="disposal-card gw-spotlight">
                <div class="disposal-title">👕 八成新・品相良好</div>
                <div class="disposal-text">優先<strong>二手轉賣</strong>（旋轉拍賣、蝦皮二手）、參與換衣市集、親友轉贈，或捐贈給實際有需求之社福單位，讓衣物繼續被穿最環保。</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        t1_cls = "disposal-card gw-spotlight disposal-highlight" if is_tier1 else "disposal-card gw-spotlight"
        t1_tag = " <span class='tag-best'>⭐ 本件破損適用</span>" if is_tier1 else ""
        c2.markdown(
            f"""
            <div class="{t1_cls}">
                <div class="disposal-title">♻️ 破損・第一級純棉/純天然{t1_tag}</div>
                <div class="disposal-text">100% 純棉破損後非常吸水，適合<strong>剪裁成居家抹布</strong>或收納布袋；若有品牌或單一材質紡織回收專案可交付再生，否則物盡其用後依一般垃圾交清潔隊處理（切勿投入街頭舊衣回收箱）。</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        t23_cls = "disposal-card gw-spotlight disposal-highlight" if is_tier23 else "disposal-card gw-spotlight"
        t23_tag = " <span class='tag-best'>⭐ 本件破損適用</span>" if is_tier23 else ""
        c3.markdown(
            f"""
            <div class="{t23_cls}">
                <div class="disposal-title">🚫 破損・第二／三級混紡{t23_tag}</div>
                <div class="disposal-text"><strong>切勿投入街頭舊衣回收箱</strong>（多數僅收堪穿衣物，混紡破損會造成後端分選與清運負擔）；建議先作一次性擦拭後再依一般垃圾處理。</div>
            </div>
            """,
            unsafe_allow_html=True,
        )


def render_scoring_guide(compact: bool = False) -> None:
    """呈現雙核心「漂綠風險 3 檔 × 永續表現 A～D 4 級」標準與三大查核支柱"""
    if not compact:
        st.markdown(
            """
            <div class="h-deck-track" data-track-id="scoring-deck">
                <div class="h-deck-panel gw-spotlight">
                    <div>
                        <div class="guide-kicker">01 / DUAL-CORE FRAMEWORK</div>
                        <h3 class="h-panel-title">🎯 我們如何判定漂綠風險與永續表現？</h3>
                        <p class="h-panel-lead">本系統採<strong>「雙核心獨立評分」</strong>：<strong>漂綠風險（🔴／🟡／🟢）</strong>純看商家有沒有誇大環保或名實不符；<strong>永續表現分級（🏅 A～🪨 D 級）</strong>則純看衣服本身對地球的友善度，讓「沒漂綠但為一般傳統或混紡衣」也能獲得客觀評估。</p>
                    </div>
                    <div class="h-panel-foot">⭐ 綜合評分為滿分 10 顆星（漂綠 3★ ＋ 永續 4★ ＋ 回收 3★）；若具國際第三方認證，星星將自動升級為璀璨金黃星。<br>📚 永續表現四級係參考歐盟 PEFCR v3.1、法國 Ecobalyse 核心指標與 Textile Exchange 優先纖維矩陣（PFMM）轉化，僅供消費端快速體檢參考。</div>
                </div>
                <div class="h-deck-panel gw-spotlight">
                    <div>
                        <div class="guide-kicker">02 / GREENWASH RISK</div>
                        <h3 class="h-panel-title">① 漂綠風險評級（純評行銷誠實度）</h3>
                        <div class="h-item risk-high">
                            <div class="h-item-title">🔴 高風險｜高度漂綠疑慮</div>
                            <div class="h-item-body"><strong>觸發條件：</strong>無實質環保投入或材質屬第三級不可回收混紡，卻大打環保、永續牌，或使用自繪環保假標、宣稱與實物存在明確造假矛盾。</div>
                        </div>
                        <div class="h-item risk-mid">
                            <div class="h-item-title">🟡 中風險｜資訊模糊或行銷偏誇大</div>
                            <div class="h-item-body"><strong>觸發條件：</strong>雖採用大廠再生／有機原料，但將上游紗線認證寫成成衣認證、缺證號，使用模糊或絕對性環保用語，或網購隱藏關鍵比例與產地。</div>
                        </div>
                        <div class="h-item risk-low">
                            <div class="h-item-title">🟢 低風險｜無漂綠疑慮或宣稱相符</div>
                            <div class="h-item-body"><strong>觸發條件：</strong>商家未拿環保當賣點且揭露誠實，或宣稱與實物及第三方認證完全相符（沒吹牛＝低漂綠風險）。</div>
                        </div>
                    </div>
                </div>
                <div class="h-deck-panel h-deck-panel-wide gw-spotlight">
                    <div>
                        <div class="guide-kicker">03 / SUSTAINABILITY GRADE</div>
                        <h3 class="h-panel-title">② 永續表現分級（純評衣物本身對地球之友善度）</h3>
                        <div class="h-eco-2x2">
                            <div class="h-item risk-low">
                                <div class="h-item-title">🏅 A 級｜標竿永續</div>
                                <div class="h-item-body">具 <strong>GOTS、IVN BEST、OEKO-TEX® MADE IN GREEN、bluesign® bluepass（舊 PRODUCT）、C2C（銀級以上）、EU Ecolabel 或成衣級 GRS 4.0／5.0</strong> 等全面性認證，且屬第一級單一純質，無高負擔紅旗。</div>
                            </div>
                            <div class="h-item risk-b">
                                <div class="h-item-title">👕 B 級｜日常友善</div>
                                <div class="h-item-body">屬<strong>第一級 100% 單一純質天然或閉環再生纖維素纖維</strong>（純棉、亞麻、授權萊賽爾等，零微塑膠、好回收、資訊透明；台灣在地製造更佳），未具全面性認證。</div>
                            </div>
                            <div class="h-item risk-mid">
                                <div class="h-item-title">🍂 C 級｜權衡待改善</div>
                                <div class="h-item-body">無毒害紅旗之<strong>第二級同屬性混紡</strong>；或 <strong>100% 純聚酯／尼龍</strong>（含大廠再生聚酯，具微塑膠與難分解權衡）；或網購部分資訊未寫清。</div>
                            </div>
                            <div class="h-item risk-high">
                                <div class="h-item-title">🪨 D 級｜高環境負擔</div>
                                <div class="h-item-body">觸發任一紅旗：無全面性認證之<strong>第三級異質混紡或含彈性纖維</strong>、<strong>PVC、壓克力纖維、無來源一般嫘縈、PFAS 含氟塗層、僅限乾洗</strong>或賣場完全黑箱。</div>
                            </div>
                        </div>
                    </div>
                </div>
                <div class="h-deck-panel gw-spotlight">
                    <div>
                        <div class="guide-kicker">04 / THREE PILLARS</div>
                        <h3 class="h-panel-title">🔎 三大核心查核支柱</h3>
                        <div class="h-item risk-neutral">
                            <div class="h-item-title">1. 認證分層與透明揭露</div>
                            <div class="h-item-body">區分「全面性成衣認證」與「單一屬性認證（如 OEKO-TEX® STANDARD 100、BCI）」；網購賣場缺比例或產地時自動產生賣家提問範本。</div>
                        </div>
                        <div class="h-item risk-neutral">
                            <div class="h-item-title">2. 混紡回收三級制</div>
                            <div class="h-item-body">依纖維組成劃分：第一級單一純質（可閉環回收）、第二級同屬性混紡（多屬降級回收）、第三級異質混紡或含 Spandex 彈性纖維（實務回收死角）。</div>
                        </div>
                        <div class="h-item risk-neutral">
                            <div class="h-item-title">3. 七宗罪與延壽洗護</div>
                            <div class="h-item-body">拆解耗水、微塑膠與高負擔紅旗，並提供單次穿著成本計算、專屬洗護延壽與台灣在地汰換指引。</div>
                        </div>
                    </div>
                </div>
            </div>
            <div class="h-uni-scroll" data-target-track="scoring-deck">
                <button type="button" class="h-uni-arrow" data-dir="-1" aria-label="向左滑動">◀</button>
                <div class="h-uni-rail"><div class="h-uni-thumb"></div></div>
                <button type="button" class="h-uni-arrow" data-dir="1" aria-label="向右滑動">▶</button>
            </div>
            """,
            unsafe_allow_html=True,
        )
        return

    st.markdown("<div class='section-mini-title'>① 漂綠風險評級（純評行銷誠實度）</div>", unsafe_allow_html=True)
    st.markdown(
        """
        <div class="rubric-grid">
            <div class="rubric-card gw-spotlight risk-high">
                <div class="rubric-title">🔴 高風險｜高度漂綠疑慮</div>
                <div class="rubric-body">
                    <strong>觸發條件：</strong>無實質環保投入或材質屬第三級不可回收混紡，卻大打環保、永續牌，或使用自繪環保假標、宣稱與實物存在明確造假矛盾。
                </div>
            </div>
            <div class="rubric-card gw-spotlight risk-mid">
                <div class="rubric-title">🟡 中風險｜資訊模糊或行銷偏誇大</div>
                <div class="rubric-body">
                    <strong>觸發條件：</strong>雖採用大廠再生／有機原料，但將上游紗線認證寫成成衣認證、缺證號，使用模糊或絕對性環保用語，或網購隱藏關鍵比例與產地。
                </div>
            </div>
            <div class="rubric-card gw-spotlight risk-low">
                <div class="rubric-title">🟢 低風險｜無漂綠疑慮或宣稱相符</div>
                <div class="rubric-body">
                    <strong>觸發條件：</strong>商家未拿環保當賣點且揭露誠實，或宣稱與實物及第三方認證完全相符（沒吹牛＝低漂綠風險）。
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    st.markdown("<div class='section-mini-title'>② 永續表現分級（純評衣物本身對地球之友善度）</div>", unsafe_allow_html=True)
    st.markdown(
        """
        <div class="eco-grid">
            <div class="rubric-card gw-spotlight risk-low">
                <div class="rubric-title">🏅 A 級｜標竿永續</div>
                <div class="rubric-body">具 <strong>GOTS、IVN BEST、OEKO-TEX® MADE IN GREEN、bluesign® bluepass（舊 PRODUCT）、C2C（銀級以上）、EU Ecolabel 或成衣級 GRS 4.0／5.0</strong> 等全面性認證，且屬第一級單一純質，無高負擔紅旗。</div>
            </div>
            <div class="rubric-card gw-spotlight risk-b">
                <div class="rubric-title">👕 B 級｜日常友善</div>
                <div class="rubric-body">屬<strong>第一級 100% 單一純質天然或閉環再生纖維素纖維</strong>（純棉、亞麻、授權萊賽爾等，零微塑膠、好回收、資訊透明；台灣在地製造更佳），未具全面性認證。</div>
            </div>
            <div class="rubric-card gw-spotlight risk-mid">
                <div class="rubric-title">🍂 C 級｜權衡待改善</div>
                <div class="rubric-body">無毒害紅旗之<strong>第二級同屬性混紡</strong>；或 <strong>100% 純聚酯／尼龍</strong>（含大廠再生聚酯，具微塑膠與難分解權衡）；或網購部分資訊未寫清。</div>
            </div>
            <div class="rubric-card gw-spotlight risk-high">
                <div class="rubric-title">🪨 D 級｜高環境負擔</div>
                <div class="rubric-body">觸發任一紅旗：無全面性認證之<strong>第三級異質混紡或含彈性纖維</strong>、<strong>PVC、壓克力纖維、無來源一般嫘縈、PFAS 含氟塗層、僅限乾洗</strong>或賣場完全黑箱。</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.caption("📚 永續表現四級係參考歐盟 PEFCR v3.1、法國 Ecobalyse 核心指標與 Textile Exchange 優先纖維矩陣（PFMM）轉化，僅供消費端快速體檢參考。")


def render_recycling_guide() -> None:
    """呈現混紡回收難度分頁專屬的「三級分類」白話定義卡片"""
    st.markdown(
        """
        <div class="rubric-grid">
            <div class="rubric-card gw-spotlight risk-low">
                <div class="rubric-title">♻️ 第一級｜100% 單一純質・可「衣到衣」閉環回收</div>
                <div class="rubric-body">
                    <strong>定義與條件：</strong>衣服主體只用<strong>一種材質（100%）</strong>做成（例如 100% 純棉、100% 聚酯纖維、100% 羊毛），沒有混其他纖維。<br>
                    <strong>白話意義：</strong>回收廠不需費力挑除雜質，直接切碎重新紡紗或溶解重抽，就能再製成同等級的新布與新衣（衣到衣循環），回收價值最高。
                </div>
            </div>
            <div class="rubric-card gw-spotlight risk-mid">
                <div class="rubric-title">🔄 第二級｜同屬性混紡・多屬降級回收</div>
                <div class="rubric-body">
                    <strong>定義與條件：</strong>由兩種以上<strong>同為天然材質</strong>（如棉＋亞麻）或<strong>同為人造化纖</strong>（如聚酯＋尼龍）混紡，但沒有含彈性纖維。<br>
                    <strong>白話意義：</strong>雖然同大類，但不同纖維耐溫與縮率不同、很難拆開提純，實務上多只能「降級」打碎做成抹布、填充棉或隔音墊，很難再變回新衣服。
                </div>
            </div>
            <div class="rubric-card gw-spotlight risk-high">
                <div class="rubric-title">⛔ 第三級｜異質混紡或含彈性纖維・回收死角</div>
                <div class="rubric-body">
                    <strong>定義與條件：</strong>把天然纖維與塑膠化纖混在一起（如棉＋聚酯），或混入任何比例的<strong>彈性纖維（英文常見 Spandex / Elastane / Lycra，類似橡皮筋的伸縮材質）</strong>。<br>
                    <strong>白話意義：</strong>現有技術極難把不同性質的材質分開，彈性纖維也會卡住機器；淘汰後多只能焚化或掩埋，因此最需要透過正確洗護延長穿著壽命。
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.caption("📚 分類邏輯依據：參考 Ellen MacArthur Foundation《A New Textiles Economy》紡織循環經濟架構、紡織回收分選實務及台灣環境部資源循環署單一材質設計方向彙整。")


@st.dialog("🎯 我們如何判定漂綠風險？（補充說明）", width="large")
def open_scoring_guide_dialog() -> None:
    """以可關閉的彈出視窗呈現評分標準與三大查核支柱，不清空或覆蓋目前報告"""
    render_scoring_guide(compact=False)
    st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
    if st.button("✖️ 關閉說明，繼續查看報告", type="primary", use_container_width=True):
        st.rerun()


def render_report_dashboard(record: dict) -> None:
    """以「頂部總覽卡 ＋ 4 大永續維度 ＋ 分頁切換」渲染完成後的檢驗報告"""
    report_text = clean_report_text(record["report"])
    elapsed = record["elapsed"]
    retrieved_kb = record.get("kb_text", "")
    is_online_mode = bool(record.get("is_online_mode", False))
    sections = parse_report_sections(report_text)
    kpi = extract_kpi_summary(report_text, sections)
    sdata = record.get("sustain_data") or parse_sustain_data("", report_text, sections, kpi, is_online_mode)
    if "eco_grade" not in sdata:
        sdata = {**sdata, "eco_grade": parse_sustain_data("", report_text, sections, kpi, is_online_mode)["eco_grade"]}
    kpi = sync_kpi_with_sustain_data(kpi, sdata)
    star_info = compute_star_rating(kpi, sdata, is_online_mode=is_online_mode)

    top_l, top_r = st.columns([3, 1.2])
    if star_info.get("is_unrated"):
        top_l.info(f"ℹ️ 未偵測到服飾成分或認證資訊（暫不評級・耗時 **{elapsed:.1f}** 秒）")
    else:
        top_l.success(f"✅ 分析完成（總耗時 **{elapsed:.1f}** 秒）")
    if top_r.button("📖 查看評分說明", use_container_width=True):
        open_scoring_guide_dialog()
    if record.get("source_url"):
        src_label = record.get("source_url_title") or urllib.parse.urlparse(record["source_url"]).netloc
        st.caption(f"🌐 本次已直接讀取商品網頁分析：{src_label}")
    if record.get("truncated"):
        st.warning("⚠️ 本次報告內容較長，末尾可能受限於單次輸出上限而略微截斷；建議可重新分析或精簡輸入文字。")

    render_star_summary_banner(star_info)
    render_kpi_cards(kpi, sdata, star_info)
    render_sustain_dimensions(sdata)
    st.markdown("<div style='height:10px'></div>", unsafe_allow_html=True)

    has_sec2 = 2 in sections
    has_core_tabs = len(sections) >= 4 and all(k in sections for k in (1, 3, 4, 5))

    file_ts = re.sub(r"[^0-9]", "", _format_record_time(record.get("time"), record_id=record.get("id"))) or _now_tw_str("%Y%m%d%H%M%S")
    full_md = build_full_markdown_export(record, report_text, kpi, sdata, star_info)

    if has_core_tabs:
        tab1_label = "📋 總評與對照" if has_sec2 else "📋 風險總評"
        tab1, tab2, tab3, tab4, tab5 = st.tabs([
            tab1_label,
            "♻️ 混紡回收",
            "🚨 漂綠與足跡",
            "🧺 洗護與替代",
            "📄 完整報告",
        ])
        with tab1:
            part12 = "\n\n".join(s for s in (sections.get(1), sections.get(2)) if s)
            st.markdown(part12 or report_text)
            st.caption("💡 第一頁僅呈現精簡評級結論；想了解材質是什麼、為何好／難回收與環境足跡詳解，請切換上方「♻️ 混紡回收」或「🚨 漂綠與足跡」分頁。")
            render_seller_question_box(sdata, is_online_mode)
            with st.expander("📖 什麼是 🔴 高風險／🟡 中風險／🟢 低風險？（風險評級標準說明）"):
                render_scoring_guide(compact=True)
        with tab2:
            st.markdown(sections.get(3, "（本報告未獨立切出混紡回收段落，請切換至「完整報告」檢視）"))
            with st.expander("📖 什麼是第一級／第二級／第三級？（混紡回收難度分級說明）"):
                render_recycling_guide()
        with tab3:
            render_env_impact_bars(sdata)
            st.markdown(sections.get(4, "（本報告未獨立切出漂綠查核段落，請切換至「完整報告」檢視）"))
        with tab4:
            st.markdown(sections.get(5, "（本報告未獨立切出洗護建議段落，請切換至「完整報告」檢視）"))
            render_wear_longevity_calculator(record["id"])
            render_taiwan_disposal_guide(kpi)
        with tab5:
            st.markdown(report_text)
            st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
            dl_col1, dl_col2 = st.columns([1.15, 1])
            with dl_col1:
                render_report_png_export_button(record, report_text, kpi, sdata, star_info)
            with dl_col2:
                st.download_button(
                    "⬇️ 下載完整檢驗報告 (.md)",
                    data=full_md.encode("utf-8"),
                    file_name=f"服飾永續檢驗報告_{file_ts}.md",
                    mime="text/markdown",
                    use_container_width=True,
                    key=f"dl_md_tab_{record.get('id', file_ts)}",
                )
    else:
        if not star_info.get("is_unrated"):
            render_env_impact_bars(sdata)
        st.markdown(report_text)
        render_seller_question_box(sdata, is_online_mode)
        if not star_info.get("is_unrated"):
            render_wear_longevity_calculator(record["id"])
            render_taiwan_disposal_guide(kpi)
        st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
        dl_col1, dl_col2 = st.columns([1.15, 1])
        with dl_col1:
            render_report_png_export_button(record, report_text, kpi, sdata, star_info)
        with dl_col2:
            st.download_button(
                "⬇️ 下載完整檢驗報告 (.md)",
                data=full_md.encode("utf-8"),
                file_name=f"服飾永續檢驗報告_{file_ts}.md",
                mime="text/markdown",
                use_container_width=True,
                key=f"dl_md_flat_{record.get('id', file_ts)}",
            )
        with st.expander("📖 什麼是 🔴 高風險／🟡 中風險／🟢 低風險？（風險評級標準說明）"):
            render_scoring_guide(compact=True)
        with st.expander("📖 什麼是第一級／第二級／第三級？（混紡回收難度分級說明）"):
            render_recycling_guide()

    if retrieved_kb:
        with st.expander("📚 查看本次判讀參考的知識庫條文"):
            st.text(retrieved_kb)


def render_live_timer(
    placeholder,
    label_text: str,
    elapsed_offset: float = 0.0,
    stopped_error: bool = False,
) -> None:
    """渲染累計計時不歸零、支援偵測停止與錯誤凍結的輕量即時碼表（不跨元件覆寫，避免 React DOM 衝突）"""
    offset_ms = int(elapsed_offset * 1000)
    safe_label = html.escape(label_text)
    if stopped_error:
        with placeholder.container():
            components.html(
                f"""
                <div translate="no" style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;padding:14px 16px;background:rgba(254,242,242,0.95);color:#991B1B;border-radius:12px;border:1px solid rgba(220,38,38,0.28);font-size:14.5px;display:flex;align-items:center;box-sizing:border-box;">
                    <span style="margin-right:10px;font-size:17px;">❌</span>
                    <span>{safe_label}（總耗時 <strong>{elapsed_offset:.1f}</strong> 秒）</span>
                </div>
                """,
                height=62,
            )
        return

    with placeholder.container():
        components.html(
            f"""
            <div id="tb" translate="no" style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;padding:14px 16px;background:rgba(242,239,234,0.96);color:#222830;border-radius:12px;border:1px solid rgba(42,49,56,0.14);font-size:14.5px;display:flex;align-items:center;box-sizing:border-box;">
                <span id="ti" style="margin-right:10px;display:inline-flex;align-items:center;">{BRAND_EMBLEM_TIMER_HTML}</span>
                <span id="tm">{safe_label}（已累計 <strong id="ts" style="color:#3D635D;">{elapsed_offset:.1f}</strong> 秒）</span>
            </div>
            <script>
                const t0 = Date.now() - {offset_ms};
                let seen = false;
                const iv = setInterval(() => {{
                    const sec = ((Date.now() - t0) / 1000).toFixed(1);
                    try {{
                        const pdoc = window.parent.document;
                        const w = pdoc.querySelector('[data-testid="stStatusWidget"]');
                        if (w) {{ seen = true; }}
                        else if (seen) {{
                            clearInterval(iv);
                            const b = document.getElementById("tb");
                            if (b) {{ b.style.background="rgba(229,226,220,0.96)"; b.style.color="#475569"; b.style.borderColor="rgba(42,49,56,0.16)"; }}
                            document.getElementById("ti").innerText = "⏹️";
                            document.getElementById("tm").innerHTML = "已手動停止分析（停止前耗時 <strong>" + sec + "</strong> 秒）";
                            return;
                        }}
                        const reportEl = pdoc.querySelector('[data-gw-streaming="1"]');
                        if (reportEl) {{
                            document.getElementById("ti").innerText = "✍️";
                            const lbl = document.getElementById("tm");
                            if (lbl && !lbl.dataset.streamMode) {{
                                lbl.dataset.streamMode = "1";
                                lbl.innerHTML = "正在即時生成檢驗報告（已累計 <strong id=\\"ts\\" style=\\"color:#3D635D;\\">" + sec + "</strong> 秒）";
                            }}
                        }}
                    }} catch (e) {{}}
                    const el = document.getElementById("ts");
                    if (el) el.innerText = sec;
                }}, 250);
            </script>
            """,
            height=62,
        )


def _iter_stream_with_first_token_timeout(
    client: genai.Client,
    model_name: str,
    contents: list,
    config: types.GenerateContentConfig,
    first_token_timeout: float = FIRST_TOKEN_TIMEOUT_SEC,
    chunk_stall_timeout: float = STREAM_CHUNK_STALL_SEC,
):
    """串流呼叫 Gemini：僅在尚未出現任何可見文字時套用首字逾時；一旦開始跳字即忽略總時限，讓報告完整生成"""
    q: queue.Queue = queue.Queue()
    stop_event = threading.Event()
    stream_holder: dict = {"stream": None}

    def _close_stream() -> None:
        stream_obj = stream_holder.get("stream")
        if stream_obj is not None and hasattr(stream_obj, "close"):
            try:
                stream_obj.close()
            except Exception:
                pass

    def _worker() -> None:
        try:
            stream = client.models.generate_content_stream(
                model=model_name, contents=contents, config=config
            )
            stream_holder["stream"] = stream
            for chunk in stream:
                if stop_event.is_set():
                    break
                q.put(("chunk", chunk))
            if not stop_event.is_set():
                q.put(("done", None))
        except Exception as exc:
            if not stop_event.is_set():
                q.put(("err", exc))
        finally:
            _close_stream()

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()

    got_first_text = False
    start_ts = time.monotonic()
    last_activity_ts = start_ts

    while True:
        now = time.monotonic()
        if not got_first_text:
            remaining = first_token_timeout - (now - start_ts)
            if remaining <= 0:
                stop_event.set()
                _close_stream()
                raise TimeoutError(f"等待首字輸出超過 {int(first_token_timeout)} 秒")
            wait_sec = min(0.5, remaining)
        else:
            remaining_stall = chunk_stall_timeout - (now - last_activity_ts)
            if remaining_stall <= 0:
                stop_event.set()
                _close_stream()
                raise TimeoutError(f"串流輸出中斷超過 {int(chunk_stall_timeout)} 秒")
            wait_sec = min(0.5, remaining_stall)

        try:
            kind, payload = q.get(timeout=wait_sec)
        except queue.Empty:
            continue

        if kind == "done":
            break
        if kind == "err":
            raise payload

        last_activity_ts = time.monotonic()
        if getattr(payload, "text", None):
            got_first_text = True
        yield payload


def _collect_url_statuses(resp_obj, out_list: list[tuple[str, str]]) -> None:
    """從模型回應或串流區塊萃取網址實際讀取狀態，供後續防誤判保底"""
    try:
        cands = getattr(resp_obj, "candidates", None) or ()
        for cand in cands:
            uc_meta = getattr(cand, "url_context_metadata", None)
            for item in (getattr(uc_meta, "url_metadata", None) or ()):
                r_url = str(getattr(item, "retrieved_url", "") or "")
                r_status = str(getattr(item, "url_retrieval_status", "") or "")
                if r_url or r_status:
                    out_list.append((r_url, r_status))
    except Exception:
        pass


def run_ai_analysis(
    api_keys: tuple[str, ...],
    invalid_keys: set[int],
    image_bytes_list: list[bytes],
    claim_text: str,
    retrieved_kb: str,
    is_online_mode: bool = False,
    source_url: str = "",
    source_url_title: str = "",
) -> dict | None:
    """執行多節點與雙模型輪替之串流快篩分析，完成後回傳結構化報告紀錄"""
    system_prompt = (
        f"{BASE_SYSTEM_PROMPT}\n\n【專屬審查知識庫精選規則】：\n{retrieved_kb}"
        if retrieved_kb
        else BASE_SYSTEM_PROMPT
    )

    has_claim_text = bool(claim_text.strip())
    has_source_url = bool(source_url.strip())
    if has_source_url and image_bytes_list:
        mode_hint = (
            "【本次輸入模式】：使用者同時提供了商品網頁連結與實物／補充圖片。"
            "請直接讀取商品網頁中的品牌環保／永續宣傳、材質成分、產地與認證字號（自動忽略導覽列、推薦商品與尺寸表等雜訊），"
            "並與上傳圖片進行交叉查核，完整輸出第 1～5 點（包含第 2 點【宣傳 vs. 實際成分交叉對照表】）。"
        )
    elif has_source_url:
        mode_hint = (
            "【本次輸入模式】：使用者處於「網購下單前（免水洗標）」模式並提供商品網頁連結。"
            "請直接讀取該網頁中的商品名稱、法定纖維成分與比例、產地、洗滌說明、第三方認證標章／字號及環保宣稱，"
            "自動忽略導覽列、頁尾、推薦商品與尺寸表等無關雜訊；"
            "因本次為網頁／網購文字檢驗而非實拍照片，第 1 區請使用「✅ 頁面已確認」與「❓ 頁面未顯示」，並避免使用「未拍到、補拍」等拍照措辭；"
            "若網頁仍欠缺確切比例、是否含彈性纖維或產地，請具體指出資訊缺口，並在末尾 ===SUSTAIN_DATA=== 的『賣家提問』欄位產出禮貌實用的私訊提問範本；"
            "完整輸出第 1～5 點（包含第 2 點【宣傳 vs. 實際成分交叉對照表】）。"
        )
    elif is_online_mode:
        mode_hint = (
            "【本次輸入模式】：使用者處於「網購下單前（免水洗標）」模式，"
            "僅有賣場文字規格或商品頁截圖，沒有實體水洗標照片。"
            "請直接依已提供資訊評估永續與漂綠風險，具體點出未標示的成分比例／產地／彈性纖維缺口，"
            "因本次為網購規格／截圖檢驗而非實拍照片，第 1 區請使用「✅ 頁面已確認」與「❓ 頁面未顯示」，並避免使用「未拍到、補拍」等拍照措辭；"
            "並在末尾 ===SUSTAIN_DATA=== 的『賣家提問』欄位產出禮貌實用的私訊提問範本；"
            "完整輸出第 1～5 點（包含第 2 點【宣傳 vs. 實際成分交叉對照表】）。"
        )
    elif has_claim_text or len(image_bytes_list) > 1:
        mode_hint = (
            "【本次輸入模式】：使用者已提供多張圖片或品牌宣傳文字（未手動區分現場／網購，請自動依內容判別）。"
            "請先自動辨識圖片是「實體水洗標／吊牌」還是「網購賣場／商品頁截圖」："
            "若為網購商品頁截圖（無實體水洗標），第 1 區請改用「✅ 頁面已確認」與「❓ 頁面未顯示」、避免要求「補拍」，並於資訊缺漏時在末尾 ===SUSTAIN_DATA=== 的『賣家提問』欄位產出禮貌實用的私訊提問範本；"
            "若包含品牌宣傳文案或環保宣稱圖，請完整輸出第 1～5 點（包含第 2 點【宣傳 vs. 實際成分交叉對照表】）。"
        )
    elif len(image_bytes_list) == 1:
        mode_hint = (
            "【本次輸入模式】：使用者未填寫宣傳文字且僅上傳 1 張圖片（請自動依圖片內容判別為實體標籤或網購截圖）。"
            "若該圖為「網購商品頁／賣場截圖」（無實體水洗標），第 1 區請改用「✅ 頁面已確認」與「❓ 頁面未顯示」、避免要求「補拍」，"
            "若資訊缺漏請在末尾 ===SUSTAIN_DATA=== 的『賣家提問』欄位產出私訊提問範本，且若圖含品牌宣稱或賣場規格請完整輸出第 1～5 點；"
            "若僅為單張實體水洗標／成分標籤照片且無任何品牌環保／永續宣傳標語，"
            "請直接省略【宣傳 vs. 實際成分交叉對照表】，並將後續三個章節直接順編為 "
            "### 2. 【混紡回收難度拆解】、### 3. 【漂綠七宗罪與環境足跡查核】、### 4. 【永續替代與洗護建議】（維持 1、2、3、4 連貫編號）。"
        )
    else:
        mode_hint = "【本次輸入模式】：請依據提供的資料審查並輸出報告。"

    user_contents: list = [
        f"請嚴格依據專屬審查知識庫規範與以下實物資料，產出客製化且各區職責不重複的審查報告（第 1 區【風險評級】務必維持 3 秒懶人包極簡風格、只講給分結論不介紹材質，將材質與回收原理統一留至【混紡回收難度拆解】等後續分頁詳述）。\n{mode_hint}"
    ]
    use_part_bytes = hasattr(types.Part, "from_bytes")
    for idx_img, img_bytes in enumerate(image_bytes_list, start=1):
        img_part = (
            types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg")
            if use_part_bytes
            else Image.open(io.BytesIO(img_bytes))
        )
        user_contents.extend([f"【圖片 {idx_img}】", img_part])
    if has_source_url:
        user_contents.append(f"【商品網頁連結（請直接讀取此頁面完整內容進行審查）】：\n{source_url.strip()}")
    if has_claim_text:
        user_contents.append(f"【品牌宣傳文字】：\n{claim_text.strip()}")

    active_thinking_budget = URL_THINKING_BUDGET if has_source_url else THINKING_BUDGET
    config_kwargs = {
        "system_instruction": system_prompt,
        "temperature": 0.2,
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "thinking_config": types.ThinkingConfig(thinking_budget=active_thinking_budget),
    }
    if image_bytes_list and hasattr(types, "MediaResolution"):
        config_kwargs["media_resolution"] = types.MediaResolution.MEDIA_RESOLUTION_HIGH
    if has_source_url and hasattr(types, "UrlContext"):
        config_kwargs["tools"] = [types.Tool(url_context=types.UrlContext())]
    gen_config = types.GenerateContentConfig(**config_kwargs)

    valid_indices = [i for i in range(len(api_keys)) if i not in invalid_keys] or list(range(len(api_keys)))
    random.shuffle(valid_indices)
    pick_key = lambda n: valid_indices[n % len(valid_indices)]

    attempt_plan = (
        (MODELS_TO_TRY[0], pick_key(0), True, SDK_REQUEST_TIMEOUT_MS),  # 第 1 順位：主力模型（節點 A｜串流）
        (MODELS_TO_TRY[1], pick_key(1), True, SDK_REQUEST_TIMEOUT_MS),  # 第 2 順位：備援模型（節點 B｜串流，避開同模型尖峰塞車）
        (MODELS_TO_TRY[0], pick_key(2), True, SDK_REQUEST_TIMEOUT_MS),  # 第 3 順位：主力模型（節點 C｜串流備援）
    )

    timer_box = st.empty()
    retry_box = st.empty()
    report_box = st.empty()

    start_time = time.time()
    # 全程只建立一次計時器 iframe，避免重試時反覆銷毀 DOM 節點
    timer_label = (
        "正在讀取商品網頁並分析成分與永續資訊"
        if has_source_url and not image_bytes_list
        else "正在分析衣物成分與永續資訊"
    )
    render_live_timer(timer_box, timer_label, elapsed_offset=0.0)

    full_text = ""
    is_truncated = False
    error_logs: list[str] = []
    last_was_auth_err = False
    url_fetch_blocked = False

    def _check_max_tokens(resp_obj) -> bool:
        try:
            cands = getattr(resp_obj, "candidates", None) or ()
            for cand in cands:
                fr = str(getattr(cand, "finish_reason", "") or "")
                if "MAX_TOKENS" in fr:
                    return True
        except Exception:
            pass
        return False

    for attempt_idx, (model_name, k_idx, use_stream, timeout_ms) in enumerate(attempt_plan, start=1):
        if k_idx in invalid_keys:
            continue
        if attempt_idx > 1:
            retry_box.caption(f"⏳ 目前伺服器尖峰較忙碌，正在自動切換備援通道重試（第 {attempt_idx} / {len(attempt_plan)} 順位）...")
            if not last_was_auth_err:
                time.sleep(min(3.0, 1.2 * (attempt_idx - 1)))

        client = get_genai_client(api_keys[k_idx], timeout_ms)
        attempt_truncated = False
        attempt_url_statuses: list[tuple[str, str]] = []
        try:
            if use_stream:
                chunks_buf: list[str] = []
                last_render = 0.0
                cleared_retry_hint = False
                for chunk in _iter_stream_with_first_token_timeout(
                    client, model_name, user_contents, gen_config
                ):
                    if _check_max_tokens(chunk):
                        attempt_truncated = True
                    _collect_url_statuses(chunk, attempt_url_statuses)
                    if not chunk.text:
                        continue
                    if not cleared_retry_hint:
                        retry_box.empty()
                        cleared_retry_hint = True
                    now = time.time()
                    chunks_buf.append(chunk.text)
                    # 節流重繪，大幅降低 WebSocket 與瀏覽器排版負荷
                    if now - last_render >= STREAM_UPDATE_INTERVAL:
                        last_render = now
                        stream_md = clean_report_text("".join(chunks_buf), strip_partial=True) + " ▌"
                        report_box.markdown(
                            f'<div data-gw-streaming="1" class="notranslate" translate="no">\n\n{stream_md}\n\n</div>',
                            unsafe_allow_html=True,
                        )
                full_text = "".join(chunks_buf)
            else:
                resp = client.models.generate_content(
                    model=model_name, contents=user_contents, config=gen_config
                )
                attempt_truncated = _check_max_tokens(resp)
                _collect_url_statuses(resp, attempt_url_statuses)
                if resp and resp.text:
                    full_text = resp.text

            if not full_text:
                raise RuntimeError("模型回傳空白內容")
            if has_source_url and attempt_url_statuses and not any("SUCCESS" in st_val for _, st_val in attempt_url_statuses):
                if not image_bytes_list and not has_claim_text:
                    url_fetch_blocked = True
                    full_text = ""
                    break
            is_truncated = attempt_truncated
            break
        except Exception as e:
            err_str = str(e)
            last_was_auth_err = any(tok in err_str for tok in ("401", "API key not valid", "UNAUTHENTICATED"))
            if last_was_auth_err:
                invalid_keys.add(k_idx)
            error_logs.append(err_str)
            full_text = ""

    total_elapsed = time.time() - start_time
    if url_fetch_blocked:
        report_box.empty()
        render_live_timer(
            timer_box,
            "此商品網頁於讀取時受到網站限制，已暫停分析",
            elapsed_offset=total_elapsed,
            stopped_error=True,
        )
        retry_box.warning(
            "⚠️ 雖然前置連線正常，但 AI 實際讀取此網頁時遭到網站限制（或需登入驗證），為避免誤判已暫停分析。"
            "請改點左下角 **＋** 上傳商品頁截圖，或複製賣場規格文字貼上！"
        )
        return None

    if full_text:
        clean_final = clean_report_text(full_text)
        if clean_final.count("**") % 2 == 1 and clean_final.rstrip().endswith("**"):
            clean_final = clean_final.rstrip()[:-2].rstrip()
        parsed_sections = parse_report_sections(clean_final)
        parsed_kpi = extract_kpi_summary(clean_final, parsed_sections)
        sustain_data = parse_sustain_data(full_text, clean_final, parsed_sections, parsed_kpi, is_online_mode)
        parsed_kpi = sync_kpi_with_sustain_data(parsed_kpi, sustain_data)
        preview = clean_final[:150]
        dot = "🔴" if "🔴" in preview else ("🟡" if "🟡" in preview else ("🟢" if "🟢" in preview else "⚪"))
        default_tag = "網購規格快篩" if is_online_mode else "水洗標單獨體檢"
        if claim_text.strip():
            raw_sn = claim_text.strip()
        elif has_source_url:
            raw_sn = " ".join(source_url_title.split()) or "🔗 網頁快篩"
        else:
            raw_sn = default_tag
        snippet = raw_sn[:14] + ("…" if len(raw_sn) > 14 else "")
        return {
            "id": int(time.time() * 1000),
            "time": _now_tw_str("%Y/%m/%d %H:%M:%S"),
            "label": f"{dot} {snippet}",
            "report": clean_final,
            "elapsed": total_elapsed,
            "kb_text": retrieved_kb,
            "truncated": is_truncated,
            "is_online_mode": is_online_mode,
            "source_url": source_url.strip(),
            "source_url_title": source_url_title.strip(),
            "sustain_data": sustain_data,
        }

    # 失敗時以同類型的靜態紅框取代碼表並凍結秒數，避免跨元件替換觸發 React removeChild 錯誤
    render_live_timer(
        timer_box,
        "目前服務忙碌或連線失敗，請稍後再試",
        elapsed_offset=total_elapsed,
        stopped_error=True,
    )
    retry_box.caption("💡 提示：目前 AI 伺服器尖峰流量較高，請稍等幾秒再試一次；若剛更新雲端設定，建議按右下角 Manage app → Reboot app 重啟生效。")
    if error_logs:
        with st.expander("ℹ️ 查看錯誤詳情"):
            st.markdown("\n".join(f"- {err}" for err in error_logs))
    return None


# --- 初始化狀態與快取資料 ---
env_path = os.path.join(BASE_DIR, ".env")
env_mtime = os.path.getmtime(env_path) if os.path.exists(env_path) else 0.0
API_KEYS = load_api_keys(env_mtime)
SUPABASE_URL, SUPABASE_KEY = load_supabase_config(env_mtime)
HAS_SUPABASE = bool(SUPABASE_URL and SUPABASE_KEY)
UNLIMITED_HISTORY_USERS = load_unlimited_history_users(env_mtime)
api_keys_sig = hashlib.sha256(",".join(API_KEYS).encode("utf-8")).hexdigest()[:16] if API_KEYS else ""
if st.session_state.get("_api_keys_sig") != api_keys_sig:
    st.session_state["_api_keys_sig"] = api_keys_sig
    st.session_state["invalid_key_indices"] = set()
invalid_key_indices: set[int] = st.session_state.setdefault("invalid_key_indices", set())
scan_history: list[dict] = st.session_state.setdefault("scan_history", [])
st.session_state.setdefault("current_report", None)
st.session_state.setdefault("use_kb_enabled", True)
st.session_state.setdefault("auth_user", None)
st.session_state.setdefault("cloud_history", [])
st.session_state.setdefault("auth_feedback", None)
st.session_state.setdefault("gw_url_input", "")
st.session_state.setdefault("gw_url_check", None)
st.session_state.setdefault("gw_url_clear_pending", False)
st.session_state.setdefault("gw_dock_reset_ver", 0)

KB_FILES, KB_CHUNKS_BY_FILE, KB_WARNINGS = load_local_knowledge_bases(
    KB_FOLDER, get_kb_signature(KB_FOLDER)
)


def _flat_html(raw: str) -> str:
    """壓平多行 HTML，避免縮排被 Streamlit Markdown 誤判為程式碼區塊。"""
    return "".join(line.strip() for line in raw.splitlines())


def build_about_overlay_html() -> str:
    """建構純前端零延遲切換的「永續專題與簡介」覆蓋層完整 HTML（Vercel 左右交替 × Linear 雙層重疊漸隱）。"""
    return _flat_html(
        f"""
        <div class="ab-overlay-inner">
            <header class="ab-overlay-nav">
                <button type="button" class="gw-nav-about-btn is-back" data-gw-close-about="1">← 返回首頁</button>
                <div class="top-brand">
                    <button type="button" class="brand-badge gw-home-badge" data-gw-go-home="1" title="回到首頁並清除輸入" aria-label="回到首頁並清除輸入">{BRAND_EMBLEM_NAV_HTML}</button>
                    <span class="brand-title">服飾永續與漂綠檢驗助手</span>
                    <span class="brand-sub">永續專題 ｜ 為何檢驗服飾與防範漂綠</span>
                </div>
            </header>
            <section class="ab-hero">
                <div class="ab-eyebrow">ABOUT &amp; SUSTAINABILITY REPORT</div>
                <h1 class="ab-hero-title">穿在身上的地球帳單：看懂每一件衣服背後的真實代價</h1>
                <p class="ab-hero-lead">
                    吊牌上一句「天然環保、愛地球」，背後可能是難以分離的石化混紡與高耗水染整。
                    我們把國際紡織規範與供應鏈查核規則化繁為簡，幫你在結帳前與看水洗標時<strong>幾秒看穿真實成分、拆解漂綠話術</strong>。
                </p>
                <div class="ab-pill-row">
                    <a class="about-toc-link" href="#sec-shopping" data-scroll-target="sec-shopping">01 隨意購物的地球代價</a>
                    <a class="about-toc-link" href="#sec-supply-chain" data-scroll-target="sec-supply-chain">02 供應鏈與漂綠警訊</a>
                    <a class="about-toc-link" href="#sec-tw-facts" data-scroll-target="sec-tw-facts">03 混紡回收與台灣現況</a>
                    <a class="about-toc-link" href="#sec-mission" data-scroll-target="sec-mission">04 雙核心檢驗初心</a>
                </div>
            </section>
            <section id="sec-shopping" class="ab-split">
                <div class="ab-copy">
                    <p class="ab-lead">
                        全球服飾業每年消耗逾 5,300 萬公噸纖維，<span class="ab-muted">卻有高達 87% 最終走向掩埋或焚化。</span>
                    </p>
                    <div class="ab-feat-group">
                        <div class="ab-feat-label">關鍵環境衝擊</div>
                        <div class="ab-feat-list">
                            <div class="ab-feat-item">
                                衣到衣閉環回收率 &lt; 1%
                                <span class="ab-feat-sub">超過 97% 仍仰賴原生石化與棉花原料，絕大多數舊衣無法回到新衣循環（Ellen MacArthur Foundation；消費後閉環再生更低於 0.1%）。</span>
                            </div>
                            <div class="ab-feat-item">
                                年耗淡水 930 億立方公尺
                                <span class="ab-feat-sub">佔全球 4% 淡水取用量，紡織染整佔 20% 工業水污染；傳統慣行棉每公斤總水足跡約 8,900–10,000 公升，並消耗全球約 16% 殺蟲劑。</span>
                            </div>
                            <div class="ab-feat-item">
                                每年 50 萬公噸塑膠微粒入海
                                <span class="ab-feat-sub">聚酯、尼龍與彈性纖維機洗脫落的微纖維，約佔海洋初級微塑膠 35%（IUCN），最高可達 40% 穿透傳統污水處理廠。</span>
                            </div>
                            <div class="ab-feat-item">
                                單件衣物平均穿著次數下滑 36%
                                <span class="ab-feat-sub">產量 15 年翻倍、超快時尚單品常僅穿 7–10 次即淘汰；反之，穿著次數倍增可減碳 44%。</span>
                            </div>
                        </div>
                    </div>
                </div>
                <div class="ab-showcase">
                    <h2 class="ab-stage-title">隨意購物的一瞬間，正在透支地球的環境帳單</h2>
                    <p class="ab-stage-hint">點擊底層卡片可將整張卡片拉至最上層檢視</p>
                    <div class="ab-stage-fade-y"><div class="ab-stage-fade-x">
                        <div class="ab-overlap-stage">
                            <div class="ab-layer-back gw-spotlight" role="button" tabindex="0" aria-pressed="false" title="點擊切換前後層級">
                                <div class="ab-win-head">
                                    <span>全球服飾纖維生命週期流向</span>
                                    <span class="ab-win-meta">EMF BENCHMARK</span>
                                </div>
                                <div class="ab-flow-row">
                                    <div class="ab-flow-label"><span>掩埋與焚化去向</span><span>87%</span></div>
                                    <div class="ab-flow-bar"><div class="ab-flow-fill" style="width:87%;background:#B85858"></div></div>
                                </div>
                                <div class="ab-flow-row">
                                    <div class="ab-flow-label"><span>降級隔熱棉／擦拭布</span><span>12%</span></div>
                                    <div class="ab-flow-bar"><div class="ab-flow-fill" style="width:12%;background:#C88A2E"></div></div>
                                </div>
                                <div class="ab-flow-row">
                                    <div class="ab-flow-label"><span>衣到衣閉環再生</span><span>&lt; 1%</span></div>
                                    <div class="ab-flow-bar"><div class="ab-flow-fill" style="width:2%;background:#3E7C74"></div></div>
                                </div>
                            </div>
                            <div class="ab-layer-front gw-spotlight" role="button" tabindex="0" aria-pressed="true" title="點擊切換前後層級">
                                <div class="ab-win-head">
                                    <span>服飾碳排、水足跡與壽命衝擊分佈</span>
                                    <span class="ab-win-meta">44% CO2E SAVED AT 2X WEAR</span>
                                </div>
                                <div class="ab-plot-wrap">
                                    <div class="ab-plot-grid">
                                        <div class="ab-plot-line"></div>
                                        <div class="ab-plot-line"></div>
                                        <div class="ab-plot-line"></div>
                                        <div class="ab-plot-line"></div>
                                    </div>
                                    <div class="ab-plot-trend" style="top:34%;background:linear-gradient(90deg,rgba(196,78,78,.38),rgba(200,138,46,.35),rgba(62,124,116,.45))"></div>
                                    <div class="ab-plot-trend" style="top:64%;background:linear-gradient(90deg,rgba(42,49,56,.14),rgba(62,124,116,.38))"></div>
                                    <span class="ab-dot is-coral" style="left:12%;top:22%"></span>
                                    <span class="ab-dot is-coral" style="left:16%;top:31%"></span>
                                    <span class="ab-dot is-coral" style="left:14%;top:42%"></span>
                                    <span class="ab-dot is-coral" style="left:21%;top:27%"></span>
                                    <span class="ab-dot is-coral" style="left:25%;top:48%"></span>
                                    <span class="ab-dot is-coral" style="left:19%;top:55%"></span>
                                    <span class="ab-dot is-amber" style="left:36%;top:36%"></span>
                                    <span class="ab-dot is-amber" style="left:41%;top:49%"></span>
                                    <span class="ab-dot is-amber" style="left:39%;top:62%"></span>
                                    <span class="ab-dot is-amber" style="left:46%;top:28%"></span>
                                    <span class="ab-dot is-amber" style="left:49%;top:54%"></span>
                                    <span class="ab-dot is-teal" style="left:60%;top:44%"></span>
                                    <span class="ab-dot is-teal" style="left:64%;top:58%"></span>
                                    <span class="ab-dot is-teal" style="left:68%;top:71%"></span>
                                    <span class="ab-dot is-teal" style="left:72%;top:38%"></span>
                                    <span class="ab-dot is-teal" style="left:76%;top:63%"></span>
                                    <span class="ab-dot is-teal" style="left:82%;top:51%"></span>
                                    <span class="ab-dot is-teal" style="left:87%;top:69%"></span>
                                    <div class="ab-plot-ticks">
                                        <span>超快時尚 7–10 次</span>
                                        <span>慣行混紡</span>
                                        <span>純質耐穿 2x 壽命</span>
                                        <span>永續閉環</span>
                                    </div>
                                </div>
                            </div>
                        </div>
                    </div></div>
                </div>
            </section>
            <section id="sec-supply-chain" class="ab-split is-reverse">
                <div class="ab-showcase">
                    <h2 class="ab-stage-title">供應鏈組織與法規揭露：藏在綠色口號後的漂綠黑箱</h2>
                    <p class="ab-stage-hint">點擊底層卡片可將整張卡片拉至最上層檢視</p>
                    <div class="ab-stage-fade-y"><div class="ab-stage-fade-x">
                        <div class="ab-overlap-stage">
                            <div class="ab-layer-back gw-spotlight" role="button" tabindex="0" aria-pressed="false" title="點擊切換前後層級">
                                <div class="ab-win-head">
                                    <span>供應鏈高風險稽核紀錄</span>
                                    <span class="ab-win-meta">4 ACTIVE FLAGS</span>
                                </div>
                                <div class="ab-trk-row"><span class="ab-trk-dot" style="background:#C44444"></span><span class="ab-trk-id">EU-2026</span><span>禁用無實據 Eco-Friendly / Green，跨境違規罰款上限至少達年營收 4%</span></div>
                                <div class="ab-trk-row"><span class="ab-trk-dot" style="background:#C44444"></span><span class="ab-trk-id">UL-SIN</span><span>以 20% 再生紗或 STANDARD 100 掩蓋異質混紡</span></div>
                                <div class="ab-trk-row"><span class="ab-trk-dot" style="background:#C88A2E"></span><span class="ab-trk-id">TE-301</span><span>挪用上游布廠企業證書（SC）冒充成衣交易追溯</span></div>
                                <div class="ab-trk-row"><span class="ab-trk-dot" style="background:#C88A2E"></span><span class="ab-trk-id">CHEM-04</span><span>一般黏膠纖維（嫘縈）CS₂ 劇毒溶劑、PFAS 含氟防潑水與資訊黑箱</span></div>
                            </div>
                            <div class="ab-layer-front gw-spotlight" role="button" tabindex="0" aria-pressed="true" title="點擊切換前後層級">
                                <div class="ab-win-head">
                                    <span>supply-chain-audit / greenwash-diff.check</span>
                                    <span class="ab-win-meta">EmpCo × TE-301</span>
                                </div>
                                <div class="ab-diff-list">
                                    <div class="ab-diff-line is-del"><span class="ab-diff-ln">01</span><span>- 品牌宣稱：「100% 純淨環保竹纖、愛地球認證（附自繪綠葉章）」</span></div>
                                    <div class="ab-diff-line is-add"><span class="ab-diff-ln">02</span><span>+ 實測判讀：實為化學抽絲黏膠（嫘縈）＋彈性纖，無 FSC 來源與可驗標章編號</span></div>
                                    <div class="ab-diff-line is-del"><span class="ab-diff-ln">03</span><span>- 常見誤導：僅含 20% rPET 或僅取無毒 STANDARD 100 即喊全件永續</span></div>
                                    <div class="ab-diff-line is-add"><span class="ab-diff-ln">04</span><span>+ 規範門檻：GRS 吊牌須 ≥ 50% 且具品牌端字號；EmpCo 禁空泛詞</span></div>
                                    <div class="ab-diff-line is-ctx"><span class="ab-diff-ln">05</span><span>  台灣環境部指引：真實有效・範圍相稱・禁模糊絕對用語</span></div>
                                </div>
                            </div>
                        </div>
                    </div></div>
                </div>
                <div class="ab-copy">
                    <p class="ab-lead">
                        歐盟 EmpCo 指令已於 2026 年 9 月正式生效，<span class="ab-muted">無實據的環保與天然宣稱不再被允許。</span>
                    </p>
                    <div class="ab-feat-group">
                        <div class="ab-feat-label">供應鏈組織與法規揭露紅線</div>
                        <div class="ab-feat-list">
                            <div class="ab-feat-item">
                                歐盟 Directive (EU) 2024/825（2026.9.27 生效）
                                <span class="ab-feat-sub">禁用無佐證 Eco-Friendly／Green／Natural、禁自創標章與碳權抵換「碳中和」，跨境重大違規罰款上限至少須達年營收 4%。</span>
                            </div>
                            <div class="ab-feat-item">
                                UL Solutions / TerraChoice 漂綠七宗罪
                                <span class="ab-feat-sub">揪出自繪綠葉假標籤、拿法定已禁用的致癌偶氮染料當賣點，或藉局部回收亮點掩蓋微塑膠與不可回收代價。</span>
                            </div>
                            <div class="ab-feat-item">
                                Textile Exchange 證號斷鏈查核
                                <span class="ab-feat-sub">嚴查企業證書（SC）冒充單品、上游布廠編號誤印與未達 GRS ≥ 50% 吊牌門檻之局部再生誇大。</span>
                            </div>
                            <div class="ab-feat-item">
                                台灣反漂綠指引與濕加工化學警訊
                                <span class="ab-feat-sub">對照台灣環境部「真實有效、範圍相稱、禁模糊用語」原則，同時揭露無來源黏膠纖維（CS₂ 與毀林風險）、PFAS 含氟永久化學品及網購隱匿成分等資訊黑箱。</span>
                            </div>
                        </div>
                    </div>
                </div>
            </section>
            <section id="sec-tw-facts" class="ab-split">
                <div class="ab-copy">
                    <p class="ab-lead">
                        投進舊衣回收箱的混紡衣，<span class="ab-muted">大多數無法重回新衣循環。</span>
                    </p>
                    <div class="ab-feat-group">
                        <div class="ab-feat-label">回收工程與台灣在地規則</div>
                        <div class="ab-feat-list">
                            <div class="ab-feat-item">
                                第一級｜可閉環回收（100% 單一純質）
                                <span class="ab-feat-sub">純棉、純聚酯、尼龍 6、萊賽爾等單一纖維，拆除鈕扣拉鍊與塗層後才具備閉環再生潛力。</span>
                            </div>
                            <div class="ab-feat-item">
                                第二級｜僅能降級利用（同屬性混紡）
                                <span class="ab-feat-sub">同屬性纖維交織（如棉麻混紡）多僅能物理破碎為隔熱棉或擦拭布，難以變回高強度成衣紗線。</span>
                            </div>
                            <div class="ab-feat-item">
                                第三級｜實質回收死角（異質混紡／彈性纖）
                                <span class="ab-feat-sub">天然＋石化混紡或含彈性纖維（Spandex / Lycra）極難低成本分離，多只能焚化或轉 SRF 燃料。</span>
                            </div>
                            <div class="ab-feat-item">
                                台灣環境部資源循環署：別讓投錯污染整批舊衣
                                <span class="ab-feat-sub">貼身衣物、襪子、毛巾寢具與破損髒污嚴禁投入回收箱；建議「修補 → 二手 → 合法回收」。</span>
                            </div>
                        </div>
                    </div>
                </div>
                <div class="ab-showcase">
                    <h2 class="ab-stage-title">從纖維分離難度到台灣舊衣去處，一眼看穿回收真相</h2>
                    <p class="ab-stage-hint">點擊底層卡片可將整張卡片拉至最上層檢視</p>
                    <div class="ab-stage-fade-y"><div class="ab-stage-fade-x">
                        <div class="ab-overlap-stage">
                            <div class="ab-layer-back gw-spotlight" role="button" tabindex="0" aria-pressed="false" title="點擊切換前後層級">
                                <div class="ab-win-head">
                                    <span>混紡回收三級判定階梯</span>
                                    <span class="ab-win-meta">FIBER SEPARATION</span>
                                </div>
                                <div class="ab-tier-row" style="border-left-color:#347660"><strong>Tier 1｜單一純質</strong>：100% 棉 / 聚酯 / 萊賽爾（可熔融或溶解再生）</div>
                                <div class="ab-tier-row" style="border-left-color:#C88A2E"><strong>Tier 2｜同屬性混紡</strong>：棉＋亞麻交織（多降級隔熱棉／擦拭布）</div>
                                <div class="ab-tier-row" style="border-left-color:#C44444"><strong>Tier 3｜異質＋彈性</strong>：棉與聚酯混紡 / 含 Lycra 彈性纖（實務難分離再生）</div>
                            </div>
                            <div class="ab-layer-front gw-spotlight" role="button" tabindex="0" aria-pressed="true" title="點擊切換前後層級">
                                <div class="ab-win-head">
                                    <span>台灣環境部資源循環署｜舊衣投入判定</span>
                                    <span class="ab-win-meta">TAIWAN RECYCLING RULE</span>
                                </div>
                                <div class="ab-tw-split">
                                    <div class="ab-tw-col is-ok">
                                        <strong>✅ 可投舊衣回收箱（乾淨堪用）</strong>
                                        外衣、T 恤、襯衫、背心、外褲、牛仔褲、裙裝、洋裝、外套、西裝、毛衣
                                    </div>
                                    <div class="ab-tw-col is-no">
                                        <strong>❌ 嚴禁投入（交一般垃圾車）</strong>
                                        內衣褲、襪子、泳衣、毛巾浴巾、床單棉被、破損發霉衣物、鞋包皮帶玩偶
                                    </div>
                                </div>
                                <div class="ab-tw-foot">淘汰順序：修補續穿 → 二手轉贈或公益 → 清潔乾燥後投入合法回收箱</div>
                            </div>
                        </div>
                    </div></div>
                </div>
            </section>
            <section id="sec-mission" class="ab-split is-reverse">
                <div class="ab-showcase">
                    <h2 class="ab-stage-title">雙核心獨立評分，把專業查核門檻還給每一位消費者</h2>
                    <p class="ab-stage-hint">點擊底層卡片可將整張卡片拉至最上層檢視</p>
                    <div class="ab-stage-fade-y"><div class="ab-stage-fade-x">
                        <div class="ab-overlap-stage">
                            <div class="ab-layer-back gw-spotlight" role="button" tabindex="0" aria-pressed="false" title="點擊切換前後層級">
                                <div class="ab-win-head">
                                    <span>雙核心評估矩陣</span>
                                    <span class="ab-win-meta">HONESTY × IMPACT</span>
                                </div>
                                <div class="ab-score-grid">
                                    <div class="ab-score-cell"><strong>軸一｜漂綠風險</strong><br>🔴 高（矛盾／假標）／🟡 模糊局部／🟢 誠實</div>
                                    <div class="ab-score-cell"><strong>軸二｜永續表現</strong><br>🏅 A 標竿 → 👕 B 純質 → 🍂 C 權衡 → 🪨 D 紅旗</div>
                                    <div class="ab-score-cell"><strong>雙場景覆蓋</strong><br>🏷️ 現場拍水洗標 ＋ 🛒 網購免水洗標盤點</div>
                                    <div class="ab-score-cell"><strong>隱私零落地</strong><br>所有圖片僅於記憶體即時判讀，絕不儲存硬碟</div>
                                </div>
                            </div>
                            <div class="ab-layer-front gw-spotlight" role="button" tabindex="0" aria-pressed="true" title="點擊切換前後層級">
                                <div class="ab-win-head">
                                    <span>買衣前 30 秒防漂綠自保清單</span>
                                    <span class="ab-win-meta">CONSUMER CHECKLIST</span>
                                </div>
                                <div class="ab-chk-row"><span class="ab-chk-num">1</span><span><strong>追問精確比例：</strong>看到「含再生聚酯／有機棉」務必核對完整成分百分比與彈性纖維。</span></div>
                                <div class="ab-chk-row"><span class="ab-chk-num">2</span><span><strong>有標章必查證號：</strong>認明 GOTS、GRS、MADE IN GREEN 可驗編號／QR 或 bluesign®（bluepass）官方驗證，不信無號綠葉章。</span></div>
                                <div class="ab-chk-row"><span class="ab-chk-num">3</span><span><strong>分清無毒與永續：</strong>STANDARD 100 僅代表出廠無毒殘留，不等於有機或可回收。</span></div>
                                <div class="ab-chk-row"><span class="ab-chk-num">4</span><span><strong>先算單次穿著成本：</strong>選單一純質耐穿款式，多穿一年就等於實質減碳與減廢。</span></div>
                            </div>
                        </div>
                    </div></div>
                </div>
                <div class="ab-copy">
                    <p class="ab-lead">
                        不製造不能買衣服的焦慮，<span class="ab-muted">而是幫你在下單前看清誠實度與地球友善度。</span>
                    </p>
                    <div class="ab-feat-group">
                        <div class="ab-feat-label">為什麼選擇雙核心檢驗</div>
                        <div class="ab-feat-list">
                            <div class="ab-feat-item">
                                行銷誠實 vs. 材質友善分開打分
                                <span class="ab-feat-sub">誠實標示的混紡衣不會被誤判漂綠；把局部再生料當遮羞布的行銷話術也會被直接拆解。</span>
                            </div>
                            <div class="ab-feat-item">
                                轉化歐盟 PEFCR 與法國 Ecobalyse 基準
                                <span class="ab-feat-sub">將複雜的纖維評分矩陣濃縮成清楚的 A～D 四級與六大高環境負擔紅旗提示。</span>
                            </div>
                            <div class="ab-feat-item">
                                網購免水洗標快篩 ＋ 賣家提問範本
                                <span class="ab-feat-sub">電商頁面沒貼水洗標也能檢出缺漏項，直接產出一鍵可貼的客服查證訊息。</span>
                            </div>
                            <div class="ab-feat-item">
                                記憶體即時判讀，隱私絕不留存
                                <span class="ab-feat-sub">上傳與相機現場拍下的照片只存在短暫運算記憶體中，不寫入硬碟。</span>
                            </div>
                        </div>
                    </div>
                </div>
            </section>
            <div class="ab-cta-band">
                <h3 class="ab-cta-title">準備好看懂手邊那件衣服的真實成分了嗎？</h3>
                <p class="ab-cta-sub">回到檢驗工作台，拍下水洗標或貼上網購賣場規格，快速完成雙核心永續體檢。</p>
                <div class="ab-cta-btn-ring">
                    <button type="button" class="ab-cta-btn" data-gw-close-about="1">🔍 回到首頁，立即檢驗手邊衣物</button>
                </div>
            </div>
        </div>
        """
    )


# 20 題「反直覺服飾永續與漂綠迷思」題庫（4 大分類各 5 題；每題第 0 項為正解，前端渲染時會亂數洗牌選項）
QUIZ_QUESTION_BANK: tuple[dict, ...] = (
    # --- 分類一：🕵️ 漂綠話術（5 題） ---
    {
        "id": 1,
        "cat": "🕵️ 漂綠話術",
        "q": "逛街看到衣服吊牌印著大大的「FSC 森林永續認證」，代表這件衣服的布料本身很環保嗎？",
        "opts": [
            "不一定！多數情況 FSC 只驗證「那張紙吊牌」，跟衣服材質無關",
            "是的，代表整件衣服採用可持續栽種的植物纖維",
            "代表這件衣服一定通過無毒染料與有機棉認證",
        ],
        "ans": 0,
        "exp": "這是超常見的「無關緊要」漂綠陷阱！FSC 管的是紙張與木漿來源，除非衣服本身是木漿人造絲且標明原料認證，否則吊牌上的 FSC 通常只證明「吊牌那張紙」環保而已。",
    },
    {
        "id": 2,
        "cat": "🕵️ 漂綠話術",
        "q": "商品標榜「100% Recycled（100% 再生）」，成分為 60% 再生棉＋40% 再生聚酯，代表穿舊後可以整件再回收（Recyclable）嗎？",
        "opts": [
            "不行！再生原料不等於穿舊後可再回收，異質混紡依然極難回收",
            "可以，只要原料寫 100% 再生，舊衣就能無限循環再造",
            "可以，因為再生棉跟再生聚酯熔點相同可一起溶解",
        ],
        "ans": 0,
        "exp": "「Recycled（由再生料做成）」不等於「Recyclable（淘汰後可再回收）」！棉與聚酯纖維一旦混紡，目前商業規模極難低成本分離，汰換後仍屬第三級回收死角。",
    },
    {
        "id": 3,
        "cat": "🕵️ 漂綠話術",
        "q": "網拍賣場自稱「本款為 100% 友善地球環保布料」，旁邊只放了一個品牌自己畫的綠色小樹葉圖示，卻沒有任何編號或機構名稱。這觸犯了什麼問題？",
        "opts": [
            "觸犯漂綠「假標籤」與「模糊不清／無證據」",
            "只要看起來像環保標章就有公信力，不算漂綠",
            "只要價格便宜，這只是正常行銷創意不必查核",
        ],
        "ans": 0,
        "exp": "沒有第三方稽核機構與許可字號的自創綠葉圖示，加上空泛的「友善地球」，正是歐盟與美國防漂綠法規重點取締的「假標籤」與「模糊用語」。",
    },
    {
        "id": 4,
        "cat": "🕵️ 漂綠話術",
        "q": "品牌文案寫「使用 GRS 認證大廠再生紗線」，是否等於「整件成衣」都已取得 GRS 認證？",
        "opts": [
            "不等於！原料有認證不代表成衣端也有取證，須查核成衣許可字號",
            "等於，只要紗線有認證，整件成衣就自動視同完整認證",
            "只要有提到 GRS 四個字就保證整廠無毒又公平貿易",
        ],
        "ans": 0,
        "exp": "紡織供應鏈常見「原料有證、成衣未認證」的落差：上游紗線雖然環保，但成衣若經過未受監督的染整或混入未認證輔料，就不能宣稱整件成品獲得完整認證。",
    },
    {
        "id": 5,
        "cat": "🕵️ 漂綠話術",
        "q": "某件純聚酯纖維（Polyester）外套只大字主打「製程省水 30%」，卻隻字不提它是石油提煉與洗滌微塑膠問題，這屬於漂綠七宗罪哪一宗？",
        "opts": [
            "「隱藏權衡」——只挑單一優點宣傳，掩蓋更嚴重的環境代價",
            "「兩害相權」——在兩個不環保的選項中選比較好的一個",
            "「完全造假」——代表這件外套其實是用純棉做的",
        ],
        "ans": 0,
        "exp": "單挑一個「省水」亮點大書特書，卻刻意遮掩石化原料碳排、微塑膠污染與千年難分解等核心問題，就是標準的「隱藏權衡（Hidden Trade-off）」。",
    },
    # --- 分類二：♻️ 回收迷思（5 題） ---
    {
        "id": 6,
        "cat": "♻️ 回收迷思",
        "q": "這件牛仔褲或彈性 T 恤寫著「95% 純棉＋5% 彈性纖維（Spandex）」，棉佔了九成五，穿破後是不是很容易回收再製新衣？",
        "opts": [
            "錯！只要混入微量彈性纖維，整件就會掉入「第三級回收死角」",
            "對，95% 以上就能直接丟進純棉閉環回收槽",
            "對，彈性纖維加熱就會自動蒸發不影響純棉回收",
        ],
        "ans": 0,
        "exp": "彈性纖維（Spandex／Elastane）就像回收廠的「一粒老鼠屎」：哪怕只有 2%～5%，在機械或化學再生過程中都很難分離，會嚴重破壞再生纖維品質。",
    },
    {
        "id": 7,
        "cat": "♻️ 回收迷思",
        "q": "把廢棄寶特瓶做成「再生聚酯（rPET）」排汗衣，穿舊了再拿去做新衣服，真的是完美的「無限閉環循環」嗎？",
        "opts": [
            "不是！這多半是「瓶到衣」的降級回收，衣服穿舊後極難再變回瓶子或新衣",
            "是的，寶特瓶變衣服後可以一直無限融化抽絲不降級",
            "是的，而且 rPET 衣服在洗衣機裡不會產生微塑膠",
        ],
        "ans": 0,
        "exp": "寶特瓶本來很容易「瓶到瓶」閉環回收；一旦抽絲做成衣服（特別是再經過染色與混紡），纖維強度下降且難分選，往往變成終點站，且洗滌依然會釋放微塑膠。",
    },
    {
        "id": 8,
        "cat": "♻️ 回收迷思",
        "q": "冬天的毛衣水洗標寫著「100% Acrylic（壓克力／聚丙烯腈纖維）」，既然是 100% 單一合成材質，應該跟 100% 聚酯一樣好做閉環回收吧？",
        "opts": [
            "錯！壓克力纖維加熱會在熔融前先分解碳化，實務屬第三級回收死角",
            "對，只要是 100% 單一化纖都能高溫熔融重新抽絲",
            "對，壓克力纖維其實是天然羊毛的一種，可以自然堆肥",
        ],
        "ans": 0,
        "exp": "100% 單一材質也有例外！壓克力纖維缺乏商業化的「衣到衣」閉環再生技術，加熱時容易直接分解變黑碳化而非變成可重抽的乾淨熔體，實務上幾乎無法回收。",
    },
    {
        "id": 9,
        "cat": "♻️ 回收迷思",
        "q": "標籤寫著「100% Viscose（嫘縈／木漿人造絲）」，既然原料是樹木植物做的，就代表製程一定零污染又友善森林嗎？",
        "opts": [
            "不一定！傳統嫘縈製程可能使用有毒二硫化碳溶劑，且有毀林風險",
            "是的，只要從植物木漿提煉就完全不用化學藥劑",
            "是的，所有木漿人造絲都自動擁有森林永續認證",
        ],
        "ans": 0,
        "exp": "天然來源不等於環保製程！傳統黏膠嫘縈（Viscose）常消耗大量化學溶劑（如二硫化碳 CS₂）並可能砍伐瀕危原始林；若要挑選木漿纖維，建議優先看 FSC 認證或採用閉環溶劑製程的萊賽爾（Lyocell）。",
    },
    {
        "id": 10,
        "cat": "♻️ 回收迷思",
        "q": "一件女性胸罩的水洗標主布寫著「100% 聚酯纖維」，為什麼系統還是把它判定為「實務第三級不可回收」？",
        "opts": [
            "因含鋼圈、泡棉罩杯、背鉤與彈性肩帶等不可拆異質結構，且受衛生規範限制",
            "因為聚酯纖維本身完全沒有任何回收技術存在",
            "因為台灣法律規定胸罩必須強制燃燒銷毀",
        ],
        "ans": 0,
        "exp": "看回收不能只看主布百分比！內著通常縫死鋼圈、海綿、塑膠調節環與彈性帶，拆解成本極高，加上台灣衛生規範對貼身舊衣回收限制多，實務上屬於不可回收結構。",
    },
    # --- 分類三：🏷️ 認證辨真（5 題） ---
    {
        "id": 11,
        "cat": "🏷️ 認證辨真",
        "q": "在夜市或平價網拍買了一件「100% 純棉 T 恤」，整件衣服找不到任何 GOTS 或 OEKO-TEX 國際認證標章，代表這家品牌在漂綠嗎？",
        "opts": [
            "不是！沒有國際認證不等於漂綠，只要沒誇大環保宣傳就不構成漂綠",
            "是的，沒申請第三方認證的衣服全部都屬於高風險漂綠",
            "是的，依法所有純棉衣服都必須附上 GOTS 證書才能販售",
        ],
        "ans": 0,
        "exp": "國際認證申請成本高昂，市面上多數日常衣物本就沒有標章。認證屬於「信任加分項」，只要品牌誠實揭露成分與產地、沒有亂打環保人設，就不算漂綠！",
    },
    {
        "id": 12,
        "cat": "🏷️ 認證辨真",
        "q": "衣服掛著「OEKO-TEX® STANDARD 100」標章，它主要在保證這件衣服是有機栽培、而且淘汰後保證可以回收嗎？",
        "opts": [
            "不是！它主要檢測成品（含線頭鈕扣）無逾千種有害化學物質，主打無毒安全",
            "是的，有這張標章就代表 100% 使用有機天然纖維",
            "是的，它保證這件衣服在海底 30 天內可以完全生物分解",
        ],
        "ans": 0,
        "exp": "很多消費者會把安全標章跟有機標章搞混！OEKO-TEX® STANDARD 100 檢驗的是甲醛、重金屬、禁用偶氮染料等有害殘留物（連車縫線與鈕扣都測），就算 100% 聚酯纖維也能通過，重點在「穿得安心無毒」。",
    },
    {
        "id": 13,
        "cat": "🏷️ 認證辨真",
        "q": "想在最終販售的成衣吊牌上印製「GRS 全球回收標準」消費端標誌，衣服裡的再生原料比例至少要達到多少？",
        "opts": [
            "至少 50% 以上（含 20% 以上可取證追蹤，但印上成品標誌須達 50%）",
            "只要混入 5% 再生材料就能在吊牌印上 GRS 大標誌",
            "必須剛好 100% 全再生才能申請 GRS 認證",
        ],
        "ans": 0,
        "exp": "GRS 有「雙門檻」設計：含 20% 以上再生原料即可申請供應鏈認證與交易憑證，但要印在消費者看得到的成衣終端吊牌與標誌上，再生比例就必須達到 50% 以上！",
    },
    {
        "id": 14,
        "cat": "🏷️ 認證辨真",
        "q": "如果水洗標只印了一個「GOTS 綠色衣服 Logo」，卻沒寫驗證機構（如 ETKO）和許可編號（Licence No.），這樣算完整的防偽標示嗎？",
        "opts": [
            "不算完整！正規 GOTS 標示須含 Logo、等級、驗證機構與許可編號四要素",
            "算完整，只要有綠色衣服圖案就代表通過最高有機標準",
            "沒寫編號反而代表廠商更低調環保，可信度更高",
        ],
        "ans": 0,
        "exp": "真正的 GOTS 標籤就像有機身分證：除了 Logo 與等級（Organic ≥95% 或 Made with 70–94%），還必須標出授權第三方稽核機構與可上網查詢的許可編號。",
    },
    {
        "id": 15,
        "cat": "🏷️ 認證辨真",
        "q": "台灣成衣水洗標下方常見一個「圓圈裡面一橫加上 M 開頭字號（BSMI 標章）」，這代表它已經通過國際環保永續認證嗎？",
        "opts": [
            "不是！那是台灣經濟部標檢局的法定安全檢驗標識，不屬於永續環保認證",
            "是的，那是聯合國授權台灣核發的最高等級永續標章",
            "是的，代表這件衣服採用 100% 台灣回收寶特瓶製造",
        ],
        "ans": 0,
        "exp": "BSMI 標識（搭配 CNS 15290 等檢驗）是確保紡織品游離甲醛、禁用偶氮染料等不超標的「台灣法定基本安全把關」，能放心買賣與穿著，但跟是否環保、有機或可回收無關。",
    },
    # --- 分類四：🧺 洗護循環（5 題） ---
    {
        "id": 16,
        "cat": "🧺 洗護循環",
        "q": "穿到破洞、發霉或汰換下來的舊內衣褲與襪子，隨手丟進台灣街頭的「舊衣回收箱」就是最環保的處理方式嗎？",
        "opts": [
            "錯！依環境部指引，舊衣回收箱只收「清潔無破損堪穿外衣」，破衣與內衣褲應作一般垃圾",
            "對，只要是布做的全部丟舊衣回收箱都能自動變成新衣服",
            "對，連沾到油漆和發霉的衣服都能丟進去重新消毒販售",
        ],
        "ans": 0,
        "exp": "環境部《民眾回收舊衣指引》明確提醒：街頭合法舊衣回收箱主要供二手堪穿外衣褲流通（破損、髒污或貼身內衣褲／襪子投入反而會污染整箱乾淨衣物，最後整批變垃圾）。",
    },
    {
        "id": 17,
        "cat": "🧺 洗護循環",
        "q": "洗純棉毛巾或運動機能排汗衣時，每次都加滿「衣物柔軟精」，對衣服的壽命跟機能是加分還是扣分？",
        "opts": [
            "往往扣分！柔軟精會在纖維表面形成蠟質薄膜，堵塞排汗孔洞並降低純棉吸水性",
            "大加分，柔軟精能把斷裂的纖維重新黏合延長壽命",
            "只會讓衣服更透氣、更排汗且完全不殘留",
        ],
        "ans": 0,
        "exp": "柔軟精的原理是在纖維表面塗上一層潤滑薄膜，雖然摸起來滑順，卻會堵住機能布的毛細排汗孔洞（還容易鎖住汗臭），也會讓純棉越洗越不吸水，少用反而更省錢又延長衣物機能！",
    },
    {
        "id": 18,
        "cat": "🧺 洗護循環",
        "q": "彈性運動褲或緊身衣（含聚酯＋彈性纖維 Spandex）洗完直接丟「高溫烘衣機」，哪一種纖維最容易先受熱老化、害整件鬆垮報銷？",
        "opts": [
            "彈性纖維（Spandex）！它極不耐高溫，約 200°C 即熱裂解、高溫烘乾極易失去彈性",
            "聚酯纖維比彈性纖維更怕熱，碰到溫水就會立刻融化",
            "兩者都耐高溫，高溫烘乾能讓彈性纖維變得更緊實耐穿",
        ],
        "ans": 0,
        "exp": "聚酯纖維本身耐熱，但裡面的彈性纖維（Spandex／Elastane）非常怕高溫！頻繁高溫烘乾會加速彈性絲斷裂、布料起泡鬆弛，改採冷水輕柔洗＋陰涼風乾才能穿得久。",
    },
    {
        "id": 19,
        "cat": "🧺 洗護循環",
        "q": "只論「原料生產與製程階段的耗水量」，100% 傳統慣行純棉 T 恤跟 100% 聚酯纖維排汗衫，哪一個通常耗水更多？",
        "opts": [
            "傳統慣行純棉通常耗水更高，但純棉勝在零微塑膠與自然可分解，兩者各有權衡",
            "聚酯纖維在工廠抽絲時需要的水比種整片棉花田多十倍",
            "兩種材質生產都完全不需要用到任何水資源",
        ],
        "ans": 0,
        "exp": "永續從來不是非黑即白：傳統棉花在田間灌溉階段耗水量極高，但天然純棉不掉微塑膠、單一純質也好回收；化纖雖然製程相對省水，卻有石化來源與洗滌微塑膠污染代價。",
    },
    {
        "id": 20,
        "cat": "🧺 洗護循環",
        "q": "根據英國廢棄物與資源行動計畫（WRAP）研究，只要把現有衣服的使用壽命多延長「9 個月」，大約能幫這件衣服削減多少環境足跡（碳排、水資源與廢棄物）？",
        "opts": [
            "可顯著削減約 20%～30% 的碳、水與廢棄物足跡",
            "只能減少不到 0.5%，不如立刻買一件新的環保衣",
            "延長穿著壽命反而會增加 50% 的總碳排",
        ],
        "ans": 0,
        "exp": "WRAP《Valuing Our Clothes》研究指出：衣服製造階段耗費最多資源，只要多珍惜穿 9 個月（降低買新衣頻率），就能大幅削減約 20%～30% 的綜合碳排、水與廢棄物足跡。最永續的衣服，就是衣櫃裡正在穿的那一件！",
    },
)


# --- 建築質感磨砂玻璃 ＋ 游標聚光邊框 ＋ 真實游標追蹤水波紋 ＋ 零延遲純前端專題層 ＋ 隨機互動問答 ---
# 防止瀏覽器自動翻譯改寫文字節點導致 React removeChild 崩潰，並將互動引擎直接注入主視窗常駐環境，避免 Streamlit 重繪銷毀 iframe 導致動畫失效
_GW_FX_VERSION = 20
_PARENT_FX_HTML_TEMPLATE = """
    <script>
    (function() {
        try {
            var doc = window.parent.document;
            var win = window.parent;
            var ABOUT_HTML = __ABOUT_HTML_JSON__;
            var QUIZ_BANK = __QUIZ_BANK_JSON__;
            var root = doc.documentElement;
            root.lang = "zh-TW";
            root.setAttribute("translate", "no");
            root.classList.add("notranslate");
            if (doc.body) {
                doc.body.setAttribute("translate", "no");
                doc.body.classList.add("notranslate");
            }
            if (!doc.querySelector('meta[name="google"][content="notranslate"]')) {
                var m = doc.createElement("meta");
                m.name = "google";
                m.content = "notranslate";
                doc.head.appendChild(m);
            }

            var TARGET_VERSION = __FX_VERSION__;
            if (win.__gwFxVersion === TARGET_VERSION) {
                if (typeof win.__gwFxRefresh === "function") {
                    win.__gwFxRefresh();
                }
                return;
            }

            if (typeof win.__gwFxCleanup === "function") {
                try { win.__gwFxCleanup(); } catch (e) {}
            }
            var oldScript = doc.getElementById("gw-parent-fx-script");
            if (oldScript && oldScript.parentNode) {
                oldScript.parentNode.removeChild(oldScript);
            }

            function gwParentFxBoot(aboutHtml, quizBank) {
                "use strict";
                var win = window;
                var doc = document;
                win.__gwFxVersion = __FX_VERSION__;

                var cleanups = [];
                var on = function(target, type, fn, opts) {
                    target.addEventListener(type, fn, opts);
                    cleanups.push(function() {
                        target.removeEventListener(type, fn, opts);
                    });
                };

                // 1. 游標手電筒聚光邊框（O(1) 僅更新當前懸停的單一卡片，避免全頁 getBoundingClientRect）
                var spotlightRaf = null;
                var lastMouseEvt = null;
                on(doc, "mousemove", function(e) {
                    lastMouseEvt = e;
                    if (spotlightRaf) return;
                    spotlightRaf = win.requestAnimationFrame(function() {
                        spotlightRaf = null;
                        if (!lastMouseEvt) return;
                        var t = lastMouseEvt.target;
                        var card = t && t.closest ? t.closest(".gw-spotlight") : null;
                        if (!card) return;
                        var r = card.getBoundingClientRect();
                        card.style.setProperty("--mx", (lastMouseEvt.clientX - r.left).toFixed(1) + "px");
                        card.style.setProperty("--my", (lastMouseEvt.clientY - r.top).toFixed(1) + "px");
                    });
                }, { passive: true });

                // 2. 真實 2D 物理水波紋（重複利用 ImageData、快取按鈕座標並於隱藏分頁時停止運算）
                var canvas = doc.getElementById("gw-water-ripple-canvas");
                if (!canvas && doc.body) {
                    canvas = doc.createElement("canvas");
                    canvas.id = "gw-water-ripple-canvas";
                    canvas.style.cssText = "position:fixed;pointer-events:none;z-index:99999;border-radius:999px;opacity:0;transition:opacity 0.45s ease;mix-blend-mode:screen;";
                    doc.body.appendChild(canvas);
                }
                if (canvas) {
                    cleanups.push(function() {
                        if (canvas && canvas.parentNode) {
                            canvas.parentNode.removeChild(canvas);
                        }
                    });
                }
                var ctx = canvas ? canvas.getContext("2d") : null;
                var W = 110;
                var H = 38;
                if (canvas) {
                    canvas.width = W;
                    canvas.height = H;
                }
                var waveImg = ctx ? ctx.createImageData(W, H) : null;

                var prev = new Float32Array(W * H);
                var curr = new Float32Array(W * H);
                var damping = 0.966;
                var activeBtn = null;
                var cachedBtnRect = null;
                var hovering = false;
                var waveRaf = null;
                var lastStepTs = 0;
                var STEP_MS = 32;

                var syncCanvasRect = function(forceMeasure) {
                    if (!canvas || !activeBtn || !doc.contains(activeBtn)) return false;
                    if (forceMeasure || !cachedBtnRect) {
                        var r = activeBtn.getBoundingClientRect();
                        if (r.width <= 0 || r.height <= 0) {
                            cachedBtnRect = null;
                            return false;
                        }
                        cachedBtnRect = { left: r.left, top: r.top, width: r.width, height: r.height };
                        var lPx = cachedBtnRect.left + "px";
                        var tPx = cachedBtnRect.top + "px";
                        var wPx = cachedBtnRect.width + "px";
                        var hPx = cachedBtnRect.height + "px";
                        if (canvas.style.left !== lPx) canvas.style.left = lPx;
                        if (canvas.style.top !== tPx) canvas.style.top = tPx;
                        if (canvas.style.width !== wPx) canvas.style.width = wPx;
                        if (canvas.style.height !== hPx) canvas.style.height = hPx;
                    }
                    return true;
                };

                var invalidateBtnRect = function() {
                    cachedBtnRect = null;
                    if (activeBtn && (hovering || waveRaf)) {
                        syncCanvasRect(true);
                    }
                };
                on(win, "scroll", invalidateBtnRect, { capture: true, passive: true });
                on(win, "resize", invalidateBtnRect, { passive: true });

                var dropWave = function(cx, cy, radius, strength) {
                    var ix = Math.floor(cx);
                    var iy = Math.floor(cy);
                    for (var y = iy - radius; y <= iy + radius; y++) {
                        if (y <= 1 || y >= H - 2) continue;
                        for (var x = ix - radius; x <= ix + radius; x++) {
                            if (x <= 1 || x >= W - 2) continue;
                            var d = Math.hypot(x - cx, y - cy);
                            if (d <= radius) {
                                var amp = strength * (1 - d / radius);
                                prev[y * W + x] += amp;
                                curr[y * W + x] += amp;
                            }
                        }
                    }
                };

                var stepWave = function(ts) {
                    if (!ctx || !waveImg) return;
                    if (doc.hidden) {
                        hovering = false;
                        ctx.clearRect(0, 0, W, H);
                        if (canvas && canvas.style.opacity !== "0") canvas.style.opacity = "0";
                        lastStepTs = 0;
                        waveRaf = null;
                        return;
                    }
                    if (activeBtn && !doc.contains(activeBtn)) {
                        hovering = false;
                        activeBtn = null;
                        cachedBtnRect = null;
                    }
                    if (ts && lastStepTs && (ts - lastStepTs < STEP_MS)) {
                        if ((hovering || activeBtn) && waveRaf !== null) {
                            waveRaf = win.requestAnimationFrame(stepWave);
                        }
                        return;
                    }
                    lastStepTs = ts || win.performance.now();

                    var data = waveImg.data;
                    var energy = 0;

                    for (var y = 1; y < H - 1; y++) {
                        for (var x = 1; x < W - 1; x++) {
                            var idx = y * W + x;
                            var avg = (prev[idx - 1] + prev[idx + 1] + prev[idx - W] + prev[idx + W]) * 0.25;
                            var next = ((prev[idx] * 2 - curr[idx]) + (avg - prev[idx]) * 0.36) * damping;
                            curr[idx] = next;
                            energy += Math.abs(next);

                            var dx = curr[idx + 1] - curr[idx - 1];
                            var dy = curr[idx + W] - curr[idx - W];
                            var caustic = Math.max(0, (dx * 0.65 + dy * 0.85) * 2.1);
                            var alpha = Math.min(220, Math.floor(caustic * 235 + Math.abs(next) * 110));

                            var p = idx * 4;
                            data[p] = 255;
                            data[p + 1] = 242;
                            data[p + 2] = 208;
                            data[p + 3] = alpha;
                        }
                    }

                    var tmp = prev;
                    prev = curr;
                    curr = tmp;
                    ctx.putImageData(waveImg, 0, 0);

                    if ((hovering || energy > 0.08) && activeBtn) {
                        waveRaf = win.requestAnimationFrame(stepWave);
                    } else {
                        ctx.clearRect(0, 0, W, H);
                        canvas.style.opacity = "0";
                        lastStepTs = 0;
                        waveRaf = null;
                    }
                };

                var findPrimaryBtn = function(target) {
                    if (!target || !target.closest) return null;
                    return target.closest('button[kind="primary"], [data-testid="stBaseButton-primary"], [data-testid="baseButton-primary"]');
                };

                var lastRippleTs = 0;
                var triggerFromEvent = function(btn, e, strength, forceMeasure) {
                    if (!canvas || !ctx || doc.hidden) return;
                    var changedBtn = activeBtn !== btn;
                    activeBtn = btn;
                    if (!syncCanvasRect(forceMeasure || changedBtn || !cachedBtnRect)) return;
                    var r = cachedBtnRect;
                    var cx = ((e.clientX - r.left) / Math.max(1, r.width)) * W;
                    var cy = ((e.clientY - r.top) / Math.max(1, r.height)) * H;
                    dropWave(cx, cy, 6, strength);
                    if (canvas.style.opacity !== "1") canvas.style.opacity = "1";
                    if (!waveRaf) waveRaf = win.requestAnimationFrame(stepWave);
                };

                on(doc, "pointerover", function(e) {
                    var btn = findPrimaryBtn(e.target);
                    if (!btn) return;
                    hovering = true;
                    lastRippleTs = win.performance.now();
                    triggerFromEvent(btn, e, 0.95, true);
                }, { passive: true });

                var handleBtnMove = function(e) {
                    var btn = findPrimaryBtn(e.target);
                    if (btn) {
                        var now = win.performance.now();
                        if (now - lastRippleTs < 42) return;
                        lastRippleTs = now;
                        hovering = true;
                        triggerFromEvent(btn, e, 0.42, false);
                    } else if (hovering) {
                        hovering = false;
                    }
                };
                on(doc, "pointermove", handleBtnMove, { passive: true });

                on(doc, "pointerout", function(e) {
                    var btn = findPrimaryBtn(e.target);
                    if (btn && (!e.relatedTarget || !btn.contains(e.relatedTarget))) {
                        hovering = false;
                    }
                }, { passive: true });

                // 3. 精準鎖定底部懸浮指令列與左側懸浮紀錄欄（先清掉舊節點殘留 class，避免 React 重用節點錯位）
                var syncTaggedContainer = function(keyClass, anchorSel, clsName) {
                    var target = doc.querySelector("." + keyClass);
                    if (!target) {
                        var anchor = doc.querySelector(anchorSel);
                        if (anchor) {
                            target =
                                anchor.closest('[data-testid="stVerticalBlockBorderWrapper"]') ||
                                anchor.closest('[data-testid="stVerticalBlock"]');
                        }
                    }
                    var existing = doc.querySelectorAll("." + clsName);
                    for (var i = 0; i < existing.length; i++) {
                        if (existing[i] !== target) {
                            existing[i].classList.remove(clsName);
                        }
                    }
                    if (target && !target.classList.contains(clsName)) {
                        target.classList.add(clsName);
                    }
                };
                var markFixedDock = function() {
                    syncTaggedContainer("st-key-gw_bottom_dock", ".gw-dock-anchor", "gw-fixed-dock");
                };
                var markHistoryDrawer = function() {
                    syncTaggedContainer("st-key-gw_left_hist_drawer", ".gw-hist-drawer-anchor", "gw-hist-drawer");
                };
                var histTrackTimer = 0;
                var scheduleHistTrackSync = function() {
                    if (histTrackTimer) win.clearTimeout(histTrackTimer);
                    histTrackTimer = win.setTimeout(function() {
                        if (typeof bindUniTracks === "function") bindUniTracks();
                    }, 380);
                };
                var closeAnyPopover = function() {
                    var popBtns = doc.querySelectorAll('[data-testid="stPopoverButton"][aria-expanded="true"]');
                    if (popBtns.length) {
                        for (var i = 0; i < popBtns.length; i++) {
                            popBtns[i].click();
                        }
                    } else if (doc.querySelector('[data-baseweb="popover"]')) {
                        doc.dispatchEvent(new win.KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, bubbles: true }));
                    }
                };
                var openHistory = function() {
                    if (!doc.body) return;
                    closeAnyPopover();
                    markFixedDock();
                    markHistoryDrawer();
                    doc.body.classList.add("gw-hist-open");
                    scheduleHistTrackSync();
                };
                var closeHistory = function() {
                    if (!doc.body) return;
                    doc.body.classList.remove("gw-hist-open");
                    scheduleHistTrackSync();
                };

                // 4. 滑鼠滾輪於橫向軌道內平滑轉為左右橫向捲動
                on(doc, "wheel", function(e) {
                    var track = e.target && e.target.closest
                        ? e.target.closest(".h-deck-track, .h-kpi-track, .h-dim-track")
                        : null;
                    if (!track) return;
                    if (track.scrollWidth <= track.clientWidth + 2) return;
                    if (Math.abs(e.deltaY) <= Math.abs(e.deltaX)) return;
                    var atLeft = track.scrollLeft <= 1 && e.deltaY < 0;
                    var atRight = track.scrollLeft + track.clientWidth >= track.scrollWidth - 1 && e.deltaY > 0;
                    if (!atLeft && !atRight) {
                        track.scrollLeft += e.deltaY;
                        e.preventDefault();
                    }
                }, { passive: false });

                // 5. 單一極簡橫向滑動條：箭頭順移、軌道點一下跳到位、滑塊輕拖即切換與雙向同步
                var dragState = null;
                var getTrackStops = function(track) {
                    var maxScroll = Math.max(0, track.scrollWidth - track.clientWidth);
                    var stops = [0];
                    var panels = track.querySelectorAll(".h-deck-panel");
                    for (var i = 0; i < panels.length; i++) {
                        var pos = Math.min(maxScroll, Math.max(0, Math.round(panels[i].offsetLeft - track.offsetLeft)));
                        stops.push(pos);
                    }
                    if (maxScroll > 2) stops.push(Math.round(maxScroll));
                    stops.sort(function(a, b) { return a - b; });
                    var unique = [];
                    for (var j = 0; j < stops.length; j++) {
                        if (!unique.length || stops[j] - unique[unique.length - 1] > 4) {
                            unique.push(stops[j]);
                        }
                    }
                    return unique;
                };
                var findNearestStopIdx = function(stops, scrollVal) {
                    var bestIdx = 0;
                    var bestDist = Infinity;
                    for (var i = 0; i < stops.length; i++) {
                        var d = Math.abs(stops[i] - scrollVal);
                        if (d < bestDist) {
                            bestDist = d;
                            bestIdx = i;
                        }
                    }
                    return bestIdx;
                };
                var smoothSnapTo = function(track, targetScroll) {
                    if (!track) return;
                    if (track._gwSnapTimer) {
                        win.clearTimeout(track._gwSnapTimer);
                        track._gwSnapTimer = 0;
                    }
                    track.style.scrollSnapType = "none";
                    track.scrollTo({ left: targetScroll, behavior: "smooth" });
                    track._gwSnapTimer = win.setTimeout(function() {
                        track._gwSnapTimer = 0;
                        if (!dragState || dragState.track !== track) {
                            track.style.scrollSnapType = "";
                        }
                    }, 380);
                };
                var syncUniBar = function(track) {
                    if (!track) return;
                    var tid = track.getAttribute("data-track-id");
                    if (!tid) return;
                    var bar = doc.querySelector('.h-uni-scroll[data-target-track="' + tid + '"]');
                    if (!bar) return;
                    var rail = bar.querySelector(".h-uni-rail");
                    var thumb = bar.querySelector(".h-uni-thumb");
                    if (!rail || !thumb) return;

                    var maxScroll = track.scrollWidth - track.clientWidth;
                    if (maxScroll <= 2) {
                        if (bar.style.display !== "none") bar.style.display = "none";
                        return;
                    }
                    if (bar.style.display !== "flex") bar.style.display = "flex";
                    var railW = rail.clientWidth;
                    if (railW <= 0) return;
                    var thumbW = Math.max(48, Math.round(railW * (track.clientWidth / track.scrollWidth)));
                    var maxLeft = Math.max(0, railW - thumbW);
                    var left = Math.round((track.scrollLeft / maxScroll) * maxLeft);
                    var wPx = thumbW + "px";
                    var lPx = left + "px";
                    if (thumb.style.width !== wPx) thumb.style.width = wPx;
                    if (thumb.style.left !== lPx) thumb.style.left = lPx;
                };

                var bindUniTracks = function() {
                    var tracks = doc.querySelectorAll(".h-deck-track[data-track-id]");
                    for (var i = 0; i < tracks.length; i++) {
                        (function(track) {
                            if (!track.dataset.gwUniSynced) {
                                track.dataset.gwUniSynced = "1";
                                track.addEventListener("scroll", function() { syncUniBar(track); }, { passive: true });
                            }
                            syncUniBar(track);
                        })(tracks[i]);
                    }
                };

                on(win, "resize", bindUniTracks, { passive: true });

                on(doc, "click", function(e) {
                    var arrow = e.target && e.target.closest ? e.target.closest(".h-uni-arrow") : null;
                    if (!arrow) return;
                    var bar = arrow.closest(".h-uni-scroll");
                    if (!bar) return;
                    var tid = bar.getAttribute("data-target-track");
                    var track = doc.querySelector('.h-deck-track[data-track-id="' + tid + '"]');
                    if (!track) return;
                    var dir = Number(arrow.getAttribute("data-dir") || "1");
                    var stops = getTrackStops(track);
                    var curIdx = findNearestStopIdx(stops, track.scrollLeft);
                    var nextIdx = Math.min(stops.length - 1, Math.max(0, curIdx + dir));
                    smoothSnapTo(track, stops[nextIdx]);
                });

                on(doc, "pointerdown", function(e) {
                    if (e.button !== undefined && e.button !== 0) return;
                    var rail = e.target && e.target.closest ? e.target.closest(".h-uni-rail") : null;
                    if (!rail) return;
                    var bar = rail.closest(".h-uni-scroll");
                    var thumb = rail.querySelector(".h-uni-thumb");
                    if (!bar || !thumb) return;
                    var tid = bar.getAttribute("data-target-track");
                    var track = doc.querySelector('.h-deck-track[data-track-id="' + tid + '"]');
                    if (!track) return;

                    e.preventDefault();
                    if (track._gwSnapTimer) {
                        win.clearTimeout(track._gwSnapTimer);
                        track._gwSnapTimer = 0;
                    }
                    var railRect = rail.getBoundingClientRect();
                    var thumbRect = thumb.getBoundingClientRect();
                    var thumbW = Math.max(48, thumbRect.width || 48);
                    var maxLeft = Math.max(1, railRect.width - thumbW);
                    var maxScroll = Math.max(0, track.scrollWidth - track.clientWidth);
                    var stops = getTrackStops(track);
                    var startStopIdx = findNearestStopIdx(stops, track.scrollLeft);

                    var hitThumb = !!(e.target && e.target.closest && e.target.closest(".h-uni-thumb"));
                    var grabOffset = hitThumb ? (e.clientX - thumbRect.left) : (thumbW / 2);

                    track.style.scrollSnapType = "none";
                    thumb.classList.add("is-dragging");
                    try {
                        if (rail.setPointerCapture && e.pointerId !== undefined) {
                            rail.setPointerCapture(e.pointerId);
                        }
                    } catch (err) {}

                    dragState = {
                        track: track,
                        rail: rail,
                        thumb: thumb,
                        pointerId: e.pointerId,
                        hitThumb: hitThumb,
                        startClientX: e.clientX,
                        lastClientX: e.clientX,
                        stops: stops,
                        startStopIdx: startStopIdx,
                        moved: false,
                        railLeft: railRect.left,
                        maxLeft: maxLeft,
                        maxScroll: maxScroll,
                        grabOffset: grabOffset
                    };

                    if (!hitThumb) {
                        var targetLeft = Math.min(maxLeft, Math.max(0, e.clientX - railRect.left - grabOffset));
                        thumb.style.left = Math.round(targetLeft) + "px";
                        track.scrollLeft = (targetLeft / maxLeft) * maxScroll;
                    }
                });

                var moveDrag = function(e) {
                    if (!dragState) return;
                    dragState.lastClientX = e.clientX;
                    if (Math.abs(e.clientX - dragState.startClientX) > 6) {
                        dragState.moved = true;
                    }
                    var railRect = dragState.rail.getBoundingClientRect();
                    var targetLeft = Math.min(
                        dragState.maxLeft,
                        Math.max(0, e.clientX - railRect.left - dragState.grabOffset)
                    );
                    dragState.thumb.style.left = Math.round(targetLeft) + "px";
                    dragState.track.scrollLeft = (targetLeft / dragState.maxLeft) * dragState.maxScroll;
                };
                on(win, "pointermove", moveDrag, { passive: true });

                var endDrag = function() {
                    if (!dragState) return;
                    var st = dragState;
                    dragState = null;
                    try {
                        if (st.rail.releasePointerCapture && st.pointerId !== undefined) {
                            st.rail.releasePointerCapture(st.pointerId);
                        }
                    } catch (err) {}
                    st.thumb.classList.remove("is-dragging");

                    var stops = st.stops;
                    if (!stops || stops.length <= 1) {
                        st.track.style.scrollSnapType = "";
                        return;
                    }
                    var curScroll = st.track.scrollLeft;
                    var dragPx = st.lastClientX - st.startClientX;
                    if (st.hitThumb) {
                        if (Math.abs(dragPx) <= 6) {
                            smoothSnapTo(st.track, stops[st.startStopIdx]);
                            return;
                        }
                        var overshootTol = 24;
                        var targetIdx = st.startStopIdx;
                        if (dragPx > 6) {
                            targetIdx = Math.min(stops.length - 1, st.startStopIdx + 1);
                            while (targetIdx < stops.length - 1 && curScroll > stops[targetIdx] + overshootTol) {
                                targetIdx++;
                            }
                        } else if (dragPx < -6) {
                            targetIdx = Math.max(0, st.startStopIdx - 1);
                            while (targetIdx > 0 && curScroll < stops[targetIdx] - overshootTol) {
                                targetIdx--;
                            }
                        }
                        smoothSnapTo(st.track, stops[targetIdx]);
                    } else {
                        smoothSnapTo(st.track, stops[findNearestStopIdx(stops, curScroll)]);
                    }
                };
                on(win, "pointerup", endDrag, { passive: true });
                on(win, "pointercancel", endDrag, { passive: true });
                on(win, "blur", endDrag, { passive: true });

                // 清理舊版 v13 遺留的動態光霧畫布（改由純 CSS 靜態漸層提供暖黃光霧，大幅降低 GPU/RAM 負載）
                var oldMistCanvas = doc.getElementById("gw-warm-mist-canvas");
                if (oldMistCanvas && oldMistCanvas.parentNode) {
                    oldMistCanvas.parentNode.removeChild(oldMistCanvas);
                }

                // 零延遲純前端 GPU 常駐專題覆蓋層（延遲掛載 DOM 節點，點擊簡介才寫入 innerHTML，省下常駐記憶體）
                var wasAboutOpen = !!(doc.body && doc.body.classList.contains("gw-about-open"));
                var oldVeil = doc.getElementById("gw-page-transition-veil");
                if (oldVeil && oldVeil.parentNode) {
                    oldVeil.parentNode.removeChild(oldVeil);
                }
                var oldOverlay = doc.getElementById("gw-about-overlay");
                if (oldOverlay && oldOverlay.parentNode) {
                    oldOverlay.parentNode.removeChild(oldOverlay);
                }
                if (doc.body) {
                    doc.body.classList.remove("gw-about-open");
                }

                var overlay = null;
                var aboutMounted = false;
                if (doc.body) {
                    overlay = doc.createElement("div");
                    overlay.id = "gw-about-overlay";
                    overlay.className = "notranslate";
                    overlay.setAttribute("translate", "no");
                    overlay.setAttribute("aria-hidden", "true");
                    doc.body.appendChild(overlay);
                    cleanups.push(function() {
                        if (doc.body) doc.body.classList.remove("gw-about-open");
                        if (overlay && overlay.parentNode) {
                            overlay.parentNode.removeChild(overlay);
                        }
                    });
                }

                var reduceMotion = win.matchMedia && win.matchMedia("(prefers-reduced-motion: reduce)").matches;
                var revealRaf = 0;
                var openCheckTimer = 0;
                var revealObs = null;
                var setReveal = function(el, delayMs, variantCls) {
                    if (!el || el.dataset.abArmed) return;
                    el.dataset.abArmed = "1";
                    el.style.setProperty("--ab-delay", delayMs + "ms");
                    if (variantCls) el.classList.add(variantCls);
                    el.classList.add("ab-rv-armed");
                    if (revealObs) revealObs.observe(el);
                };
                var revealElNow = function(el) {
                    if (!el || el.classList.contains("ab-rv-in")) return;
                    el.classList.add("ab-rv-in");
                    if (revealObs) {
                        try { revealObs.unobserve(el); } catch (err) {}
                    }
                };
                var checkAboutReveals = function() {
                    if (!overlay || !doc.body || !doc.body.classList.contains("gw-about-open")) return;
                    var armed = overlay.querySelectorAll(".ab-rv-armed:not(.ab-rv-in)");
                    if (!armed.length) return;
                    var ovRect = overlay.getBoundingClientRect();
                    var triggerY = ovRect.top + ovRect.height * 0.92;
                    var atBottom = overlay.scrollTop + overlay.clientHeight >= overlay.scrollHeight - 28;
                    for (var i = 0; i < armed.length; i++) {
                        var el = armed[i];
                        var rect = el.getBoundingClientRect();
                        if (atBottom || (rect.top <= triggerY && rect.bottom >= ovRect.top - 40)) {
                            revealElNow(el);
                        }
                    }
                };
                var scheduleRevealCheck = function() {
                    if (revealRaf) return;
                    revealRaf = win.requestAnimationFrame(function() {
                        revealRaf = 0;
                        checkAboutReveals();
                    });
                };
                var armAboutReveals = function() {
                    if (reduceMotion || !overlay) return;
                    if (!revealObs && typeof win.IntersectionObserver === "function") {
                        revealObs = new win.IntersectionObserver(function(entries) {
                            for (var i = 0; i < entries.length; i++) {
                                if (entries[i].isIntersecting) {
                                    revealElNow(entries[i].target);
                                }
                            }
                        }, { root: overlay, threshold: 0.06 });
                    }
                    var hero = overlay.querySelector(".ab-hero");
                    if (hero) {
                        setReveal(hero.querySelector(".ab-eyebrow"), 0, "");
                        setReveal(hero.querySelector(".ab-hero-title"), 70, "");
                        setReveal(hero.querySelector(".ab-hero-lead"), 140, "");
                        setReveal(hero.querySelector(".ab-pill-row"), 210, "");
                    }
                    var splits = overlay.querySelectorAll(".ab-split");
                    for (var sIdx = 0; sIdx < splits.length; sIdx++) {
                        var sp = splits[sIdx];
                        var isRev = sp.classList.contains("is-reverse");
                        var copyDir = isRev ? "ab-rv-right" : "ab-rv-left";
                        setReveal(sp.querySelector(".ab-lead"), 0, copyDir);
                        setReveal(sp.querySelector(".ab-feat-label"), 65, copyDir);
                        var feats = sp.querySelectorAll(".ab-feat-item");
                        for (var fIdx = 0; fIdx < feats.length; fIdx++) {
                            setReveal(feats[fIdx], 120 + fIdx * 85, copyDir);
                        }
                        setReveal(sp.querySelector(".ab-stage-title"), 45, isRev ? "ab-rv-left" : "ab-rv-right");
                        setReveal(sp.querySelector(".ab-layer-back"), 130, "ab-rv-back");
                        setReveal(sp.querySelector(".ab-layer-front"), 255, "ab-rv-front");
                    }
                    var cta = overlay.querySelector(".ab-cta-band");
                    if (cta) {
                        setReveal(cta.querySelector(".ab-cta-title"), 0, "");
                        setReveal(cta.querySelector(".ab-cta-sub"), 90, "");
                        setReveal(cta.querySelector(".ab-cta-btn-ring"), 170, "");
                    }
                };
                var resetAboutReveals = function() {
                    if (!overlay) return;
                    var showcases = overlay.querySelectorAll(".ab-showcase.is-swapped");
                    for (var sc = 0; sc < showcases.length; sc++) {
                        showcases[sc].classList.remove("is-swapped");
                    }
                    var stages = overlay.querySelectorAll(".ab-overlap-stage");
                    for (var s = 0; s < stages.length; s++) {
                        stages[s].classList.remove("is-swapped", "is-interacted");
                        var backEl = stages[s].querySelector(".ab-layer-back");
                        var frontEl = stages[s].querySelector(".ab-layer-front");
                        if (backEl) backEl.setAttribute("aria-pressed", "false");
                        if (frontEl) frontEl.setAttribute("aria-pressed", "true");
                    }
                    var shown = overlay.querySelectorAll(".ab-rv-in");
                    for (var i = 0; i < shown.length; i++) {
                        shown[i].classList.remove("ab-rv-in");
                        if (revealObs) revealObs.observe(shown[i]);
                    }
                };
                var setOverlapLayer = function(stage, showBackOnTop) {
                    if (!stage) return;
                    var isBackOnTop = !!showBackOnTop;
                    stage.classList.add("is-interacted");
                    stage.classList.toggle("is-swapped", isBackOnTop);
                    var sc = stage.closest ? stage.closest(".ab-showcase") : null;
                    if (sc) sc.classList.toggle("is-swapped", isBackOnTop);
                    var backEl = stage.querySelector(".ab-layer-back");
                    var frontEl = stage.querySelector(".ab-layer-front");
                    if (backEl) backEl.setAttribute("aria-pressed", String(isBackOnTop));
                    if (frontEl) frontEl.setAttribute("aria-pressed", String(!isBackOnTop));
                };

                var openAbout = function() {
                    if (!overlay || !doc.body) return;
                    if (doc.body.classList.contains("gw-quiz-open")) closeQuiz();
                    if (!aboutMounted) {
                        overlay.innerHTML = aboutHtml || "";
                        aboutMounted = true;
                    }
                    overlay.scrollTop = 0;
                    if (!reduceMotion) {
                        armAboutReveals();
                        resetAboutReveals();
                        void overlay.offsetHeight;
                    }
                    doc.body.classList.add("gw-about-open");
                    overlay.setAttribute("aria-hidden", "false");
                    if (openCheckTimer) win.clearTimeout(openCheckTimer);
                    openCheckTimer = win.setTimeout(checkAboutReveals, 60);
                };
                var closeAbout = function() {
                    if (!doc.body) return;
                    doc.body.classList.remove("gw-about-open");
                    if (overlay) overlay.setAttribute("aria-hidden", "true");
                };

                // 零延遲純前端「漂綠挑戰」20 題隨機抽 5 題互動問答（完全不記錄任何成績或歷史）
                var oldQuizOverlay = doc.getElementById("gw-quiz-overlay");
                if (oldQuizOverlay && oldQuizOverlay.parentNode) {
                    oldQuizOverlay.parentNode.removeChild(oldQuizOverlay);
                }
                if (doc.body) {
                    doc.body.classList.remove("gw-quiz-open");
                }
                var quizOverlay = null;
                if (doc.body) {
                    quizOverlay = doc.createElement("div");
                    quizOverlay.id = "gw-quiz-overlay";
                    quizOverlay.className = "notranslate";
                    quizOverlay.setAttribute("translate", "no");
                    quizOverlay.setAttribute("aria-hidden", "true");
                    doc.body.appendChild(quizOverlay);
                    cleanups.push(function() {
                        if (doc.body) doc.body.classList.remove("gw-quiz-open");
                        if (quizOverlay && quizOverlay.parentNode) {
                            quizOverlay.parentNode.removeChild(quizOverlay);
                        }
                    });
                }

                var escHtml = function(str) {
                    return String(str == null ? "" : str)
                        .replace(/&/g, "&amp;")
                        .replace(/</g, "&lt;")
                        .replace(/>/g, "&gt;")
                        .replace(/"/g, "&quot;")
                        .replace(/'/g, "&#39;");
                };
                var shuffleArr = function(arr) {
                    var copy = arr.slice();
                    for (var i = copy.length - 1; i > 0; i--) {
                        var j = Math.floor(Math.random() * (i + 1));
                        var tmp = copy[i];
                        copy[i] = copy[j];
                        copy[j] = tmp;
                    }
                    return copy;
                };

                var quizUsedIds = [];
                var quizState = { roundItems: [], curIdx: 0, score: 0, answered: false, currentOpts: [] };

                var pickQuizQuestions = function(count) {
                    var bank = Array.isArray(quizBank) ? quizBank : [];
                    if (!bank.length) return [];
                    var unseen = bank.filter(function(item) {
                        return quizUsedIds.indexOf(item.id) === -1;
                    });
                    if (unseen.length < count) {
                        var picked = shuffleArr(unseen);
                        var restPool = bank.filter(function(item) {
                            for (var k = 0; k < picked.length; k++) {
                                if (picked[k].id === item.id) return false;
                            }
                            return true;
                        });
                        var extra = shuffleArr(restPool).slice(0, Math.max(0, count - picked.length));
                        var combined = picked.concat(extra);
                        quizUsedIds = combined.map(function(item) { return item.id; });
                        return combined;
                    }
                    var chosen = shuffleArr(unseen).slice(0, count);
                    for (var i = 0; i < chosen.length; i++) {
                        quizUsedIds.push(chosen[i].id);
                    }
                    return chosen;
                };

                var prepareQuestionOpts = function(item) {
                    if (!item || !Array.isArray(item.opts)) return [];
                    var mapped = item.opts.map(function(txt, idx) {
                        return { text: txt, isCorrect: idx === Number(item.ans || 0) };
                    });
                    return shuffleArr(mapped);
                };

                var renderQuizView = function() {
                    if (!quizOverlay) return;
                    var total = quizState.roundItems.length;
                    var navHtml =
                        '<div class="qz-nav">' +
                            '<div class="qz-nav-brand">' +
                                '<span class="qz-nav-badge">🎯</span>' +
                                '<div>' +
                                    '<div class="qz-nav-title">服飾漂綠迷思快問快答</div>' +
                                    '<div class="qz-nav-sub">隨機抽選 5 題 · 反直覺永續真相 · 即玩即散不留紀錄</div>' +
                                '</div>' +
                            '</div>' +
                            '<button type="button" class="gw-nav-about-btn is-back" data-gw-close-quiz="1">← 返回首頁</button>' +
                        '</div>';

                    if (!total) {
                        quizOverlay.innerHTML = '<div class="qz-inner">' + navHtml + '<div class="qz-card"><p>題庫暫時為空。</p></div></div>';
                        return;
                    }

                    if (quizState.curIdx >= total) {
                        var sc = quizState.score;
                        var rankEmoji = "🧐";
                        var rankTitle = "迷思見習偵探";
                        var rankDesc = "快時尚的話術真的很狡猾！多玩一輪就能一眼看穿標籤陷阱。";
                        if (sc >= 5) {
                            rankEmoji = "🏅";
                            rankTitle = "頂級漂綠神探";
                            rankDesc = "滿分通關！無論是 FSC 吊牌陷阱還是混紡死角都騙不到你。";
                        } else if (sc >= 3) {
                            rankEmoji = "🌿";
                            rankTitle = "清醒永續消費者";
                            rankDesc = "判斷力很敏銳，已經超越多數容易被綠葉包裝誤導的買家了！";
                        }
                        quizOverlay.innerHTML =
                            '<div class="qz-inner">' +
                                navHtml +
                                '<div class="qz-card qz-result">' +
                                    '<div class="qz-res-emoji">' + rankEmoji + '</div>' +
                                    '<div class="qz-res-kicker">本輪隨機 5 題挑戰完成</div>' +
                                    '<div class="qz-res-score">' + sc + ' <span>/ ' + total + ' 題答對</span></div>' +
                                    '<div class="qz-res-rank">' + escHtml(rankTitle) + '</div>' +
                                    '<p class="qz-res-desc">' + escHtml(rankDesc) + '</p>' +
                                    '<div class="qz-res-actions">' +
                                        '<button type="button" class="qz-btn-primary" data-gw-quiz-restart="1">🔄 換一組新題目再挑戰</button>' +
                                        '<button type="button" class="qz-btn-secondary" data-gw-close-quiz="1">← 回到檢驗工作台</button>' +
                                    '</div>' +
                                '</div>' +
                            '</div>';
                        return;
                    }

                    var item = quizState.roundItems[quizState.curIdx];
                    var pct = Math.round(((quizState.curIdx + (quizState.answered ? 1 : 0)) / total) * 100);
                    var optLetters = ["A", "B", "C", "D"];
                    var optsHtml = "";
                    for (var i = 0; i < quizState.currentOpts.length; i++) {
                        var opt = quizState.currentOpts[i];
                        var cls = "qz-opt-btn";
                        var tag = "";
                        if (quizState.answered) {
                            if (opt.isCorrect) {
                                cls += " is-correct";
                                tag = '<span class="qz-opt-tag">正解</span>';
                            } else if (quizState.chosenIdx === i) {
                                cls += " is-wrong";
                                tag = '<span class="qz-opt-tag">你選的</span>';
                            } else {
                                cls += " is-dim";
                            }
                        }
                        optsHtml +=
                            '<button type="button" class="' + cls + '" data-gw-quiz-opt="' + i + '"' + (quizState.answered ? " disabled" : "") + '>' +
                                '<span class="qz-opt-key">' + (optLetters[i] || String(i + 1)) + '</span>' +
                                '<span class="qz-opt-text">' + escHtml(opt.text) + '</span>' +
                                tag +
                            '</button>';
                    }

                    var feedbackHtml = "";
                    if (quizState.answered) {
                        var pickedOpt = quizState.currentOpts[quizState.chosenIdx];
                        var isHit = !!(pickedOpt && pickedOpt.isCorrect);
                        var nextLabel = (quizState.curIdx + 1 < total) ? "下一題 →" : "查看本輪結果 →";
                        feedbackHtml =
                            '<div class="qz-feedback ' + (isHit ? "is-hit" : "is-miss") + '">' +
                                '<div class="qz-fb-head">' + (isHit ? "✅ 答對了！一眼看穿迷思" : "😮 差點中招！直覺與真相剛好相反") + '</div>' +
                                '<div class="qz-fb-exp">' + escHtml(item.exp) + '</div>' +
                                '<div class="qz-fb-actions">' +
                                    '<button type="button" class="qz-btn-primary" data-gw-quiz-next="1">' + nextLabel + '</button>' +
                                '</div>' +
                            '</div>';
                    }

                    quizOverlay.innerHTML =
                        '<div class="qz-inner">' +
                            navHtml +
                            '<div class="qz-card">' +
                                '<div class="qz-head">' +
                                    '<span class="qz-cat-pill">' + escHtml(item.cat) + '</span>' +
                                    '<div class="qz-head-right">' +
                                        '<span class="qz-progress-txt">第 ' + (quizState.curIdx + 1) + ' / ' + total + ' 題</span>' +
                                        (!quizState.answered ? '<button type="button" class="qz-swap-btn" data-gw-quiz-swap="1" title="現場隨機抽換一題">🔀 換一題</button>' : '') +
                                    '</div>' +
                                '</div>' +
                                '<div class="qz-bar-track"><div class="qz-bar-fill" style="width:' + pct + '%"></div></div>' +
                                '<h2 class="qz-question">' + escHtml(item.q) + '</h2>' +
                                '<div class="qz-opts">' + optsHtml + '</div>' +
                                feedbackHtml +
                            '</div>' +
                        '</div>';
                };

                var startNewQuizRound = function() {
                    var picked = pickQuizQuestions(5);
                    quizState = {
                        roundItems: picked,
                        curIdx: 0,
                        score: 0,
                        answered: false,
                        chosenIdx: -1,
                        currentOpts: picked.length ? prepareQuestionOpts(picked[0]) : [],
                    };
                    renderQuizView();
                };

                var closeQuiz = function() {
                    if (!doc.body) return;
                    doc.body.classList.remove("gw-quiz-open");
                    if (quizOverlay) quizOverlay.setAttribute("aria-hidden", "true");
                };

                var openQuiz = function() {
                    if (!quizOverlay || !doc.body) return;
                    closeAnyPopover();
                    if (doc.body.classList.contains("gw-about-open")) closeAbout();
                    if (doc.body.classList.contains("gw-hist-open")) closeHistory();
                    startNewQuizRound();
                    quizOverlay.scrollTop = 0;
                    doc.body.classList.add("gw-quiz-open");
                    quizOverlay.setAttribute("aria-hidden", "false");
                };

                on(doc, "click", function(e) {
                    var t = e.target && e.target.closest ? e.target : null;
                    if (!t) return;
                    var goHomeBtn = t.closest("[data-gw-go-home]");
                    if (goHomeBtn) {
                        e.preventDefault();
                        closeAnyPopover();
                        if (doc.body && doc.body.classList.contains("gw-about-open")) closeAbout();
                        if (doc.body && doc.body.classList.contains("gw-quiz-open")) closeQuiz();
                        if (doc.body && doc.body.classList.contains("gw-hist-open")) closeHistory();
                        try { win.scrollTo({ top: 0, behavior: "smooth" }); } catch (err) {}
                        var hiddenHome = doc.querySelector(".st-key-gw_go_home_btn button") || doc.querySelector(".st-key-gw_home_trigger_wrap button");
                        if (hiddenHome) hiddenHome.click();
                        return;
                    }
                    var openBtn = t.closest("[data-gw-open-about]");
                    if (openBtn) {
                        e.preventDefault();
                        openAbout();
                        return;
                    }
                    var closeBtn = t.closest("[data-gw-close-about]");
                    if (closeBtn) {
                        e.preventDefault();
                        closeAbout();
                        return;
                    }
                    var openQuizBtn = t.closest("[data-gw-open-quiz]");
                    if (openQuizBtn) {
                        e.preventDefault();
                        openQuiz();
                        return;
                    }
                    var closeQuizBtn = t.closest("[data-gw-close-quiz]");
                    if (closeQuizBtn) {
                        e.preventDefault();
                        closeQuiz();
                        return;
                    }
                    var quizOptBtn = t.closest("[data-gw-quiz-opt]");
                    if (quizOptBtn) {
                        e.preventDefault();
                        if (!quizState.answered) {
                            var optIdx = Number(quizOptBtn.getAttribute("data-gw-quiz-opt"));
                            if (!isNaN(optIdx) && quizState.currentOpts[optIdx]) {
                                quizState.answered = true;
                                quizState.chosenIdx = optIdx;
                                if (quizState.currentOpts[optIdx].isCorrect) {
                                    quizState.score += 1;
                                }
                                renderQuizView();
                            }
                        }
                        return;
                    }
                    var quizNextBtn = t.closest("[data-gw-quiz-next]");
                    if (quizNextBtn) {
                        e.preventDefault();
                        quizState.curIdx += 1;
                        quizState.answered = false;
                        quizState.chosenIdx = -1;
                        if (quizState.curIdx < quizState.roundItems.length) {
                            quizState.currentOpts = prepareQuestionOpts(quizState.roundItems[quizState.curIdx]);
                        }
                        renderQuizView();
                        if (quizOverlay) quizOverlay.scrollTop = 0;
                        return;
                    }
                    var quizSwapBtn = t.closest("[data-gw-quiz-swap]");
                    if (quizSwapBtn) {
                        e.preventDefault();
                        if (!quizState.answered && quizState.roundItems.length) {
                            var curItem = quizState.roundItems[quizState.curIdx];
                            var roundIds = quizState.roundItems.map(function(it) { return it.id; });
                            var bank = Array.isArray(quizBank) ? quizBank : [];
                            var candidates = bank.filter(function(it) {
                                return roundIds.indexOf(it.id) === -1 && quizUsedIds.indexOf(it.id) === -1;
                            });
                            if (!candidates.length) {
                                candidates = bank.filter(function(it) { return roundIds.indexOf(it.id) === -1; });
                            }
                            if (candidates.length) {
                                var replacement = candidates[Math.floor(Math.random() * candidates.length)];
                                quizState.roundItems[quizState.curIdx] = replacement;
                                if (quizUsedIds.indexOf(replacement.id) === -1) quizUsedIds.push(replacement.id);
                                if (curItem && curItem.id !== replacement.id) {
                                    quizState.currentOpts = prepareQuestionOpts(replacement);
                                    renderQuizView();
                                }
                            }
                        }
                        return;
                    }
                    var quizRestartBtn = t.closest("[data-gw-quiz-restart]");
                    if (quizRestartBtn) {
                        e.preventDefault();
                        startNewQuizRound();
                        if (quizOverlay) quizOverlay.scrollTop = 0;
                        return;
                    }
                    var openHistBtn = t.closest("[data-gw-open-hist]");
                    if (openHistBtn) {
                        e.preventDefault();
                        openHistory();
                        return;
                    }
                    var closeHistBtn = t.closest("[data-gw-close-hist]");
                    if (closeHistBtn) {
                        e.preventDefault();
                        closeHistory();
                        return;
                    }
                    var toc = t.closest(".about-toc-link[data-scroll-target]");
                    if (toc) {
                        var tid = toc.getAttribute("data-scroll-target");
                        var targetEl = (overlay && tid) ? overlay.querySelector("#" + tid) : (tid ? doc.getElementById(tid) : null);
                        if (targetEl) {
                            e.preventDefault();
                            targetEl.scrollIntoView({ behavior: "smooth", block: "start" });
                        }
                        return;
                    }
                    var abLayer = t.closest(".ab-layer-back, .ab-layer-front");
                    if (abLayer) {
                        var sel = win.getSelection ? String(win.getSelection()).trim() : "";
                        if (!sel) {
                            var stage = abLayer.closest(".ab-overlap-stage");
                            if (stage) setOverlapLayer(stage, abLayer.classList.contains("ab-layer-back"));
                        }
                        return;
                    }
                });
                on(doc, "keydown", function(e) {
                    if (e.key === "Escape") {
                        if (doc.body && doc.body.classList.contains("gw-quiz-open")) {
                            closeQuiz();
                        } else if (doc.body && doc.body.classList.contains("gw-about-open")) {
                            closeAbout();
                        } else if (doc.body && doc.body.classList.contains("gw-hist-open") && !doc.querySelector('[data-baseweb="popover"]')) {
                            closeHistory();
                        }
                    } else if ((e.key === "Enter" || e.key === " ") && e.target && e.target.closest) {
                        var abKeyLayer = e.target.closest(".ab-layer-back, .ab-layer-front");
                        if (abKeyLayer) {
                            e.preventDefault();
                            var keyStage = abKeyLayer.closest(".ab-overlap-stage");
                            if (keyStage) setOverlapLayer(keyStage, abKeyLayer.classList.contains("ab-layer-back"));
                        }
                    }
                });
                if (overlay) {
                    on(overlay, "scroll", scheduleRevealCheck, { passive: true });
                }
                on(win, "resize", scheduleRevealCheck, { passive: true });

                var refreshAll = function() {
                    markFixedDock();
                    markHistoryDrawer();
                    bindUniTracks();
                };
                refreshAll();
                if (wasAboutOpen) {
                    openAbout();
                }

                var obsRaf = 0;
                var domObs = new win.MutationObserver(function() {
                    if (obsRaf) return;
                    obsRaf = win.requestAnimationFrame(function() {
                        obsRaf = 0;
                        refreshAll();
                    });
                });
                if (doc.body) {
                    domObs.observe(doc.body, { childList: true, subtree: true });
                }

                win.__gwFxRefresh = refreshAll;
                win.__gwFxCleanup = function() {
                    if (spotlightRaf) win.cancelAnimationFrame(spotlightRaf);
                    if (waveRaf) win.cancelAnimationFrame(waveRaf);
                    if (revealRaf) win.cancelAnimationFrame(revealRaf);
                    if (obsRaf) win.cancelAnimationFrame(obsRaf);
                    if (openCheckTimer) win.clearTimeout(openCheckTimer);
                    if (histTrackTimer) win.clearTimeout(histTrackTimer);
                    if (doc.body) doc.body.classList.remove("gw-hist-open");
                    if (revealObs) revealObs.disconnect();
                    domObs.disconnect();
                    for (var i = 0; i < cleanups.length; i++) {
                        try { cleanups[i](); } catch (err) {}
                    }
                    cleanups = [];
                };
            }

            var s = doc.createElement("script");
            s.id = "gw-parent-fx-script";
            s.textContent = "(" + gwParentFxBoot.toString() + ")(" + JSON.stringify(ABOUT_HTML) + "," + JSON.stringify(QUIZ_BANK) + ");";
            doc.head.appendChild(s);
        } catch (e) {}
    })();
    </script>
    """
_PARENT_FX_REFRESH_HTML = (
    "<script>try{if(window.parent&&typeof window.parent.__gwFxRefresh==='function')"
    "{window.parent.__gwFxRefresh();}}catch(e){}</script>"
)


@st.cache_data(show_spinner=False, max_entries=2)
def _get_parent_fx_boot_html(fx_version: int) -> str:
    """快取前端互動引擎啟動腳本、專題頁與隨機問答題庫 JSON，並以版本號作為快取鍵避免改版殘留舊快取"""
    about_html_json = json.dumps(build_about_overlay_html(), ensure_ascii=False).replace("</", "<\\/")
    quiz_bank_json = json.dumps(QUIZ_QUESTION_BANK, ensure_ascii=False).replace("</", "<\\/")
    return (
        _PARENT_FX_HTML_TEMPLATE
        .replace("__FX_VERSION__", str(fx_version))
        .replace("__ABOUT_HTML_JSON__", about_html_json)
        .replace("__QUIZ_BANK_JSON__", quiz_bank_json)
    )


if st.session_state.get("_gw_fx_booted_v") != _GW_FX_VERSION:
    components.html(_get_parent_fx_boot_html(_GW_FX_VERSION), height=0)
    st.session_state["_gw_fx_booted_v"] = _GW_FX_VERSION
else:
    components.html(_PARENT_FX_REFRESH_HTML, height=0)
st.markdown(
    """<style>
:root{color-scheme:light}
html,body{
  background:linear-gradient(135deg,#D8DDE2 0%,#E3DFD9 48%,#CDD3DA 100%)!important;
}
body::before{
  content:"";position:fixed;inset:0;z-index:0;pointer-events:none;
  background:
    radial-gradient(46vw 42vh at 78% 14%,rgba(255,226,144,.40),transparent 70%),
    radial-gradient(40vw 36vh at 66% 22%,rgba(255,241,196,.36),transparent 68%),
    radial-gradient(36vw 34vh at 87% 26%,rgba(252,212,118,.30),transparent 72%),
    radial-gradient(640px 640px at 6% 30%,rgba(56,65,74,.14),transparent 62%);
}
.stApp,[data-testid="stAppViewContainer"],[data-testid="stMain"],section.main{
  background:transparent!important;
  background-color:transparent!important;
}
.stApp{color:#222830!important}
#root,.stApp,[data-testid="stAppViewContainer"],[data-testid="stMain"]{position:relative;z-index:1}
header[data-testid="stHeader"]{
  background:transparent!important;border-bottom:none!important;box-shadow:none!important;
  pointer-events:none!important;
}
header[data-testid="stHeader"] [data-testid="stToolbar"]{
  pointer-events:none!important;
}
header[data-testid="stHeader"] [data-testid="stToolbar"] button,
header[data-testid="stHeader"] [data-testid="stToolbar"] a,
header[data-testid="stHeader"] [data-testid="stToolbar"] [role="button"],
header[data-testid="stHeader"] [data-testid="stStatusWidget"],
header[data-testid="stHeader"] [data-testid="stMainMenu"],
header[data-testid="stHeader"] [data-testid="stAppDeployButton"]{
  pointer-events:auto!important;
}
[data-testid="stDecoration"]{display:none!important}
[data-testid="stToolbar"]{opacity:.65}
section[data-testid="stSidebar"],[data-testid="collapsedControl"]{display:none!important}
.block-container{
  padding-top:2.65rem!important;padding-bottom:2rem!important;max-width:1320px!important;
  transition:margin-left .36s cubic-bezier(.16,1,.3,1),max-width .36s cubic-bezier(.16,1,.3,1),padding .36s cubic-bezier(.16,1,.3,1);
}
@media (min-width:769px){
  .block-container{
    padding-bottom:115px!important;
    margin-left:max(0px,calc(50vw - 660px))!important;
    margin-right:auto!important;
  }
  body.gw-hist-open .block-container{
    margin-left:max(300px,calc(50vw - 488px))!important;
    margin-right:auto!important;
    max-width:min(1260px,calc(100vw - 316px))!important;
    padding-left:1.5rem!important;
    padding-right:2rem!important;
  }
}

/* 頂部偏淺冷石板灰玻璃導覽列（帶暖香檳燈光下緣，與下方卡片區隔又不沉重） */
.top-nav-anchor{display:none}
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor){
  background:rgba(92,102,114,.84);
  backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);
  border:1px solid rgba(255,255,255,.24);
  border-radius:16px;
  padding:.78rem 1.25rem!important;
  margin-bottom:1.15rem;
  align-items:center;
  box-shadow:0 8px 24px rgba(34,40,48,.12),inset 0 -1px 0 rgba(255,236,194,.42);
}
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) .stElementContainer,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stMarkdownContainer"],
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stMarkdownContainer"] p{
  margin:0!important;padding:0!important;line-height:1!important;
}
.top-brand{display:flex;align-items:center;gap:.75rem;flex-wrap:wrap;line-height:1}
.brand-badge{
  width:36px;height:36px;border-radius:10px;
  display:inline-flex;align-items:center;justify-content:center;
  background:rgba(255,255,255,.14);border:1px solid rgba(255,255,255,.24);font-size:1.1rem;flex-shrink:0
}
button.brand-badge.gw-home-badge{
  padding:0;margin:0;cursor:pointer;appearance:none;-webkit-appearance:none;
  transition:background .18s ease,border-color .18s ease,transform .15s ease,box-shadow .18s ease;
}
button.brand-badge.gw-home-badge:hover{
  background:rgba(255,255,255,.24);border-color:rgba(255,236,194,.62);
  transform:translateY(-1px);box-shadow:0 4px 12px rgba(34,40,48,.18);
}
button.brand-badge.gw-home-badge:active{transform:scale(.94)}
button.brand-badge.gw-home-badge:focus-visible{
  outline:2px solid rgba(255,236,194,.85);outline-offset:2px;
}
[data-testid="stLayoutWrapper"]:has(> .st-key-gw_home_trigger_wrap),
.st-key-gw_home_trigger_wrap{
  position:fixed!important;left:-9999px!important;top:-9999px!important;
  width:1px!important;height:1px!important;overflow:hidden!important;
  opacity:0!important;pointer-events:none!important;margin:0!important;padding:0!important;
}
.brand-logo-img{width:22px;height:22px;display:block;object-fit:contain}
.brand-title{margin:0;font-size:clamp(1.0rem,.62rem + .65vw,1.22rem);font-weight:700;letter-spacing:.2px;color:#FFFFFF;line-height:1.25}
.brand-sub{font-size:clamp(.72rem,.54rem + .30vw,.82rem);color:#E2E8F0;margin-left:.2rem;line-height:1.25}
.gw-nav-btn-wrap{display:flex;align-items:center;width:100%;margin:0;padding:0}
.gw-nav-about-btn{
  width:100%;height:2.5rem!important;min-height:2.5rem!important;box-sizing:border-box;
  padding:0 14px;border-radius:999px;
  display:inline-flex;align-items:center;justify-content:center;gap:6px;
  background:rgba(255,255,255,.10);border:1px solid rgba(255,255,255,.18);
  color:#F8FAFC;font-size:.82rem;font-weight:600;line-height:1;
  cursor:pointer;white-space:nowrap;user-select:none;
  transition:background .18s ease,border-color .18s ease,transform .15s ease;
}
.gw-nav-about-btn:hover{
  background:rgba(255,255,255,.18);border-color:rgba(255,236,194,.42);
}
.gw-nav-about-btn:active{transform:scale(.97)}
.gw-nav-about-btn.is-back{width:auto;min-width:124px;flex-shrink:0}

/* 深炭導覽列內的 Popover 與頁面跳轉／返回按鈕（統一高對比微霧炭灰膠囊） */
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopover"] button,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopoverButton"],
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) .stButton button,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stBaseButton-secondary"]{
  height:2.5rem!important;min-height:2.5rem!important;box-sizing:border-box;
  background:rgba(255,255,255,.10)!important;
  border:1px solid rgba(255,255,255,.18)!important;
  color:#F8FAFC!important;
  box-shadow:none!important;
  border-radius:999px!important;
}
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopover"] button:hover,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopoverButton"]:hover,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) .stButton button:hover,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stBaseButton-secondary"]:hover{
  background:rgba(255,255,255,.18)!important;
  border-color:rgba(255,236,194,.42)!important;
}
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopover"] button p,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopover"] button span,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopoverButton"] p,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopoverButton"] span,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) .stButton button p,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) .stButton button span,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stBaseButton-secondary"] p,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stBaseButton-secondary"] span{
  color:#F8FAFC!important;opacity:1!important;font-weight:600!important;
}
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopover"] button svg,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopoverButton"] svg,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) .stButton button svg,
[data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stBaseButton-secondary"] svg{
  color:#E5E7EB!important;fill:#E5E7EB!important;
}

/* 游標聚光多層建築灰磨砂玻璃卡片（冷鴿灰 × 暖石灰交錯 ＋ 建築暖黃光游標聚光） */
.gw-spotlight{
  position:relative;overflow:hidden;
  background:rgba(244,245,247,.90)!important;
  border:1px solid rgba(42,49,56,.11)!important;
  transition:border-color .22s ease,transform .18s ease;
  box-shadow:0 8px 24px rgba(34,40,48,.07);
}
.h-deck-panel:nth-child(even){
  background:rgba(238,234,227,.92)!important;
}
.gw-spotlight::before{
  content:"";position:absolute;inset:0;border-radius:inherit;padding:1.5px;
  background:radial-gradient(250px circle at var(--mx,-400px) var(--my,-400px),rgba(214,158,72,.72),rgba(255,232,178,.45) 42%,transparent 75%);
  -webkit-mask:linear-gradient(#fff 0 0) content-box,linear-gradient(#fff 0 0);
  -webkit-mask-composite:xor;mask-composite:exclude;
  pointer-events:none;opacity:0;transition:opacity .2s ease;z-index:2;
}
.gw-spotlight::after{
  content:"";position:absolute;inset:0;
  background:radial-gradient(300px circle at var(--mx,-400px) var(--my,-400px),rgba(255,245,218,.62),rgba(255,235,190,.14) 45%,transparent 70%);
  pointer-events:none;opacity:0;transition:opacity .2s ease;z-index:1;
}
.gw-spotlight:hover::before,.gw-spotlight:hover::after{opacity:1}

/* 隱藏 Streamlit 標題旁自動出現的錨點小圖示 */
[data-testid="stMarkdownContainer"] h3 a,.h-panel-title a{display:none!important}

/* 主舞台各類玻璃卡片 */
.guide-hero{border-radius:14px;padding:1.15rem 1.35rem;margin-bottom:.95rem}
.guide-kicker{font-size:.82rem;font-weight:700;letter-spacing:1.5px;color:#5A686E;margin-bottom:.32rem;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.guide-hero h3{margin:0 0 .35rem;font-size:1.16rem;color:#1F262E}
.guide-hero p{margin:0;font-size:.9rem;line-height:1.62;color:#3E4752}

.rubric-grid{display:flex;flex-direction:column;gap:.6rem;margin-bottom:1rem}
.rubric-card{border-radius:12px;padding:.85rem 1.05rem;border-left-width:3px!important}
.rubric-title{font-weight:700;font-size:.95rem;margin-bottom:.28rem;color:#1F262E}
.rubric-body{font-size:.85rem;line-height:1.58;color:#3E4752}
.rubric-body strong{color:#1F262E}

.pillar-card{border-radius:12px;padding:.85rem .95rem;height:100%}
.pillar-title{font-weight:700;font-size:.9rem;color:#1F262E;margin-bottom:.25rem}
.pillar-text{font-size:.82rem;line-height:1.54;color:#3E4752}

.kpi-card{border-radius:13px;padding:.92rem 1.05rem;border-top-width:2.5px!important;min-height:118px}
.kpi-card.is-cert-gold{
  border-color:rgba(218,162,38,.52)!important;
  background:linear-gradient(145deg,rgba(255,249,224,.90),rgba(245,238,216,.84))!important;
  box-shadow:0 10px 26px rgba(198,142,20,.15),inset 0 1px 0 rgba(255,253,238,.95)!important;
}
.kpi-label{font-size:.75rem;font-weight:600;color:#5A646E;letter-spacing:.5px;margin-bottom:.28rem}
.kpi-value{font-size:1.1rem;font-weight:700;color:#1F262E;margin-bottom:.26rem}
.kpi-desc{font-size:.79rem;line-height:1.45;color:#3E4752}
.kpi-star-line{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:.12rem 0 .34rem}
.kpi-star-num{font-size:.73rem;font-weight:700;color:#5A646E;letter-spacing:.2px}
.kpi-cert-fx{
  display:inline-flex;align-items:center;gap:4px;
  font-size:.72rem;font-weight:700;padding:2px 9px;border-radius:999px;
}
.kpi-cert-fx.is-radiant{
  background:linear-gradient(135deg,#FFF4C4 0%,#FFE184 100%);
  color:#7A4B00;border:1px solid rgba(206,142,16,.48);
  box-shadow:0 2px 8px rgba(235,174,24,.22);
}
.kpi-cert-fx.is-standard{
  background:rgba(42,49,56,.07);color:#5A646E;border:1px solid rgba(42,49,56,.12);
}

/* 綜合 10 顆星總評橫幅 ＋ 普通霧金星 vs. 國際認證璀璨金黃星 */
.star-summary-banner{
  border-radius:15px;padding:.95rem 1.2rem;margin-bottom:.78rem;
  border:1px solid rgba(42,49,56,.12)!important;
}
.star-summary-banner.is-certified{
  background:linear-gradient(135deg,rgba(255,250,226,.92) 0%,rgba(248,239,204,.88) 55%,rgba(255,246,210,.92) 100%)!important;
  border:1.5px solid rgba(218,162,38,.58)!important;
  box-shadow:0 12px 30px rgba(202,146,18,.18),inset 0 1px 0 rgba(255,254,242,.96)!important;
}
.star-banner-top{
  display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;
  margin-bottom:.42rem;
}
.star-banner-kicker{font-size:.78rem;font-weight:700;color:#4B5660;letter-spacing:.6px}
.star-cert-badge{
  font-size:.73rem;font-weight:700;padding:3px 10px;border-radius:999px;line-height:1.25;
}
.star-cert-badge.is-radiant{
  background:linear-gradient(135deg,#FFF3BE 0%,#FFD86E 100%);
  color:#744500;border:1px solid rgba(204,138,12,.52);
  box-shadow:0 2px 10px rgba(242,182,28,.28);
}
.star-cert-badge.is-standard{
  background:rgba(42,49,56,.07);color:#5A646E;border:1px solid rgba(42,49,56,.12);
}
.star-banner-main{
  display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin-bottom:.52rem;
}
.star-score-num{font-size:1.52rem;font-weight:800;color:#1F262E;line-height:1.1;letter-spacing:-.02em}
.star-score-max{font-size:.88rem;font-weight:600;color:#5A646E;margin-left:1px}
.star-summary-banner.is-certified .star-score-num{color:#7B4D00}
.star-banner-stars{display:inline-flex;align-items:center}
.star-verdict-pill{
  font-size:.79rem;font-weight:700;padding:3px 11px;border-radius:999px;
  background:rgba(255,253,249,.78);color:#274E45;border:1px solid rgba(39,78,69,.20);
}
.star-summary-banner.is-certified .star-verdict-pill{
  background:rgba(255,253,246,.88);color:#744500;border-color:rgba(206,142,16,.38);
}
.star-sub-pills{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.star-sub-pill{
  font-size:.74rem;font-weight:600;color:#3E4752;
  padding:2px 9px;border-radius:999px;
  background:rgba(255,253,249,.64);border:1px solid rgba(42,49,56,.09);
}

.gw-stars{display:inline-flex;align-items:center;gap:3px;vertical-align:middle}
.gw-stars.sz-lg{gap:4px}
.gw-star{display:inline-flex;align-items:center;justify-content:center;flex-shrink:0}
.gw-star.sz-lg{width:22px;height:22px}
.gw-star.sz-sm{width:15px;height:15px}
.gw-star svg{display:block;overflow:visible}
.gw-star.is-filled.is-standard .gw-star-body{
  fill:#A89472;stroke:#806D4E;stroke-width:1.1;stroke-linejoin:round;
}
.gw-star.is-empty .gw-star-body{
  fill:rgba(42,49,56,.13);stroke:rgba(42,49,56,.18);stroke-width:1;stroke-linejoin:round;
}
.gw-stars.is-cert-mode .gw-star.is-empty .gw-star-body{
  fill:rgba(205,152,32,.18);stroke:rgba(198,140,18,.32);
}
@keyframes gwStarSparkle{
  0%,100%{
    transform:scale(1);
    opacity:.86;
  }
  50%{
    transform:scale(1.10);
    opacity:1;
  }
}
.gw-star.is-filled.is-radiant{
  filter:drop-shadow(0 0 4px rgba(245,180,24,.65));
  animation:gwStarSparkle 2.4s ease-in-out infinite;
  animation-delay:calc(var(--si, 0) * 140ms);
  transform-origin:center;
}
.gw-star.is-filled.is-radiant .gw-star-body{
  fill:#F6BA1E;stroke:#C27605;stroke-width:1.05;stroke-linejoin:round;
}
.gw-star.is-filled.is-radiant .gw-star-shine{
  fill:#FFF8CC;opacity:.84;
}

.section-mini-title{font-size:.84rem;font-weight:700;color:#323A43;margin:.85rem 0 .45rem;letter-spacing:.4px}
.dim-card,.env-card{border-radius:12px;padding:.75rem .88rem;height:100%}
.dim-head{display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:.34rem;flex-wrap:wrap}
.dim-title,.env-title{font-size:.82rem;font-weight:700;color:#1F262E}
.dim-badge{font-size:.71rem;font-weight:700;padding:2px 8px;border-radius:999px;white-space:nowrap}
.dim-badge.lvl-good{background:#DCEBE5;color:#274E45;border:1px solid rgba(39,78,69,.22)}
.dim-badge.lvl-mid{background:#F6EAD1;color:#7C5314;border:1px solid rgba(124,83,20,.22)}
.dim-badge.lvl-bad{background:#F5DCDC;color:#842C2C;border:1px solid rgba(132,44,44,.22)}
.dim-badge.lvl-neutral{background:#E2E5E9;color:#3E4752;border:1px solid rgba(62,71,82,.18)}
.dim-desc{font-size:.77rem;line-height:1.44;color:#3E4752}

.env-bar-bg{background:rgba(42,49,56,.10);height:6px;border-radius:999px;overflow:hidden;margin:.3rem 0 .36rem}
.env-bar-fill{height:100%;border-radius:999px}
.env-bar-fill.lvl-good{background:linear-gradient(90deg,#3E6B62,#5B8C82)}
.env-bar-fill.lvl-mid{background:linear-gradient(90deg,#C58B32,#DFAA54)}
.env-bar-fill.lvl-bad{background:linear-gradient(90deg,#B84242,#D96060)}
.env-bar-fill.lvl-neutral{background:#B8BFC6}

.seller-box{border-left:3px solid #4A6F68!important;border-radius:12px;padding:.8rem 1rem;margin:.9rem 0 .45rem}
.seller-box-title{font-size:.9rem;font-weight:700;color:#2C524B;margin-bottom:.2rem}
.seller-box-sub{font-size:.81rem;color:#3E4752}

.cpw-result{border-left-width:3px!important;border-radius:12px;padding:.82rem 1rem;margin-top:.38rem}
.cpw-main{font-size:.96rem;color:#1F262E;margin-bottom:.25rem}
.cpw-sub{font-size:.84rem;color:#3E4752;margin-bottom:.35rem}
.cpw-tip{font-size:.78rem;line-height:1.48;color:#5A646E}

.disposal-card{border-radius:12px;padding:.82rem .92rem;height:100%}
.disposal-highlight{border-color:rgba(74,111,104,.48)!important;background:rgba(220,235,229,.58)!important}
.disposal-title{font-size:.86rem;font-weight:700;color:#1F262E;margin-bottom:.3rem}
.disposal-text{font-size:.8rem;line-height:1.52;color:#3E4752}
.disposal-text strong{color:#1F262E}
.tag-best{display:inline-block;background:#DCEBE5;color:#274E45;font-size:.7rem;padding:1px 7px;border-radius:999px;margin-left:4px}

/* 狀態色僅做低飽和建築質感微細強調 */
.risk-high{border-left-color:rgba(196,68,68,.75)!important;border-top-color:rgba(196,68,68,.62)!important}
.risk-mid{border-left-color:rgba(198,136,42,.78)!important;border-top-color:rgba(198,136,42,.64)!important}
.risk-b{border-left-color:rgba(68,128,116,.72)!important;border-top-color:rgba(68,128,116,.58)!important}
.risk-low{border-left-color:rgba(52,118,96,.8)!important;border-top-color:rgba(52,118,96,.66)!important}
.risk-neutral{border-left-color:rgba(100,112,124,.5)!important;border-top-color:rgba(100,112,124,.38)!important}
.eco-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.65rem;margin-bottom:.65rem}
@media (max-width:768px){.eco-grid{grid-template-columns:1fr}}

/* 橫向滑動主舞台：精準兩張等寬滿版、停在最左或滑動時絕不裁切第 2 點 */
.h-deck-track{
  display:flex;flex-direction:row;flex-wrap:nowrap;gap:18px;
  width:100%;max-width:100%;box-sizing:border-box;
  overflow-x:auto;overflow-y:hidden;padding:4px 0 8px;
  scroll-snap-type:x mandatory;
  scrollbar-width:none;-ms-overflow-style:none;
}
.h-deck-track::-webkit-scrollbar{display:none}
.h-deck-panel,.h-deck-panel-wide{
  flex:0 0 calc((100% - 18px) / 2);min-width:calc((100% - 18px) / 2);
  box-sizing:border-box;scroll-snap-align:start;
  min-height:clamp(340px,calc(100vh - 245px),520px);
  min-height:clamp(340px,calc(100dvh - 245px),520px);
  border-radius:16px;padding:clamp(1rem,.65rem + .55vw,1.4rem) clamp(1.05rem,.70rem + .58vw,1.5rem);
  display:flex;flex-direction:column;justify-content:space-between;
}
@media (max-width:768px){
  .h-deck-panel,.h-deck-panel-wide{flex:0 0 100%;min-width:100%;min-height:auto;padding:1.1rem 1.15rem}
}
.h-panel-title{margin:0 0 .9rem;font-size:clamp(1.08rem,.42rem + 1.15vw,1.46rem);font-weight:700;color:#1F262E;line-height:1.35}
.h-panel-lead{margin:0;font-size:clamp(.92rem,.49rem + .70vw,1.12rem);line-height:1.8;color:#3E4752}
.h-panel-lead strong{color:#1F262E}
.h-panel-foot{margin-top:1.1rem;padding-top:.85rem;border-top:1px solid rgba(42,49,56,.1);font-size:clamp(.78rem,.54rem + .38vw,.88rem);line-height:1.62;color:#5A646E}
.h-item{
  background:rgba(255,253,249,.56);border:1px solid rgba(42,49,56,.09);
  border-left-width:3px!important;border-radius:11px;
  padding:.75rem .95rem;margin-bottom:.65rem;
}
.h-item:last-child{margin-bottom:0}
.h-item-title{font-size:clamp(.90rem,.56rem + .55vw,1.06rem);font-weight:700;color:#1F262E;margin-bottom:.25rem}
.h-item-body{font-size:clamp(.82rem,.54rem + .45vw,.95rem);line-height:1.62;color:#3E4752}
.h-item-body strong{color:#1F262E}
.h-eco-2x2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.65rem}
.h-eco-2x2 .h-item{margin-bottom:0;padding:.68rem .85rem}
.h-eco-2x2 .h-item-title{font-size:clamp(.86rem,.56rem + .46vw,.98rem)}
.h-eco-2x2 .h-item-body{font-size:clamp(.78rem,.54rem + .38vw,.88rem);line-height:1.52}

.h-uni-scroll{
  display:flex;align-items:center;gap:6px;margin-top:6px;height:24px;padding:0 5px;
  background:rgba(215,218,222,.85);border:1px solid rgba(42,49,56,.14);border-radius:7px;user-select:none;
}
.h-uni-arrow{
  width:22px;height:18px;border:none;outline:none!important;box-shadow:none!important;
  background:transparent;color:#384949;
  font-size:10px;line-height:1;display:inline-flex;align-items:center;justify-content:center;
  cursor:pointer;padding:0;border-radius:4px;transition:background .15s ease,color .15s ease;
}
.h-uni-arrow:hover{color:#1F2933;background:rgba(42,49,56,.08)}
.h-uni-arrow:focus,.h-uni-arrow:focus-visible{outline:none!important;box-shadow:none!important}
.h-uni-rail{position:relative;flex:1;height:100%;display:flex;align-items:center;cursor:pointer;touch-action:none}
.h-uni-thumb{
  position:absolute;left:0;top:50%;transform:translateY(-50%);
  height:10px;min-width:48px;border-radius:999px;
  background:linear-gradient(90deg,#4B6360,#68807C);cursor:grab;transition:background .15s ease;
}
.h-uni-thumb:hover,.h-uni-thumb.is-dragging{background:#2F4240}
.h-uni-thumb.is-dragging{cursor:grabbing}

.h-kpi-track{display:flex;flex-wrap:nowrap;gap:12px;width:100%;max-width:100%;box-sizing:border-box;overflow-x:auto;padding-bottom:8px;scroll-snap-type:x proximity;scrollbar-width:auto;scrollbar-color:rgba(75,99,96,.62) rgba(42,49,56,.09)}
.h-kpi-track .kpi-card{flex:1 0 240px;scroll-snap-align:start}
.h-dim-track{display:flex;flex-wrap:nowrap;gap:10px;width:100%;max-width:100%;box-sizing:border-box;overflow-x:auto;padding-bottom:8px;scroll-snap-type:x proximity;scrollbar-width:auto;scrollbar-color:rgba(75,99,96,.62) rgba(42,49,56,.09)}
.h-dim-track .dim-card{flex:1 0 225px;scroll-snap-align:start}
.h-kpi-track::-webkit-scrollbar,.h-dim-track::-webkit-scrollbar{height:10px}
.h-kpi-track::-webkit-scrollbar-track,.h-dim-track::-webkit-scrollbar-track{background:rgba(42,49,56,.08);border-radius:999px}
.h-kpi-track::-webkit-scrollbar-thumb,.h-dim-track::-webkit-scrollbar-thumb{background:rgba(75,99,96,.58);border-radius:999px}
.h-kpi-track::-webkit-scrollbar-thumb:hover,.h-dim-track::-webkit-scrollbar-thumb:hover{background:#2F4240}

/* 通用 Streamlit 元件建築暖灰磨砂化 */
[data-testid="stMarkdownContainer"] h1,[data-testid="stMarkdownContainer"] h2,[data-testid="stMarkdownContainer"] h3,[data-testid="stMarkdownContainer"] h4{color:#1F262E!important}
[data-testid="stMarkdownContainer"] p,[data-testid="stMarkdownContainer"] li{color:#3E4752}
[data-testid="stMarkdownContainer"] strong{color:#1F262E}
[data-testid="stMarkdownContainer"] code{
  background:rgba(220,224,228,.92)!important;color:#2C524B!important;
  border:1px solid rgba(42,49,56,.12);border-radius:6px;padding:1px 6px;
}
[data-testid="stMarkdownContainer"] table{width:100%;border-collapse:collapse;background:rgba(242,243,245,.86);border-radius:10px;overflow:hidden;border:1px solid rgba(42,49,56,.11)}
[data-testid="stMarkdownContainer"] th{background:rgba(222,226,230,.85);color:#1F262E;font-weight:600;border-bottom:1px solid rgba(42,49,56,.13)!important;padding:.6rem .75rem!important}
[data-testid="stMarkdownContainer"] td{border-top:1px solid rgba(42,49,56,.09)!important;color:#3E4752;padding:.58rem .75rem!important}
[data-testid="stCaptionContainer"] p{color:#5A646E!important}
[data-testid="stCodeBlock"],pre{background:rgba(232,230,225,.92)!important;border:1px solid rgba(42,49,56,.12)!important;border-radius:10px!important;color:#222830!important}
[data-testid="stAlert"],[data-testid="stAlert"] > div,[data-testid="stAlertContainer"],[role="alert"]{
  background:rgba(241,238,233,.94)!important;background-color:rgba(241,238,233,.94)!important;
  border:1px solid rgba(74,111,104,.38)!important;
  color:#222830!important;border-radius:12px!important;
}
[data-testid="stAlert"] p,[data-testid="stAlert"] span,[data-testid="stAlert"] strong,[data-testid="stAlertContainer"] p,[data-testid="stAlertContainer"] strong{
  color:#222830!important;opacity:1!important;
}
[data-testid="stExpander"]{background:rgba(240,240,238,.84)!important;border:1px solid rgba(42,49,56,.11)!important;border-radius:12px!important}
[data-testid="stExpander"] summary,[data-testid="stExpander"] summary p{color:#1F262E!important}
[data-testid="stVerticalBlockBorderWrapper"]:has(> div > .stElementContainer){border-color:rgba(42,49,56,.11)!important;background:rgba(240,240,238,.84)!important;border-radius:14px!important}

/* 分頁標籤（高質感底線風格） */
.stTabs [data-baseweb="tab-list"]{gap:1.25rem;border-bottom:1px solid rgba(42,49,56,.12);background:transparent}
.stTabs [data-baseweb="tab"]{color:#5A646E!important;background:transparent!important;padding:.55rem .2rem!important;font-weight:500}
.stTabs [data-baseweb="tab"][aria-selected="true"]{color:#1F262E!important;font-weight:700}
.stTabs [data-baseweb="tab-highlight"]{background-color:#4A6F68!important;height:2px!important}

/* 一般 Popover 與次要按鈕（暖石灰磨砂按鈕） */
[data-testid="stPopover"] button,[data-testid="stPopoverButton"],.stDownloadButton button,.stButton button[kind="secondary"],[data-testid="stBaseButton-secondary"]{
  background:rgba(227,224,218,.90)!important;
  border:1px solid rgba(42,49,56,.14)!important;
  color:#222830!important;
  border-radius:999px!important;
  font-size:.82rem!important;
  box-shadow:0 2px 8px rgba(34,40,48,.06)!important;
  transition:background .18s ease,border-color .18s ease!important;
}
[data-testid="stPopover"] button:hover,[data-testid="stPopoverButton"]:hover,.stDownloadButton button:hover,.stButton button[kind="secondary"]:hover,[data-testid="stBaseButton-secondary"]:hover{
  background:rgba(214,211,204,.98)!important;
  border-color:rgba(42,49,56,.26)!important;
}
[data-testid="stPopover"] button p,[data-testid="stPopover"] button span,[data-testid="stPopoverButton"] p,[data-testid="stPopoverButton"] span{
  color:#222830!important;opacity:1!important;font-weight:600!important;
}
[data-testid="stPopover"] button svg,[data-testid="stPopoverButton"] svg{
  color:#3E4752!important;fill:#3E4752!important;
}
[data-testid="stPopoverBody"],[data-baseweb="popover"] > div,[data-testid="stDialog"] [role="dialog"]{
  background:#ECEAE5!important;color:#222830!important;
  border:1px solid rgba(42,49,56,.14)!important;border-radius:14px!important;
}
[data-testid="stCheckbox"] label p,[data-testid="stWidgetLabel"] p{color:#222830!important}

/* 底部固定細長圓潤懸浮暖石灰玻璃膠囊指令列 */
.gw-dock-anchor{display:none}
.st-key-gw_bottom_dock,.gw-fixed-dock{
  background:rgba(241,238,233,.93)!important;
  backdrop-filter:blur(10px)!important;-webkit-backdrop-filter:blur(10px)!important;
  border:1px solid rgba(42,49,56,.15)!important;
  border-radius:999px!important;
  padding:.38rem .52rem!important;
  margin-top:1rem!important;
  box-shadow:0 16px 40px rgba(34,40,48,.14),inset 0 1px 0 rgba(255,248,230,.95)!important;
}
@media (min-width:769px){
  .st-key-gw_bottom_dock,.gw-fixed-dock{
    position:fixed!important;bottom:16px!important;left:50vw!important;
    transform:translateX(-50%)!important;
    width:min(760px,calc(100vw - 2.4rem))!important;
    z-index:95!important;margin-top:0!important;
    transition:left .36s cubic-bezier(.16,1,.3,1),width .36s cubic-bezier(.16,1,.3,1)!important;
  }
  body.gw-hist-open .st-key-gw_bottom_dock,
  body.gw-hist-open .gw-fixed-dock{
    left:calc(50vw + 146px)!important;
    width:min(720px,calc(100vw - 340px))!important;
  }
  .st-key-gw_bottom_dock [data-testid="stHorizontalBlock"],
  .gw-fixed-dock [data-testid="stHorizontalBlock"]{
    display:flex!important;flex-wrap:nowrap!important;align-items:center!important;gap:.55rem!important;
  }
  .st-key-gw_bottom_dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1),
  .gw-fixed-dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1){
    flex:0 0 auto!important;width:auto!important;min-width:0!important;
  }
  .st-key-gw_bottom_dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(2),
  .gw-fixed-dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(2){
    flex:1 1 auto!important;width:auto!important;min-width:0!important;
  }
  .st-key-gw_bottom_dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(3),
  .gw-fixed-dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(3){
    flex:0 0 auto!important;width:auto!important;min-width:136px!important;
  }
}
.st-key-gw_bottom_dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1) [data-testid="stPopoverButton"],
.gw-fixed-dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1) [data-testid="stPopoverButton"],
.st-key-gw_bottom_dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1) [data-testid="stPopover"] button,
.gw-fixed-dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1) [data-testid="stPopover"] button{
  width:auto!important;min-width:74px!important;height:44px!important;min-height:44px!important;
  padding:0 16px!important;border-radius:999px!important;
  display:inline-flex!important;align-items:center!important;justify-content:center!important;gap:4px!important;
}
.st-key-gw_bottom_dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1) [data-testid="stPopoverButton"] > div,
.gw-fixed-dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1) [data-testid="stPopoverButton"] > div,
.st-key-gw_bottom_dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1) [data-testid="stPopover"] button > div,
.gw-fixed-dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1) [data-testid="stPopover"] button > div{
  margin:0!important;padding:0!important;display:inline-flex!important;align-items:center!important;justify-content:center!important;
}
.st-key-gw_bottom_dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1) [data-testid="stPopoverButton"] p,
.gw-fixed-dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1) [data-testid="stPopoverButton"] p,
.st-key-gw_bottom_dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1) [data-testid="stPopover"] button p,
.gw-fixed-dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1) [data-testid="stPopover"] button p{
  font-size:.96rem!important;line-height:1!important;margin:0!important;white-space:nowrap!important;
}
.gw-fixed-dock [data-testid="stVerticalBlock"],.st-key-gw_bottom_dock [data-testid="stVerticalBlock"]{gap:0!important}
.gw-fixed-dock .stElementContainer,.st-key-gw_bottom_dock .stElementContainer{margin-bottom:0!important}

/* 左側懸浮紀錄欄（常駐純前端 0ms GPU 雙向滑入滑出，絕不干擾主舞台與浮島節點） */
.gw-hist-drawer-anchor,.gw-hist-active-flag{display:none}
[data-testid="stElementContainer"]:has(.gw-hist-active-flag),
.stElementContainer:has(.gw-hist-active-flag),
[data-testid="stElementContainer"]:has(.gw-hist-drawer-anchor),
.stElementContainer:has(.gw-hist-drawer-anchor){display:none!important}
.st-key-gw_left_hist_drawer,.gw-hist-drawer{
  position:fixed!important;
  left:16px!important;top:16px!important;bottom:16px!important;
  width:276px!important;max-width:276px!important;
  z-index:120!important;
  margin:0!important;padding:0 .8rem 1.05rem!important;
  border-radius:20px!important;
  background:rgba(241,238,233,.92)!important;
  border:1px solid rgba(255,255,255,.60)!important;
  box-shadow:0 22px 52px rgba(34,40,48,.18),0 6px 16px rgba(34,40,48,.08),inset 0 1px 0 rgba(255,252,244,.95)!important;
  overflow-y:auto!important;overflow-x:hidden!important;
  scrollbar-width:thin;scrollbar-color:rgba(75,99,96,.42) transparent;
  opacity:0!important;visibility:hidden!important;pointer-events:none!important;
  transform:translate3d(-308px,0,0) scale(.98)!important;
  transition:transform .36s cubic-bezier(.16,1,.3,1),opacity .26s ease,visibility 0s linear .36s!important;
}
body.gw-hist-open .st-key-gw_left_hist_drawer,
body.gw-hist-open .gw-hist-drawer{
  opacity:1!important;visibility:visible!important;pointer-events:auto!important;
  backdrop-filter:blur(12px)!important;-webkit-backdrop-filter:blur(12px)!important;
  transform:translate3d(0,0,0) scale(1)!important;
  transition:transform .36s cubic-bezier(.16,1,.3,1),opacity .26s ease,visibility 0s linear 0s!important;
}
.st-key-gw_left_hist_drawer::-webkit-scrollbar,
.gw-hist-drawer::-webkit-scrollbar{width:5px}
.st-key-gw_left_hist_drawer::-webkit-scrollbar-thumb,
.gw-hist-drawer::-webkit-scrollbar-thumb{background:rgba(75,99,96,.38);border-radius:999px}
@media (max-width:768px){
  .st-key-gw_left_hist_drawer,.gw-hist-drawer{
    left:12px!important;top:12px!important;bottom:12px!important;
    width:min(300px,calc(100vw - 24px))!important;
    max-width:calc(100vw - 24px)!important;
    z-index:160!important;
  }
}
.gw-hist-drawer [data-testid="stVerticalBlock"],.st-key-gw_left_hist_drawer [data-testid="stVerticalBlock"]{gap:.42rem!important}
.gw-hist-drawer [data-testid="stHorizontalBlock"],.st-key-gw_left_hist_drawer [data-testid="stHorizontalBlock"]{gap:.36rem!important;align-items:center!important}
.gw-hist-drawer .stElementContainer,.st-key-gw_left_hist_drawer .stElementContainer{margin-bottom:0!important}
.st-key-gw_left_hist_drawer > [data-testid="stLayoutWrapper"]:has(> .st-key-gw_hist_drawer_head),
.gw-hist-drawer > [data-testid="stLayoutWrapper"]:has(> .st-key-gw_hist_drawer_head),
.st-key-gw_left_hist_drawer > .st-key-gw_hist_drawer_head,
.gw-hist-drawer > .st-key-gw_hist_drawer_head,
.st-key-gw_left_hist_drawer > div > [data-testid="stVerticalBlock"] > :has(.st-key-gw_hist_drawer_head),
.gw-hist-drawer > div > [data-testid="stVerticalBlock"] > :has(.st-key-gw_hist_drawer_head){
  position:sticky!important;
  top:0!important;
  z-index:30!important;
  flex:0 0 auto!important;
  background:rgba(241,238,233,.96)!important;
  backdrop-filter:blur(12px)!important;-webkit-backdrop-filter:blur(12px)!important;
  padding:.82rem .8rem .48rem!important;
  margin:0 -.8rem!important;
  width:calc(100% + 1.6rem)!important;
  max-width:calc(100% + 1.6rem)!important;
  box-sizing:border-box!important;
  border-bottom:1px solid rgba(42,49,56,.07)!important;
  box-shadow:0 4px 12px -6px rgba(34,40,48,.14)!important;
}
.st-key-gw_hist_drawer_head{
  background:transparent!important;
  padding:0!important;
  margin:0!important;
  box-shadow:none!important;
  border-radius:0!important;
}
.gw-hist-head-title{
  font-size:.98rem;font-weight:700;color:#1F262E;line-height:1.25;
  display:flex;align-items:center;gap:.38rem;margin:0;padding:0;
}
.gw-hist-sub{
  font-size:.76rem;color:#5A646E;line-height:1.4;
  padding-bottom:.52rem;margin-bottom:.18rem;
  border-bottom:1px solid rgba(42,49,56,.10);
}
.gw-pop-hist-btn{
  width:100%;height:2.35rem;border-radius:999px;
  background:rgba(227,224,218,.90);border:1px solid rgba(42,49,56,.14);
  color:#222830;font-size:.82rem;font-weight:600;line-height:1;
  display:inline-flex;align-items:center;justify-content:center;gap:6px;
  cursor:pointer;box-shadow:0 2px 8px rgba(34,40,48,.06);
  transition:background .18s ease,border-color .18s ease,transform .14s ease;
}
.gw-pop-hist-btn:hover{background:rgba(214,211,204,.98);border-color:rgba(42,49,56,.26)}
.gw-pop-hist-btn:active{transform:scale(.98)}
.gw-hist-close-btn{
  width:100%;height:2.1rem;min-height:2.1rem;border-radius:10px;
  background:rgba(255,253,249,.62);border:1px solid rgba(42,49,56,.10);
  color:#222830;font-size:.86rem;font-weight:700;line-height:1;
  display:inline-flex;align-items:center;justify-content:center;
  cursor:pointer;box-shadow:0 1px 4px rgba(34,40,48,.04);
  transition:background .16s ease,border-color .16s ease,transform .14s ease;
}
.gw-hist-close-btn:hover{background:rgba(255,253,249,.94);border-color:rgba(74,111,104,.38)}
.gw-hist-close-btn:active{transform:scale(.96)}
.gw-hist-drawer [data-testid="stBaseButton-secondary"],
.gw-hist-drawer .stButton button[kind="secondary"],
.st-key-gw_left_hist_drawer [data-testid="stBaseButton-secondary"],
.st-key-gw_left_hist_drawer .stButton button[kind="secondary"]{
  border-radius:12px!important;
  padding:.48rem .66rem!important;
  min-height:2.3rem!important;height:auto!important;
  justify-content:flex-start!important;text-align:left!important;
  background:rgba(255,253,249,.62)!important;
  border:1px solid rgba(42,49,56,.10)!important;
  box-shadow:0 1px 4px rgba(34,40,48,.04)!important;
  transition:background .16s ease,border-color .16s ease,transform .16s ease!important;
}
.gw-hist-drawer [data-testid="stBaseButton-secondary"]:hover,
.gw-hist-drawer .stButton button[kind="secondary"]:hover,
.st-key-gw_left_hist_drawer [data-testid="stBaseButton-secondary"]:hover,
.st-key-gw_left_hist_drawer .stButton button[kind="secondary"]:hover{
  background:rgba(255,253,249,.94)!important;
  border-color:rgba(74,111,104,.38)!important;
  transform:translateX(2px);
}
.gw-hist-drawer [data-testid="stBaseButton-secondary"] p,
.gw-hist-drawer .stButton button[kind="secondary"] p,
.st-key-gw_left_hist_drawer [data-testid="stBaseButton-secondary"] p,
.st-key-gw_left_hist_drawer .stButton button[kind="secondary"] p{
  font-size:.80rem!important;line-height:1.38!important;
  white-space:normal!important;word-break:break-word!important;text-align:left!important;
}
.gw-hist-drawer [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:not(:first-child) [data-testid="stBaseButton-secondary"],
.gw-hist-drawer [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:not(:first-child) .stButton button[kind="secondary"],
.st-key-gw_left_hist_drawer [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:not(:first-child) [data-testid="stBaseButton-secondary"],
.st-key-gw_left_hist_drawer [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:not(:first-child) .stButton button[kind="secondary"]{
  justify-content:center!important;text-align:center!important;
  padding:.35rem .3rem!important;min-height:2.1rem!important;border-radius:10px!important;
}
.gw-hist-drawer [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:not(:first-child) [data-testid="stBaseButton-secondary"] p,
.st-key-gw_left_hist_drawer [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:not(:first-child) [data-testid="stBaseButton-secondary"] p{
  text-align:center!important;
}
.gw-hist-drawer [data-testid="stVerticalBlock"]:has(> .stElementContainer .gw-hist-active-flag) [data-testid="stBaseButton-secondary"],
.st-key-gw_left_hist_drawer [data-testid="stVerticalBlock"]:has(> .stElementContainer .gw-hist-active-flag) [data-testid="stBaseButton-secondary"]{
  background:rgba(220,235,229,.84)!important;
  border-color:rgba(74,111,104,.46)!important;
  box-shadow:0 3px 10px rgba(45,76,70,.10)!important;
}

/* 指令列內輸入控件：內嵌區別感霧灰膠囊輸入槽 */
[data-testid="stTextInput"] div,
[data-testid="stTextInputRootElement"],
[data-testid="stTextInputRootElement"] > div,
[data-testid="stTextInput"] [data-baseweb="input"],
[data-testid="stTextInput"] [data-baseweb="base-input"],
[data-testid="stTextInput"] input,
[data-testid="stTextArea"] [data-baseweb="textarea"],
[data-testid="stTextArea"] [data-baseweb="base-input"],
[data-testid="stTextArea"] textarea,
[data-testid="stNumberInput"] [data-baseweb="base-input"],
[data-testid="stNumberInput"] input{
  background:transparent!important;
  background-color:transparent!important;
  color:#1F262E!important;
  -webkit-text-fill-color:#1F262E!important;
  border:none!important;
  box-shadow:none!important;
}
.st-key-gw_bottom_dock [data-testid="stTextInputRootElement"],
.gw-fixed-dock [data-testid="stTextInputRootElement"]{
  background:rgba(255,253,249,.62)!important;
  background-color:rgba(255,253,249,.62)!important;
  border:1px solid rgba(42,49,56,.11)!important;
  border-radius:999px!important;
  min-height:44px!important;
  padding:2px 16px!important;
  box-shadow:inset 0 1px 2px rgba(34,40,48,.04)!important;
  transition:background .2s ease,border-color .2s ease!important;
}
.st-key-gw_bottom_dock [data-testid="stTextInputRootElement"]:focus-within,
.gw-fixed-dock [data-testid="stTextInputRootElement"]:focus-within{
  background:rgba(255,253,248,.92)!important;
  background-color:rgba(255,253,248,.92)!important;
  border-color:rgba(214,158,72,.58)!important;
}
[data-testid="stPopoverBody"] [data-testid="stTextInputRootElement"]{
  background:rgba(255,253,249,.88)!important;
  background-color:rgba(255,253,249,.88)!important;
  border:1px solid rgba(42,49,56,.18)!important;
  border-radius:10px!important;
  padding:2px 10px!important;
}
[data-testid="stPopoverBody"] [data-testid="stTextInputRootElement"]:focus-within{
  border-color:rgba(74,111,104,.64)!important;
}
[data-testid="stPopoverBody"] [data-testid="stTextInput"] button{
  background:transparent!important;border:none!important;box-shadow:none!important;height:auto!important;min-height:0!important;
}
[data-testid="stNumberInput"] [data-baseweb="base-input"],
[data-testid="stTextArea"] [data-baseweb="textarea"]{
  background:rgba(227,224,218,.78)!important;
  border:1px solid rgba(42,49,56,.14)!important;
  border-radius:12px!important;
}
.gw-fixed-dock [data-testid="stTextInput"] input{padding-left:2px!important;font-size:.92rem!important}
[data-testid="stTextInput"] input::placeholder,[data-testid="stTextArea"] textarea::placeholder{
  color:#5A646E!important;-webkit-text-fill-color:#5A646E!important;opacity:.9!important;
}
[data-testid="stFileUploaderDropzone"]{
  background:rgba(227,224,218,.72)!important;
  border:1px dashed rgba(42,49,56,.22)!important;
  border-radius:14px!important;
  padding:.45rem .65rem!important;
  min-height:66px!important;
}
[data-testid="stFileUploaderDropzone"] small,[data-testid="stFileUploaderDropzone"] span{color:#3E4752!important}
[data-testid="stFileUploaderDropzone"] button{
  background:rgba(255,253,249,.85)!important;color:#1F262E!important;
  border:1px solid rgba(42,49,56,.16)!important;border-radius:999px!important;
}
[data-testid="stRadio"] > div{gap:.35rem!important}
[data-testid="stRadio"] label{
  background:rgba(227,224,218,.75);border:1px solid rgba(42,49,56,.12);
  border-radius:999px;padding:.2rem .75rem!important;margin:0!important;
}
[data-testid="stRadio"] label p{font-size:.8rem!important;color:#222830!important}

/* Mercury 雙層半透明玻璃外框 ＋ 深炭青建築主按鈕（強制純白文字＋暖光水波紋） */
.stButton:has(> button[kind="primary"]),.stButton:has(> [data-testid="stBaseButton-primary"]){
  padding:4px;
  border-radius:999px;
  background:rgba(255,253,249,.72);
  border:1px solid rgba(42,49,56,.15);
}
.stButton > button[kind="primary"],[data-testid="stBaseButton-primary"]{
  position:relative;overflow:hidden;
  background:linear-gradient(135deg,#2D383D 0%,#435D59 100%)!important;
  border:none!important;
  color:#FFFFFF!important;
  -webkit-text-fill-color:#FFFFFF!important;
  border-radius:999px!important;
  font-weight:600!important;
  padding:.62rem 1.2rem!important;
  box-shadow:0 4px 16px rgba(45,56,61,.28)!important;
  transition:transform .15s ease,filter .2s ease!important;
}
.stButton > button[kind="primary"] *,[data-testid="stBaseButton-primary"] *,[data-testid="stBaseButton-primary"] p,[data-testid="stBaseButton-primary"] span{
  color:#FFFFFF!important;-webkit-text-fill-color:#FFFFFF!important;opacity:1!important;
}
.stButton > button[kind="primary"]:hover,[data-testid="stBaseButton-primary"]:hover{
  filter:brightness(1.08);
}
.stButton > button[kind="primary"]:active,[data-testid="stBaseButton-primary"]:active{
  transform:scale(.98);
}

[data-testid="stImage"] img{
  max-height:110px!important;width:auto!important;max-width:100%!important;
  object-fit:contain!important;border-radius:10px;
  border:1px solid rgba(42,49,56,.14);padding:3px;background:rgba(255,253,249,.78)
}

/* 永續專題與簡介獨立頁（Vercel 左右交替排版 ＋ Linear 雙層重疊與雙向透明漸隱） */
.about-page-anchor{display:none}
.block-container:has(.about-page-anchor){padding-bottom:4rem!important}
.ab-hero{padding:2.2rem .4rem 2.6rem}
.ab-eyebrow{
  font-size:.78rem;font-weight:700;letter-spacing:1.8px;color:#4B6360;
  margin-bottom:.65rem;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;
}
.ab-hero-title{
  margin:0 0 .85rem;font-size:clamp(1.95rem,3.4vw,2.7rem);font-weight:800;
  line-height:1.18;letter-spacing:-.025em;color:#1A2128;max-width:860px;
}
.ab-hero-lead{
  margin:0 0 1.45rem;font-size:1.06rem;line-height:1.78;color:#46515D;max-width:740px;
}
.ab-hero-lead strong{color:#1A2128}
.ab-pill-row{display:flex;flex-wrap:wrap;gap:9px}
.about-toc-link{
  display:inline-flex;align-items:center;gap:6px;
  padding:6px 14px;border-radius:999px;font-size:.82rem;font-weight:600;
  color:#2C3B3A!important;text-decoration:none!important;
  background:rgba(244,244,242,.74);border:1px solid rgba(42,49,56,.13);
  transition:background .18s ease,border-color .18s ease,transform .15s ease;
  cursor:pointer;
}
.about-toc-link:hover{
  background:rgba(220,231,226,.92);border-color:rgba(74,111,104,.48);transform:translateY(-1px);
}

/* Vercel 式左右交錯雙欄區段 */
.ab-split{
  display:grid;grid-template-columns:minmax(0,.37fr) minmax(0,.63fr);
  gap:3rem;align-items:center;padding:2.8rem 0;
  border-top:1px solid rgba(42,49,56,.10);scroll-margin-top:84px;
}
.ab-split.is-reverse{grid-template-columns:minmax(0,.63fr) minmax(0,.37fr)}
@media (max-width:900px){
  .ab-split,.ab-split.is-reverse{grid-template-columns:1fr;gap:1.5rem;padding:2rem 0}
}

/* 極簡文字描述側：深色主句＋淺灰副句＋無框條列 */
.ab-copy{display:flex;flex-direction:column;gap:1.35rem}
.ab-lead{
  margin:0;font-size:1.24rem;font-weight:600;line-height:1.58;
  letter-spacing:-.01em;color:#1F262E;
}
.ab-muted{color:#636E79;font-weight:500}
.ab-feat-group{display:flex;flex-direction:column;gap:.55rem}
.ab-feat-label{
  font-size:.78rem;font-weight:700;letter-spacing:1.1px;color:#5A646E;
  text-transform:uppercase;margin-bottom:.1rem;
}
.ab-feat-list{display:flex;flex-direction:column;gap:.68rem}
.ab-feat-item{
  padding-bottom:.62rem;border-bottom:1px solid rgba(42,49,56,.08);
  font-size:.92rem;font-weight:600;color:#2B343E;line-height:1.65;
}
.ab-feat-item:last-child{border-bottom:none;padding-bottom:0}
.ab-feat-sub{display:block;font-size:.83rem;font-weight:500;color:#5A646E;margin-top:.12rem;line-height:1.55}

/* Linear 式雙層重疊展示側 ＋ 右側＆底部純 Alpha 透明漸隱遮罩 */
.ab-showcase{min-width:0}
.ab-stage-title{
  margin:0 0 .45rem;font-size:clamp(1.55rem,2.5vw,2.15rem);font-weight:700;
  letter-spacing:-.02em;line-height:1.24;color:#1A2128;
}
.ab-stage-hint{
  margin:0 0 1.05rem;font-size:.78rem;font-weight:500;
  color:#626C76;letter-spacing:.02em;
}
.ab-stage-fade-y{
  -webkit-mask-image:linear-gradient(to bottom,#000 0%,#000 72%,transparent 100%);
  mask-image:linear-gradient(to bottom,#000 0%,#000 72%,transparent 100%);
}
.ab-stage-fade-x{
  -webkit-mask-image:linear-gradient(to right,#000 0%,#000 78%,transparent 100%);
  mask-image:linear-gradient(to right,#000 0%,#000 78%,transparent 100%);
}
.ab-showcase.is-swapped .ab-stage-fade-y{
  -webkit-mask-image:linear-gradient(to bottom,#000 0%,#000 86%,transparent 100%);
  mask-image:linear-gradient(to bottom,#000 0%,#000 86%,transparent 100%);
}
.ab-showcase.is-swapped .ab-stage-fade-x{
  -webkit-mask-image:linear-gradient(to right,#000 0%,#000 88%,transparent 100%);
  mask-image:linear-gradient(to right,#000 0%,#000 88%,transparent 100%);
}
.ab-overlap-stage{position:relative;isolation:isolate;padding:4px 4px 18px}
.ab-layer-back,.ab-layer-front{
  position:relative;
}
.ab-layer-back:focus-visible,.ab-layer-front:focus-visible{
  outline:2px solid rgba(74,111,104,.55);outline-offset:2px;
}
.ab-layer-back{
  z-index:1!important;width:76%;cursor:pointer;
  background:rgba(224,227,232,.84)!important;
  border:1px solid rgba(42,49,56,.13)!important;border-radius:14px;
  padding:1rem 1.1rem 2.2rem;
  box-shadow:0 10px 28px rgba(26,32,38,.08);
}
.ab-layer-front{
  z-index:5!important;width:82%;margin-left:auto;margin-top:-172px;cursor:default;
  background:#FAF9F6!important;
  border:1px solid rgba(42,49,56,.16)!important;border-radius:14px;
  padding:1.05rem 1.15rem 1.25rem;
  box-shadow:0 22px 48px rgba(26,32,38,.15),0 3px 10px rgba(26,32,38,.06);
}
.ab-overlap-stage:not(.is-swapped) .ab-layer-back:not(.ab-rv-armed),
.ab-overlap-stage:not(.is-swapped) .ab-layer-back.ab-rv-in{
  opacity:.86;transform:translate3d(0,0,0) scale(.988);
}
.ab-overlap-stage:not(.is-swapped) .ab-layer-front:not(.ab-rv-armed),
.ab-overlap-stage:not(.is-swapped) .ab-layer-front.ab-rv-in{
  opacity:1;transform:translate3d(0,0,0) scale(1);
}
.ab-overlap-stage.is-swapped .ab-layer-back{
  z-index:5!important;cursor:default;
  background:#FAF9F6!important;
  border-color:rgba(42,49,56,.16)!important;
  box-shadow:0 22px 48px rgba(26,32,38,.16),0 3px 10px rgba(26,32,38,.07);
}
.ab-overlap-stage.is-swapped .ab-layer-back:not(.ab-rv-armed),
.ab-overlap-stage.is-swapped .ab-layer-back.ab-rv-in{
  opacity:1;transform:translate3d(0,-3px,0) scale(1);
}
.ab-overlap-stage.is-swapped .ab-layer-front{
  z-index:1!important;cursor:pointer;
  background:rgba(224,227,232,.84)!important;
  border-color:rgba(42,49,56,.13)!important;
  box-shadow:0 10px 28px rgba(26,32,38,.08);
}
.ab-overlap-stage.is-swapped .ab-layer-front:not(.ab-rv-armed),
.ab-overlap-stage.is-swapped .ab-layer-front.ab-rv-in{
  opacity:.84;transform:translate3d(0,5px,0) scale(.986);
}
.ab-overlap-stage:not(.is-swapped) .ab-layer-back.ab-rv-in:hover,
.ab-overlap-stage:not(.is-swapped) .ab-layer-back:not(.ab-rv-armed):hover{
  opacity:.95;transform:translate3d(0,-4px,0) scale(.996);
  border-color:rgba(74,111,104,.42)!important;
}
.ab-overlap-stage.is-swapped .ab-layer-front.ab-rv-in:hover,
.ab-overlap-stage.is-swapped .ab-layer-front:not(.ab-rv-armed):hover{
  opacity:.95;transform:translate3d(0,1px,0) scale(.994);
  border-color:rgba(74,111,104,.42)!important;
}
.ab-overlap-stage:not(.is-swapped) .ab-layer-back::before,
.ab-overlap-stage:not(.is-swapped) .ab-layer-back::after,
.ab-overlap-stage.is-swapped .ab-layer-front::before,
.ab-overlap-stage.is-swapped .ab-layer-front::after{
  opacity:0!important;
}
.ab-overlap-stage.is-interacted .ab-layer-back,
.ab-overlap-stage.is-interacted .ab-layer-front{
  transition:
    transform .38s cubic-bezier(.22,1,.36,1) 0ms,
    opacity .30s ease 0ms,
    background-color .30s ease 0ms,
    border-color .22s ease 0ms,
    box-shadow .38s cubic-bezier(.22,1,.36,1) 0ms;
}
@media (max-width:768px){
  .ab-layer-back{width:92%;padding-bottom:1.4rem}
  .ab-layer-front{width:92%;margin-top:-56px}
}
.ab-win-head{
  display:flex;justify-content:space-between;align-items:center;gap:8px;
  padding-bottom:.6rem;margin-bottom:.75rem;
  border-bottom:1px solid rgba(42,49,56,.10);
  font-size:.82rem;font-weight:700;color:#222830;
}
.ab-win-meta{
  font-size:.72rem;font-weight:600;color:#5A646E;
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace;
}

/* 視覺 1：Linear 風格散點與流向條 */
.ab-flow-row{margin-bottom:.7rem}
.ab-flow-label{display:flex;justify-content:space-between;font-size:.76rem;font-weight:600;color:#3E4752;margin-bottom:4px}
.ab-flow-bar{height:7px;border-radius:999px;background:rgba(42,49,56,.09);overflow:hidden}
.ab-flow-fill{height:100%;border-radius:999px}
.ab-plot-wrap{position:relative;height:184px;padding:10px 8px 24px;overflow:hidden}
.ab-plot-grid{position:absolute;inset:10px 8px 26px;display:flex;flex-direction:column;justify-content:space-between;pointer-events:none}
.ab-plot-line{border-top:1px dashed rgba(42,49,56,.14);width:100%}
.ab-plot-trend{
  position:absolute;left:10px;right:12px;height:2px;pointer-events:none;border-radius:2px;
}
.ab-dot{
  position:absolute;width:8px;height:8px;border-radius:999px;transform:translate(-50%,-50%);
  box-shadow:0 0 0 2px rgba(248,247,244,.7);
}
.ab-dot.is-teal{background:#3E7C74}
.ab-dot.is-amber{background:#C88A2E}
.ab-dot.is-coral{background:#C44E4E}
.ab-plot-ticks{
  position:absolute;left:10px;right:10px;bottom:2px;
  display:flex;justify-content:space-between;font-size:.7rem;font-weight:600;color:#626C76;
}

/* 視覺 2：Linear 清單 ＋ 紅綠 Diff 查核窗 */
.ab-trk-row{
  display:flex;align-items:flex-start;gap:8px;padding:.42rem .2rem;
  border-bottom:1px solid rgba(42,49,56,.07);font-size:.78rem;line-height:1.45;color:#2E3640;white-space:normal;
}
.ab-trk-row:last-child{border-bottom:none}
.ab-trk-dot{width:8px;height:8px;border-radius:999px;flex-shrink:0;margin-top:5px}
.ab-trk-id{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.71rem;color:#5A646E;flex-shrink:0}
.ab-diff-list{display:flex;flex-direction:column;gap:4px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.76rem}
.ab-diff-line{
  display:flex;align-items:flex-start;gap:8px;padding:5px 8px;border-radius:6px;line-height:1.48;
  color:#2B343E;
}
.ab-diff-ln{color:#7A848E;min-width:18px;user-select:none}
.ab-diff-line.is-del{background:rgba(196,68,68,.12);color:#7E2424}
.ab-diff-line.is-add{background:rgba(52,118,96,.12);color:#1E4A3E}
.ab-diff-line.is-ctx{background:rgba(42,49,56,.04);color:#4A5562}

/* 視覺 3 & 4：回收階梯、台灣雙欄與雙核心矩陣 */
.ab-tier-row{
  padding:.48rem .6rem;margin-bottom:.42rem;border-radius:8px;
  background:rgba(248,247,244,.65);border-left:3px solid #4A6F68;font-size:.77rem;color:#2B343E;
}
.ab-tw-split{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.65rem;margin-bottom:.55rem}
@media (max-width:640px){.ab-tw-split{grid-template-columns:1fr}}
.ab-tw-col{
  border-radius:10px;padding:.72rem .8rem;background:rgba(255,253,249,.75);
  border:1px solid rgba(42,49,56,.10);font-size:.79rem;line-height:1.58;color:#3E4752;
}
.ab-tw-col.is-ok{border-top:2.5px solid #347660}
.ab-tw-col.is-no{border-top:2.5px solid #C44444}
.ab-tw-col strong{display:block;color:#1F262E;margin-bottom:.25rem;font-size:.82rem}
.ab-tw-foot{
  font-size:.75rem;color:#4B6360;font-weight:600;padding-top:.45rem;
  border-top:1px dashed rgba(42,49,56,.12);
}
.ab-score-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.48rem}
.ab-score-cell{
  border-radius:8px;padding:.52rem .62rem;background:rgba(248,247,244,.72);
  border:1px solid rgba(42,49,56,.10);font-size:.75rem;line-height:1.45;color:#2E3640;
}
.ab-chk-row{
  display:flex;align-items:flex-start;gap:9px;padding:.5rem .55rem;margin-bottom:.4rem;
  border-radius:9px;background:rgba(255,253,249,.72);border:1px solid rgba(42,49,56,.09);
  font-size:.81rem;line-height:1.52;color:#37404A;
}
.ab-chk-row:last-child{margin-bottom:0}
.ab-chk-num{
  width:20px;height:20px;border-radius:999px;flex-shrink:0;
  display:inline-flex;align-items:center;justify-content:center;
  background:#2D383D;color:#FFFFFF;font-size:.71rem;font-weight:700;margin-top:1px;
}
.ab-cta-band{
  text-align:center;padding:2.4rem 1rem 1rem;
  border-top:1px solid rgba(42,49,56,.10);margin-top:.5rem;
}
.ab-cta-title{margin:0 0 .4rem;font-size:1.35rem;font-weight:700;color:#1A2128}
.ab-cta-sub{margin:0 0 1.25rem;font-size:.92rem;color:#5A646E}
.ab-cta-btn-ring{
  display:inline-block;padding:4px;border-radius:999px;
  background:rgba(255,253,249,.72);border:1px solid rgba(42,49,56,.15);
}
.ab-cta-btn{
  border:none;border-radius:999px;padding:.72rem 1.85rem;
  background:linear-gradient(135deg,#2D383D 0%,#435D59 100%);
  color:#FFFFFF;font-size:.94rem;font-weight:600;cursor:pointer;
  box-shadow:0 4px 16px rgba(45,56,61,.28);
  transition:transform .15s ease,filter .2s ease;
}
.ab-cta-btn:hover{filter:brightness(1.08)}
.ab-cta-btn:active{transform:scale(.98)}

/* 零延遲純前端常駐專題與隨機問答覆蓋層（60fps GPU 開合 ＋ 不改變 #root transform 保固底部固定列） */
#root{transition:opacity .26s cubic-bezier(.22,1,.36,1)}
body.gw-about-open,body.gw-quiz-open{overflow:hidden!important}
body.gw-about-open #root,body.gw-quiz-open #root{opacity:0!important;pointer-events:none!important;user-select:none!important}
#gw-about-overlay,#gw-quiz-overlay{
  position:fixed;inset:0;z-index:200;overflow-y:auto;overflow-x:hidden;
  background:transparent;
  opacity:0;visibility:hidden;pointer-events:none;
  transform:translate3d(0,22px,0) scale(.992);
  transition:
    opacity .36s cubic-bezier(.16,1,.3,1),
    transform .44s cubic-bezier(.16,1,.3,1),
    visibility 0s linear .44s;
}
body.gw-about-open #gw-about-overlay,
body.gw-quiz-open #gw-quiz-overlay{
  opacity:1;visibility:visible;pointer-events:auto;
  transform:translate3d(0,0,0) scale(1);
  transition:
    opacity .38s cubic-bezier(.16,1,.3,1),
    transform .44s cubic-bezier(.16,1,.3,1),
    visibility 0s linear 0s;
}
.qz-inner{max-width:780px;margin:0 auto;padding:2.5rem 1rem 4rem;box-sizing:border-box}
.qz-nav{
  display:flex;align-items:center;justify-content:space-between;gap:1rem;flex-wrap:wrap;
  background:rgba(92,102,114,.84);
  backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);
  border:1px solid rgba(255,255,255,.24);border-radius:16px;
  padding:.78rem 1.2rem;margin-bottom:1.15rem;
  box-shadow:0 8px 24px rgba(34,40,48,.12),inset 0 -1px 0 rgba(255,236,194,.42);
}
.qz-nav-brand{display:flex;align-items:center;gap:.7rem;min-width:0}
.qz-nav-badge{
  width:34px;height:34px;border-radius:10px;flex-shrink:0;
  background:rgba(255,253,249,.16);border:1px solid rgba(255,255,255,.26);
  display:inline-flex;align-items:center;justify-content:center;font-size:1.1rem;
}
.qz-nav-title{font-size:1rem;font-weight:700;color:#FFFFFF;line-height:1.25}
.qz-nav-sub{font-size:.76rem;color:rgba(255,255,255,.82);line-height:1.35;margin-top:2px}
.qz-card{
  background:rgba(241,238,233,.92);
  backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);
  border:1px solid rgba(255,255,255,.65);border-radius:20px;
  padding:1.55rem 1.65rem;
  box-shadow:0 18px 46px rgba(34,40,48,.14),inset 0 1px 0 rgba(255,252,244,.95);
}
.qz-head{display:flex;align-items:center;justify-content:space-between;gap:.65rem;flex-wrap:wrap;margin-bottom:.75rem}
.qz-cat-pill{
  display:inline-flex;align-items:center;padding:.28rem .78rem;border-radius:999px;
  background:rgba(74,111,104,.13);border:1px solid rgba(74,111,104,.26);
  color:#2D4C46;font-size:.82rem;font-weight:700;
}
.qz-head-right{display:inline-flex;align-items:center;gap:.55rem}
.qz-progress-txt{font-size:.84rem;font-weight:700;color:#3E4752}
.qz-swap-btn{
  background:rgba(255,253,249,.78);border:1px solid rgba(42,49,56,.16);
  border-radius:999px;padding:.22rem .68rem;font-size:.78rem;font-weight:600;
  color:#222830;cursor:pointer;transition:background .16s ease,border-color .16s ease;
}
.qz-swap-btn:hover{background:#FFFFFF;border-color:rgba(42,49,56,.32)}
.qz-bar-track{
  width:100%;height:7px;border-radius:999px;background:rgba(42,49,56,.10);
  overflow:hidden;margin-bottom:1.15rem;
}
.qz-bar-fill{
  height:100%;border-radius:999px;
  background:linear-gradient(90deg,#4A6F68 0%,#C9963B 100%);
  transition:width .28s cubic-bezier(.16,1,.3,1);
}
.qz-question{
  margin:0 0 1.1rem;font-size:1.18rem;font-weight:700;color:#1F262E;line-height:1.58;
}
.qz-opts{display:flex;flex-direction:column;gap:.65rem}
.qz-opt-btn{
  width:100%;text-align:left;display:flex;align-items:center;gap:.78rem;
  padding:.88rem 1rem;border-radius:14px;
  background:rgba(255,253,249,.82);border:1px solid rgba(42,49,56,.14);
  color:#1F262E;font-size:.95rem;font-weight:600;line-height:1.5;cursor:pointer;
  box-shadow:0 2px 8px rgba(34,40,48,.05);
  transition:transform .12s ease,background .16s ease,border-color .16s ease,opacity .16s ease;
}
.qz-opt-btn:hover:not(:disabled){
  background:#FFFFFF;border-color:rgba(74,111,104,.55);transform:translateY(-1px);
}
.qz-opt-btn:disabled{cursor:default}
.qz-opt-key{
  width:28px;height:28px;border-radius:8px;flex-shrink:0;
  background:rgba(42,49,56,.08);color:#222830;font-size:.82rem;font-weight:700;
  display:inline-flex;align-items:center;justify-content:center;
}
.qz-opt-text{flex:1 1 auto}
.qz-opt-tag{
  flex-shrink:0;font-size:.74rem;font-weight:700;padding:.18rem .55rem;border-radius:999px;
}
.qz-opt-btn.is-correct{
  background:rgba(232,244,238,.96);border-color:#2D6A4F;color:#1B4332;
}
.qz-opt-btn.is-correct .qz-opt-key{background:#2D6A4F;color:#FFFFFF}
.qz-opt-btn.is-correct .qz-opt-tag{background:rgba(45,106,79,.16);color:#1B4332}
.qz-opt-btn.is-wrong{
  background:rgba(253,237,232,.96);border-color:#C0563B;color:#7F2915;
}
.qz-opt-btn.is-wrong .qz-opt-key{background:#C0563B;color:#FFFFFF}
.qz-opt-btn.is-wrong .qz-opt-tag{background:rgba(192,86,59,.16);color:#7F2915}
.qz-opt-btn.is-dim{opacity:.58}
.qz-feedback{
  margin-top:1.05rem;padding:1rem 1.12rem;border-radius:14px;
  border:1px solid rgba(42,49,56,.12);
}
.qz-feedback.is-hit{background:rgba(232,244,238,.86);border-color:rgba(45,106,79,.32)}
.qz-feedback.is-miss{background:rgba(254,244,235,.92);border-color:rgba(201,119,59,.35)}
.qz-fb-head{font-size:.98rem;font-weight:700;color:#1F262E;margin-bottom:.38rem}
.qz-fb-exp{font-size:.91rem;color:#2E3640;line-height:1.65}
.qz-fb-actions{margin-top:.85rem;display:flex;justify-content:flex-end}
.qz-btn-primary{
  background:linear-gradient(135deg,#2D383D 0%,#435D59 100%);
  color:#FFFFFF;border:none;border-radius:999px;
  padding:.62rem 1.35rem;font-size:.9rem;font-weight:600;cursor:pointer;
  box-shadow:0 6px 16px rgba(45,56,61,.24);
  transition:filter .16s ease,transform .12s ease;
}
.qz-btn-primary:hover{filter:brightness(1.08)}
.qz-btn-primary:active{transform:scale(.98)}
.qz-btn-secondary{
  background:rgba(227,224,218,.92);color:#222830;
  border:1px solid rgba(42,49,56,.16);border-radius:999px;
  padding:.62rem 1.25rem;font-size:.9rem;font-weight:600;cursor:pointer;
  transition:background .16s ease,border-color .16s ease;
}
.qz-btn-secondary:hover{background:rgba(214,211,204,.98);border-color:rgba(42,49,56,.28)}
.qz-result{text-align:center;padding:2rem 1.5rem}
.qz-res-emoji{font-size:2.6rem;line-height:1.1;margin-bottom:.45rem}
.qz-res-kicker{font-size:.82rem;font-weight:700;color:#4A6F68;letter-spacing:.04em}
.qz-res-score{font-size:2.3rem;font-weight:800;color:#1F262E;margin:.35rem 0 .25rem}
.qz-res-score span{font-size:1rem;font-weight:600;color:#5A646E}
.qz-res-rank{
  display:inline-block;padding:.3rem .95rem;border-radius:999px;margin:.35rem 0 .7rem;
  background:rgba(201,150,59,.18);border:1px solid rgba(201,150,59,.42);
  color:#7A5110;font-size:.96rem;font-weight:700;
}
.qz-res-desc{max-width:460px;margin:0 auto 1.3rem;font-size:.94rem;color:#3E4752;line-height:1.65}
.qz-res-actions{display:flex;justify-content:center;gap:.7rem;flex-wrap:wrap}
.ab-overlay-inner{max-width:1320px;margin:0 auto;padding:2.65rem 1rem 4rem;box-sizing:border-box}
.ab-overlay-nav{
  display:flex;align-items:center;justify-content:space-between;gap:1.1rem;flex-wrap:wrap;
  background:rgba(92,102,114,.84);
  backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);
  border:1px solid rgba(255,255,255,.24);border-radius:16px;
  padding:.78rem 1.25rem;margin-bottom:1.15rem;
  box-shadow:0 8px 24px rgba(34,40,48,.12),inset 0 -1px 0 rgba(255,236,194,.42);
}

.ab-rv-armed{
  opacity:0;transform:translate3d(0,24px,0);
}
.ab-rv-armed.ab-rv-left{transform:translate3d(-18px,18px,0)}
.ab-rv-armed.ab-rv-right{transform:translate3d(18px,18px,0)}
.ab-rv-armed.ab-rv-back{transform:translate3d(-14px,26px,0) scale(.975)}
.ab-rv-armed.ab-rv-front{transform:translate3d(16px,34px,0) scale(.965)}
.ab-rv-armed.ab-rv-in{
  opacity:1;transform:none;
  transition:
    opacity .68s cubic-bezier(.16,1,.3,1) var(--ab-delay,0ms),
    transform .74s cubic-bezier(.16,1,.3,1) var(--ab-delay,0ms);
}
.gw-page-disclaimer{
  margin:2.1rem auto .35rem;
  padding:.95rem 1.2rem .2rem;
  max-width:860px;
  border-top:1px solid rgba(42,49,56,.09);
  text-align:center;
  font-size:.76rem;
  line-height:1.7;
  color:#7A838D;
}
.gw-page-disclaimer strong{color:#66707A;font-weight:600}
/* 全裝置三段式響應式適配：中小筆電／矮螢幕自動微縮一屏呈現 ＋ 手機直立專屬版型（不影響大桌機原樣） */
@media (min-width:769px) and (max-width:1380px),(min-width:769px) and (max-height:780px){
  .block-container{padding-top:1.5rem!important;padding-bottom:92px!important}
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor){
    padding:.56rem 1rem!important;margin-bottom:.78rem!important;
  }
  .brand-badge{width:32px;height:32px;border-radius:9px}
  .brand-logo-img{width:19px;height:19px}
  .h-deck-panel,.h-deck-panel-wide{
    min-height:clamp(290px,calc(100vh - 215px),450px);
    min-height:clamp(290px,calc(100dvh - 215px),450px);
    padding:1rem 1.12rem;
  }
  .h-panel-title{margin:0 0 .58rem}
  .h-panel-lead{line-height:1.64}
  .h-panel-foot{margin-top:.72rem;padding-top:.62rem;line-height:1.5}
  .h-item{padding:.54rem .76rem;margin-bottom:.46rem}
  .h-item-title{margin-bottom:.16rem}
  .h-item-body{line-height:1.5}
  .h-eco-2x2{gap:.48rem}
  .h-eco-2x2 .h-item{padding:.52rem .68rem}
  .h-eco-2x2 .h-item-body{line-height:1.42}
  .st-key-gw_bottom_dock,.gw-fixed-dock{
    bottom:10px!important;padding:.26rem .46rem!important;
  }
  .ab-split{gap:2rem;padding:2.1rem 0}
}
@media (min-width:769px) and (max-width:1080px){
  .brand-sub{display:none}
  .h-eco-2x2{grid-template-columns:1fr}
}
@media (min-width:769px) and (max-height:660px){
  .block-container{padding-top:1.05rem!important;padding-bottom:82px!important}
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor){
    padding:.45rem .9rem!important;margin-bottom:.58rem!important;
  }
  .h-deck-panel,.h-deck-panel-wide{min-height:auto;padding:.88rem 1rem}
}
@media (max-width:768px){
  .block-container{
    padding-top:2.75rem!important;
    padding-left:.75rem!important;
    padding-right:.75rem!important;
    padding-bottom:4.2rem!important;
  }
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor){
    display:flex!important;flex-direction:row!important;flex-wrap:wrap!important;
    gap:.45rem!important;padding:.68rem .78rem!important;
    margin-bottom:.85rem!important;border-radius:16px!important;
  }
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) > [data-testid="stColumn"]:nth-child(1){
    flex:1 0 100%!important;min-width:100%!important;width:100%!important;margin-bottom:.15rem!important;
  }
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) > [data-testid="stColumn"]:nth-child(n+2){
    flex:1 1 calc(50% - .25rem)!important;min-width:0!important;width:auto!important;
  }
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) .gw-nav-about-btn,
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopover"] button,
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopoverButton"],
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) .stButton button,
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stBaseButton-secondary"]{
    height:2.2rem!important;min-height:2.2rem!important;
    padding:0 6px!important;font-size:.76rem!important;
  }
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopover"] button p,
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopover"] button span,
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopoverButton"] p,
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stPopoverButton"] span,
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) .stButton button p,
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) .stButton button span,
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stBaseButton-secondary"] p,
  [data-testid="stHorizontalBlock"]:has(.top-nav-anchor) [data-testid="stBaseButton-secondary"] span{
    font-size:.76rem!important;white-space:nowrap!important;
  }
  .top-brand{gap:.5rem}
  .brand-badge{width:30px;height:30px;border-radius:8px}
  .brand-logo-img{width:18px;height:18px}
  .brand-sub{margin-left:0;width:100%}
  .h-deck-panel,.h-deck-panel-wide{
    flex:0 0 100%;min-width:100%;min-height:auto;padding:1rem;border-radius:14px;
  }
  .h-eco-2x2{grid-template-columns:1fr!important;gap:.5rem}
  .h-panel-lead{line-height:1.65}
  .h-panel-foot{margin-top:.8rem;padding-top:.68rem}
  .st-key-gw_bottom_dock,.gw-fixed-dock{
    border-radius:22px!important;
    padding:.68rem .72rem!important;
    margin-top:.78rem!important;
    box-shadow:0 12px 30px rgba(34,40,48,.12),inset 0 1px 0 rgba(255,248,230,.95)!important;
  }
  .st-key-gw_bottom_dock [data-testid="stHorizontalBlock"],
  .gw-fixed-dock [data-testid="stHorizontalBlock"]{
    display:flex!important;flex-direction:row!important;flex-wrap:wrap!important;
    gap:.45rem!important;align-items:center!important;
  }
  .st-key-gw_bottom_dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1),
  .gw-fixed-dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1){
    flex:0 0 auto!important;width:auto!important;min-width:0!important;
  }
  .st-key-gw_bottom_dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(2),
  .gw-fixed-dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(2){
    flex:1 1 0!important;min-width:0!important;width:auto!important;
  }
  .st-key-gw_bottom_dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(3),
  .gw-fixed-dock [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(3){
    flex:1 0 100%!important;min-width:100%!important;width:100%!important;
  }
  .gw-fixed-dock [data-testid="stTextInputRootElement"],
  .st-key-gw_bottom_dock [data-testid="stTextInputRootElement"]{
    border-radius:14px!important;padding:2px 12px!important;
  }
  .gw-fixed-dock [data-testid="stTextInput"] input,
  .st-key-gw_bottom_dock [data-testid="stTextInput"] input{
    font-size:16px!important;
  }
  .ab-overlay-inner,.qz-inner{padding:1.25rem .8rem 3.5rem}
  .ab-overlay-nav,.qz-nav{padding:.65rem .85rem;gap:.6rem}
  .qz-card{padding:1.15rem 1rem;border-radius:16px}
  .qz-question{font-size:1.06rem}
  .ab-layer-back,.ab-layer-front{width:94%}
  .ab-layer-front{margin-top:-44px}
  .ab-stage-fade-y{
    -webkit-mask-image:linear-gradient(to bottom,#000 0%,#000 88%,transparent 100%);
    mask-image:linear-gradient(to bottom,#000 0%,#000 88%,transparent 100%);
  }
  .ab-stage-fade-x{
    -webkit-mask-image:linear-gradient(to right,#000 0%,#000 90%,transparent 100%);
    mask-image:linear-gradient(to right,#000 0%,#000 90%,transparent 100%);
  }
}
@media (prefers-reduced-motion:reduce){
  #root,#gw-about-overlay,#gw-quiz-overlay,.st-key-gw_left_hist_drawer,.gw-hist-drawer,.st-key-gw_bottom_dock,.gw-fixed-dock,.block-container,.ab-layer-back,.ab-layer-front{transition:none!important}
  #root,#gw-about-overlay,#gw-quiz-overlay{transform:none!important}
  .gw-star.is-filled.is-radiant{animation:none!important;transform:none!important;filter:drop-shadow(0 0 4px rgba(245,180,24,.55))!important}
  .ab-rv-armed,.ab-rv-armed.ab-rv-left,.ab-rv-armed.ab-rv-right,.ab-rv-armed.ab-rv-back,.ab-rv-armed.ab-rv-front{
    opacity:1!important;transform:none!important;filter:none!important;transition:none!important;
  }
}
</style>""",
    unsafe_allow_html=True,
)
# --- 頂部懸浮玻璃導覽列（整合知識庫開關、雲端帳號與純前端簡介頁） ---
def _cb_logout() -> None:
    """登出雲端帳號回呼（避免按鈕觸發後再二次 st.rerun）"""
    cur_rep = st.session_state.get("current_report")
    if isinstance(cur_rep, dict) and cur_rep.get("cloud_db_id"):
        st.session_state["current_report"] = None
    st.session_state["auth_user"] = None
    st.session_state["cloud_history"] = []
    st.session_state["auth_feedback"] = "已登出帳號，回到免登入訪客模式。"


def _cb_clear_url() -> None:
    """清除商品網址與檢測結果回呼"""
    st.session_state["gw_url_input"] = ""
    st.session_state["gw_url_check"] = None
    st.session_state["gw_url_clear_pending"] = False


def _cb_select_report(rec: dict) -> None:
    """切換目前檢視的檢驗報告回呼"""
    st.session_state["current_report"] = rec


def _cb_go_home() -> None:
    """點擊品牌衣服圖示回首頁：切回首頁說明畫面並清除底部所有輸入（保留登入狀態與歷史紀錄）"""
    st.session_state["current_report"] = None
    st.session_state["gw_url_input"] = ""
    st.session_state["gw_url_check"] = None
    st.session_state["gw_url_clear_pending"] = False
    old_ver = int(st.session_state.get("gw_dock_reset_ver", 0))
    st.session_state["gw_dock_reset_ver"] = old_ver + 1
    for old_key in (
        f"unified_uploader_{old_ver}",
        f"gw_enable_camera_{old_ver}",
        f"gw_camera_input_{old_ver}",
        f"gw_claim_text_{old_ver}",
    ):
        st.session_state.pop(old_key, None)


auth_user: str | None = st.session_state.get("auth_user")
cloud_history: list[dict] = st.session_state.get("cloud_history", [])
is_unlimited_user = is_unlimited_history_user(auth_user, UNLIMITED_HISTORY_USERS)
active_history = cloud_history if auth_user else scan_history

if st.session_state.get("auth_feedback"):
    st.toast(st.session_state.pop("auth_feedback"), icon="☁️")

acc_btn_label = (
    f"👤 {auth_user[:6]}…" if auth_user and len(auth_user) > 7 else (f"👤 {auth_user}" if auth_user else "👤 帳號")
)

nav_brand, nav_kb, nav_acc, nav_quiz, nav_info = st.columns([2.35, 0.80, 0.86, 0.96, 0.70], vertical_alignment="center")
with nav_brand:
    st.markdown(
        f"""
        <span class="top-nav-anchor"></span>
        <div class="top-brand">
            <button type="button" class="brand-badge gw-home-badge" data-gw-go-home="1" title="回到首頁並清除輸入" aria-label="回到首頁並清除輸入">{BRAND_EMBLEM_NAV_HTML}</button>
            <span class="brand-title">服飾永續與漂綠檢驗助手</span>
            <span class="brand-sub">核對成分認證 · 解析混紡回收 · 漂綠七宗罪查核</span>
        </div>
        """,
        unsafe_allow_html=True,
    )

with nav_kb:
    def _sync_kb_toggle() -> None:
        st.session_state["use_kb_enabled"] = bool(st.session_state.get("use_kb_toggle", True))

    with st.popover("📚 知識庫", use_container_width=True):
        st.subheader("📚 永續規範知識庫")
        use_kb = st.toggle(
            "開啟知識庫",
            value=bool(st.session_state["use_kb_enabled"]),
            key="use_kb_toggle",
            on_change=_sync_kb_toggle,
            help="開啟後會參考本地服飾永續規範文件進行審查；關閉則僅依 AI 內建知識判讀",
        )
        if use_kb:
            if KB_FILES:
                st.caption(f"目前狀態：已開啟（共載入 **{len(KB_FILES)}** 份規範文件）")
                st.caption("  \n".join(f"• `{f}`" for f in KB_FILES))
            else:
                st.warning("⚠️ 尚未在 `kb_docs` 資料夾偵測到 `.docx` 檔案")
        else:
            st.caption("目前狀態：已關閉（本次將僅依 AI 內建知識判讀）")
        for warn in KB_WARNINGS:
            st.warning(warn)

with nav_acc:
    with st.popover(acc_btn_label, use_container_width=True):
        st.subheader("👤 雲端帳號")
        if not HAS_SUPABASE:
            st.info("目前尚未設定雲端資料庫連線資訊（`SUPABASE_URL` / `SUPABASE_KEY`），僅使用單次分頁暫存模式。")
            st.markdown(
                f'<button type="button" class="gw-pop-hist-btn" data-gw-open-hist="1">🕘 紀錄 ({len(active_history)})</button>',
                unsafe_allow_html=True,
            )
        elif auth_user:
            if is_unlimited_user:
                st.markdown(f"目前登入：**`{auth_user}`** · `✨ 無上限權限`")
                st.caption(f"☁️ 已同步 **{len(cloud_history)}** 筆紀錄（無筆數上限），關掉網頁或在手機／電腦登入同一組代號皆可讀取。")
            else:
                st.markdown(f"目前登入：**`{auth_user}`**")
                st.caption(f"☁️ 已同步 **{len(cloud_history)}** 筆紀錄（最多顯示最新 {MAX_CLOUD_HISTORY_ITEMS} 筆），關掉網頁或在手機／電腦登入同一組代號皆可讀取。")
            st.markdown(
                f'<button type="button" class="gw-pop-hist-btn" data-gw-open-hist="1">🕘 紀錄 ({len(cloud_history)})</button>',
                unsafe_allow_html=True,
            )
            st.button("🚪 登出帳號", key="acc_logout_btn", use_container_width=True, on_click=_cb_logout)
        else:
            auth_mode = st.radio(
                "帳號操作",
                ("🔑 登入現有帳號", "✨ 註冊新帳號"),
                key="gw_auth_mode",
                horizontal=True,
                label_visibility="collapsed",
            )
            acc_username = st.text_input(
                "帳號代號（2～24 字，中英文或數字皆可）",
                key="gw_auth_user",
                placeholder="例如：alex2026",
            )
            acc_password = st.text_input(
                "密碼（至少 4 個字元）",
                type="password",
                key="gw_auth_pass",
                placeholder="請輸入自訂密碼",
            )
            is_register_tab = auth_mode.startswith("✨")
            submit_label = "✨ 建立帳號並開啟同步" if is_register_tab else "🔑 登入並載入紀錄"
            if st.button(submit_label, key="gw_auth_submit_btn", type="primary", use_container_width=True):
                if is_register_tab:
                    ok_auth, norm_user, msg_auth = register_cloud_user(
                        SUPABASE_URL, SUPABASE_KEY, acc_username, acc_password
                    )
                else:
                    ok_auth, norm_user, msg_auth = login_cloud_user(
                        SUPABASE_URL, SUPABASE_KEY, acc_username, acc_password
                    )
                if ok_auth:
                    _sync_guest_records_to_cloud(SUPABASE_URL, SUPABASE_KEY, norm_user, scan_history)
                    fetch_limit = None if is_unlimited_history_user(norm_user, UNLIMITED_HISTORY_USERS) else MAX_CLOUD_HISTORY_ITEMS
                    ok_fetch, cloud_rows, _ = fetch_cloud_records(SUPABASE_URL, SUPABASE_KEY, norm_user, limit=fetch_limit)
                    st.session_state["auth_user"] = norm_user
                    st.session_state["cloud_history"] = cloud_rows if ok_fetch else list(scan_history)
                    scan_history.clear()
                    st.session_state["auth_feedback"] = msg_auth
                    st.rerun()
                else:
                    st.error(msg_auth)
            st.divider()
            st.markdown(
                f'<button type="button" class="gw-pop-hist-btn" data-gw-open-hist="1">🕘 紀錄 ({len(active_history)})</button>',
                unsafe_allow_html=True,
            )

with nav_quiz:
    st.markdown(
        '<div class="gw-nav-btn-wrap"><button type="button" class="gw-nav-about-btn" data-gw-open-quiz="1">🎯 漂綠挑戰</button></div>',
        unsafe_allow_html=True,
    )

with nav_info:
    st.markdown(
        '<div class="gw-nav-btn-wrap"><button type="button" class="gw-nav-about-btn" data-gw-open-about="1">ℹ️ 簡介</button></div>',
        unsafe_allow_html=True,
    )

# --- 上方主舞台佔位區（報告結果／雙核心評分說明置於視覺主角位置；固定容器鍵與順序避免重繪錯位） ---
stage_container = st.container(key="gw_main_stage")
with st.container(key="gw_home_trigger_wrap"):
    st.button("回到首頁", key="gw_go_home_btn", on_click=_cb_go_home)

# --- 底部 Gemini 風格細長懸浮玻璃膠囊指令列（長橢圓 ＋ 網址／上傳／拍照、單行文案與水波紋主按鈕） ---
if st.session_state.pop("gw_url_clear_pending", False):
    st.session_state["gw_url_input"] = ""
    st.session_state["gw_url_check"] = None

dock_ver = int(st.session_state.get("gw_dock_reset_ver", 0))
uploader_key = f"unified_uploader_{dock_ver}"
camera_toggle_key = f"gw_enable_camera_{dock_ver}"
camera_input_key = f"gw_camera_input_{dock_ver}"
claim_input_key = f"gw_claim_text_{dock_ver}"

n_uploaded = len(st.session_state.get(uploader_key) or [])
cur_url_raw = str(st.session_state.get("gw_url_input", "")).strip()
cur_url_check = st.session_state.get("gw_url_check")
url_check_matches = bool(
    isinstance(cur_url_check, dict) and cur_url_raw and cur_url_check.get("raw_input") == cur_url_raw
)
url_is_ready = bool(url_check_matches and cur_url_check.get("ok"))

if n_uploaded and url_is_ready:
    plus_label = f"＋ {n_uploaded}🔗"
elif n_uploaded:
    plus_label = f"＋ {n_uploaded}"
elif url_is_ready:
    plus_label = "＋ 🔗"
else:
    plus_label = "＋"

with st.container(border=True, key="gw_bottom_dock"):
    st.markdown('<span class="gw-dock-anchor"></span>', unsafe_allow_html=True)
    dock_plus, dock_text, dock_cta = st.columns([0.45, 4.2, 1.05], vertical_alignment="center")

    with dock_plus:
        with st.popover(plus_label, use_container_width=False):
            st.markdown("##### 🔗 貼上商品網址（先檢測可否讀取）")
            url_col, btn_col = st.columns([3.3, 1.1], vertical_alignment="center")
            with url_col:
                st.text_input(
                    "商品網址",
                    key="gw_url_input",
                    placeholder="貼上品牌官網或商品頁連結 https://...",
                    label_visibility="collapsed",
                )
            with btn_col:
                verify_clicked = st.button("確認", key="gw_url_verify_btn", use_container_width=True)

            if verify_clicked:
                with st.spinner("正在檢測網址可否讀取..."):
                    st.session_state["gw_url_check"] = check_url_readable_for_ai(
                        st.session_state.get("gw_url_input", "")
                    )
                st.rerun()

            latest_url_raw = str(st.session_state.get("gw_url_input", "")).strip()
            latest_check = st.session_state.get("gw_url_check")
            latest_matches = bool(
                isinstance(latest_check, dict)
                and (
                    (latest_url_raw and latest_check.get("raw_input") == latest_url_raw)
                    or (not latest_url_raw and latest_check.get("raw_input") == "" and latest_check.get("ok") is False)
                )
            )
            if latest_matches:
                if latest_check.get("ok"):
                    display_name = latest_check.get("title") or latest_check.get("domain") or "商品網頁"
                    st.success(f"✅ 網址可用（免截圖）｜{display_name}")
                    st.caption("💡 分析時將由 AI 直接讀取此網頁完整內容（可再搭配下方補傳照片交叉核對）。")
                else:
                    st.warning(f"⚠️ {latest_check.get('reason', '此網址無法自動讀取，請改用下方上傳截圖。')}")
            elif latest_url_raw:
                st.caption("👆 請點右側「確認」檢測網址是否可讀取（不會消耗分析額度）。")

            if latest_url_raw or latest_matches:
                st.button("🗑️ 清除網址", key="gw_url_clear_btn", use_container_width=True, on_click=_cb_clear_url)

            st.divider()
            st.markdown("##### 📎 新增衣物照片")
            uploader_label = f"上傳水洗標、吊牌或商品頁截圖（最多 {MAX_IMAGES} 張）"
            uploaded_files = st.file_uploader(
                uploader_label,
                type=["jpg", "jpeg", "png", "webp"],
                accept_multiple_files=True,
                key=uploader_key,
            )
            st.divider()
            enable_camera = st.toggle("📷 現場相機拍攝（適合手機逛街實測）", value=False, key=camera_toggle_key)
            camera_photo = st.camera_input("對準衣物水洗標或吊牌拍照", key=camera_input_key) if enable_camera else None

            raw_inputs = list(uploaded_files or [])
            if camera_photo is not None:
                raw_inputs.append(camera_photo)
            if len(raw_inputs) > MAX_IMAGES:
                st.warning(f"⚠️ 單次分析上限為 {MAX_IMAGES} 張圖片，已自動採用前 {MAX_IMAGES} 張。")
                raw_inputs = raw_inputs[:MAX_IMAGES]

            processed_images: list[bytes] = []
            if raw_inputs:
                thumb_cols = st.columns(min(3, len(raw_inputs)))
                for i, file in enumerate(raw_inputs):
                    img_bytes = compress_image(file.getvalue())
                    processed_images.append(img_bytes)
                    with thumb_cols[i % len(thumb_cols)]:
                        st.image(img_bytes, caption=f"圖 {i + 1} ({len(img_bytes) // 1024}KB)")

            st.caption("💡 圖片僅於記憶體即時判讀，絕不儲存於硬碟；網購無水洗標或未附國際認證時，系統仍會公正體檢並附上賣家提問範本。")

    with dock_text:
        text_placeholder = "貼上品牌宣傳文案或賣場規格（點左側 ＋ 傳水洗標、拍照或貼網址）"
        claim_text = st.text_input(
            "品牌宣傳文案或賣場規格",
            key=claim_input_key,
            placeholder=text_placeholder,
            max_chars=MAX_CLAIM_CHARS,
            label_visibility="collapsed",
        )

    with dock_cta:
        run_real_ai = st.button("🔍 開始分析", key="run_real_ai_btn", type="primary", use_container_width=True)

# --- 左側懸浮紀錄欄（常駐掛載於固定位置，開關純前端 GPU 動畫 0ms 零延遲） ---
with st.container(border=True, key="gw_left_hist_drawer"):
    st.markdown('<span class="gw-hist-drawer-anchor"></span>', unsafe_allow_html=True)
    with st.container(key="gw_hist_drawer_head"):
        if auth_user and HAS_SUPABASE:
            hd_title, hd_ref, hd_close = st.columns([3.0, 0.95, 0.95], vertical_alignment="center")
        else:
            hd_title, hd_close = st.columns([3.9, 0.95], vertical_alignment="center")
            hd_ref = None

        with hd_title:
            drawer_title = "☁️ 雲端紀錄" if auth_user else "🕘 檢驗紀錄"
            st.markdown(f'<div class="gw-hist-head-title">{drawer_title}</div>', unsafe_allow_html=True)

        if hd_ref is not None:
            with hd_ref:
                if st.button("🔄", key="drawer_refresh_btn", help="重新同步雲端紀錄", use_container_width=True):
                    fetch_limit = None if is_unlimited_user else MAX_CLOUD_HISTORY_ITEMS
                    ok_ref, fresh_rows, err_ref = fetch_cloud_records(SUPABASE_URL, SUPABASE_KEY, auth_user, limit=fetch_limit)
                    if ok_ref:
                        st.session_state["cloud_history"] = fresh_rows
                        st.rerun()
                    else:
                        st.error(err_ref)

        with hd_close:
            st.markdown(
                '<button type="button" class="gw-hist-close-btn" data-gw-close-hist="1" title="收合左側紀錄欄" aria-label="收合左側紀錄欄">✕</button>',
                unsafe_allow_html=True,
            )

    sub_html = (
        (
            f"帳號 <strong>{html.escape(auth_user)}</strong> · 已同步 {len(active_history)} 筆（無上限）"
            if is_unlimited_user
            else f"帳號 <strong>{html.escape(auth_user)}</strong> · 已同步 {len(active_history)} 筆"
        )
        if auth_user
        else f"訪客暫存 · 最多 {MAX_HISTORY_ITEMS} 筆（登入可永久同步）"
    )
    st.markdown(f'<div class="gw-hist-sub">{sub_html}</div>', unsafe_allow_html=True)

    cur_rep = st.session_state.get("current_report") or {}
    if active_history:
        for idx, rec in enumerate(active_history):
            is_active_rec = bool(
                cur_rep
                and (
                    (rec.get("cloud_db_id") and rec.get("cloud_db_id") == cur_rep.get("cloud_db_id"))
                    or (rec.get("id") and rec.get("id") == cur_rep.get("id"))
                )
            )
            rec_time = _format_record_time(rec.get("time"), record_id=rec.get("id"))
            row_label = f"{'▸ ' if is_active_rec else ''}{rec['label']}  \n{rec_time}"
            with st.container():
                if is_active_rec:
                    st.markdown('<span class="gw-hist-active-flag"></span>', unsafe_allow_html=True)
                if auth_user and rec.get("cloud_db_id"):
                    h_load, h_del = st.columns([4.1, 1.0], vertical_alignment="center")
                    with h_load:
                        st.button(
                            row_label,
                            key=f"cloud_hist_{rec['cloud_db_id']}_{idx}",
                            use_container_width=True,
                            on_click=_cb_select_report,
                            args=(rec,),
                        )
                    with h_del:
                        if st.button("🗑️", key=f"cloud_del_{rec['cloud_db_id']}_{idx}", help="刪除此筆雲端紀錄", use_container_width=True):
                            del_ok, del_err = delete_cloud_record(
                                SUPABASE_URL, SUPABASE_KEY, auth_user, int(rec["cloud_db_id"])
                            )
                            if del_ok:
                                st.session_state["cloud_history"] = [
                                    r for r in cloud_history if r.get("cloud_db_id") != rec.get("cloud_db_id")
                                ]
                                st.session_state["auth_feedback"] = "已從雲端刪除該筆紀錄。"
                                st.rerun()
                            else:
                                st.error(del_err)
                else:
                    st.button(
                        row_label,
                        key=f"hist_{rec['id']}_{idx}",
                        use_container_width=True,
                        on_click=_cb_select_report,
                        args=(rec,),
                    )
    else:
        st.caption(
            "這個帳號目前還沒有雲端紀錄；送出分析後就會自動永久存檔。"
            if auth_user
            else "尚無檢驗紀錄；送出分析後會暫存最近 5 筆結果。"
        )

with stage_container:
    if run_real_ai:
        verified_url = str(cur_url_check.get("url", "")).strip() if url_is_ready else ""
        verified_url_title = str(cur_url_check.get("title", "")).strip() if url_is_ready else ""
        verified_url_kb_hint = str(cur_url_check.get("kb_hint_text", "")).strip() if url_is_ready else ""

        if not processed_images and not claim_text.strip() and not verified_url:
            if url_check_matches and cur_url_check.get("ok") is False:
                st.warning("⚠️ 目前貼上的網址無法自動讀取，請點左下角 **＋** 改上傳商品頁截圖，或複製賣場規格文字貼上！")
            elif cur_url_raw:
                st.warning("👆 您已貼上網址但尚未完成檢測！請先點左下角 **＋** 內的「確認」檢查能否讀取，再開始分析。")
            else:
                st.warning("👇 請先在左下角 **＋** 貼上商品網址／上傳照片，或貼上賣場規格與宣傳文案再開始分析！")
            if st.session_state["current_report"]:
                render_report_dashboard(st.session_state["current_report"])
            else:
                render_scoring_guide()
        elif not API_KEYS:
            st.error("❌ 尚未在 `.env` 或雲端 Secrets 中設定有效的 `GEMINI_API_KEYS`。")
        else:
            effective_online_mode = bool(
                (verified_url and not processed_images)
                or (claim_text.strip() and not processed_images)
            )
            kb_query_text = "\n".join(part for part in (claim_text.strip(), verified_url_kb_hint) if part)
            retrieved_kb = (
                retrieve_relevant_kb_context(KB_CHUNKS_BY_FILE, kb_query_text)
                if use_kb and KB_FILES
                else ""
            )
            result = run_ai_analysis(
                api_keys=API_KEYS,
                invalid_keys=invalid_key_indices,
                image_bytes_list=processed_images,
                claim_text=claim_text,
                retrieved_kb=retrieved_kb,
                is_online_mode=effective_online_mode,
                source_url=verified_url,
                source_url_title=verified_url_title,
            )
            if result:
                if auth_user and HAS_SUPABASE:
                    ok_save, row_id, err_save = save_cloud_record(SUPABASE_URL, SUPABASE_KEY, auth_user, result)
                    if ok_save:
                        if row_id is not None:
                            result["cloud_db_id"] = row_id
                        cloud_history.insert(0, result)
                        if not is_unlimited_user:
                            del cloud_history[MAX_CLOUD_HISTORY_ITEMS:]
                    else:
                        scan_history.insert(0, result)
                        del scan_history[MAX_HISTORY_ITEMS:]
                        st.session_state["auth_feedback"] = f"報告已產生，但雲端存檔失敗：{err_save}"
                else:
                    scan_history.insert(0, result)
                    del scan_history[MAX_HISTORY_ITEMS:]
                st.session_state["current_report"] = result
                st.rerun()
    elif st.session_state["current_report"]:
        render_report_dashboard(st.session_state["current_report"])
    else:
        render_scoring_guide()

st.markdown(
    """
    <footer class="gw-page-disclaimer">
        <strong>免責聲明：</strong>本平台產出的永續表現分級、混紡回收評估與漂綠風險查核結果，是由 AI 依據使用者提供的圖片、文字或公開網頁資訊結合既有永續準則自動推論，僅供消費選購與環保教育參考，不構成具法律效力的檢驗報告、官方認證或針對特定品牌的商業評價；實際商品材質、洗護規範與第三方認證效力，請以商品實體標示及各驗證機構公開資料庫為準。
    </footer>
    """,
    unsafe_allow_html=True,
)
