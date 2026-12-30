"""외부 데이터: 카카오 장소 검색과 Open-Meteo 날씨."""

import csv
import html
import math
import os
import random
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import httpx

FRANCHISES = ("스타벅스", "투썸", "이디야", "메가MGC", "메가커피", "컴포즈", "빽다방", "공차", "할리스",
              "파스쿠찌", "커피빈", "폴바셋", "더벤티", "매머드", "엔제리너스", "탐앤탐스", "잠바주스", "디저트39", "설빙",
              "맥도날드", "버거킹", "롯데리아", "맘스터치", "파리바게뜨", "던킨", "배스킨라빈스", "뚜레쥬르", "파리크라상", "크리스피크림")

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


def _settings(name: str) -> list[dict]:
    with open(Path(__file__).parent / "settings" / name, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def kinds() -> dict[str, dict]:
    """찾을 수 있는 장소 종류. 표를 고치면 바로 다시 읽는다."""
    return _kinds((Path(__file__).parent / "settings" / "categories.csv").stat().st_mtime_ns)


@lru_cache(maxsize=1)
def _kinds(_changed: int) -> dict[str, dict]:
    """찾을 수 있는 장소 종류. settings/categories.csv의 카카오 분류로 정한다."""
    def words(text: str | None) -> list[str]:
        return [w.strip() for w in (text or "").split("/") if w.strip()]

    return {
        r["종류"].strip(): {"in": words(r["카카오 분류"]), "out": words(r["빼는 분류"]),
                          "group": (r["그룹 코드"] or "").strip(), "seeds": words(r["모으는 말"]),
                          "stay": (int(r.get("최소 분") or 45), int(r.get("최대 분") or 90))}
        for r in _settings("categories.csv") if (r["종류"] or "").strip() and words(r["카카오 분류"])
    }


# 카카오 음식점 분류의 대분류. AI가 땡기는 음식의 분류를 정할 때 이 중에서 고른다.
FOOD_GROUPS = ("한식", "중식", "일식", "양식", "아시아음식", "분식", "치킨", "패스트푸드", "샤브샤브", "뷔페", "퓨전요리", "샐러드", "카페", "간식", "술집")


def food_kind(category: str) -> str:
    """음식점 분류를 식당, 카페, 술집으로 나눈다. 빵집과 도넛 가게 같은 간식은 카페로 본다."""
    return "술집" if "술집" in category else "카페" if "카페" in category or "간식" in category else "식당"


def _excluded(name: str, words: list[str]) -> bool:
    return any(w in name for w in words)


def _exclude_words() -> list[str]:
    return [r[key].strip() for r in _settings("exclude.csv") if (key := next(iter(r))) and (r[key] or "").strip()]


def _squeeze(text: str) -> str:
    return re.sub(r"\s", "", html.unescape(re.sub(r"<[^>]+>", "", text))).lower()


@lru_cache(maxsize=2000)
def _blog_posts(name: str, craving: str) -> tuple[int, int]:
    """블로그 글 최대 50개 중 가게와 음식이 함께 나온 글의 수. (제목에 음식이 있는 글, 전체)"""
    shop, food = _squeeze(name.split()[0]), _squeeze(craving)
    if len(shop) < 2:  # '열' 같은 한 글자 이름은 다른 낱말과 구별할 수 없다.
        return 0, 0
    r = httpx.get("https://dapi.kakao.com/v2/search/blog", params={"query": f"{name} {craving}", "size": 50},
                  headers={"Authorization": f"KakaoAK {os.environ['KAKAO_REST_API_KEY'].strip()}"}, timeout=5)
    r.raise_for_status()
    posts = [(_squeeze(d["title"]), _squeeze(d["contents"])) for d in r.json()["documents"]]
    both = [title for title, body in posts if shop in title + body and food in title + body]
    return sum(food in title for title in both), len(both)


def search_craving(area: dict, craving: str, radius_m: int) -> list[dict]:
    """땡기는 음식으로 블로그에 많이 나온 곳. 소금빵이면 카페, 와인이면 술집처럼 카카오 분류에 따라 종류를 붙인다.

    카카오 장소 검색에는 메뉴와 리뷰가 없어서, 가게 이름과 음식이 함께 나온 블로그 글의 수로 줄을 세운다.
    """
    excluded = _exclude_words()
    where = {"x": area["lon"], "y": area["lat"], "radius": radius_m}
    found = {p["id"]: p for n in (1, 2, 3) for p in _kakao(query=craving, page=n, **where)}.values()
    found = [{**p, "kind": food_kind(p["category"])} for p in found
             if p["category"].startswith("음식점") and not _excluded(p["name"], excluded)]
    # 프랜차이즈는 다른 곳이 하나도 없을 때만 보여 준다.
    found = [p for p in found if not _excluded(p["name"] + p["category"], FRANCHISES)] or found
    try:
        with ThreadPoolExecutor(8) as pool:
            posts = list(pool.map(lambda p: _blog_posts(p["name"], craving), found))
    except (httpx.HTTPError, KeyError):
        return found  # 블로그 검색이 안 되면 장소 검색 순서를 그대로 쓴다.
    # '한상'처럼 흔한 이름은 다른 글까지 세어진다. 이름이나 분류에 그 음식이 있는 곳을 먼저 놓는다.
    ranked = sorted(zip(posts, found), reverse=True,
                    key=lambda x: (x[0][0] >= 10 and _squeeze(craving) in _squeeze(x[1]["name"] + x[1]["category"]), x[0]))
    # 후기 글이 거의 없는 곳은 다른 곳이 있을 때 뺀다.
    return [p for (_, both), p in ranked if both >= 5] or [p for _, p in ranked]


# 카카오에는 출판사와 교재 회사도 서점으로 적혀 있다. 제목에 종류 이름이 들어간 후기 글이 이만큼 있는 곳만 남긴다.
MIN_POSTS = {"서점": 10}


def _visited(found: list[dict], kind: str) -> list[dict]:
    """사람들이 실제로 찾아간 후기가 있는 곳. 하나도 없거나 블로그 검색이 안 되면 그대로 돌려준다."""
    try:
        with ThreadPoolExecutor(8) as pool:
            posts = list(pool.map(lambda p: _blog_posts(p["name"], kind)[0], found[:24]))
    except (httpx.HTTPError, KeyError):
        return found
    return [p for n, p in zip(posts, found) if n >= MIN_POSTS[kind]] or found


def search(area: dict, kind: str, radius_m: int, menu: str = "") -> list[dict]:
    """area 주변에서 카카오 분류가 kind인 장소. 가게 이름은 보지 않는다.

    menu(마라탕 등)는 카카오 분류에 없어서 그 말로 찾은 뒤 분류로 거른다.
    """
    rule = kinds()[kind]
    where = {"x": area["lon"], "y": area["lat"], "radius": radius_m}
    if menu:
        found = _kakao(query=menu, **where)
    else:
        found = [p for word in rule["seeds"] for p in _kakao(query=word, **where)]
        if rule["group"]:
            found += [p for n in (1, 2, 3) for p in _kakao("category", category_group_code=rule["group"], page=n, **where)]
        # 매번 같은 곳만 나오지 않게 섞는다.
        random.shuffle(found)
    excluded = _exclude_words()
    found = [
        {**p, "kind": kind} for p in {p["id"]: p for p in found}.values()
        if any(w in p["category"] for w in rule["in"]) and not any(w in p["category"] for w in rule["out"])
        and not _excluded(p["name"], excluded)
    ]
    if kind in MIN_POSTS:
        found = _visited(found, kind)
    # 흔한 프랜차이즈는 뒤로 보낸다.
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
