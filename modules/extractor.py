import json
import mimetypes
import re
from pathlib import Path
from typing import Dict, Any, Optional
from config import GEMINI_API_KEY, GOOGLE_MAPS_API_KEY

SYSTEM_PROMPT = """你是一位專業的美食資訊架構師。使用者會提供美食推薦貼文的內容。
你的任務是精確萃取出該餐廳的結構化資訊，並以標準 JSON 格式回傳。

請嚴格遵循以下 JSON 欄位定義：
{
  "name": "餐廳店名（請去除宣傳用形容詞，僅保留店名）",
  "city": "縣市名稱（例如：台北市、新北市、台中市、台南市、高雄市等，若無提及則填'其他'）",
  "district": "行政區或鄉鎮市區（例如：大安區、西區、板橋區，若無提及則填'其他'）",
  "address": "詳細地址或門市位置（若貼文僅提及捷運站或地標，請標註如'捷運忠孝復興站附近'；若完全未提地址請填'貼文未提及，建議搜尋店名確認'）",
  "opening_hours": "營業時間與公休日（例如'17:30-21:30（週一、二公休）'；若貼文完全未提及請填'未註明（請點選地圖查看最新營業時間）'）",
  "recommended_dishes": ["推薦品項1", "推薦品項2"],
  "price_range": "價位區間（例如'NT$ 100 - 200'、'單點約80元'，若貼文完全無提及價錢，請填'未註明（依現場菜單為準）'）",
  "notes": "貼文中的心得特色、排隊狀況或特別建議（簡明扼要，1-2句話，不需要重複寫營業時間）"
}

注意事項：
1. 只輸出符合上述結構的純 JSON 字串，不要包含任何開頭或結尾的 Markdown 語法（如 ```json ... ```）。
2. 若有分店資訊且貼文特別推薦某分店，店名或地址請附上分店名。
"""

ENRICH_PROMPT = """你是一位專業的台灣餐廳資料查核員。請利用 Google 搜尋，找出指定餐廳在 Google 地圖上的公開地址、縣市、行政區與營業時間。
請只回傳 JSON，格式如下：
{
  "city": "縣市名稱（例如：台南市）",
  "district": "行政區（例如：中西區）",
  "address": "完整門牌地址（若查無確切資料請回傳空字串）",
  "opening_hours": "簡潔的營業時間與公休日摘要（若查無確切資料請回傳空字串）"
}
"""


def clean_json_response(text: str) -> str:
    """清理 Markdown 標記，取得純 JSON 字串"""
    text = text.strip()
    match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
    if match:
        return match.group(1).strip()
    return text


def _needs_address(address: str) -> bool:
    return (not address) or ("未提及" in address) or ("未提供" in address)


def _needs_opening_hours(hours: str) -> bool:
    return (not hours) or ("未註明" in hours) or ("未提及" in hours)


def _fetch_from_google_places_api(name: str, city: str, maps_api_key: str) -> Dict[str, Any]:
    """
    方案 B：呼叫官方 Google Places API (New) Text Search 取得精準地址與營業時間。
    """
    import requests

    url = "https://places.googleapis.com/v1/places:searchText"
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": maps_api_key,
        "X-Goog-FieldMask": (
            "places.displayName,places.formattedAddress,"
            "places.regularOpeningHours.weekdayDescriptions,places.googleMapsUri"
        ),
    }
    query = f"{name} {city}".strip() if city and city != "其他" else name
    payload = {"textQuery": query, "languageCode": "zh-TW"}

    resp = requests.post(url, headers=headers, json=payload, timeout=10)
    resp.raise_for_status()
    places = resp.json().get("places", [])
    if not places:
        return {}

    place = places[0]
    result: Dict[str, Any] = {}
    if place.get("formattedAddress"):
        # 去除開頭的郵遞區號與「台灣」字樣
        addr = re.sub(r"^\d{3,6}\s*台灣", "", place["formattedAddress"]).strip()
        result["address"] = addr
    weekday_desc = place.get("regularOpeningHours", {}).get("weekdayDescriptions", [])
    if weekday_desc:
        result["opening_hours"] = " / ".join(weekday_desc)
    if place.get("googleMapsUri"):
        result["google_maps_url"] = place["googleMapsUri"]
    return result


def _fetch_via_gemini_search(name: str, city: str, gemini_api_key: str) -> Dict[str, Any]:
    """
    方案 A：使用 Gemini API 內建 Google Search Grounding 自動查補地址與營業時間（免另申請 GCP Places API）。
    """
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=gemini_api_key)
    query_target = f"{city} {name}".strip() if city and city != "其他" else name
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=f"請查詢餐廳「{query_target}」的完整地址、縣市、行政區與 Google 地圖營業時間。",
        config=types.GenerateContentConfig(
            system_instruction=ENRICH_PROMPT,
            tools=[{"google_search": {}}],
            temperature=0.1,
        ),
    )
    json_str = clean_json_response(response.text)
    return json.loads(json_str)


def enrich_missing_place_info(
    extracted: Dict[str, Any],
    api_key: Optional[str] = None,
    maps_api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    若貼文缺少地址或營業時間，自動嘗試從 Google Places API 或 Gemini Search Grounding 補全。
    """
    need_addr = _needs_address(extracted.get("address", ""))
    need_hours = _needs_opening_hours(extracted.get("opening_hours", ""))
    if not (need_addr or need_hours):
        return extracted

    name = extracted.get("name", "").strip()
    city = extracted.get("city", "").strip()
    if not name:
        return extracted

    gmaps_key = maps_api_key or GOOGLE_MAPS_API_KEY
    gemini_key = api_key or GEMINI_API_KEY
    enriched: Dict[str, Any] = {}

    try:
        if gmaps_key:
            enriched = _fetch_from_google_places_api(name, city, gmaps_key)
        elif gemini_key:
            enriched = _fetch_via_gemini_search(name, city, gemini_key)
    except Exception:
        return extracted

    if need_addr and enriched.get("address"):
        extracted["address"] = enriched["address"]
        if enriched.get("city"):
            extracted["city"] = enriched["city"]
        if enriched.get("district"):
            extracted["district"] = enriched["district"]
    if need_hours and enriched.get("opening_hours"):
        extracted["opening_hours"] = enriched["opening_hours"]
    if enriched.get("google_maps_url"):
        extracted["google_maps_url"] = enriched["google_maps_url"]

    return extracted


def extract_restaurant_info(
    post_url: str,
    raw_content: str,
    api_key: Optional[str] = None,
    auto_enrich: bool = True,
    image_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    呼叫 LLM 剖析貼文文字（可選附帶地圖或菜單截圖），回傳結構化字典。
    當 auto_enrich=True 且貼文缺少地址或營業時間時，會自動嘗試從外部公開資訊補全。
    """
    key = api_key or GEMINI_API_KEY
    if not key:
        raise ValueError(
            "未偵測到 GEMINI_API_KEY！\n"
            "請在專案目錄下的 .env 檔案中設定 GEMINI_API_KEY=your_key，\n"
            "或傳入有效的 API Key。"
        )

    # 優先嘗試使用官方 google-genai SDK（原生支援文字 + 截圖多模態萃取）
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=key)
        prompt = f"貼文來源網址：{post_url}\n\n貼文內容如下：\n{raw_content}"
        contents = [prompt]

        if image_path:
            img_file = Path(image_path)
            if img_file.exists():
                mime_type = mimetypes.guess_type(str(img_file))[0] or "image/jpeg"
                contents.append(
                    types.Part.from_bytes(data=img_file.read_bytes(), mime_type=mime_type)
                )

        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                response_mime_type="application/json",
                temperature=0.2,
            ),
        )
        json_str = clean_json_response(response.text)
        extracted = json.loads(json_str)

    except ImportError:
        # 相容使用舊版 google-generativeai
        try:
            import google.generativeai as legacy_genai

            legacy_genai.configure(api_key=key)
            model = legacy_genai.GenerativeModel(
                model_name="gemini-1.5-flash",
                system_instruction=SYSTEM_PROMPT,
                generation_config={"response_mime_type": "application/json", "temperature": 0.2},
            )
            prompt = f"貼文來源網址：{post_url}\n\n貼文內容如下：\n{raw_content}"
            response = model.generate_content(prompt)
            json_str = clean_json_response(response.text)
            extracted = json.loads(json_str)
        except Exception as e:
            raise RuntimeError(f"呼叫舊版 Gemini API 失敗：{e}")
    except Exception as e:
        raise RuntimeError(f"呼叫 Gemini API 失敗：{e}")

    if auto_enrich:
        extracted = enrich_missing_place_info(extracted, api_key=key)

    return extracted
