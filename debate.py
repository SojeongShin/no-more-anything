"""'아무거나 금지' 토론 에이전트.

진행자(메인 에이전트)가 친구 셋(하위 에이전트)에게 주장과 반박을 시키고 코스마다 점수를 준다.
반박은 대사 검토 담당(하위 에이전트)이 다듬은 뒤에 화면으로 내보낸다.
순위는 settings/weights.csv의 배점으로 계산하고, 결과를 logs/priorities.csv에 남긴다.

예시 실행: ../.venv/bin/python debate.py [순한맛|중간맛|매운맛]
"""

import collections
import csv
import difflib
import itertools
import json
import math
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
from pydantic import BaseModel, Field

import places
from models import MODEL, PROFILE, make_llm

KST = ZoneInfo("Asia/Seoul")
ROOT = Path(__file__).parent
LOG_FILE = ROOT / "logs" / "priorities.csv"
DETOUR = 1.4  # 중간 지점보다 가장 먼 친구의 거리가 이 배수를 넘는 동네는 거절한다
_log_lock = threading.Lock()
MAX_HOP_KM = 1.5  # 코스 안에서 다음 장소까지 허용하는 직선거리

# 노는 시간(시간). 장소 수는 정하지 않고 시간이 차는 만큼 넣는다
LENGTHS = {"가볍게": 3, "저녁까지": 5, "한잔까지": 6}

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
    PROFILE,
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
    # 음식점은 검색할 때 정한 종류를 따른다. 땡기는 음식은 AI의 판단에 따라 카카오 분류와 다를 수 있다.
    if place.get("kind") in ("식당", "카페", "술집"):
        return "식사" if place["kind"] == "식당" else place["kind"]
    category = place["category"]
    if "술집" in category:
        return "술집"
    if category.startswith("음식점"):
        return "카페" if places.food_kind(category) == "카페" else "식사"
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
# 확인할 수 없는 가게 험담. 실제 가게 이름이 공개되므로 맛, 줄, 서비스, 위생, 후기, 영업 여부를 지어내지 못하게 한다.
# '앉는 맛도 없네'처럼 재미를 뜻하는 맛과, '난 커피 안 땡겨' 같은 내 취향은 막지 않는다.
SMEAR = re.compile(
    r"맛없|노맛|(?<![걷앉도가오노보먹하사]는 )(?<![온을] )맛(?:이|은|도)? ?(?:없|별로|그저)"
    r"|줄(?:이|도|을)? ?(?:서|섰|설|선|길)|웨이팅|대기 ?(?:줄|시간)"
    r"|불친절|서비스[가는도]? ?(?:별로|나쁘|안 ?좋|최악|구리|엉망)|더럽|더러(?:워|운|웠)|지저분|비위생|위생|냄새.{0,3}(?:심하|지독|역하)"
    r"|시끄럽(?!게)|시끄러|좁(?:아|고|은|잖)|바가지|후기|리뷰|평점|별점|소문|문 ?닫|휴무|폐업")


# 문장에서 누구 얘기인지 알려 주는 말. '네 코스'처럼 소유를 뜻하는 말은 뺀다.
SPEAKER = re.compile(
    r"(?<![가-힣])(?:(?P<you>너(?:는|가|도|만|한테는?|한텐)?|넌|네가|니가)|(?P<me>나(?:는|도|만|한테는?|한텐|더러|보고)?|난|내가))"
    r"(?![가-힣])(?! ?(?:때문|보러|만나|있는|사는))")
# 버릇을 놀리는 말. (그 버릇을 가진 친구의 버릇에 들어 있는 낱말, 대사에서 찾을 표현)
TEASES = [
    (("맛집",), r"맛집"),
    (("아무거나", "다 싫"), r"아무거나|다 싫(?:다|어)"),
    (("늦", "지각"), r"지각|30분 ?늦|늦(?:는 애|게 오|게 나오)"),
    (("사진",), r"사진(?!관)(?=.{0,4}(?:챙기|집착|타령|꽂|밖에|부터))"),
]


def about(line: str, position: int) -> str | None:
    """line의 position에 있는 말이 누구 얘기인지. 같은 문장에서 바로 앞에 나온 '너'나 '나'를 따른다."""
    start = max((m.end() for m in re.finditer(r"[.!?]+\s+|\n", line[:position])), default=0)
    found = list(SPEAKER.finditer(line, start, position))
    return found[-1].lastgroup if found else None


def smear_in(line: str, craving: str = "") -> str | None:
    """대사에서 확인할 수 없는 가게 험담을 찾아 그 표현을 돌려준다. 땡기는 음식을 안 판다는 말도 메뉴를 모르므로 막는다."""
    found = SMEAR.search(line)
    if not found and craving:
        found = re.search(re.escape(craving) + r"(?:도|은|는|이|가|조차|을|를)? ?(?:없(?!이)|안 ?팔)", line)
    return found.group() if found else None


EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")

SPARE = 30  # 시간표에서 이만큼 남는 것은 괜찮다


def round5(minutes: float) -> int:
    return round(minutes / 5) * 5


def walks_of(stops) -> list[int]:
    # 실제 길은 직선보다 길어 1.3배로 보고, 분당 67m를 걷는다고 어림한다. 5분 단위로 올린다.
    return [0] + [max(5, math.ceil(places.distance_km(a, b) * 1300 / 67 / 5) * 5) for a, b in zip(stops, stops[1:])]


def time_gap(hours: int, stops: list[dict]) -> int:
    """코스가 노는 시간보다 길면 넘치는 분(양수), 짧으면 남는 분(음수), 맞으면 0."""
    stays, table = [], places.kinds()
    for p in stops:
        stays.append(table[p["kind"]]["stay"])
    room = hours * 60 - sum(walks_of(stops))
    if sum(low for low, _ in stays) > room:
        return sum(low for low, _ in stays) - room
    return min(0, sum(high for _, high in stays) + SPARE - room)


def timetables(start: datetime, hours: int, stops: list[dict]):
    """장소마다 도착 시각(at), 머무는 시간(minutes), 걷는 시간(walk)을 정한 시간표 후보를 고른 것부터 내놓는다.

    종류마다 최소~최대 시간이 있다. 남는 시간을 앞쪽과 뒤쪽 장소에 나눠 주는 비율만 바꿔 본다.
    """
    table, walks = places.kinds(), walks_of(stops)
    lows = [table[p["kind"]]["stay"][0] for p in stops]
    caps = [table[p["kind"]]["stay"][1] - low for p, low in zip(stops, lows)]
    spare = max(0, min(hours * 60 - sum(walks) - sum(lows), sum(caps)))

    def give(caps: list[int], amount: int) -> list[int]:
        out, left, cap_left = [], amount, sum(caps)
        for cap in caps:
            x = min(cap, left, round5(left * cap / cap_left)) if cap_left else 0
            out.append(x)
            left, cap_left = left - x, cap_left - cap
        return out

    options = []
    for cut in range(1, len(stops) + 1):
        front, back = sum(caps[:cut]), sum(caps[cut:])
        for x in range(max(0, spare - back), min(front, spare) + 1, 5):
            even = spare * front / sum(caps) if sum(caps) else 0
            options.append((abs(x - even), cut, x))
    for _, cut, x in sorted(options):
        extra = give(caps[:cut], x) + give(caps[cut:], spare - x)
        rows, now = [], start
        for walk, low, more in zip(walks, lows, extra):
            now += timedelta(minutes=walk)
            rows.append({"at": now, "minutes": low + more, "walk": walk})
            now += timedelta(minutes=low + more)
        yield rows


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


def fix_spelling(line: str) -> str:
    return re.sub(r"(?<![가-힣])너 (코스|동네|쪽|취향)", r"네 \1", line)


def won(n: int) -> str:
    """47000 -> 4만 7천 원"""
    parts = ([f"{n // 10000}만"] if n >= 10000 else []) + ([f"{n % 10000 // 1000}천"] if n % 10000 >= 1000 else [])
    return " ".join(parts) + " 원" if parts and n % 1000 == 0 else f"{n:,}원"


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


USUAL_COST = {"카페": 7000, "식당": 15000, "술집": 20000}  # 땡기는 음식을 코드가 후보에 넣을 때 쓰는 1인 어림값
LEAST_COST = {"카페": 4000, "식사": 8000, "술집": 15000}  # AI가 이보다 싸게 적으면 올린다
CRAVING = "땡기는 음식"  # search_places에서 친구 카드에 적은 음식을 찾을 때 쓰는 종류


class Debate:
    """토론 한 판의 상태. 도구가 여기에 기록하고, 최종 결과도 여기서 만든다."""

    def __init__(self, meeting: Meeting, on_event: Callable[[dict], None]):
        self.meeting, self.on_event = meeting, on_event
        self.found: dict[str, dict[str, dict]] = {f.name: {} for f in meeting.friends}  # 친구마다 찾은 장소. 같은 곳도 친구에 따라 종류가 다를 수 있다
        self.plans: dict[str, dict] = {}  # 확정했지만 아직 주장을 쓰지 않은 코스
        self.courses: dict[str, dict] = {}
        self.rebuttals: dict[str, dict] = {}
        self.drafts: dict[str, str] = {}  # 검토 전 반박
        self.reviewed = False
        self.review_tries = 0
        self.claim_rejected = {f.name: 0 for f in meeting.friends}
        self.asked = 0  # 빠진 반박을 맡기라고 안내한 횟수. 첫 요청도 센다
        self.rejected = {f.name: 0 for f in meeting.friends}  # 반박이 거절된 횟수
        self.weather: list[dict] = []
        self.topics: dict[str, str] = {}
        self.topic_lock = threading.Lock()  # 친구 셋이 동시에 물어본다
        self.keywords: dict[str, list[str]] = {f.name: [] for f in meeting.friends}
        self.craved: dict[str, dict[str, None]] = {f.name: {} for f in meeting.friends}  # 땡기는 음식을 파는 곳의 id. 후기 글이 많은 순서
        self.craving_category: dict[str, str] = {}  # AI가 판단한 땡기는 음식의 카카오 분류. '술집 > 일본식주점'처럼 적는다
        self.craving_asked: set[str] = set()  # 땡기는 음식을 빠뜨려 한 번 돌려보낸 친구
        self.hours = LENGTHS[meeting.length]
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

    def area_problem(self, friend: Friend, center: dict) -> str | None:
        if "자기 동네" in friend.habit:
            return None
        far = max(self.travel(center).values())
        if far > self.limit_km + 1:
            return f"가장 먼 친구가 {far}km를 와야 합니다. 받은 동네 후보 중에서 고르세요."
        for name, plan in list(self.plans.items()):
            if name != friend.name and places.distance_km(plan["stops"][0], center) < 1:
                return f"{name}이(가) 이미 이 동네를 골랐습니다. 받은 후보 중 다른 동네로 바꾸세요."
        return None

    def best_plan(self, chosen: list[dict], costs: dict[str, int], craved: set[str] = frozenset()) -> tuple[list[dict], list[dict]] | None:
        """땡기는 음식(craved)과 앞에 적은 곳을 우선 넣어 시간, 예산, 끼니때, 걷는 거리를 모두 지키는 코스를 찾는다."""
        need = {"가볍게": set(), "저녁까지": {"식사"}, "한잔까지": {"식사", "술집"}}[self.meeting.length]
        loose = None
        sets = [c for n in range(2, min(6, len(chosen)) + 1) for c in itertools.combinations(range(len(chosen)), n)]
        for picked in sorted(sets, key=lambda c: (not any(chosen[i]["id"] in craved for i in c), c)):
            stops = [chosen[i] for i in picked]
            kinds, types = [kind_of(p) for p in stops], [type_of(p) for p in stops]
            if (len(set(types)) < len(types) or not need <= set(kinds) or ("술집" in kinds and "술집" not in need)
                    or sum(costs[p["id"]] for p in stops) > self.meeting.budget):
                continue
            for order in itertools.permutations(stops):
                if any(kind_of(p) == "술집" for p in order[:-1]) or time_gap(self.hours, order):
                    continue
                if max(places.distance_km(a, b) for a, b in zip(order, order[1:])) > MAX_HOP_KM:
                    continue
                if rows := self.schedule(list(order)):
                    return list(order), rows
                loose = loose or list(order)
        # 만나는 시간 때문에 끼니때를 도저히 맞출 수 없으면 시간만 맞는 코스를 쓴다.
        if loose and not self.meal_possible():
            return loose, next(timetables(self.meeting.when, self.hours, loose))
        return None

    def plan_advice(self, chosen: list[dict], costs: dict[str, int]) -> str:
        """맞는 조합이 없을 때 어떤 후보를 더 내야 하는지 알려 준다."""
        kinds = [kind_of(p) for p in chosen]
        tips = []
        if self.meeting.length != "가볍게" and "식사" not in kinds:
            tips.append("식당을 넣으세요.")
        if self.meeting.length == "한잔까지" and "술집" not in kinds:
            tips.append("술집을 넣으세요.")
        must = sum(min((costs[p["id"]] for p in chosen if kind_of(p) == k), default=0) for k in ("식사", "술집"))
        if must > self.meeting.budget * 0.8:
            tips.append(f"밥과 술에만 {must}원이 들어 예산 {self.meeting.budget}원에 맞지 않습니다. 더 싼 식당이나 술집으로 바꾸세요.")
        elif self.meeting.budget:
            tips.append(f"밥과 술을 빼면 {self.meeting.budget - must}원이 남습니다. 무료이거나 싼 곳(서점, 공원, 전시, 사진관, 카페)을 더 넣으세요.")
        tips.append(f"서로 다른 종류의 후보를 6~7곳으로 늘리세요. 모두 '중심에서(m)'가 700 이하면 좋습니다. 지금 종류: {', '.join(p['kind'] for p in chosen)}.")
        return "시간과 예산에 맞는 조합이 없습니다. " + " ".join(tips)

    def claim_task(self, friend: Friend) -> str:
        """확정된 코스에서 말할 거리 하나를 골라 준다."""
        plan = self.plans[friend.name]
        stops = plan["stops"]
        best = next(p for p in stops if p["id"] == plan["favorite"])
        meal = next((p for p in stops if kind_of(p) == "식사"), None)
        wish = {
            "카페": "카페에서 수다 떨고 싶다", "식당": f"{best['name']}에서 밥을 먹고 싶다", "술집": "마지막에 한잔하고 싶다", "전시": "전시를 보고 싶다",
            "영화관": "영화를 보고 싶다", "소품샵": "소품샵을 구경하고 싶다", "서점": "서점을 구경하고 싶다", "공방": "공방에서 뭔가 만들어 보고 싶다",
            "사진관": "같이 사진을 찍고 싶다", "시장": "시장을 구경하고 싶다", "공원": "공원에서 산책하고 싶다", "테마거리": "거리를 구경하고 싶다",
        }.get(best["kind"], f"{best['kind']}에 가서 놀고 싶다")
        if "자기 동네" in friend.habit:
            wish = f"{plan['area']}에서 만나고 싶다. 우리 집에서 가깝고 익숙하다"
        elif "늦는" in friend.habit:
            wish = f"처음에 {stops[0]['name']}에서 만나고 싶다. 내가 늦어도 안에서 기다릴 수 있다"
        elif any(p["id"] in self.craved[friend.name] for p in stops):
            wish = f"{friend.craving} 땡긴다"
        elif meal and "맛집" in friend.habit:
            wish = f"{meal['name']}에서 밥을 먹고 싶다"
        return ("코스가 정해졌습니다. 이제 submit_claim으로 주장을 보내세요.\n"
                f"할 말: {wish}\n이 뜻을 친구들에게 카톡하듯 말하고, 왜 그런지 내 성향에 맞는 마음을 한마디 붙이세요. "
                "다른 장소나 순서, 시간, 예산은 말하지 마세요.")

    def schedule(self, stops: list[dict]) -> list[dict] | None:
        """끼니때와 닫는 시간을 모두 지키는 시간표. 없으면 None."""
        if time_gap(self.hours, stops):
            return None
        return next((rows for rows in timetables(self.meeting.when, self.hours, stops)
                     if self.meal_on_time(stops, rows) and shops_open(stops, rows)), None)

    def meal_possible(self) -> bool:
        start = self.meeting.when.hour + self.meeting.when.minute / 60
        last = start + self.hours - (3.5 if self.meeting.length == "한잔까지" else 1.5)
        return any(start <= b and last >= a for a, b in ((11, 14), (17, 20.5)))

    def meal_on_time(self, stops, rows: list[dict]) -> bool:
        if self.meeting.length == "가볍게":
            return True
        for p, r in zip(stops, rows):
            hour = (r["at"] - self.meeting.when.replace(hour=0, minute=0)).total_seconds() / 3600
            if kind_of(p) == "식사" and not (11 <= hour <= 14 or 17 <= hour <= 20.5):
                return False
            if kind_of(p) == "술집" and 5 < hour < 17:
                return False
        return True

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

        def search_places(area: str, kind: str, menu: str = "", food_category: str = "", radius_m: int = 1000) -> str:
            """동네(area) 주변에서 분류가 kind인 실제 장소를 찾는다. kind는 정해진 종류 중 하나이거나 '땡기는 음식'. menu는 식당을 찾을 때만 쓰는 음식 이름. food_category는 땡기는 음식을 찾을 때만 쓰는 카카오 분류 '대분류 > 소분류'."""
            kind, menu = kind.strip(), menu.strip()[:30]
            craving = friend.craving.strip()
            if kind == CRAVING and not craving:
                return "땡기는 음식을 적지 않았습니다. 다른 종류를 찾으세요."
            if kind != CRAVING and kind not in places.kinds():
                return f"없는 종류입니다. 이 중에서 고르세요: {', '.join(places.kinds())}"
            if kind == CRAVING and me not in self.craving_category:
                if food_category.split(">")[0].strip() not in places.FOOD_GROUPS:
                    return (f"food_category에 {craving}을(를) 보통 먹으러 가는 곳의 카카오 분류를 '대분류 > 소분류'로 적어 다시 찾으세요. "
                            f"대분류는 이 중 하나입니다: {', '.join(places.FOOD_GROUPS)}")
                self.craving_category[me] = food_category.strip()[:40]
            # 술집은 늘 분류 전체에서 찾는다. 한 가지 술집만 나오지 않게 한다.
            if kind != "식당" or menu in ("없음", "아무거나", "식당"):
                menu = ""
            try:
                center = places.find_area(area[:30])
                if center is None:
                    return "동네를 찾지 못했습니다. 근처 역 이름으로 다시 찾으세요."
                if problem := self.area_problem(friend, center):
                    return problem
                radius_m = max(300, min(radius_m, 3000))
                if kind == CRAVING:
                    rows = places.search_craving(center, craving, radius_m)
                    if rows and not (rows := self.sort_craving(me, rows)):
                        self.craving_asked.add(me)
                        return f"{craving}은(는) 술집에만 있는데 이번 약속은 술집에 가지 않습니다. 다른 종류로 코스를 짜세요."
                    self.craved[me].update(dict.fromkeys(p["id"] for p in rows))
                else:
                    rows = places.search(center, kind, radius_m, menu)
                    # 땡기는 음식으로 이미 찾은 곳은 AI가 판단한 종류를 그대로 둔다.
                    rows = [p for p in rows if p["id"] not in self.craved[me]]
            except httpx.HTTPError:
                return "장소 검색에 실패했습니다. 다시 시도하세요."
            keyword = craving if kind == CRAVING else menu or kind
            self.keywords[me].append(f"{area} {keyword}" + (f"({self.craving_category[me]})" if kind == CRAVING else ""))
            self.on_event({"type": "search", "friend": me, "area": area, "keyword": keyword})
            if not rows:
                return "이 근처에는 없습니다. radius_m을 2000으로 넓히거나 다른 종류로 찾으세요."
            self.found[me].update({p["id"]: p for p in rows})
            return json.dumps(
                [{"id": p["id"], "이름": p["name"], "종류": p["kind"], "분류": p["category"], "주소": p["address"], "머무는 분": "~".join(map(str, dict.fromkeys(places.kinds()[p["kind"]]["stay"]))),
                  "중심에서(m)": round(places.distance_km(center, p) * 1000)} for p in rows[:10]],
                ensure_ascii=False,
            )

        def submit_course(area: str, candidates: list[StopInput]) -> str:
            """1라운드. 가고 싶은 후보를 마음에 드는 순서로 4~7곳 낸다. 시간, 예산, 끼니때에 맞는 조합과 순서는 자동으로 정해진다."""
            if me in self.plans:
                return self.claim_task(friend)
            costs = {c.place_id: c.cost for c in candidates}
            chosen = [self.found[me].get(i) for i in list(costs)[:7]]
            if None in chosen or not chosen:
                return "검색 결과에 없는 id가 있습니다. search_places의 id만 쓰세요."
            center = places.find_area(area[:30])
            if center is None:
                return "동네를 찾지 못했습니다. search_places에 쓴 동네 이름을 그대로 쓰세요."
            if problem := self.area_problem(friend, center):
                return problem
            chosen = [p for p in chosen if places.distance_km(center, p) <= 3]
            # 이 동네에서 찾은 땡기는 음식은 빼먹어도 넣어 준다.
            near = [p for i in self.craved[me] if places.distance_km(center, p := self.found[me][i]) <= 1.5]
            if friend.craving.strip() and me not in self.craving_asked and not near:
                self.craving_asked.add(me)
                return f"이 동네에서 땡기는 음식({friend.craving})을 아직 찾지 않았습니다. search_places에서 kind를 '{CRAVING}'으로 먼저 찾으세요."
            ids = {p["id"] for p in chosen}
            extra = [p for p in near[:4] if p["id"] not in ids][:max(0, 3 - len(ids & set(self.craved[me])))]
            costs = {p["id"]: USUAL_COST[p["kind"]] for p in extra} | costs
            chosen = extra + chosen
            # 예산이 빠듯하면 조합이 아예 없어지므로 그대로 둔다.
            if self.meeting.budget >= 30000:
                costs |= {p["id"]: max(costs[p["id"]], LEAST_COST.get(kind_of(p), 0)) for p in chosen}
            plan = self.best_plan(chosen, costs, self.craved[me])
            if plan and near and me not in self.craving_asked and not any(p["id"] in self.craved[me] for p in plan[0]):
                self.craving_asked.add(me)
                return f"땡기는 음식({friend.craving})을 넣으면 시간이나 예산이 맞지 않습니다. 무료이거나 짧게 들르는 후보를 더 넣어 다시 내세요."
            if plan is None:
                return self.plan_advice(chosen, costs)
            stops, rows = plan
            self.plans[me] = {
                "friend": me, "area": area, "cost": sum(costs[p["id"]] for p in stops), "travel_km": self.travel(stops[0]),
                "favorite": min(stops, key=lambda p: list(costs).index(p["id"]))["id"],
                "stops": [{**p, "cost": costs[p["id"]], **r, "at": f"{r['at']:%H:%M}"} for p, r in zip(stops, rows)],
            }
            return self.claim_task(friend)

        def submit_claim(claim: str) -> str:
            """1라운드. 확정된 코스에 대한 내 주장을 단톡방에 보낸다."""
            if me not in self.plans:
                return "먼저 submit_course로 코스를 정하세요."
            if me in self.courses:
                return "이미 제출했습니다. 여기서 끝내세요."
            claim = claim.strip()
            problem = self.line_problem(me, claim) or self.claim_problem(claim, self.plans[me]["stops"])
            if YOU.search(claim) or any(n != me and len(n) > 1 and n in claim for n in self.homes):
                problem = "주장은 내 얘기입니다. '너', '네', 친구 이름을 빼고 내가 하고 싶은 것을 말하세요."
            if (friend.craving.strip() and friend.craving.strip() in claim and re.search(r"부터|먼저|시작", claim)
                    and self.plans[me]["stops"][0]["id"] not in self.craved[me]):
                problem = f"{friend.craving}은(는) 처음에 가는 곳이 아닙니다. '부터', '먼저', '시작' 같은 말을 빼고 다시 쓰세요."
            # 두 번까지만 돌려보낸다. 대사 때문에 토론이 멈추면 안 된다.
            if problem and self.claim_rejected[me] < 2:
                self.claim_rejected[me] += 1
                return problem
            self.courses[me] = {**self.plans[me], "claim": claim}
            self.on_event({"type": "claim", **self.courses[me]})
            return "제출했습니다. 여기서 끝내세요."

        def my_turn() -> str:
            """지금 내가 할 일을 확인한다. 맨 먼저 호출한다."""
            if me not in self.plans:
                return "지금 할 일은 코스 정하기입니다. search_places로 찾고 submit_course로 후보를 내세요."
            if me not in self.courses:
                return self.claim_task(friend)
            if len(self.courses) < 3:
                return "다른 친구가 아직 코스를 내지 않았습니다. 여기서 끝내세요."
            if me in self.rebuttals:
                return "할 일을 모두 마쳤습니다. 여기서 끝내세요."
            topic = self.topic_for(me)
            weak = self.weaknesses(me, topic) or [
                {"상대": n, "약점": f"네 코스는 {c['stops'][0]['name']}에서 시작한다. 나는 다른 데서 시작하고 싶다."}
                for n, c in self.courses.items() if n != me]
            return (f"지금 할 일은 반박입니다. 소재는 '{topic}'입니다. 아래에서 하나를 골라, 그 약점의 뜻을 그대로 친구에게 말하듯 바꿔 submit_rebuttal로 내세요. "
                    "약점에 없는 숫자나 사실은 덧붙이지 마세요.\n" + json.dumps([{"상대": w["상대"], "약점": w["약점"]} for w in weak], ensure_ascii=False))

        def submit_rebuttal(target: str, line: str) -> str:
            """2라운드. target(친구 이름)의 코스를 반박하는 대사를 낸다."""
            line = fix_spelling(line)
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

        return [my_turn, search_places, submit_course, submit_claim, submit_rebuttal]

    def swap_in(self, me: str, target: str, line: str) -> str | None:
        """내 버릇, 거리, 땡기는 음식을 상대의 것처럼(또는 거꾸로) 말했으면 고칠 점을 돌려준다."""
        habit = next(f.habit for f in self.meeting.friends if f.name == target)
        for owners, pattern in TEASES:
            if any(w in habit for w in owners):
                continue
            for m in re.finditer(pattern, line):
                who = about(line, m.start())
                blamed = who == "you" or re.search(r"(?<![가-힣])(?:네|너의|니) ?$", line[:m.start()])
                if blamed or (who is None and re.match(r".{0,3}(?:라면서|라더니|해 ?놓고|집착|타령|고집)", line[m.end():])):
                    return f"'{m.group()}'은(는) {target}의 버릇이 아닙니다. {target}의 버릇은 '{habit}'입니다. 그 말을 빼고 다시 쓰세요."
        mine, yours = self.courses[target]["travel_km"][me], self.courses[target]["travel_km"][target]
        for m in re.finditer(r"(\d+(?:\.\d+)?) ?(?:km|킬로)", line):
            # '너 거기까지 13.9km나 가자고?'는 내가 가는 거리를 말한 것이다.
            if re.match(r".{0,12}(?:가자|오라|부르|불러)", line[m.end():]) or re.search(r"우리[가-힣]* ?$", line[:m.start()]):
                continue
            if mine != yours and (about(line, m.start()), float(m.group(1))) in (("you", mine), ("me", yours)):
                return f"거리의 주인이 바뀌었습니다. 나는 {mine}km, 너는 {yours}km입니다."
        craving, theirs = self.craving_of(me), self.craving_of(target)
        if craving and craving in line and craving != theirs:
            if any(about(line, m.start()) == "you" for m in re.finditer(r"(?<!안 )(?:땡기|땡긴|땡겨|먹고 싶)", line)):
                return f"{craving}이(가) 땡기는 사람은 {target}이(가) 아니라 나입니다. '내가 땡기는'으로 바꾸세요."
        return None

    def craving_of(self, name: str) -> str:
        return next(f.craving for f in self.meeting.friends if f.name == name).strip()

    def rebuttal_problem(self, me: str, target: str, line: str) -> str | None:
        if problem := self.line_problem(me, line):
            return problem
        third = next(n for n in self.homes if n not in (me, target))
        if not YOU.search(line) and target not in line:
            return f"{target}에게 직접 말하듯 '너'를 넣어 다시 쓰세요."
        if len(third) > 1 and third in line:
            return f"지금은 {target}에게만 말하세요. {third} 얘기는 빼세요."
        facts = [w["약점"] for w in self.weaknesses(me, self.topic_for(me)) if w["상대"] == target]
        if not facts and self.weaknesses(me, self.topic_for(me)):
            return "my_turn에서 받은 '상대' 중에서 고르세요."
        if facts and (wrong := set(re.findall(r"\d+(?:\.\d+)?", line)) - set(re.findall(r"\d+(?:\.\d+)?", " ".join(facts)))):
            return f"약점에 없는 숫자({', '.join(sorted(wrong))})가 들어갔습니다. 약점에 적힌 대로 쓰세요: {facts[0]}"
        if smear := smear_in(line, self.craving_of(me)):
            return f"'{smear}'은(는) 확인할 수 없는 가게 이야기입니다. 가게를 깎아내리는 말을 빼고, 받은 약점이나 내 취향만 말하세요."
        if swap := self.swap_in(me, target, line):
            return swap
        if self.topic_for(me) == "거리" and re.search(r"걷|걸어", line):
            return "걸어서 오는 거리가 아닙니다. 걷는다는 말을 빼고 다시 쓰세요."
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

    @staticmethod
    def claim_problem(claim: str, stops: list[dict]) -> str | None:
        """주장이 코스와 맞는지 본다."""
        said = [w for w in ("전시|미술관", "서점|책방", "카페(?!인)|커피|디저트", "밥|식사", "보드게임|방탈출|볼링|오락실|노래방",
                            "이자카야|술|한잔|와인|포차", "공원|산책", "소품", "공방", "영화") if re.search(w, claim)]
        if len(claim) < 15:
            return "너무 짧습니다. 왜 땡기는지 한마디를 붙여 자연스럽게 쓰세요."
        if len(said) > 1:
            return "여러 곳을 늘어놓았습니다. 제일 하고 싶은 것 하나와 그게 땡기는 마음만 말하세요."
        if re.search(r"왜냐|이유[는?]|\d+시간|예산|코스|동선|비용", claim + " "):
            return "보고서 같습니다. '왜냐하면', '이유는', 시간, 예산, 코스 얘기를 빼고 카톡하듯 다시 쓰세요."
        food = any(kind_of(p) == "식사" and (p["name"].split()[0] in claim or re.search(r"밥|먹|식사|탕|국물|뜨끈", claim)) for p in stops)
        if food and re.search(r"부터|먼저|시작|식사하고|먹고 나", claim) and kind_of(stops[0]) != "식사":
            return "밥은 처음에 먹지 않습니다. '부터', '먼저', '시작' 같은 말을 빼고 먹고 싶다는 마음만 쓰세요."
        return None

    def weaknesses(self, me: str, topic: str) -> list[dict]:
        """me가 topic으로 말할 수 있는 다른 코스의 약점. 내 코스에도 있는 약점은 되도록 뺀다."""
        found = self.all_weaknesses(me, topic)
        return [w for w in found if w["떳떳함"]] or found

    def all_weaknesses(self, me: str, topic: str) -> list[dict]:
        """약점을 사실만 담은 문장으로 만든다. '떳떳함'은 내 코스에는 그 약점이 없거나 덜하다는 뜻이다."""
        out = []
        play = {"보드게임카페", "방탈출카페", "볼링장", "노래방", "오락실", "당구장", "공방", "사진관", "만화카페"}
        own = self.courses[me]
        own_meal = next((x for x in own["stops"] if kind_of(x) == "식사"), None)
        own_kinds = {x["kind"] for x in own["stops"]}
        craving = next(f.craving for f in self.meeting.friends if f.name == me).strip()
        temps = [r["기온"] for r in self.weather]
        rain = max((r["강수확률"] or 0 for r in self.weather), default=0)
        for n, c in self.courses.items():
            if n == me:
                continue
            stops, facts = c["stops"], []
            meal = next((x for x in stops if kind_of(x) == "식사"), None)
            moves = len(stops) - 1
            if topic == "거리":
                mine, yours = c["travel_km"][me], c["travel_km"][n]
                if mine >= 5 and mine - yours >= 2:
                    facts.append(f"{c['area']}까지 나는 {mine}km를 가야 하는데 너는 {yours}km만 오면 된다.")
            elif topic == "비용" and self.meeting.budget and c["cost"] >= self.meeting.budget * 0.8:
                left = self.meeting.budget - c["cost"]
                facts.append(f"네 코스는 1인 {won(c['cost'])}이 들어서 예산 {won(self.meeting.budget)}을 "
                             + ("다 쓴다." if left <= 0 else f"거의 다 쓴다. {won(left)}만 남는다."))
            elif topic == "날씨" and temps:
                outside = next((x for x in stops if x["kind"] in ("공원", "시장", "테마거리")), None)
                state = (f"비나 눈이 올 확률이 {rain}%인데" if rain >= 50 else "날이 영하로 추운데" if min(temps) < 0
                         else "날이 추운데" if min(temps) <= 5 else "날이 더운데" if max(temps) >= 29 else "")
                if state and outside:
                    facts.append(f"{state} 네 코스는 야외인 {outside['name']}에 간다.")
                elif state and moves >= 2:
                    facts.append(f"{state} 네 코스는 밖으로 나와서 {moves}번이나 옮겨 다녀야 한다.")
            elif topic == "음식":
                if meal is None:
                    facts.append("네 코스에는 밥 먹는 곳이 없다.")
                elif craving and (fact := self.craving_fact(me, craving, stops)):
                    facts.append(fact)
            elif topic == "장소 종류":
                kinds = [x["kind"] for x in stops]
                rest = [k for k in kinds if k not in ("식당", "술집")]
                if not set(kinds) & play:
                    facts.append(f"네 코스에서 노는 곳은 {', '.join(rest)}뿐이라 셋이 같이 게임하거나 만들면서 놀 거리가 없다.")
                elif "카페" not in kinds and moves >= 2:
                    facts.append("네 코스에는 중간에 쉬면서 수다 떨 카페가 없다.")
            elif topic == "코스 구성":
                if meal and (wait := self.wait_minutes(meal["at"])) >= 120:
                    facts.append(f"{self.meeting.when:%-H}시에 만나는데 밥은 {meal['at']}에야 먹는다. 만나서 {wait // 60}시간 넘게 기다려야 한다.")
                elif moves >= 3:
                    facts.append(f"네 코스는 {self.hours}시간 동안 {len(stops)}곳을 돌아서 한 곳에 느긋하게 있을 수 없다.")
            fair = {
                "거리": True, "음식": any(x["id"] in self.craved[me] for x in own["stops"]) if craving else own_meal is not None,
                "비용": own["cost"] + 3000 <= c["cost"],
                "날씨": len(own["stops"]) < len(stops) or (not own_kinds & {"공원", "시장", "테마거리"} and any(x["kind"] in ("공원", "시장", "테마거리") for x in stops)),
                "장소 종류": bool(own_kinds & play) if not {x["kind"] for x in stops} & play else "카페" in own_kinds,
                "코스 구성": (own_meal is not None and self.wait_minutes(own_meal["at"]) + 30 <= self.wait_minutes(meal["at"])
                          if meal and self.wait_minutes(meal["at"]) >= 120 else len(own["stops"]) < len(stops)),
            }[topic] if topic in TOPICS else True
            out += [{"상대": n, "약점": x, "떳떳함": fair} for x in facts]
        return out

    def sort_craving(self, me: str, rows: list[dict]) -> list[dict]:
        """AI가 판단한 음식 분류가 카카오에서 식당, 카페, 술집 중 어디인지 보고 거기에 맞는 곳을 앞에 놓는다."""
        want = places.food_kind(self.craving_category[me])
        bars = self.meeting.length == "한잔까지"
        if not bars:
            rows = [p for p in rows if p["kind"] != "술집"]
        same = [p for p in rows if p["kind"] == want]
        if want == "술집" and bars:
            # 술안주를 파는 곳이 카카오에는 일식이나 한식으로 적히기도 한다. 이런 곳도 술집으로 보고 뒤에 놓는다.
            return same + [{**p, "kind": want} for p in rows if p["kind"] == "식당"]
        return same or rows

    def craving_fact(self, me: str, craving: str, stops: list[dict]) -> str | None:
        """상대 코스에 내가 땡기는 음식이 없다는 사실. 있거나 비슷한 곳이면 None."""
        mine = [self.found[me][i] for i in self.craved[me]]
        if not mine or any(x["id"] in self.craved[me] or craving in x["name"] + x["category"] for x in stops):
            return None
        want = collections.Counter(p["kind"] for p in mine).most_common(1)[0][0]
        theirs = next((x for x in stops if x["kind"] == want), None)
        if theirs is None:
            return f"내가 땡기는 건 {craving}인데 네 코스에는 {want}{'가' if want == '카페' else '이'} 없다."
        # 이자카야와 일본식주점처럼 분류가 같으면 다른 음식이라고 말할 수 없다.
        if want != "카페" and theirs["category"] in {p["category"] for p in mine}:
            return None
        return f"내가 땡기는 건 {craving}인데 네 코스의 {want}{'는' if want == '카페' else '은'} {theirs['name']}이다."

    def wait_minutes(self, at: str) -> int:
        hour, minute = map(int, at.split(":"))
        return ((hour - self.meeting.when.hour) * 60 + minute - self.meeting.when.minute) % 1440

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
        """반박이 모두 나왔거나, 처음 맡긴 뒤 두 번 다시 시켜도 안 나와서 건너뛰기로 했으면 True."""
        return len(self.rebuttals) == 3 or self.asked > 3

    def publish_rebuttals(self) -> None:
        """검토가 끝난 반박을 화면으로 내보낸다."""
        self.reviewed = True
        for r in self.rebuttals.values():
            r["line"] = self.safe_line(r)
            self.on_event({"type": "rebuttal", **r})

    def safe_line(self, rebuttal: dict) -> str:
        """여러 번 돌려보내도 남은 가게 험담이나 주인이 바뀐 말은 그 문장만 지운다. 남는 말이 없으면 약점을 그대로 쓴다."""
        me, target, line = rebuttal["friend"], rebuttal["target"], rebuttal["line"]

        def wrong(text: str) -> bool:
            return bool(smear_in(text, self.craving_of(me)) or self.swap_in(me, target, text))

        if not wrong(line):
            return line
        kept = " ".join(s for s in re.split(r"(?<=[.!?])\s+", line) if not wrong(s))
        if YOU.search(kept):
            return kept
        facts = [w["약점"] for w in self.weaknesses(me, rebuttal["topic"]) if w["상대"] == target]
        return facts[0] if facts else "네 코스보다 내 코스가 더 끌려."

    def editor_tools(self) -> list:
        def read_lines() -> str:
            """검토할 반박 대사와 사실을 읽는다. 맨 먼저 호출한다."""
            if not self.rebuttals_done():
                return "반박이 아직 모두 나오지 않았습니다. 여기서 끝내세요."
            if self.reviewed:
                return "이미 검토했습니다. 여기서 끝내세요."
            rows = [
                {"말하는 친구(나)": r["friend"], "듣는 친구(너)": r["target"], "소재": r["topic"], "대사": r["line"],
                 "약점": [w["약점"] for w in self.weaknesses(r["friend"], r["topic"]) if w["상대"] == r["target"]]}
                for r in self.rebuttals.values()
            ]
            return json.dumps(rows, ensure_ascii=False)

        def submit_lines(lines: list[Fix]) -> str:
            """검토를 마친 반박을 한 번에 낸다."""
            if not self.rebuttals_done() or self.reviewed:
                return "지금은 검토할 대사가 없습니다. 여기서 끝내세요."
            self.review_tries += 1
            fixed = {x.friend: fix_spelling(x.line.strip()) for x in lines if x.friend in self.rebuttals}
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
                    usable = [t for t in topics_of(f) if self.topic_works(f.name, t)] or [t for t in TOPICS if self.topic_works(f.name, t)]
                    options.append(usable or [t for t in TOPICS if self.weaknesses(f.name, t)] or ["코스 구성"])
                picks = list(itertools.product(*options))
                most = max(len(set(p)) for p in picks)
                pick = random.choice([p for p in picks if len(set(p)) == most])
                self.topics = {f.name: t for f, t in zip(self.meeting.friends, pick)}
            return self.topics[me]

    def topic_works(self, me: str, topic: str) -> bool:
        """사실로 뒷받침할 약점이 있고, 내 코스는 그 점에서 떳떳한 소재만 쓴다."""
        return any(w["떳떳함"] for w in self.all_weaknesses(me, topic))

    def courses_text(self) -> str:
        cravings = {f.name: f.craving.strip() for f in self.meeting.friends}

        def craving_in(c: dict) -> str:
            """이 친구가 땡긴다고 한 음식이 코스에 실제로 있는지. 진행자가 없는 음식을 칭찬하지 않게 한다."""
            food = cravings[c["friend"]]
            place = next((x["name"] for x in c["stops"] if x["id"] in self.craved[c["friend"]]), None)
            return "" if not food else f"{food}: {place}에서 먹는다" if place else f"{food}: 이 코스에 없다"

        return json.dumps(
            [{"친구": c["friend"], "동네": c["area"], "주장": c["claim"], "1인 비용": c["cost"],
              "출발지에서 직선거리(km)": c["travel_km"], "땡기는 음식": craving_in(c),
              "장소": [{"도착": s["at"], "이름": s["name"], "분류": s["category"]} for s in c["stops"]],
              "이 코스가 받은 반박": [r["line"] for r in self.rebuttals.values() if r["target"] == c["friend"]]}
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
            return json.dumps({"다음 할 일": self.next_step() or "채점해서 제출하세요.", "코스": json.loads(self.courses_text())},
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
2. 한 번의 응답에서 search_places를 5~6개 동시에 호출해 서로 다른 종류를 한꺼번에 찾으세요. 하나씩 차례로 찾지 마세요. 땡기는 음식이 있으면 꼭 함께 찾으세요.
   kind는 이 중에서 고르세요: {kinds}. 가게 이름이 아니라 카카오 분류로 찾습니다.
   좋아하는 장소 예시는 참고만 하고, 날씨와 상황에 맞게 다른 종류도 고르세요.
   땡기는 음식은 kind를 '땡기는 음식'으로 찾으세요. 이때 food_category에 그 음식을 보통 먹으러 가는 곳의 카카오 분류를 '대분류 > 소분류'로 적으세요.
   대분류는 이 중 하나입니다: {food_groups}. 밥보다 술에 곁들여 먹는 음식이면 어느 나라 음식이든 대분류는 술집이고, 빵과 디저트는 카페나 간식입니다. 나온 곳의 '종류'를 보고 나머지 종류를 채우세요.
   {time_rule}
   약속은 {hours}시간입니다. 종류마다 머무는 시간(분): {stays}.
   전시와 소품샵은 저녁 7시 전에 끝나야 합니다. 그 뒤에는 보드게임카페, 방탈출카페, 볼링장, 영화관, 카페처럼 밤에도 갈 만한 곳을 고르세요.
3. 분류를 보고 친구끼리 놀러 갈 수 있는 곳만 고르세요. 시공업체, 사무실, 학원은 빼세요.
4. submit_course에 가고 싶은 후보를 마음에 드는 순서로 5~7곳 내세요. 서로 다른 종류로 섞으세요. 어떤 곳을 어떤 순서로 갈지는 시간과 예산에 맞춰 자동으로 정해집니다.
5. 코스가 정해지면 '할 말'을 받습니다. 그 뜻을 그대로 친구들에게 카톡하듯 바꿔 submit_claim으로 보내세요. 누구도 놀리지 말고, '너'나 친구 이름도 쓰지 마세요.

2라운드
- my_turn이 주는 약점 하나를 골라 submit_rebuttal로 말하세요. 그 코스를 낸 친구 한 명에게 직접 말합니다. 나는 '나', 상대는 '너'입니다.
- 첫 문장은 약점을 그대로 짚고, 둘째 문장은 그래서 내가 왜 싫은지나 어떻게 하자는지를 말하세요. 둘째 문장은 첫 문장에서 바로 이어져야 합니다. 이어지는 말이 없으면 첫 문장만 쓰세요.

대사 규칙
- 한두 문장, 100자 안팎으로 실제 단톡방 말투로 쓰세요. 가게 이름은 많아야 하나만 말하고, 코스를 줄줄이 읊지 마세요. 코스는 화면에 따로 나옵니다.
- 위 '나'에 적힌 버릇과 땡기는 음식은 내 것입니다. 상대의 버릇을 놀릴 때는 my_turn이 알려 준 '너의 버릇'만 쓰고, 내 버릇을 상대의 것처럼 말하지 마세요. 버릇은 꼭 언급하지 않아도 됩니다.
- 웃긴 말보다 뜻이 통하는 말이 중요합니다. 평소 친구에게 보내는 카톡처럼 쉬운 말로 쓰고, 비유나 말장난은 쓰지 마세요. 주어와 목적어를 빼먹지 마세요.
- 대사마다 어울리는 이모지를 하나 넣고, 웃길 때는 ㅋㅋ를 써도 됩니다.
- 날씨는 꼭 필요할 때만 '영하라 춥다'처럼 말하세요. 기온과 구름을 그대로 읽지 마세요.
- MBTI 글자나 '내 성향상' 같은 설명을 입에 올리지 마세요. 버릇은 행동으로 보여 주세요.
- 검색 결과에 있는 이름, 분류, 주소, 거리만 사실로 말하세요. 맛, 리뷰, 분위기, 가격, 영업시간은 확인된 것처럼 말하지 마세요.
- 거리는 직선거리입니다. 이동 시간으로 바꿔 말하지 마세요.
- 제안과 버릇만 놀리세요. 외모, 능력, 형편, 가족은 건드리지 말고 욕설도 쓰지 마세요."""

EDITOR_PROMPT = """당신은 친구들의 단톡방 대사를 다듬는 검토 담당입니다. read_lines로 읽고, 검토한 대사를 submit_lines로 한 번에 제출하세요. 답변에는 대사를 쓰지 마세요.

'약점'은 확인된 사실이고, '대사'는 그 약점을 친구에게 말하듯 바꾼 것입니다. 대사마다 확인하세요.
1. 대사의 뜻이 약점과 같은가. 나와 너가 바뀌었거나 약점에 없는 사실이 있으면 고칩니다.
2. 문장끼리 이어지는가. 앞 문장과 상관없는 말, 뜻이 안 통하는 비유, 빠진 주어나 목적어가 있으면 빼거나 쉬운 말로 고칩니다.

지킬 것
- 문제가 없는 대사는 한 글자도 바꾸지 마세요. 고칠 때도 새 농담이나 격언 같은 마무리를 덧붙이지 마세요.
- 말투({tone}: {tone_rule})를 살린 한국어 반말로, 듣는 친구에게 직접 말하듯 '너'를 넣어 쓰세요. 한두 문장, 100자 안팎, 이모지는 하나입니다.
- 세 대사는 서로 다른 친구의 말입니다. 내용을 섞지 말고, 말하는 친구 자신과 다른 한 명의 이름은 쓰지 마세요.
- 외모, 능력, 형편, 가족은 놀리지 않습니다."""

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

이유는 두 문장입니다. 첫 문장은 이 코스의 좋은 점, 둘째 문장은 아쉬운 점을 처음 보는 사람도 알아듣게 쓰세요. '반박에서'처럼 토론 과정을 설명하지 말고, 다른 코스의 내용을 섞지 마세요. read_debate에 있는 장소와 숫자만 쓰세요. 거기에 없는 일은 지어내지 마세요. '땡기는 음식'이 이 코스에 없으면 챙겼다고 쓰지 마세요. 목소리가 큰 친구가 아니라 세 명 모두에게 나은 코스에 높은 점수를 주세요."""


def run(meeting: Meeting, on_event: Callable[[dict], None] = lambda e: None) -> dict:
    started = time.time()
    debate = Debate(meeting, on_event)
    llm = make_llm()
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
                 "오후 6시 이후에 만나면 식사를 맨 앞에 놓으세요. 술집은 검색 결과의 분류를 보고 내 성향에 맞는 곳을 고르세요."),
    }[meeting.length]
    stays = ", ".join(f"{k} {'~'.join(map(str, dict.fromkeys(v['stay'])))}" for k, v in places.kinds().items())
    subagents = [
        {
            "name": f"friend_{i}",
            "description": f"{f.name}. {f.home}에서 출발하고 버릇은 '{f.habit}'",
            "system_prompt": FRIEND_PROMPT.format(
                name=f.name, home=f.home, mbti=f.mbti, habit=f.habit, craving=f.craving or "없음",
                persona=persona(f), when=when, budget=meeting.budget, tone=meeting.tone,
                tone_rule=TONES[meeting.tone], objection=objection, hours=debate.hours, time_rule=time_rule, kinds=", ".join(places.kinds()), food_groups=", ".join(places.FOOD_GROUPS), stays=stays, area_rule=area_rule(i, f),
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
        "model": make_llm(light=True),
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
            "모델": MODEL, "걸린초": result["seconds"], "이의": meeting.objection, "반박소재": debate.topics.get(f.name, ""),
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
