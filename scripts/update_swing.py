import json
import os
import re
import smtplib
import urllib.parse
import urllib.request
from datetime import datetime
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

from google import genai
from google.genai import types

KST = ZoneInfo("Asia/Seoul")
NOW_KST = datetime.now(KST)
TODAY_STR = NOW_KST.strftime("%Y-%m-%d")
UPDATED_STR = NOW_KST.strftime("%Y-%m-%d %H:%M KST")

MODEL_ID = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
DASHBOARD_URL = os.getenv("DASHBOARD_URL", "").strip()


def build_prompt() -> str:
    return f"""
오늘은 한국 시간 기준으로 {TODAY_STR} 입니다.
너는 한국 주식(KOSPI/KOSDAQ) 단기 스윙 데이터를 수집·요약하는 AI 주식 스터디 비서야.
반드시 Google Search 도구를 사용해 직전 거래일 한국 증시 종가, 최근 증권사 리포트, 특징주 시황 기사를 실시간 검색한 뒤 분석해.
절대 과거 기억으로 주가를 지어내지 말고, 검색으로 확인된 실제 직전 거래일 종가와 최근 10거래일 흐름을 반영해.

[직장인 스윙 6대 황금 기준]
1. U자형 눌림목: 급등 후 거래량 감소 및 바닥 다지기·추세 전환 언급 종목
2. 1일~2주 단기 스윙: 14일 이내 실적·일정·수급 모멘텀 대기 종목
3. 바닥 지지 구간: 20일 이동평균선 또는 핵심 지지선 부근 하방 경직성 확인
4. 재료 50점 : 차트 50점 정확히 5:5 비율 채점 (총점 100점 만점)
5. 가장 총점이 높은 핵심 종목 딱 3개만 엄선
6. 신호등 3대 타점(매수 지지선, 1차 목표 저항선, 손절 생명선)을 구체적 원(KRW)과 현재가 대비 %로 산출

반드시 아래 JSON 스키마에 정확히 맞춰 순수 JSON 객체만 출력해. 마크다운 설명이나 여분 텍스트는 넣지 마.
{{
  "marketDate": "직전 거래일 기준 날짜 (예: 2026-12-28 종가 기준)",
  "marketSummary": "오늘 장전 핵심 시황 한 줄 요약 (80자 이내)",
  "stocks": [
    {{
      "rank": 1,
      "name": "종목명",
      "code": "6자리 종목코드",
      "sector": "섹터/테마",
      "style": "성격 태그 (예: 실적 방어형 / 수급 주도주형 / 이벤트 모멘텀형)",
      "price": 183700,
      "changePct": 1.25,
      "ma20": 183715,
      "materialScore": 45,
      "chartScore": 43,
      "summary": "핵심 재료와 차트 지지 근거를 2문장으로 간결하게 요약",
      "sparkline": [180000, 178500, 176000, 174500, 175000, 177500, 179000, 181000, 182500, 183700],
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
        {{"id": "02", "title": "1일~2주 단기 모멘텀", "detail": "구체적 일정·촉매제"}},
        {{"id": "03", "title": "20일선·바닥 지지", "detail": "20일선 및 지지 가격대 근거"}},
        {{"id": "04", "title": "재료 5 : 차트 5 밸런스", "detail": "재료/차트 채점 근거"}},
        {{"id": "05", "title": "수급 및 거래량 체크", "detail": "외국인·기관 수급 및 거래량 변화"}},
        {{"id": "06", "title": "리스크 및 대응 포인트", "detail": "주의해야 할 핵심 리스크"}}
      ]
    }}
  ]
}}
""".strip()


def call_gemini_with_search(prompt: str) -> str:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    # 1순위: 최신 Interactions API + Google Search Grounding
    try:
        interaction = client.interactions.create(
            model=MODEL_ID,
            input=prompt,
            tools=[{"type": "google_search"}],
        )
        if getattr(interaction, "output_text", None):
            return interaction.output_text
    except Exception as e:
        print(f"[INFO] Interactions API fallback to generate_content: {e}")

    # 2순위: generate_content API + Google Search Grounding
    response = client.models.generate_content(
        model=MODEL_ID,
        contents=prompt,
        config=types.GenerateContentConfig(
            tools=[types.Tool(google_search=types.GoogleSearch())],
            temperature=0.2,
        ),
    )
    return response.text


def extract_json(raw_text: str) -> dict:
    cleaned = re.sub(r"```(?:json)?", "", raw_text).replace("```", "").strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError(f"JSON 객체를 찾을 수 없습니다:\n{raw_text[:500]}")
    data = json.loads(cleaned[start : end + 1])

    stocks = data.get("stocks", [])
    if not isinstance(stocks, list) or len(stocks) != 3:
        raise ValueError(f"stocks 항목이 3개가 아닙니다: {len(stocks)}개")

    for s in stocks:
        for req in ("name", "code", "price", "materialScore", "chartScore", "targets"):
            if req not in s:
                raise ValueError(f"필수 키 누락: {req}")

    data["updatedAt"] = UPDATED_STR
    data["model"] = MODEL_ID
    return data


def format_notification(data: dict) -> str:
    lines = [
        f"🚀 [아르곤 AI 스윙 아침 브리핑] {TODAY_STR}",
        f"📌 {data.get('marketSummary', '')}",
        "",
    ]
    for idx, s in enumerate(data["stocks"], 1):
        total = int(float(s["materialScore"])) + int(float(s["chartScore"]))
        price = int(float(s["price"]))
        t = s["targets"]
        target_pct = float(t["targetPct"])
        stop_pct = float(t["stopPct"])
        lines.extend(
            [
                f"{idx}. {s['name']} ({s['code']}) — {price:,}원 (총점 {total}점)",
                f"   🟢 지지: {t['buyRange']} | 🔵 목표: {t['targetRange']} ({target_pct:+.1f}%)",
                f"   🔴 손절: {t['stopRange']} ({stop_pct:+.1f}%)",
                f"   💡 {s['summary']}",
                "",
            ]
        )
    if DASHBOARD_URL:
        lines.append(f"🔗 실시간 대시보드 열기:\n{DASHBOARD_URL}")
    lines.append("\n※ 본 브리핑은 스터디용 참고 자료이며, 투자 판단의 책임은 본인에게 있습니다.")
    return "\n".join(lines)


def send_telegram(message: str) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[INFO] Telegram Secrets 미설정으로 텔레그램 발송을 건너뜁니다.")
        return

    url = f"https://api.telegram.org/bot{token}/sendMessage"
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
    print(f"[START] {UPDATED_STR} 스윙 데이터 스캔 시작 (Model: {MODEL_ID})")
    raw = call_gemini_with_search(build_prompt())
    parsed = extract_json(raw)

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(parsed, f, ensure_ascii=False, indent=2)
    print("[OK] data.json 저장 완료")

    alert_text = format_notification(parsed)
    send_telegram(alert_text)
    send_email(alert_text)


if __name__ == "__main__":
    main()
