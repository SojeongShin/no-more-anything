"""토론 규칙 테스트. AI와 외부 API를 부르지 않아 키 없이 몇 초 만에 끝난다."""
import json
from datetime import datetime, timedelta

import httpx
import pytest

import debate as d
import places

HOMES = {"홍대": (37.5563, 126.9236), "판교": (37.3948, 127.1112), "잠실": (37.5133, 127.1001),
         "강남역": (37.4979, 127.0276), "수원역": (37.2660, 127.0001)}
GANGNAM = HOMES["강남역"]


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """실수로 외부 API를 부르면 바로 실패하게 한다."""
    def refuse(*args, **kwargs):
        raise AssertionError("테스트에서 외부 API를 불렀습니다.")

    monkeypatch.setattr(httpx.Client, "send", refuse)
    monkeypatch.setattr(places, "find_area", lambda name: {"name": name, "lat": HOMES[name][0], "lon": HOMES[name][1]})
    monkeypatch.setattr(places, "stations_near", lambda center: [])


def place(name, kind, category, north_m=0):
    return {"id": name, "name": name, "kind": kind, "category": category,
            "lat": GANGNAM[0] + north_m / 111_000, "lon": GANGNAM[1], "address": "", "url": ""}


CAFE = place("가온카페", "카페", "음식점 > 카페 > 커피전문점")
MEAL = place("나루국밥", "식당", "음식점 > 한식 > 국밥", 200)
BAR = place("다온주점", "술집", "음식점 > 술집 > 호프,요리주점", 300)
ART = place("라온미술관", "전시", "문화,예술 > 문화시설 > 미술관", 100)
GAME = place("마루보드", "보드게임카페", "가정,생활 > 여가시설 > 보드카페", 150)
COSTS = {CAFE["id"]: 7000, MEAL["id"]: 12000, BAR["id"]: 20000, ART["id"]: 5000, GAME["id"]: 8000}


def make_debate(length="한잔까지", hour=15, budget=50000, craving="소금빵"):
    friends = [
        d.Friend(name="민지", home="홍대", mbti="ENFP", habit="맛집에 집착하는 애", craving=craving),
        d.Friend(name="준호", home="판교", mbti="ISTJ", habit="늘 30분 늦는 애"),
        d.Friend(name="서연", home="잠실", mbti="INFP", habit="사진이 제일 중요한 애"),
    ]
    when = datetime(2027, 1, 2, hour, tzinfo=d.KST)
    return d.Debate(d.Meeting(when=when, length=length, budget=budget, tone="매운맛", friends=friends), lambda e: None)


def add_courses(debate, travel=None, costs=(30000, 45000, 20000)):
    travel = travel or {"민지": 9.0, "준호": 9.0, "서연": 9.0}
    for name, stop, cost in zip(debate.homes, (CAFE, GAME, ART), costs):
        debate.courses[name] = {"friend": name, "area": "강남역", "claim": "놀자", "cost": cost, "travel_km": travel,
                                "stops": [{**stop, "at": "15:00", "minutes": 60}]}
    debate.topics = {n: "비용" for n in debate.homes}


def tools(items):
    return {f.__name__: f for f in items}


# --- 가게 험담: 확인할 수 없는 말은 막고, 내 취향은 허용한다 ---

@pytest.mark.parametrize("line", [
    "너 거기 커피 맛없고 맨날 줄 서잖아 😑", "네 코스 카페는 커피 맛이 별로잖아", "너 거기 웨이팅 장난 아니야",
    "네가 고른 데 불친절하대", "너 거기 후기 봤어?", "네 코스 식당 좁고 더러워", "너 거기 일요일엔 문 닫아",
    "네 코스의 카페는 소금빵도 없는데 무슨 카페야 🥐",
])
def test_shop_smear_is_rejected(line):
    debate = make_debate()
    add_courses(debate)
    assert "확인할 수 없는" in debate.rebuttal_problem("민지", "준호", line)


@pytest.mark.parametrize("line", [
    "네 코스도 좋은데 난 오늘 커피 안 땡겨 😅", "너 전시만 보면 난 노는 맛도 없네 ㅋㅋ", "너 나더러 거기까지 오라고? 😅",
    "너 이렇게 돌면 걸을 맛도 없고 힘들어", "내가 땡기는 건 소금빵인데 네 코스에는 카페가 없잖아 🥐",
])
def test_own_taste_is_allowed(line):
    debate = make_debate()
    add_courses(debate)
    assert debate.rebuttal_problem("민지", "준호", line) is None


def test_smear_never_reaches_the_screen():
    """여러 번 돌려보내도 고치지 않으면 험담한 문장만 지우고 내보낸다."""
    debate = make_debate()
    add_courses(debate)
    shown = []
    debate.on_event = lambda e: shown.append(e.get("line"))
    submit = tools(debate.friend_tools(debate.meeting.friends[0]))["submit_rebuttal"]
    for _ in range(3):
        submit("준호", "네 코스는 너무 비싸다. 거기 커피도 맛없잖아.")
    debate.publish_rebuttals()
    assert shown[-1] == "네 코스는 너무 비싸다."


# --- 반박의 사실 검사 ---

def test_number_must_come_from_the_given_fact():
    debate = make_debate()
    add_courses(debate)
    assert debate.rebuttal_problem("민지", "준호", "네 코스 4만 5천 원이면 예산 거의 다 쓰잖아") is None
    assert "약점에 없는 숫자" in debate.rebuttal_problem("민지", "준호", "네 코스 9만 원이나 들잖아")


def test_shop_from_another_course_is_rejected():
    debate = make_debate()
    add_courses(debate)
    assert "준호의 코스에 없습니다" in debate.rebuttal_problem("민지", "준호", "너 라온미술관에 돈 다 쓰네")


def test_false_hometown_teasing_is_rejected():
    debate = make_debate()
    add_courses(debate)
    assert "자기 동네를 고집하지 않았습니다" in debate.rebuttal_problem("민지", "준호", "너는 또 네 동네로 부르네")


# --- 말의 주인: 내 얘기를 상대의 것처럼 말하지 않는다 ---
# 민지는 맛집, 준호는 지각, 서연은 사진이 버릇이다. 민지가 땡기는 음식은 소금빵이다.

def swap_debate():
    debate = make_debate()
    add_courses(debate, travel={"민지": 13.6, "준호": 5.3, "서연": 8.0})
    debate.topics = {n: "거리" for n in debate.homes}
    return debate


@pytest.mark.parametrize("me, target, line", [
    ("민지", "준호", "너는 또 맛집에만 꽂혔네 ㅋㅋ"),
    ("민지", "준호", "너 전시만 보고 끝이야? 맛집 집착은 못 숨기네 ㅋㅋ"),
    ("준호", "민지", "너 또 30분 늦는 거 아니야?"),
    ("서연", "준호", "너 사진 챙기다 저녁 다 놓치겠네"),
    ("서연", "준호", "너 입으로는 아무거나라면서 고집이잖아"),
])
def test_habit_of_someone_else_is_rejected(me, target, line):
    assert f"{target}의 버릇이 아닙니다" in swap_debate().rebuttal_problem(me, target, line)


@pytest.mark.parametrize("me, target, line", [
    ("준호", "민지", "너는 또 맛집에만 꽂혔네 ㅋㅋ"),
    ("민지", "준호", "너도 알잖아, 나 맛집 집착하는 거 ㅋㅋ"),
    ("민지", "서연", "너 또 사진만 챙기다 끝나겠네"),
])
def test_real_habit_is_allowed(me, target, line):
    assert swap_debate().swap_in(me, target, line) is None


def test_swapped_distance_is_rejected():
    debate = swap_debate()
    assert debate.rebuttal_problem("민지", "준호", "강남역까지 나는 13.6km를 가야 하는데 너는 5.3km만 오면 되네") is None
    assert debate.rebuttal_problem("민지", "준호", "너 강남역까지 13.6km나 가자고? 너무하네") is None
    assert "주인이 바뀌었습니다" in debate.rebuttal_problem("민지", "준호", "강남역까지 너는 13.6km를 가야 하는데 나는 5.3km만 가면 돼")


def test_swapped_craving_is_rejected():
    debate = swap_debate()
    assert debate.swap_in("민지", "준호", "내가 땡기는 건 소금빵인데 네 코스에는 카페가 없잖아") is None
    assert "땡기는 사람" in debate.swap_in("민지", "준호", "네가 땡기는 건 소금빵인데 네 코스에는 카페가 없잖아")


def test_swap_never_reaches_the_screen():
    debate = swap_debate()
    debate.rebuttals["민지"] = {"friend": "민지", "target": "준호", "topic": "거리", "line": "네 코스는 너무 멀다. 너는 또 맛집에만 꽂혔네."}
    debate.publish_rebuttals()
    assert debate.rebuttals["민지"]["line"] == "네 코스는 너무 멀다."


# --- 그 밖의 대사 규칙 ---

@pytest.mark.parametrize("line, reason", [
    ("민지는 너희 코스 별로야", "나를 '민지'"), ("서연이 코스도 너랑 똑같아", "서연 얘기는 빼세요"),
    ("강남역 별로야", "'너'를 넣어"), ("너 때문에 더 걷는 건 나잖아", "걸어서 오는 거리가 아닙니다"),
])
def test_line_talks_to_the_right_friend(line, reason):
    assert reason in swap_debate().rebuttal_problem("민지", "준호", line)


def test_editor_cannot_rewrite_the_whole_line():
    debate = make_debate()
    add_courses(debate)
    draft = "네 코스는 4만 5천 원이라 너무 비싸잖아"
    for me, target in (("민지", "준호"), ("준호", "서연"), ("서연", "민지")):
        debate.rebuttals[me] = {"friend": me, "target": target, "topic": "비용", "line": draft if me == "민지" else "네 코스보다 내 코스가 더 끌려"}
        debate.drafts[me] = debate.rebuttals[me]["line"]
    submit = tools(debate.editor_tools())["submit_lines"]
    fixes = [d.Fix(friend=n, line="추위보다 딴짓이 먼저인 너답다 ❄️" if n == "민지" else debate.drafts[n]) for n in debate.homes]
    assert "너무 많이 바꿨습니다" in submit(fixes)
    submit(fixes)
    assert debate.rebuttals["민지"]["line"] == draft


def test_claim_does_not_talk_to_a_friend():
    debate = make_debate()
    add_courses(debate)
    debate.plans["민지"] = debate.courses.pop("민지")
    claim = tools(debate.friend_tools(debate.meeting.friends[0]))["submit_claim"]
    assert "주장은 내 얘기입니다" in claim("너 오늘 카페에서 수다 떨고 싶지 않아? 난 좋아")


def test_topics_do_not_overlap(monkeypatch):
    debate = make_debate()
    add_courses(debate)
    debate.topics = {}
    monkeypatch.setattr(debate, "topic_works", lambda me, topic: True)
    for name in debate.homes:
        debate.topic_for(name)
    assert len(set(debate.topics.values())) == 3


# --- 코스 짜기 ---

def assert_valid(debate, plan):
    stops, rows = plan
    kinds = [d.kind_of(p) for p in stops]
    assert len({d.type_of(p) for p in stops}) == len(stops), "같은 종류가 두 번 나왔다"
    assert sum(COSTS[p["id"]] for p in stops) <= debate.meeting.budget
    assert all(places.distance_km(a, b) <= d.MAX_HOP_KM for a, b in zip(stops, stops[1:]))
    assert rows[-1]["at"] + timedelta(minutes=rows[-1]["minutes"]) <= debate.meeting.when + timedelta(hours=debate.hours)
    for p, r in zip(stops, rows):
        if d.closes_early(p):
            assert r["at"] + timedelta(minutes=r["minutes"]) <= r["at"].replace(hour=19, minute=0)
    return kinds


def test_drinks_course_has_dinner_then_bar_at_the_end():
    debate = make_debate("한잔까지")
    plan = debate.best_plan([BAR, MEAL, CAFE, ART, GAME], COSTS)
    kinds = assert_valid(debate, plan)
    assert kinds[-1] == "술집" and "식사" in kinds
    dinner = plan[1][kinds.index("식사")]["at"]
    assert 17 <= dinner.hour + dinner.minute / 60 <= 20.5


@pytest.mark.parametrize("length", ["가볍게", "저녁까지"])
def test_bar_only_appears_in_drinks_course(length):
    debate = make_debate(length)
    kinds = assert_valid(debate, debate.best_plan([BAR, MEAL, CAFE, ART, GAME], COSTS))
    assert "술집" not in kinds


def test_craved_place_comes_first_in_choice():
    """땡기는 음식을 파는 곳은 후보의 맨 뒤에 있어도 코스에 들어간다."""
    debate = make_debate("가볍게")
    stops, _ = debate.best_plan([ART, GAME, CAFE], COSTS, craved={CAFE["id"]})
    assert CAFE["id"] in [p["id"] for p in stops]


def test_no_course_when_budget_is_too_small():
    debate = make_debate(budget=10000)
    assert debate.best_plan([BAR, MEAL, CAFE, ART, GAME], COSTS) is None


def test_shop_moves_before_closing_time():
    """전시는 저녁 7시 전에 끝나야 한다. 6시 반에 만나면 넣을 수 없다."""
    debate = make_debate("가볍게", hour=18)
    assert not d.shops_open([ART], [{"at": debate.meeting.when.replace(minute=30), "minutes": 45}])
    assert d.shops_open([ART], [{"at": debate.meeting.when, "minutes": 45}])


def test_stay_is_within_the_settings():
    debate = make_debate("한잔까지")
    stops, rows = debate.best_plan([BAR, MEAL, CAFE, ART, GAME], COSTS)
    for p, r in zip(stops, rows):
        low, high = places.kinds()[p["kind"]]["stay"]
        assert low <= r["minutes"] <= high


def test_far_area_is_rejected_except_for_hometown_habit():
    debate = make_debate()
    friend, far = debate.meeting.friends[0], places.find_area("수원역")
    assert "받은 동네 후보" in debate.area_problem(friend, far)
    assert debate.area_problem(friend.model_copy(update={"habit": "무조건 자기 동네로 부르는 애"}), far) is None


def test_suggested_areas_are_fair():
    """셋이 자기 동네만 고집하지 않게 모두가 오기 편한 번화가를 제시한다."""
    debate = make_debate()
    hubs = {r["번화가"]: {"lat": float(r["위도"]), "lon": float(r["경도"])} for r in d.read_settings("hubs.csv")}
    assert debate.areas
    assert all(max(debate.travel(hubs[a]).values()) <= debate.limit_km for a in debate.areas)


# --- 점수와 순위 ---

def verdict(**scores):
    return d.Verdict(scores=[d.Score(friend=n, taste=t, weather=w, reason="좋다. 아쉽다.") for n, (t, w) in scores.items()])


def test_rank_uses_the_weights(monkeypatch):
    debate = make_debate()
    add_courses(debate, costs=(0, 50000, 25000))
    monkeypatch.setattr(d, "read_settings", lambda name: [{"항목": k, "배점": v} for k, v in (("취향", 30), ("이동", 40), ("예산", 15), ("날씨", 15))])
    debate.courses["준호"]["travel_km"] = {"민지": 30.0, "준호": 0.0, "서연": 10.0}
    rows = debate.rank(verdict(민지=(10, 10), 준호=(10, 10), 서연=(0, 0)))
    first = rows[0]
    assert [r["friend"] for r in rows] == ["민지", "준호", "서연"] and [r["rank"] for r in rows] == [1, 2, 3]
    # 취향 10*30 + 이동 7*40 + 예산 10*15 + 날씨 10*15 = 880 → 88점
    assert first["points"] == {"취향": 10, "이동": 7.0, "예산": 10.0, "날씨": 10} and first["total"] == 88.0
    assert rows[1]["points"]["이동"] == 0.0 and rows[1]["points"]["예산"] == 5.0


def test_rank_refuses_a_missing_course():
    debate = make_debate()
    add_courses(debate)
    with pytest.raises(ValueError):
        debate.rank(verdict(민지=(5, 5), 준호=(5, 5)))


# --- 토론이 끝나지 않는 상황 ---

def test_missing_rebuttal_is_asked_three_times_in_total():
    """처음 한 번과 다시 두 번 시킨 뒤에는 건너뛰고 검토로 넘어간다."""
    debate = make_debate()
    add_courses(debate)
    read = tools(debate.moderator_tools())["read_debate"]
    steps = [json.loads(read())["다음 할 일"] for _ in range(4)]
    assert ["2라운드 반박" in s for s in steps] == [True, True, True, False]
    assert "editor" in steps[3]
