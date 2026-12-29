"""외부 데이터: 카카오 장소 검색과 Open-Meteo 날씨."""

import csv
import math
import os
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import httpx

FRANCHISES = ("스타벅스", "투썸", "이디야", "메가MGC", "메가커피", "컴포즈", "빽다방", "공차", "할리스",
              "파스쿠찌", "맥도날드", "버거킹", "롯데리아", "맘스터치", "파리바게뜨", "던킨", "배스킨라빈스")

# 약속 장소가 될 수 없는 분류
NOT_OUTING = ("부동산", "사회,공공기관", "교통,수송", "교육,학문", "서비스,산업", "의료,건강", "금융,보험",
              "가정,생활 > 통신판매", "가정,생활 > 전자제품")

WEATHER = {
    0: "맑음", 1: "대체로 맑음", 2: "구름 조금", 3: "흐림", 45: "안개", 48: "안개",
    51: "이슬비", 53: "이슬비", 55: "이슬비", 56: "어는 비", 57: "어는 비",
    61: "약한 비", 63: "비", 65: "강한 비", 66: "어는 비", 67: "어는 비",
    71: "약한 눈", 73: "눈", 75: "많은 눈", 77: "싸락눈",
    80: "소나기", 81: "소나기", 82: "강한 소나기", 85: "눈 소나기", 86: "눈 소나기",
    95: "뇌우", 96: "뇌우와 우박", 99: "뇌우와 우박",
}


def distance_km(a: dict, b: dict) -> float:
    """두 좌표 사이의 직선거리(km)."""
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dp, dl = p2 - p1, math.radians(b["lon"] - a["lon"])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def _kakao(kind: str = "keyword", **params) -> list[dict]:
    r = httpx.get(
        f"https://dapi.kakao.com/v2/local/search/{kind}.json",
        params=params,
        headers={"Authorization": f"KakaoAK {os.environ['KAKAO_REST_API_KEY'].strip()}"},
        timeout=10,
    )
    r.raise_for_status()
    return [
        {"id": d["id"], "name": d["place_name"], "category": d["category_name"],
         "address": d["road_address_name"] or d["address_name"],
         "lat": float(d["y"]), "lon": float(d["x"]), "url": d["place_url"]}
        for d in r.json()["documents"]
    ]


@lru_cache(maxsize=256)
def find_area(name: str) -> dict | None:
    """동네 이름의 좌표. 같은 이름의 지하철역이 있으면 역을 먼저 쓴다."""
    found = _kakao(query=name, category_group_code="SW8") or _kakao(query=name)
    return found[0] if found else None


def midpoint(points: list[dict]) -> dict:
    """가장 먼 사람의 거리가 가장 짧아지는 지점."""
    lat = sum(p["lat"] for p in points) / len(points)
    lon = sum(p["lon"] for p in points) / len(points)
    for i in range(1, 500):
        far = max(points, key=lambda p: distance_km({"lat": lat, "lon": lon}, p))
        lat += (far["lat"] - lat) / (i + 1)
        lon += (far["lon"] - lon) / (i + 1)
    return {"lat": lat, "lon": lon}


def stations_near(center: dict) -> list[str]:
    """center에서 가까운 지하철역 이름. 없으면 빈 목록."""
    names: list[str] = []
    for radius in (3000, 7000, 15000):
        found = _kakao("category", category_group_code="SW8", x=center["lon"], y=center["lat"],
                       radius=radius, sort="distance")
        names = list(dict.fromkeys(p["name"].split(" ")[0] for p in found))
        if len(names) >= 5:
            break
    return names[:8]


def _excluded_words() -> list[str]:
    with open(Path(__file__).parent / "settings" / "exclude.csv", encoding="utf-8-sig", newline="") as f:
        return [row[0].strip() for row in list(csv.reader(f))[1:] if row and row[0].strip()]


def _is_outing(place: dict, excluded: list[str]) -> bool:
    if any(word in place["name"] for word in excluded):
        return False
    if "도서관" in place["category"]:
        return True
    return not place["category"].startswith(NOT_OUTING)


def search(area: dict, keyword: str, radius_m: int) -> list[dict]:
    """area 주변의 장소. 흔한 프랜차이즈는 뒤로 보낸다."""
    found = _kakao(query=keyword, x=area["lon"], y=area["lat"], radius=radius_m)
    excluded = _excluded_words()
    found = [p for p in found if _is_outing(p, excluded)]
    return sorted(found, key=lambda p: any(f in p["name"] for f in FRANCHISES))


def forecast(area: dict, when: datetime, hours: int = 5) -> list[dict]:
    """약속 시각부터 몇 시간 동안의 예보. 예보 범위(16일)를 벗어나면 빈 목록."""
    r = httpx.get(
        "https://api.open-meteo.com/v1/forecast",
        params={"latitude": area["lat"], "longitude": area["lon"], "timezone": "Asia/Seoul",
                "forecast_days": 16, "hourly": "temperature_2m,precipitation_probability,weather_code"},
        timeout=10,
    )
    r.raise_for_status()
    h = r.json()["hourly"]
    start = when.strftime("%Y-%m-%dT%H:00")
    if start not in h["time"]:
        return []
    i = h["time"].index(start)
    return [
        {"시각": h["time"][k][11:], "기온": h["temperature_2m"][k],
         "강수확률": h["precipitation_probability"][k], "날씨": WEATHER.get(h["weather_code"][k], "알 수 없음")}
        for k in range(i, min(i + hours, len(h["time"])))
    ]
