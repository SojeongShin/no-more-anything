"""'아무거나 금지' 토론 에이전트.

진행자(메인 에이전트)가 친구 셋(하위 에이전트)에게 주장과 반박을 시키고 코스마다 점수를 준다.
반박은 대사 검토 담당(하위 에이전트)이 다듬은 뒤에 화면으로 내보낸다.
순위는 settings/weights.csv의 배점으로 계산하고, 결과를 logs/priorities.csv에 남긴다.

예시 실행: ../.venv/bin/python debate.py [순한맛|중간맛|매운맛]
"""

import csv
import difflib
import itertools
import json
import os
import random
import re
import sys
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from deepagents import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
    create_deep_agent,
    register_harness_profile,
)
from langchain.agents.structured_output import ToolStrategy
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

import places

MODEL = "gpt-5.4-mini"
KST = ZoneInfo("Asia/Seoul")
ROOT = Path(__file__).parent
LOG_FILE = ROOT / "logs" / "priorities.csv"
DETOUR = 1.4  # 중간 지점보다 가장 먼 친구의 거리가 이 배수를 넘는 동네는 거절한다
_log_lock = threading.Lock()
MAX_HOP_KM = 1.5  # 코스 안에서 다음 장소까지 허용하는 직선거리

# 노는 시간: (시간, 장소 수)
LENGTHS = {"가볍게": (3, 2), "저녁까지": (5, 3), "한잔까지": (6, 4)}

TONES = {
    "순한맛": "서로 배려하며 부드럽게 말한다. 상대 제안의 좋은 점을 먼저 인정한다.",
    "중간맛": "친한 친구끼리 티격태격하듯 말한다. 가볍게 놀린다.",
    "매운맛": "팩트로 거침없이 때린다. 짧고 날카롭고 웃기게 말한다.",
}

# 반박 소재. 버릇마다 쓸 소재는 settings/keywords.csv의 '반박소재' 열에서 고른다.
TOPICS = {
    "거리": "내가 그 동네까지 가야 하는 거리",
    "비용": "1인 비용(어림값)이 예산에서 차지하는 정도",
    "날씨": "그 시간대 날씨에 그 코스를 돌아다니는 일",
    "음식": "고른 음식의 종류, 또는 식당이 없는 점",
    "장소 종류": "장소 하나의 종류가 친구 셋이 놀기에 어색한 점",
    "코스 구성": "장소의 순서와 조합, 시간 배분",
}
FAR = re.compile(r"\d\s*(?:km|킬로)|집 ?앞|출퇴근|원정")  # 거리 소재가 아닐 때 막는 말

# 하위 에이전트(task)만 쓰고 파일, 셸 도구는 모델에 보여주지 않는다.
register_harness_profile(
    f"openai:{MODEL}",
    HarnessProfile(
        excluded_tools=frozenset(
            {"ls", "read_file", "write_file", "edit_file", "delete", "glob", "grep", "execute", "write_todos"}
        ),
        general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
    ),
)


class UserError(ValueError):
    """사용자에게 그대로 보여 줄 수 있는 오류."""


class Friend(BaseModel):
    name: str = Field(min_length=1, max_length=10)
    home: str = Field(min_length=1, max_length=30)
    mbti: str = Field(pattern="^[EI][SN][TF][JP]$")
    habit: str = Field(min_length=1, max_length=60)
    craving: str = Field(default="", max_length=30)


class Meeting(BaseModel):
    when: datetime
    length: str = Field(pattern="^(가볍게|저녁까지|한잔까지)$")
    budget: int = Field(ge=0, le=1_000_000)
    tone: str = Field(pattern="^(순한맛|중간맛|매운맛)$")
    friends: list[Friend] = Field(min_length=3, max_length=3)
    objection: str = Field(default="", max_length=100)
    previous: str = Field(default="", max_length=600, description="이의를 제기한 지난 결과")


class StopInput(BaseModel):
    place_id: str = Field(description="search_places 결과의 id")
    cost: int = Field(ge=0, description="1인 예상 비용(원). 어림값")


class Score(BaseModel):
    friend: str = Field(description="코스를 제안한 친구 이름")
    taste: int = Field(ge=0, le=10, description="취향 점수")
    weather: int = Field(ge=0, le=10, description="날씨 점수")
    reason: str = Field(description="이 코스의 장점과 약점. 두 문장 이내. 순위는 언급하지 않는다")


class Verdict(BaseModel):
    """세 코스의 점수를 제출한다."""

    scores: list[Score]


def kind_of(place: dict) -> str:
    """분류를 식사, 술집, 카페, 구경, 활동으로 나눈다."""
    category = place["category"]
    if "술집" in category:
        return "술집"
    if category.startswith("음식점"):
        return "카페" if "카페" in category else "식사"
    return "구경" if "생활용품점" in category or "시장" in category else "활동"


# 같은 종류가 한 코스에 두 번 나오지 않게 묶는 기준
SAME_TYPE = {"전시": ("전시", "미술관", "박물관", "화랑"), "보드게임": ("보드카페",), "만화카페": ("만화",),
             "방탈출": ("방탈출",), "영화관": ("영화관",), "사진관": ("사진",), "공방": ("공예",),
             "소품샵": ("생활용품점",), "시장": ("시장",), "공원": ("공원",)}


def type_of(place: dict) -> str:
    kind = kind_of(place)
    if kind in ("식사", "술집", "카페"):
        return kind
    for name, words in SAME_TYPE.items():
        if any(w in place["category"] for w in words):
            return name
    return " > ".join(place["category"].split(" > ")[:3])


# 상대를 부르는 말. '네 곳', '네 시'처럼 숫자로 쓴 '네'는 뺀다.
YOU = re.compile(r"(?<![가-힣])(?:너(?:는|가|를|도|만|의|네|희|한테|한텐|랑|보다|처럼|야|나)?|넌|널|니가|네가|네(?! ?(?:곳|군데|시|명|번|개|가지|시간)))(?![가-힣])")
# 상대가 동네를 고집한다고 놀리는 말. 내 동네, 우리 동네는 제외한다.
OWN_TOWN = re.compile(r"(?:자기|너의|너네|너희|너|네|니) ?동네|(?<!내 )(?<!내)(?<!우리 )(?<!우리)동네(?:만|부터| ?고집)")
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")

# 머무는 시간(분)의 기본값. 남는 시간만큼 똑같은 비율로 늘린다.
STAY = {"식사": 60, "술집": 90, "카페": 60, "구경": 45, "활동": 90}


def timetable(start: datetime, hours: int, stops: list[dict]) -> list[dict]:
    """장소마다 도착 시각(at), 머무는 시간(minutes), 앞 장소에서 걷는 시간(walk)을 계산한다."""
    # 실제 길은 직선보다 길어 1.3배로 보고, 분당 67m를 걷는다고 어림한다.
    walks = [0] + [max(1, round(places.distance_km(a, b) * 1300 / 67)) for a, b in zip(stops, stops[1:])]
    stays = [STAY[kind_of(p)] for p in stops]
    scale = (hours * 60 - sum(walks)) / sum(stays)
    rows, now = [], start
    for walk, stay in zip(walks, stays):
        now += timedelta(minutes=walk)
        minutes = round(stay * scale)
        rows.append({"at": now, "minutes": minutes, "walk": walk})
        now += timedelta(minutes=minutes)
    return rows


# 영업시간을 알 수 없어, 보통 일찍 닫는 전시와 소품샵은 저녁 7시 전에 끝나게 한다.
EARLY_CLOSING = ("전시", "미술", "박물관", "화랑", "공예", "생활용품점")
CLOSING_HOUR = 19


def closes_early(place: dict) -> bool:
    return any(word in place["category"] for word in EARLY_CLOSING)


def shops_open(stops, rows: list[dict]) -> bool:
    return all(
        r["at"].hour >= 10 and r["at"] + timedelta(minutes=r["minutes"]) <= r["at"].replace(hour=CLOSING_HOUR, minute=0)
        for p, r in zip(stops, rows) if closes_early(p)
    )


def read_settings(name: str) -> list[dict]:
    with open(ROOT / "settings" / name, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def persona(friend: Friend) -> str:
    """키워드 표에서 이 친구에게 해당하는 줄만 뽑는다."""
    lines = []
    for row in read_settings("keywords.csv"):
        if (row["구분"] == "MBTI" and row["값"] in friend.mbti) or (row["구분"] == "버릇" and row["값"] == friend.habit):
            examples = f" (좋아하는 장소 예시: {row['키워드 예시']})" if row["키워드 예시"] else ""
            lines.append(f"- {row['값']}: {row['성향']}{examples}")
    return "\n".join(lines)


def topics_of(friend: Friend) -> list[str]:
    """이 친구의 버릇에 적힌 반박 소재. 없으면(직접 쓴 버릇) 전체 소재."""
    for row in read_settings("keywords.csv"):
        if row["구분"] == "버릇" and row["값"] == friend.habit:
            if mine := [t.strip() for t in (row.get("반박소재") or "").split("/") if t.strip()]:
                return mine
    return list(TOPICS)


class Fix(BaseModel):
    friend: str = Field(description="말하는 친구의 이름")
    line: str = Field(description="검토를 마친 대사 전체. 고칠 것이 없으면 원래 대사 그대로")


class Debate:
    """토론 한 판의 상태. 도구가 여기에 기록하고, 최종 결과도 여기서 만든다."""

    def __init__(self, meeting: Meeting, on_event: Callable[[dict], None]):
        self.meeting, self.on_event = meeting, on_event
        self.found: dict[str, dict] = {}
        self.courses: dict[str, dict] = {}
        self.rebuttals: dict[str, dict] = {}
        self.drafts: dict[str, str] = {}  # 검토 전 반박
        self.reviewed = False
        self.review_tries = 0
        self.asked = 0  # 빠진 반박을 다시 시킨 횟수
        self.rejected = {f.name: 0 for f in meeting.friends}  # 반박이 거절된 횟수
        self.weather: list[dict] = []
        self.topics: dict[str, str] = {}
        self.topic_lock = threading.Lock()  # 친구 셋이 동시에 물어본다
        self.keywords: dict[str, list[str]] = {f.name: [] for f in meeting.friends}
        self.hours, self.count = LENGTHS[meeting.length]
        self.homes = {}
        for f in meeting.friends:
            home = places.find_area(f.home)
            if home is None:
                raise UserError(f"'{f.home}' 위치를 찾지 못했어요. 근처 역 이름으로 바꿔 주세요.")
            self.homes[f.name] = home
        center = places.midpoint(list(self.homes.values()))
        self.fair_km = max(places.distance_km(center, h) for h in self.homes.values())
        self.limit_km = max(3.0, self.fair_km * DETOUR)
        self.areas = self.fair_areas(center)

    def fair_areas(self, center: dict) -> list[str]:
        """가장 먼 친구의 거리가 짧은 순서로 번화가 후보를 뽑는다."""
        rows = []
        for r in read_settings("hubs.csv"):
            far = max(self.travel({"lat": float(r["위도"]), "lon": float(r["경도"])}).values())
            if far <= self.limit_km:
                rows.append((far, r["번화가"]))
        names = [name for _, name in sorted(rows)[:9]]
        # 근처에 등록된 번화가가 적으면 지하철역으로 채운다.
        return names if len(names) >= 6 else names + [n for n in places.stations_near(center) if n not in names]

    def travel(self, spot: dict) -> dict[str, float]:
        return {n: round(places.distance_km(h, spot), 1) for n, h in self.homes.items()}

    def order_problem(self, chosen: list[dict], rows: list[dict]) -> str | None:
        """식사와 술집의 개수, 순서, 도착 시각을 검사한다."""
        kinds = [kind_of(p) for p in chosen]
        if kinds.count("식사") > 1:
            return "식당은 한 곳만 넣으세요. 나머지는 카페, 전시, 놀거리처럼 다른 종류로 바꾸세요."
        types = [type_of(p) for p in chosen]
        if twice := {t for t in types if types.count(t) > 1}:
            return (f"같은 종류({', '.join(twice)})가 두 번 들어갔습니다. 한 곳만 남기고 다른 종류로 바꾸세요. "
                    "카페, 전시, 소품샵, 보드게임카페, 방탈출카페, 볼링장, 영화관, 만화카페, 공원 중에서 고르면 됩니다.")
        if self.meeting.length == "한잔까지":
            if kinds.count("술집") != 1 or kinds[-1] != "술집":
                return "마지막 장소 하나만 술집으로 하세요."
        elif "술집" in kinds:
            return "이번 약속에는 술집을 넣지 마세요."
        if self.meeting.length != "가볍게" and "식사" not in kinds:
            return "식당을 한 곳 넣으세요."
        if self.meal_on_time(chosen, rows) and shops_open(chosen, rows):
            return None
        for order in itertools.permutations(chosen):
            hops = [places.distance_km(a, b) for a, b in zip(order, order[1:])]
            bar_last = "술집" not in kinds or kind_of(order[-1]) == "술집"
            new_rows = timetable(self.meeting.when, self.hours, order)
            if (bar_last and max(hops) <= MAX_HOP_KM and self.meal_on_time(order, new_rows)
                    and shops_open(order, new_rows)):
                return ("식사가 끼니때를 벗어나거나 전시·소품샵이 저녁 7시를 넘깁니다. "
                        "이 순서로 다시 제출하고 주장도 순서에 맞추세요: "
                        + " > ".join(f"{p['name']}({p['id']})" for p in order))
        if not shops_open(chosen, rows):
            late = [p["name"] for p in chosen if closes_early(p)]
            return (f"{', '.join(late)}: 전시와 소품샵은 저녁 7시 전에 끝나야 하는데 순서를 바꿔도 맞지 않습니다. "
                    "보드게임카페, 방탈출카페, 볼링장, 영화관, 카페처럼 밤에도 갈 만한 종류로 바꾸세요.")
        return None  # 어떤 순서로도 끼니때를 맞출 수 없는 약속 시간이면 그대로 둔다.

    def meal_on_time(self, stops, rows: list[dict]) -> bool:
        if self.meeting.length == "가볍게":
            return True
        at = next(r["at"] for p, r in zip(stops, rows) if kind_of(p) == "식사")
        return 11 <= at.hour + at.minute / 60 <= 14 or 17 <= at.hour + at.minute / 60 <= 20.5

    @staticmethod
    def line_problem(me: str, line: str) -> str | None:
        """단톡방 대사답지 않으면 고칠 점을 돌려준다."""
        if len(line) > 140:
            return "너무 깁니다. 140자 안으로 줄이세요."
        if len(me) > 1 and me in line:
            return f"나를 '{me}'라고 부르지 말고 '나'라고 쓰세요."
        if "라운드" in line or "요약" in line:
            return "'라운드', '요약' 같은 진행용 말을 빼세요."
        if len(EMOJI.findall(line)) > 2:
            return "이모지는 하나나 두 개만 쓰세요."
        return None

    def friend_tools(self, friend: Friend) -> list:
        me = friend.name
        stubborn = "자기 동네" in friend.habit

        def search_places(area: str, kind: str, menu: str = "", radius_m: int = 1000) -> str:
            """동네(area) 주변에서 분류가 kind인 실제 장소를 찾는다. kind는 정해진 종류 중 하나. menu는 식당이나 술집을 찾을 때만 쓰는 음식이나 술 종류(마라탕, 이자카야)."""
            kind, menu = kind.strip(), menu.strip()[:30]
            if kind not in places.kinds():
                return f"없는 종류입니다. 이 중에서 고르세요: {', '.join(places.kinds())}"
            if kind not in ("식당", "술집") or menu in ("없음", "아무거나", "식당", "술집"):
                menu = ""
            try:
                center = places.find_area(area[:30])
                if center is None:
                    return "동네를 찾지 못했습니다. 근처 역 이름으로 다시 찾으세요."
                rows = places.search(center, kind, max(300, min(radius_m, 3000)), menu)
            except httpx.HTTPError:
                return "장소 검색에 실패했습니다. 다시 시도하세요."
            keyword = menu or kind
            self.keywords[me].append(f"{area} {keyword}")
            self.on_event({"type": "search", "friend": me, "area": area, "keyword": keyword})
            if not rows:
                return "이 근처에는 없습니다. radius_m을 2000으로 넓히거나 다른 종류로 찾으세요."
            self.found.update({p["id"]: p for p in rows})
            return json.dumps(
                [{"id": p["id"], "이름": p["name"], "분류": p["category"], "주소": p["address"],
                  "중심에서(m)": round(places.distance_km(center, p) * 1000)} for p in rows[:10]],
                ensure_ascii=False,
            )

        def submit_course(area: str, stops: list[StopInput], claim: str) -> str:
            """1라운드. 장소를 도는 순서대로 제출한다. 도착 시각은 자동으로 계산된다. claim은 친구들에게 하는 주장 대사."""
            if me in self.courses:
                return "이미 제출했습니다. 여기서 끝내세요."
            if problem := self.line_problem(me, claim):
                return problem
            others = [n for n in self.homes if n != me and len(n) > 1 and n in claim]
            if YOU.search(claim) or others:
                return "주장은 내 얘기입니다. '너', '네', 친구 이름을 빼고 내가 하고 싶은 것을 말하세요."
            chosen = [self.found.get(s.place_id) for s in stops]
            if None in chosen:
                return "검색 결과에 없는 id가 있습니다. search_places의 id만 쓰세요."
            if len(chosen) != self.count or len({p["id"] for p in chosen}) != self.count:
                return f"서로 다른 장소를 정확히 {self.count}곳 고르세요."
            hops = [places.distance_km(a, b) for a, b in zip(chosen, chosen[1:])]
            if max(hops) > MAX_HOP_KM:
                return f"다음 장소까지 {max(hops):.1f}km입니다. {MAX_HOP_KM}km 안에서 고르세요. 모두 '중심에서(m)'가 700 이하인 곳으로 고르면 됩니다."
            center = places.find_area(area[:30])
            if center is None or places.distance_km(center, chosen[0]) > 3:
                return f"'{area}'은(는) 고른 장소가 있는 동네가 아닙니다. area에 장소를 찾을 때 쓴 동네 이름을 쓰세요."
            rows = timetable(self.meeting.when, self.hours, chosen)
            if problem := self.order_problem(chosen, rows):
                return problem
            travel = self.travel(chosen[0])
            far = max(travel.values())
            if not stubborn and far > self.limit_km:
                return f"가장 먼 친구가 {far}km를 와야 합니다. 받은 동네 후보 중에서 고르세요."
            for other in [] if stubborn else list(self.courses.values()):
                if places.distance_km(other["stops"][0], chosen[0]) < 1:
                    return f"{other['friend']}이(가) 이미 이 동네를 냈습니다. 다른 동네로 바꾸세요."
            total = sum(s.cost for s in stops)
            if total > self.meeting.budget:
                return f"합계 {total}원이 예산 {self.meeting.budget}원을 넘습니다."
            self.courses[me] = {
                "friend": me, "area": area, "claim": claim, "cost": total, "travel_km": travel,
                "stops": [{**p, "cost": s.cost, **r, "at": f"{r['at']:%H:%M}"} for p, s, r in zip(chosen, stops, rows)],
            }
            self.on_event({"type": "claim", **self.courses[me]})
            return "제출했습니다. 여기서 끝내세요."

        def my_turn() -> str:
            """지금 내가 할 일을 확인한다. 맨 먼저 호출한다."""
            if me not in self.courses:
                return "1라운드: search_places로 찾고 submit_course로 코스를 제출하세요."
            if len(self.courses) < 3:
                return "다른 친구가 아직 코스를 내지 않았습니다. 여기서 끝내세요."
            if me in self.rebuttals:
                return "할 일을 모두 마쳤습니다. 여기서 끝내세요."
            topic = self.topic_for(me)
            courses = []
            for n, c in self.courses.items():
                if n == me:
                    continue
                other = next(f for f in self.meeting.friends if f.name == n)
                course = {"제안한 친구(너)": n, "너의 버릇": other.habit, "너의 땡기는 음식": other.craving or "없음", "만날 동네": c["area"], "너의 주장": c["claim"],
                          "장소": [f"{s['at']} {s['name']}({type_of(s)})" for s in c["stops"]]}
                # 다른 소재로 새지 않도록 뽑힌 소재에 필요한 숫자만 준다.
                if topic == "거리":
                    course |= {"너의 출발 동네": other.home,
                               "나(반박하는 사람)의 이동 거리(km)": c["travel_km"][me], "너의 이동 거리(km)": c["travel_km"][n]}
                if topic == "비용":
                    course |= {"1인 비용": c["cost"], "1인 예산": self.meeting.budget}
                courses.append(course)
            weather = f"\n날씨: {json.dumps(self.weather, ensure_ascii=False)}" if topic == "날씨" else ""
            return (f"2라운드: 이번 반박 소재는 '{topic}'입니다({TOPICS.get(topic, '이 소재로만 말하세요')}). "
                    f"내 버릇은 '{friend.habit}'이고, 상대의 버릇은 각 코스의 '너의 버릇'에 있습니다. 둘을 바꿔 말하지 마세요. "
                    "이 소재로 찌르기 가장 좋은 코스 하나를 골라 submit_rebuttal로 반박하세요. 다른 소재는 꺼내지 마세요.\n"
                    + json.dumps(courses, ensure_ascii=False) + weather)

        def submit_rebuttal(target: str, line: str) -> str:
            """2라운드. target(친구 이름)의 코스를 반박하는 대사를 낸다."""
            if len(self.courses) < 3:
                return "아직 모두 제출하지 않았습니다. 지금은 1라운드입니다."
            if target == me or target not in self.courses:
                return "다른 친구의 이름을 쓰세요."
            if me in self.rebuttals or self.reviewed:
                return "이미 반박이 끝났습니다. 여기서 끝내세요."
            # 세 번째부터는 받아 두고 검토 담당에게 맡긴다. 끝없이 거절하면 토론이 멈춘다.
            if (problem := self.rebuttal_problem(me, target, line)) and self.rejected[me] < 2:
                self.rejected[me] += 1
                return problem
            self.rebuttals[me] = {"friend": me, "target": target, "topic": self.topic_for(me), "line": line}
            self.drafts[me] = line
            self.on_event({"type": "draft", "friend": me})
            return "제출했습니다. 여기서 끝내세요."

        return [my_turn, search_places, submit_course, submit_rebuttal]

    def rebuttal_problem(self, me: str, target: str, line: str) -> str | None:
        if problem := self.line_problem(me, line):
            return problem
        third = next(n for n in self.homes if n not in (me, target))
        if not YOU.search(line) and target not in line:
            return f"{target}에게 직접 말하듯 '너'를 넣어 다시 쓰세요."
        if len(third) > 1 and third in line:
            return f"지금은 {target}에게만 말하세요. {third} 얘기는 빼세요."
        if place := self.foreign_place(target, line):
            mine = ", ".join(x["name"] for x in self.courses[target]["stops"])
            return f"'{place}'은(는) {target}의 코스에 없습니다. {target}의 코스는 {mine}입니다. 이 코스만 두고 다시 쓰세요."
        # 상대의 버릇도 아니고 실제로 상대의 동네도 아닌데 동네 고집을 놀리면 사실이 틀린다.
        habit = next(f.habit for f in self.meeting.friends if f.name == target)
        if "자기 동네" not in habit and self.courses[target]["travel_km"][target] > 2 and OWN_TOWN.search(line):
            return (f"{target}는 자기 동네를 고집하지 않았습니다. 만날 동네 {self.courses[target]['area']}도 {target}의 동네가 아닙니다. "
                    "동네를 고집한다는 말을 빼고 다시 쓰세요.")
        topic = self.topic_for(me)
        if topic in TOPICS and topic != "거리" and FAR.search(line):
            return f"이번 소재는 '{topic}'입니다. 거리 얘기를 빼고 다시 쓰세요."
        return None

    def foreign_place(self, target: str, line: str) -> str | None:
        """상대의 코스에 없는데 다른 코스에서 가져온 가게 이름을 찾는다. '달무티 교대점'은 '달무티'로 줄여 말해도 잡는다."""
        def squeeze(text: str) -> str:
            return text.replace(" ", "").lower()

        course = self.courses[target]
        theirs = squeeze(" ".join([course["area"], course["claim"], *(x["name"] for x in course["stops"])]))
        said = squeeze(line)
        for n, c in self.courses.items():
            if n == target:
                continue
            for stop in c["stops"]:
                for name in (stop["name"], stop["name"].split()[0]):
                    key = squeeze(name)
                    if len(key) >= 3 and key in said and key not in theirs:
                        return name
        return None

    def rebuttals_done(self) -> bool:
        """반박이 모두 나왔거나, 세 번 다시 시켜도 안 나와서 건너뛰기로 했으면 True."""
        return len(self.rebuttals) == 3 or self.asked > 3

    def publish_rebuttals(self) -> None:
        """검토가 끝난 반박을 화면으로 내보낸다."""
        self.reviewed = True
        for r in self.rebuttals.values():
            self.on_event({"type": "rebuttal", **r})

    def editor_tools(self) -> list:
        def read_lines() -> str:
            """검토할 반박 대사와 사실을 읽는다. 맨 먼저 호출한다."""
            if not self.rebuttals_done():
                return "반박이 아직 모두 나오지 않았습니다. 여기서 끝내세요."
            if self.reviewed:
                return "이미 검토했습니다. 여기서 끝내세요."
            friends = {f.name: f for f in self.meeting.friends}
            rows = []
            for r in self.rebuttals.values():
                me, you, c = friends[r["friend"]], friends[r["target"]], self.courses[r["target"]]
                rows.append({
                    "대사": r["line"], "소재": r["topic"],
                    "말하는 친구(나)": {"이름": me.name, "출발 동네": me.home, "버릇": me.habit, "땡기는 음식": me.craving or "없음",
                                   "만날 동네까지 거리(km)": c["travel_km"][me.name]},
                    "듣는 친구(너)": {"이름": you.name, "출발 동네": you.home, "버릇": you.habit, "땡기는 음식": you.craving or "없음",
                                  "만날 동네까지 거리(km)": c["travel_km"][you.name]},
                    "너의 코스": {"만날 동네": c["area"], "주장": c["claim"], "코스 전체 1인 비용": c["cost"],
                              "장소": [f"{x['at']} {x['name']}({type_of(x)})" for x in c["stops"]]},
                })
            return json.dumps({"1인 예산": self.meeting.budget, "날씨": self.weather, "반박": rows}, ensure_ascii=False)

        def submit_lines(lines: list[Fix]) -> str:
            """검토를 마친 반박을 한 번에 낸다."""
            if not self.rebuttals_done() or self.reviewed:
                return "지금은 검토할 대사가 없습니다. 여기서 끝내세요."
            self.review_tries += 1
            fixed = {x.friend: x.line.strip() for x in lines if x.friend in self.rebuttals}
            problems = [f"{n}: 대사가 빠졌습니다." for n in self.rebuttals if n not in fixed]
            for n, line in fixed.items():
                # 통째로 새로 쓰면 다른 친구의 코스가 섞이곤 한다.
                if difflib.SequenceMatcher(None, self.drafts[n], line, autojunk=False).ratio() < 0.5:
                    problems.append(f"{n}: 너무 많이 바꿨습니다. 원래 대사 '{self.drafts[n]}'에서 틀리거나 어색한 부분만 고치세요.")
                elif problem := self.rebuttal_problem(n, self.rebuttals[n]["target"], line):
                    problems.append(f"{n}: {problem}")
                else:
                    self.rebuttals[n]["line"] = line
            # 두 번째에도 규칙에 어긋난 대사는 원래 대사를 쓴다.
            if problems and self.review_tries < 2:
                return "고쳐서 모두 다시 내세요.\n" + "\n".join(problems)
            self.publish_rebuttals()
            return "검토를 마쳤습니다. 여기서 끝내세요."

        return [read_lines, submit_lines]

    def topic_for(self, me: str) -> str:
        """반박 소재를 한 판에 한 번 랜덤으로 뽑는다. 셋이 되도록 겹치지 않게 나눈다."""
        with self.topic_lock:
            if not self.topics:
                options = []
                for f in self.meeting.friends:
                    usable = [t for t in topics_of(f) if self.topic_works(f.name, t)]
                    options.append(usable or ["장소 종류", "코스 구성"])
                picks = list(itertools.product(*options))
                most = max(len(set(p)) for p in picks)
                pick = random.choice([p for p in picks if len(set(p)) == most])
                self.topics = {f.name: t for f, t in zip(self.meeting.friends, pick)}
            return self.topics[me]

    def topic_works(self, me: str, topic: str) -> bool:
        """사실로 뒷받침할 수 없는 소재는 뽑지 않는다."""
        if topic == "거리":
            return any(c["travel_km"][me] >= 5 for n, c in self.courses.items() if n != me)
        return topic != "날씨" or bool(self.weather)

    def courses_text(self) -> str:
        return json.dumps(
            [{"친구": c["friend"], "동네": c["area"], "주장": c["claim"], "1인 비용": c["cost"],
              "출발지에서 직선거리(km)": c["travel_km"],
              "장소": [{"도착": s["at"], "이름": s["name"], "분류": s["category"]} for s in c["stops"]]}
             for c in self.courses.values()],
            ensure_ascii=False,
        )

    def next_step(self) -> str | None:
        """아직 끝나지 않은 일. 토론이 모두 끝났으면 None."""
        for label, done in (("1라운드 코스", self.courses), ("2라운드 반박", self.rebuttals)):
            missing = [f"friend_{i}({f.name})" for i, f in enumerate(self.meeting.friends, 1) if f.name not in done]
            if missing and done is self.rebuttals and self.courses:
                self.asked += 1
                if self.rebuttals_done():
                    continue
            if missing:
                return f"{label}가 빠졌습니다. task로 맡기세요: {', '.join(missing)}"
        if not self.reviewed:
            return "대사 검토가 빠졌습니다. task로 editor에게 '검토'라고 맡기세요."
        return None

    def moderator_tools(self) -> list:
        def get_weather() -> str:
            """약속 시간의 날씨 예보를 가져온다."""
            try:
                rows = places.forecast(next(iter(self.homes.values())), self.meeting.when, self.hours + 1)
            except httpx.HTTPError:
                rows = []
            self.weather = rows
            self.on_event({"type": "weather", "rows": rows})
            return json.dumps(rows, ensure_ascii=False) if rows else "예보가 없습니다. 날씨를 모른다고 하세요."

        def read_debate() -> str:
            """지금까지 나온 코스와 반박, 다음 할 일을 읽는다. 라운드가 끝날 때마다 호출한다."""
            return json.dumps({"다음 할 일": self.next_step() or "채점해서 제출하세요.", "코스": json.loads(self.courses_text()), "반박": list(self.rebuttals.values())},
                              ensure_ascii=False)

        return [get_weather, read_debate]

    def rank(self, verdict: Verdict) -> list[dict]:
        """배점표로 총점을 계산해 1~3위를 정한다."""
        weights = {r["항목"]: float(r["배점"]) for r in read_settings("weights.csv")}
        rows = []
        for s in {s.friend: s for s in verdict.scores if s.friend in self.courses}.values():
            course = self.courses[s.friend]
            # 가장 멀리 오는 친구가 0km면 10점, 30km 이상이면 0점
            travel = round(max(0.0, 10 - max(course["travel_km"].values()) / 3), 1)
            # 무료면 10점, 예산을 다 쓰면 5점
            budget = round(10 - 5 * course["cost"] / self.meeting.budget, 1) if self.meeting.budget else 10.0
            points = {"취향": s.taste, "이동": travel, "예산": budget, "날씨": s.weather}
            total = sum(points[k] * w for k, w in weights.items()) / sum(weights.values()) * 10
            rows.append({**course, "points": points, "total": round(total, 1), "reason": s.reason})
        if len(rows) != 3:
            raise ValueError("진행자가 세 코스를 모두 채점하지 않았습니다.")
        rows.sort(key=lambda r: -r["total"])
        return [{"rank": i, **r} for i, r in enumerate(rows, 1)]


FRIEND_PROMPT = """당신은 약속 장소를 두고 토론하는 친구 '{name}'입니다. 한국어 반말로 말하세요.

나
- 출발 동네: {home}
- MBTI: {mbti}
- 약속 잡을 때 버릇: {habit}
- 땡기는 음식: {craving}
{persona}

약속: {when}부터 {hours}시간, 1인 예산 {budget}원. 함께 가는 친구: {others}
말투({tone}): {tone_rule}
{objection}
먼저 my_turn으로 할 일을 확인하세요. 대사는 답변에 쓰지 말고 반드시 submit 도구로 제출하세요.

1라운드
1. {area_rule}
2. search_places를 {count}번쯤 하세요. 땡기는 음식이 있으면 그것부터 찾으세요.
   kind는 이 중에서 고르세요: {kinds}. 가게 이름이 아니라 카카오 분류로 찾습니다.
   좋아하는 장소 예시는 참고만 하고, 날씨와 상황에 맞게 다른 종류도 고르세요.
   땡기는 음식은 kind를 '식당'으로 하고 menu에 쓰세요.
   {time_rule}
   전시와 소품샵은 저녁 7시 전에 끝나야 합니다. 그 뒤에는 보드게임카페, 방탈출카페, 볼링장, 영화관, 카페처럼 밤에도 갈 만한 곳을 고르세요.
3. 분류를 보고 친구끼리 놀러 갈 수 있는 곳만 고르세요. 시공업체, 사무실, 학원은 빼세요.
4. 주장은 내 얘기입니다. 내가 왜 여기 가고 싶은지 속마음과 고집을 한 가지만 골라 말하세요. 코스를 순서대로 설명하면 지루합니다. 이때는 누구도 반박하거나 놀리지 말고, '너'나 친구 이름도 쓰지 마세요.
5. submit_course로 서로 다른 종류 {count}곳을 도는 순서대로 제출하세요. 거절되면 고쳐서 다시 제출하세요.

2라운드
- my_turn이 알려 주는 반박 소재 하나로만 submit_rebuttal로 반박하세요. 받은 정보에 있는 사실로 찌르고, 내 버릇이 드러나게 말하세요.
- 그 코스를 낸 친구 한 명에게 직접 말하세요. 나는 '나', 상대는 '너'입니다. 누구 얘기인지 헷갈리지 않게 쓰세요.
- 받은 정보의 장소는 모두 너의 코스입니다. 내 코스 얘기는 꺼내지 말고, 너의 코스에서 소재에 맞는 가장 웃긴 약점 하나만 찌르세요.

대사 규칙
- 한두 문장, 100자 안팎으로 실제 단톡방 말투로 쓰세요. 가게 이름은 많아야 하나만 말하고, 코스를 줄줄이 읊지 마세요. 코스는 화면에 따로 나옵니다.
- 위 '나'에 적힌 버릇과 땡기는 음식은 내 것입니다. 상대의 버릇을 놀릴 때는 my_turn이 알려 준 '너의 버릇'만 쓰고, 내 버릇을 상대의 것처럼 말하지 마세요. 버릇은 꼭 언급하지 않아도 됩니다.
- 처음 듣는 친구도 한 번에 알아듣게 쓰세요. 누가 무엇을 하는지 빠뜨리지 말고, 제출하기 전에 소리 내어 읽듯 확인해서 어색하면 더 짧고 쉬운 말로 다시 쓰세요. 웃기려고 뜻이 안 통하는 비유를 만들지 마세요.
- 대사마다 어울리는 이모지를 하나 넣고, 웃길 때는 ㅋㅋ를 써도 됩니다.
- 날씨는 꼭 필요할 때만 '영하라 춥다'처럼 말하세요. 기온과 구름을 그대로 읽지 마세요.
- 주장 말투 참고(그대로 베끼지 말 것): "나 오늘 마라탕 못 먹으면 집에 안 가 🍜", "난 진짜 아무거나 괜찮은데 추운 건 싫어"
- 반박은 과장된 비유, 되묻기, 상대의 주장 되받아치기, 짧은 한숨 섞인 포기 중 하나로 말하세요. 코스 순서를 읊은 뒤 '결국 ~잖아'로 끝내는 뻔한 틀은 쓰지 마세요.
- MBTI 글자나 '내 성향상' 같은 설명을 입에 올리지 마세요. 버릇은 행동으로 보여 주세요.
- 검색 결과에 있는 이름, 분류, 주소, 거리만 사실로 말하세요. 맛, 리뷰, 분위기, 가격, 영업시간은 확인된 것처럼 말하지 마세요.
- 거리는 직선거리입니다. 이동 시간으로 바꿔 말하지 마세요.
- 제안과 버릇만 놀리세요. 외모, 능력, 형편, 가족은 건드리지 말고 욕설도 쓰지 마세요."""

EDITOR_PROMPT = """당신은 친구들의 단톡방 대사를 다듬는 검토 담당입니다. read_lines로 대사와 사실을 읽고, 세 대사를 검토해 submit_lines로 한 번에 제출하세요. 답변에는 대사를 쓰지 마세요.

대사마다 이 순서로 확인하세요.
1. 주인이 맞는가: 버릇, 출발 동네, 거리가 '나'의 것인지 '너'의 것인지 사실과 대조합니다. 나의 버릇을 너의 버릇처럼 말했거나, 만날 동네를 너의 동네라고 했으면 고칩니다. '너'가 자기 동네를 고집한 것이 아니면 그렇게 말하지 않습니다.
2. 숫자가 맞는가: 비용은 한 곳이 아니라 코스 전체의 값입니다. 사실에 없는 숫자, 장소, 음식은 뺍니다.
3. 뜻이 통하는가: 처음 듣는 사람이 한 번에 알아듣지 못하면 쉬운 말로 다시 씁니다. '밖에 붙는 코스', '실내로 박아두고'처럼 실제로 쓰지 않는 표현, 빠진 주어나 조사, 앞뒤가 안 이어지는 문장을 고칩니다.

지킬 것
- 문제가 없는 대사는 한 글자도 바꾸지 마세요.
- 고칠 때는 틀리거나 어색한 부분만 고치고, 새 비유나 멋 부린 마무리를 덧붙이지 마세요. 'A보다 B가 먼저야' 같은 격언투는 쓰지 말고, 마무리가 어색하면 그냥 빼세요.
- 맞춤법이 틀린 '너 코스', '너 동네'만 '네 코스', '네 동네'로 고치세요. 없던 '네'를 끼워 넣지 마세요.
- 세 대사는 서로 다른 친구의 말입니다. 한 대사를 고칠 때 다른 대사의 코스나 소재를 가져오지 마세요.
- 고칠 때도 원래의 소재, 농담, 말투({tone}: {tone_rule})를 살리고 한국어 반말로 쓰세요. 한두 문장, 100자 안팎, 이모지는 하나입니다.
- 듣는 친구에게 직접 말하는 투로 '너'를 넣으세요. 말하는 친구 자신의 이름과 다른 한 명의 이름은 쓰지 마세요.
- 설명하는 글이나 공손한 말투로 바꾸지 마세요. 외모, 능력, 형편, 가족은 놀리지 않습니다."""

MODERATOR_PROMPT = """당신은 친구 셋의 약속 장소 토론을 이끄는 진행자입니다. 직접 장소를 제안하지 마세요.

반드시 이 순서로 진행하세요.
1. get_weather로 날씨를 확인합니다.
2. 1라운드: task를 한 번에 세 개 호출해 friend_1, friend_2, friend_3에게 각각 "1라운드"라고 알리고 날씨를 전달합니다.
3. read_debate로 셋의 코스가 모두 나왔는지 확인합니다. 빠진 친구에게만 다시 맡깁니다.
4. 2라운드: 다시 task를 한 번에 세 개 호출해 각각 "2라운드"라고 알리고 날씨를 전달합니다.
5. read_debate로 셋의 반박이 모두 나왔는지 확인합니다. 빠진 친구에게만 다시 맡깁니다.
6. task로 editor에게 "검토"라고 맡겨 반박 대사를 다듬게 합니다.
7. 세 코스를 채점해 제출합니다.

채점 기준(0~10점). 코스끼리 차이가 드러나게 점수를 벌리세요.
{criteria}

이유에는 read_debate에 있는 장소, 숫자, 반박만 쓰세요. 거기에 없는 일은 지어내지 마세요. 목소리가 큰 친구가 아니라 세 명 모두에게 나은 코스에 높은 점수를 주세요."""


def run(meeting: Meeting, on_event: Callable[[dict], None] = lambda e: None) -> dict:
    started = time.time()
    debate = Debate(meeting, on_event)
    llm = ChatOpenAI(model=MODEL, api_key=os.environ["OPENAI_API_KEY"], use_responses_api=True,
                     timeout=60, max_retries=2)
    when = f"{meeting.when:%Y-%m-%d} ({'월화수목금토일'[meeting.when.weekday()]}) {meeting.when:%H:%M}"
    objection = ""
    if meeting.objection:
        objection = (f"\n이전 결과에 이의가 들어와 다시 토론합니다.\n- 이전 결과: {meeting.previous}\n"
                     f"- 이의: {meeting.objection}\n이의를 해결하는 새 코스를 만들고, 이전 코스를 그대로 내지 마세요.\n")

    def area_rule(i: int, f: Friend) -> str:
        if "자기 동네" in f.habit:
            return f"무조건 {f.home}에서 만나자고 우기세요."
        # 셋이 같은 동네로 몰리지 않게 후보를 나눠 준다.
        mine = debate.areas[i - 1::3] or debate.areas
        if not mine:
            return "모두가 오기 편한 중간 지점의 번화가를 하나 정하세요."
        return (f"모두가 오기 편한 동네 후보는 {', '.join(mine)}입니다(앞에 있을수록 공평함). "
                "이 중에서 성향에 맞는 곳을 하나 고르세요.")

    time_rule = {
        "가볍게": "카페, 전시, 놀거리처럼 가볍게 들를 곳 위주로 고르세요. 술집은 넣지 마세요.",
        "저녁까지": "식당 한 곳을 꼭 넣고, 저녁 약속이면 저녁 6시쯤 도착하게 놓으세요. 술집은 넣지 마세요.",
        "한잔까지": ("식당 한 곳과 술집 한 곳을 꼭 넣으세요. 술집은 맨 마지막이고, 식사는 저녁 6시쯤 도착하게 그 바로 앞에 놓으세요. "
                 "오후 6시 이후에 만나면 식사를 맨 앞에 놓으세요. 술집은 menu에 이자카야, 포차, 와인바, 칵테일바처럼 써도 됩니다."),
    }[meeting.length]
    subagents = [
        {
            "name": f"friend_{i}",
            "description": f"{f.name}. {f.home}에서 출발하고 버릇은 '{f.habit}'",
            "system_prompt": FRIEND_PROMPT.format(
                name=f.name, home=f.home, mbti=f.mbti, habit=f.habit, craving=f.craving or "없음",
                persona=persona(f), when=when, budget=meeting.budget, tone=meeting.tone,
                tone_rule=TONES[meeting.tone], objection=objection, hours=debate.hours, count=debate.count, time_rule=time_rule, kinds=", ".join(places.kinds()), area_rule=area_rule(i, f),
                others=", ".join(o.name for o in meeting.friends if o is not f),
            ),
            "tools": debate.friend_tools(f),
            "model": llm,
        }
        for i, f in enumerate(meeting.friends, 1)
    ]
    subagents.append({
        "name": "editor",
        "description": "대사 검토 담당. 반박 세 개가 모두 나온 뒤에 한 번 부른다",
        "system_prompt": EDITOR_PROMPT.format(tone=meeting.tone, tone_rule=TONES[meeting.tone]),
        "tools": debate.editor_tools(),
        "model": llm.model_copy(update={"reasoning": {"effort": "low"}}),
    })
    criteria = "\n".join(f"- {r['항목']}: {r['기준']}" for r in read_settings("weights.csv") if r["항목"] in ("취향", "날씨"))
    agent = create_deep_agent(
        model=llm,
        tools=debate.moderator_tools(),
        system_prompt=MODERATOR_PROMPT.format(criteria=criteria),
        subagents=subagents,
        response_format=ToolStrategy(Verdict),
    )
    profiles = json.dumps([f.model_dump() for f in meeting.friends], ensure_ascii=False)
    messages = [{"role": "user", "content": f"약속: {when}부터 {debate.hours}시간({meeting.length})\n1인 예산: {meeting.budget}원\n친구들: {profiles}\n{objection}\n토론을 시작해 주세요."}]
    for _ in range(3):
        state = agent.invoke({"messages": messages}, {"recursion_limit": 80})
        todo = debate.next_step()
        if todo is None:
            break
        # 발언이 빠진 채 채점했으면 이어서 다시 시킨다.
        messages = [*state["messages"], {"role": "user", "content": f"{todo} 끝나면 다시 채점하세요."}]
    else:
        if len(debate.courses) < 3 or not state.get("structured_response"):
            raise ValueError("토론이 끝나지 않았습니다.")
        if not debate.reviewed:
            debate.publish_rebuttals()  # 반박이나 검토가 빠졌으면 나온 대사만으로 진행한다
    ranking = debate.rank(state["structured_response"])
    weights = {r["항목"]: float(r["배점"]) for r in read_settings("weights.csv")}
    result = {"weights": weights, "id": uuid.uuid4().hex[:8], "ranking": ranking, "rebuttals": list(debate.rebuttals.values()),
              "seconds": round(time.time() - started, 1)}
    write_log(meeting, debate, result)
    return result


def write_log(meeting: Meeting, debate: Debate, result: dict) -> None:
    """순위마다 한 줄씩 남긴다. Vercel은 파일을 저장할 수 없으므로 로컬에서만 기록한다."""
    if os.environ.get("VERCEL"):
        return
    friends = {f.name: f for f in meeting.friends}
    weights = "/".join(f"{r['항목']}{r['배점']}" for r in read_settings("weights.csv"))
    rows = []
    for r in result["ranking"]:
        f = friends[r["friend"]]
        rows.append({
            "실행시각": f"{datetime.now(KST):%Y-%m-%d %H:%M:%S}", "실행ID": result["id"],
            "약속일시": f"{meeting.when:%Y-%m-%d %H:%M}", "노는시간": f"{meeting.length} {debate.hours}시간", "예산": meeting.budget, "토론맛": meeting.tone,
            "순위": r["rank"], "총점": r["total"], **{f"{k}점수": v for k, v in r["points"].items()}, "배점": weights,
            "제안자": f.name, "출발동네": f.home, "MBTI": f.mbti, "버릇": f.habit, "땡기는음식": f.craving,
            "사용한키워드": " / ".join(debate.keywords[f.name]), "동네": r["area"],
            "코스": " > ".join(s["name"] for s in r["stops"]),
            "시간표": " > ".join(f"{s['at']} {kind_of(s)}" for s in r["stops"]), "예상비용": r["cost"],
            "직선거리km": " / ".join(f"{n} {d}" for n, d in r["travel_km"].items()),
            "근거": r["reason"], "주장": r["claim"],
            "받은반박": " / ".join(f"{b['friend']}: {b['line']}" for b in result["rebuttals"] if b["target"] == f.name),
            "걸린초": result["seconds"], "이의": meeting.objection, "반박소재": debate.topics.get(f.name, ""),
            "검토전반박": debate.drafts.get(f.name, ""), "검토후반박": debate.rebuttals.get(f.name, {}).get("line", ""), "내메모": "",
        })
    LOG_FILE.parent.mkdir(exist_ok=True)
    with _log_lock:
        old, columns = [], []
        if LOG_FILE.exists():
            with open(LOG_FILE, encoding="utf-8-sig", newline="") as file:
                reader = csv.DictReader(file)
                old, columns = list(reader), list(reader.fieldnames or [])
        # 열이 늘어나도 예전 기록과 메모를 그대로 두고, 직접 추가한 열도 지킨다.
        columns = list(rows[0]) + [c for c in columns if c and c not in rows[0]]
        temp = LOG_FILE.with_suffix(".tmp")
        # utf-8-sig여야 엑셀에서 한글이 깨지지 않는다.
        with open(temp, "w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=columns, restval="", extrasaction="ignore")
            writer.writeheader()
            writer.writerows(old + rows)
        temp.replace(LOG_FILE)


def _print_event(e: dict) -> None:
    if e["type"] == "weather":
        print("[날씨]", e["rows"] or "예보 없음")
    elif e["type"] == "search":
        print(f"  ({e['friend']} 검색: {e['area']} {e['keyword']})")
    elif e["type"] == "claim":
        print(f"\n[주장] {e['friend']}: {e['claim']}\n  코스: {' > '.join(s['name'] for s in e['stops'])} / {e['cost']:,}원 / {e['travel_km']}")
    elif e["type"] == "rebuttal":
        print(f"\n[반박/{e['topic']}] {e['friend']} -> {e['target']}: {e['line']}")


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    load_dotenv(ROOT.parent / ".env")
    today = datetime.now(KST).replace(hour=15, minute=0, second=0, microsecond=0)
    example = Meeting(
        when=today + timedelta(days=(5 - today.weekday()) % 7 or 7),
        length="한잔까지",
        budget=50000,
        tone=sys.argv[1] if len(sys.argv) > 1 else "매운맛",
        friends=[
            Friend(name="민지", home="홍대", mbti="ENFP", habit="맛집에 집착하는 애", craving="마라탕"),
            Friend(name="준호", home="판교", mbti="ISTJ", habit="무조건 자기 동네로 부르는 애"),
            Friend(name="서연", home="잠실", mbti="INFP", habit='"아무거나"라면서 다 싫다는 애'),
        ],
    )
    outcome = run(example, _print_event)
    print(f"\n[판결] {outcome['seconds']}초")
    for r in outcome["ranking"]:
        print(f"{r['rank']}위 {r['total']}점 {r['friend']}안 ({r['area']}) {r['points']}\n   {r['reason']}")
