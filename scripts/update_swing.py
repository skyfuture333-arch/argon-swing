import json
import os
import re
import smtplib
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

from google import genai
from google.genai import types

KST = ZoneInfo("Asia/Seoul")
NOW_KST = datetime.now(KST)
TODAY_STR = NOW_KST.strftime("%Y-%m-%d")
UPDATED_STR = NOW_KST.strftime("%Y-%m-%d %H:%M KST")

DASHBOARD_URL = os.getenv("DASHBOARD_URL", "").strip()

# 무료 티어 지원 모델 자동 순회 목록 (한 모델이 429/오류 나면 다음 모델 자동 호출)
FREE_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-3.1-flash-lite",
    "gemini-4-hydrogen",
    "gemini-flash-latest",
    "gemma-4-31b-it",
]

# 국내 시장 대표 스윙 주도주 후보군 (반도체·AI부품·로봇·방산·조선·전력·원전·바이오·자동차·플랫폼·2차전지)
UNIVERSE = [
    ("005930", "삼성전자", "반도체", "KS"),
    ("000660", "SK하이닉스", "반도체/HBM", "KS"),
    ("009150", "삼성전기", "AI 부품/기판", "KS"),
    ("042700", "한미반도체", "반도체 장비", "KS"),
    ("454910", "두산로보틱스", "로봇/피지컬AI", "KS"),
    ("277810", "레인보우로보틱스", "로봇/피지컬AI", "KQ"),
    ("012450", "한화에어로스페이스", "방산/우주", "KS"),
    ("329180", "HD현대중공업", "조선/해양", "KS"),
    ("267260", "HD현대일렉트릭", "전력인프라/AI", "KS"),
    ("034020", "두산에너빌리티", "원전/에너지", "KS"),
    ("196170", "알테오젠", "바이오/플랫폼", "KQ"),
    ("068270", "셀트리온", "바이오/제약", "KS"),
    ("005380", "현대차", "자동차/모빌리티", "KS"),
    ("035420", "NAVER", "AI/플랫폼", "KS"),
    ("247540", "에코프로비엠", "2차전지", "KQ"),
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
}


def http_get(url: str, timeout: int = 15) -> bytes:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_ohlcv_naver(code: str) -> list[dict]:
    url = f"https://fchart.stock.naver.com/sise.nhn?symbol={code}&timeframe=day&count=35&requestType=0"
    raw = http_get(url).decode("euc-kr", errors="ignore")
    items = re.findall(r'data="([^"]+)"', raw)
    candles = []
    for item in items:
        parts = item.split("|")
        if len(parts) < 6:
            continue
        dt_raw, o, h, l, c, v = parts[:6]
        if c in ("", "null", "0"):
            continue
        candles.append(
            {
                "date": f"{dt_raw[:4]}-{dt_raw[4:6]}-{dt_raw[6:8]}",
                "open": int(float(o)),
                "high": int(float(h)),
                "low": int(float(l)),
                "close": int(float(c)),
                "volume": int(float(v)),
            }
        )
    return candles


def fetch_ohlcv_yahoo(code: str, market: str) -> list[dict]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{code}.{market}?range=3mo&interval=1d"
    data = json.loads(http_get(url).decode("utf-8"))
    result = data["chart"]["result"][0]
    timestamps = result.get("timestamp", [])
    quote = result["indicators"]["quote"][0]
    candles = []
    for i, ts in enumerate(timestamps):
        c = quote["close"][i]
        if c is None:
            continue
        dt = datetime.fromtimestamp(ts, tz=KST).strftime("%Y-%m-%d")
        candles.append(
            {
                "date": dt,
                "open": int(round(quote["open"][i] or c)),
                "high": int(round(quote["high"][i] or c)),
                "low": int(round(quote["low"][i] or c)),
                "close": int(round(c)),
                "volume": int(quote["volume"][i] or 0),
            }
        )
    return candles


def fetch_stock_metrics(code: str, name: str, sector: str, market: str) -> dict | None:
    candles = []
    try:
        candles = fetch_ohlcv_naver(code)
    except Exception as e:
        print(f"[WARN] Naver 조회 실패 ({name}): {e}")

    if len(candles) < 20:
        try:
            candles = fetch_ohlcv_yahoo(code, market)
        except Exception as e:
            print(f"[WARN] Yahoo 조회 실패 ({name}): {e}")
            return None

    if len(candles) < 20:
        return None

    closes = [c["close"] for c in candles]
    highs = [c["high"] for c in candles]
    lows = [c["low"] for c in candles]
    vols = [c["volume"] for c in candles]

    price = closes[-1]
    prev_close = closes[-2]
    change_pct = round(((price - prev_close) / prev_close) * 100, 2) if prev_close else 0.0
    ma20 = int(round(sum(closes[-20:]) / 20))
    ma5 = int(round(sum(closes[-5:]) / 5))
    high20 = max(highs[-20:])
    low20 = min(lows[-20:])

    dist_ma20_pct = round(((price - ma20) / ma20) * 100, 2) if ma20 else 0.0
    pullback_pct = round(((price - high20) / high20) * 100, 2) if high20 else 0.0
    rebound_from_low_pct = round(((price - low20) / low20) * 100, 2) if low20 else 0.0

    vol_avg20 = sum(vols[-20:]) / 20 if sum(vols[-20:]) else 1
    vol_recent3 = sum(vols[-3:]) / 3
    vol_ratio = round(vol_recent3 / vol_avg20, 2)

    # 1차 정량 필터 점수: 20일선 근접 눌림목 + 거래량 진정 + 바닥 반등 우대
    quant_score = 50.0
    quant_score -= abs(dist_ma20_pct) * 2.5
    if -14.0 <= pullback_pct <= -2.0:
        quant_score += 12.0
    elif pullback_pct > -1.0:
        quant_score -= 6.0  # 고점 추격 감점
    if vol_ratio <= 0.9:
        quant_score += 8.0
    if 1.0 <= rebound_from_low_pct <= 10.0:
        quant_score += 7.0
    if price >= ma5:
        quant_score += 4.0

    return {
        "code": code,
        "name": name,
        "sector": sector,
        "latestDate": candles[-1]["date"],
        "price": price,
        "changePct": change_pct,
        "ma20": ma20,
        "ma5": ma5,
        "high20": high20,
        "low20": low20,
        "distMa20Pct": dist_ma20_pct,
        "pullbackFromHigh20Pct": pullback_pct,
        "reboundFromLow20Pct": rebound_from_low_pct,
        "volRatio": vol_ratio,
        "sparkline": closes[-10:],
        "quantScore": round(quant_score, 2),
    }


def fetch_google_news(query: str, limit: int = 4) -> list[str]:
    q = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
    try:
        raw = http_get(url, timeout=12)
        root = ET.fromstring(raw)
        titles = []
        for item in root.findall("./channel/item"):
            title_el = item.find("title")
            date_el = item.find("pubDate")
            if title_el is not None and title_el.text:
                pub = date_el.text[:16] if (date_el is not None and date_el.text) else ""
                titles.append(f"[{pub}] {title_el.text.strip()}")
            if len(titles) >= limit:
                break
        return titles
    except Exception as e:
        print(f"[WARN] 뉴스 조회 실패 ({query}): {e}")
        return []


def collect_candidates() -> tuple[list[dict], list[str], str]:
    metrics_list = []
    for code, name, sector, market in UNIVERSE:
        m = fetch_stock_metrics(code, name, sector, market)
        if m:
            metrics_list.append(m)
            print(f"[DATA] {name}({code}): {m['price']:,}원 | 20일선 {m['ma20']:,}원 ({m['distMa20Pct']:+.1f}%) | 거래량비 {m['volRatio']}")

    if len(metrics_list) < 3:
        raise RuntimeError(f"주가 데이터 수집 종목이 부족합니다 ({len(metrics_list)}개).")

    # 눌림목 정량 점수 상위 6종목 추출 후 최신 뉴스 수집
    metrics_list.sort(key=lambda x: x["quantScore"], reverse=True)
    top6 = metrics_list[:6]

    for item in top6:
        item["news"] = fetch_google_news(f"{item['name']} 주가 OR 실적 OR 리포트", limit=4)

    market_news = fetch_google_news("코스피 코스닥 증시 시황 특징주", limit=5)
    latest_date = max(x["latestDate"] for x in top6)
    return top6, market_news, latest_date


def build_prompt(candidates: list[dict], market_news: list[str], latest_date: str) -> str:
    compact_candidates = [
        {
            "code": c["code"],
            "name": c["name"],
            "sector": c["sector"],
            "price": c["price"],
            "changePct": c["changePct"],
            "ma20": c["ma20"],
            "high20": c["high20"],
            "low20": c["low20"],
            "distMa20Pct": c["distMa20Pct"],
            "pullbackFromHigh20Pct": c["pullbackFromHigh20Pct"],
            "volRatio": c["volRatio"],
            "recentNews": c["news"],
        }
        for c in candidates
    ]

    return f"""
오늘은 한국 시간 {TODAY_STR}이며, 아래 데이터는 방금 수집한 실제 {latest_date} 종가 기준 주가·이동평균선·거래량과 최신 구글 뉴스입니다.
너는 한국 주식 단기 스윙 데이터를 분석하는 AI 주식 스터디 비서야.

[전체 시황 최신 뉴스]
{json.dumps(market_news, ensure_ascii=False, indent=2)}

[실시간 수집된 눌림목 후보 6종목 데이터]
{json.dumps(compact_candidates, ensure_ascii=False, indent=2)}

[직장인 스윙 6대 황금 기준]
1. U자형 눌림목: 고점 대비 조정 후 거래량 감소(volRatio 낮음) 및 바닥 다지기·반등 전환
2. 1일~2주 단기 스윙: 최신 뉴스상 14일 이내 실적·수주·이벤트·수급 모멘텀 존재
3. 바닥 지지 구간: 20일 이동평균선(ma20) 또는 20일 저점(low20) 부근 하방 경직성
4. 재료 50점 : 차트 50점 정확히 5:5 비율 채점 (총점 100점 만점)
5. 위 6종목 후보 중에서만 가장 총점이 높은 핵심 종목 딱 3개를 엄선
6. 신호등 3대 타점(매수 지지선, 1차 목표 저항선, 손절 생명선)을 실제 price, ma20, high20, low20에 근거해 구체적 원(KRW)과 현재가 대비 %로 산출

주의사항:
- 반드시 위 후보 6종목의 실제 code와 price, ma20 수치에 근거해 분석하고, 없는 뉴스나 주가를 지어내지 마.
- 순수 JSON 객체만 출력해. 마크다운 코드블록(```)이나 여분 설명을 절대 넣지 마.

{{
  "marketDate": "{latest_date} 종가 기준",
  "marketSummary": "오늘 장전 핵심 시황 및 선정 배경 한 줄 요약 (80자 이내)",
  "stocks": [
    {{
      "rank": 1,
      "name": "종목명",
      "code": "6자리 종목코드",
      "sector": "섹터",
      "style": "성격 태그 (예: 실적 방어형 / 수급 주도주형 / 이벤트 모멘텀형)",
      "materialScore": 45,
      "chartScore": 43,
      "summary": "최신 뉴스 재료와 20일선·거래량 지지 근거를 2문장으로 간결하게 요약",
      "targets": {{
        "buyPrice": 180000,
        "buyRange": "176,000 ~ 183,000원",
        "buyPct": -2.0,
        "targetPrice": 203000,
        "targetRange": "200,000 ~ 206,500원",
        "targetPct": 10.5,
        "stopPrice": 170000,
        "stopRange": "169,000 ~ 171,000원",
        "stopPct": -7.5
      }},
      "criteria": [
        {{"id": "01", "title": "U자형 눌림목", "detail": "구체적 검증 근거"}},
        {{"id": "02", "title": "1일~2주 단기 모멘텀", "detail": "뉴스 기반 단기 촉매제"}},
        {{"id": "03", "title": "20일선·바닥 지지", "detail": "20일선 및 저점 지지 가격대 근거"}},
        {{"id": "04", "title": "재료 5 : 차트 5 밸런스", "detail": "재료/차트 채점 근거"}},
        {{"id": "05", "title": "수급 및 거래량 체크", "detail": "거래량 비율(volRatio) 및 추세 변화"}},
        {{"id": "06", "title": "리스크 및 대응 포인트", "detail": "주의할 핵심 리스크와 손절 원칙"}}
      ]
    }}
  ]
}}
""".strip()


def extract_and_sync_json(raw_text: str, candidate_map: dict, latest_date: str, used_model: str) -> dict:
    cleaned = re.sub(r"```(?:json)?", "", raw_text).replace("```", "").strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError(f"JSON 객체를 찾을 수 없습니다: {raw_text[:300]}")

    data = json.loads(cleaned[start : end + 1])
    stocks = data.get("stocks", [])
    if not isinstance(stocks, list) or len(stocks) != 3:
        raise ValueError(f"stocks 항목이 3개가 아닙니다: {len(stocks)}개")

    synced_stocks = []
    for idx, s in enumerate(stocks, 1):
        code = str(s.get("code", "")).strip()
        real = candidate_map.get(code)
        if not real:
            # 종목명으로 보조 매칭
            for c in candidate_map.values():
                if c["name"] == s.get("name"):
                    real = c
                    break
        if not real:
            raise ValueError(f"후보군에 없는 종목이 반환되었습니다: {s.get('name')} ({code})")

        price = real["price"]
        t = s.get("targets", {})
        buy_p = int(round(float(t.get("buyPrice", price))))
        target_p = int(round(float(t.get("targetPrice", round(price * 1.08)))))
        stop_p = int(round(float(t.get("stopPrice", round(price * 0.94)))))

        t["buyPrice"] = buy_p
        t["targetPrice"] = target_p
        t["stopPrice"] = stop_p
        t["buyPct"] = round(((buy_p - price) / price) * 100, 1)
        t["targetPct"] = round(((target_p - price) / price) * 100, 1)
        t["stopPct"] = round(((stop_p - price) / price) * 100, 1)
        t.setdefault("buyRange", f"{buy_p:,}원 부근")
        t.setdefault("targetRange", f"{target_p:,}원 부근")
        t.setdefault("stopRange", f"{stop_p:,}원 이탈 시")

        synced_stocks.append(
            {
                "rank": idx,
                "name": real["name"],
                "code": real["code"],
                "sector": real["sector"],
                "style": s.get("style", real["sector"]),
                "price": price,
                "changePct": real["changePct"],
                "ma20": real["ma20"],
                "materialScore": max(1, min(50, int(round(float(s.get("materialScore", 40)))))),
                "chartScore": max(1, min(50, int(round(float(s.get("chartScore", 40)))))),
                "summary": s.get("summary", ""),
                "sparkline": real["sparkline"],
                "targets": t,
                "criteria": s.get("criteria", []),
            }
        )

    return {
        "updatedAt": UPDATED_STR,
        "marketDate": f"{latest_date} 종가 기준",
        "marketSummary": data.get("marketSummary", f"{latest_date} 종가 기준 20일선 눌림목 상위 3종목입니다."),
        "model": used_model,
        "stocks": synced_stocks,
    }


def call_free_gemini(prompt: str, candidate_map: dict, latest_date: str) -> dict:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    last_err = None

    for model_name in FREE_MODELS:
        try:
            print(f"[AI] 무료 모델 호출 시도: {model_name}")
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.2),
            )
            if not response.text:
                raise ValueError("빈 응답이 반환되었습니다.")
            parsed = extract_and_sync_json(response.text, candidate_map, latest_date, model_name)
            print(f"[OK] AI 분석 성공 (사용 모델: {model_name})")
            return parsed
        except Exception as e:
            print(f"[WARN] {model_name} 실패 → 다음 무료 모델로 전환: {e}")
            last_err = e
            time.sleep(2)

    raise RuntimeError(f"모든 무료 Gemini 모델 호출 실패. 마지막 오류: {last_err}")


def format_notification(data: dict) -> str:
    lines = [
        f"🚀 [아르곤 AI 스윙 아침 브리핑] {TODAY_STR}",
        f"📅 {data.get('marketDate', '')}",
        f"📌 {data.get('marketSummary', '')}",
        "",
    ]
    for idx, s in enumerate(data["stocks"], 1):
        total = int(s["materialScore"]) + int(s["chartScore"])
        t = s["targets"]
        lines.extend(
            [
                f"{idx}. {s['name']} ({s['code']}) — {s['price']:,}원 ({s['changePct']:+.1f}%) | 총점 {total}점",
                f"   🟢 지지: {t['buyRange']} | 🔵 목표: {t['targetRange']} ({t['targetPct']:+.1f}%)",
                f"   🔴 손절: {t['stopRange']} ({t['stopPct']:+.1f}%)",
                f"   💡 {s['summary']}",
                "",
            ]
        )
    if DASHBOARD_URL:
        lines.append(f"🔗 실시간 대시보드 열기:\n{DASHBOARD_URL}")
    lines.append("\n※ 실제 종가·뉴스 기반 스터디 참고 자료이며, 투자 판단의 책임은 본인에게 있습니다.")
    return "\n".join(lines)


def send_telegram(message: str) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[INFO] Telegram Secrets 미설정으로 텔레그램 발송을 건너뜁니다.")
        return

    url = f"[https://api.telegram.org/bot](https://api.telegram.org/bot){token}/sendMessage"
    payload = urllib.parse.urlencode(
        {"chat_id": chat_id, "text": message, "disable_web_page_preview": "false"}
    ).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(req, timeout=20) as resp:
        print(f"[OK] Telegram 발송 완료 (HTTP {resp.status})")


def send_email(message: str) -> None:
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_pass = os.getenv("SMTP_PASS", "").strip()
    to_email = os.getenv("ALERT_EMAIL_TO", "").strip()
    if not (smtp_user and smtp_pass and to_email):
        return

    msg = MIMEText(message, "plain", "utf-8")
    msg["Subject"] = f"🚀 [아르곤 AI 스윙] {TODAY_STR} 아침 8시 눌림목 3종목"
    msg["From"] = smtp_user
    msg["To"] = to_email

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as server:
        server.login(smtp_user, smtp_pass)
        server.send_message(msg)
    print("[OK] 이메일 발송 완료")


def main() -> None:
    print(f"[START] {UPDATED_STR} 무료 실시간 스윙 스캔 시작")
    top6, market_news, latest_date = collect_candidates()
    candidate_map = {c["code"]: c for c in top6}

    prompt = build_prompt(top6, market_news, latest_date)
    parsed = call_free_gemini(prompt, candidate_map, latest_date)

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(parsed, f, ensure_ascii=False, indent=2)
    print("[OK] data.json 저장 완료")

    alert_text = format_notification(parsed)
    send_telegram(alert_text)
    send_email(alert_text)


if __name__ == "__main__":
    main()
