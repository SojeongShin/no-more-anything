"""장소 검색 테스트. 카카오의 답을 흉내 내서, 어떤 곳을 남기고 빼는지 확인한다."""
import json

import httpx
import pytest

import debate as d
import places
from test_debate import CAFE, GAME, HOMES, MEAL, make_debate, no_network, place, tools  # noqa: F401

AREA = {"name": "강남역", "lat": HOMES["강남역"][0], "lon": HOMES["강남역"][1]}


@pytest.fixture
def kakao(monkeypatch):
    """카카오가 돌려줄 가게와 블로그 글 수를 정한다."""
    def answer(found, posts=None):
        monkeypatch.setattr(places, "_kakao", lambda kind="keyword", **params: list(found))
        monkeypatch.setattr(places, "_blog_posts", lambda name, word: (posts or {}).get(name, (0, 0)))
    return answer


def names(rows):
    return [p["name"] for p in rows]


def test_search_uses_the_category_not_the_name(kakao):
    kakao([place("트리오드", "", "음식점 > 카페 > 커피전문점"), place("북카페라는이름의학원", "", "교육,학문 > 학원")])
    assert names(places.search(AREA, "카페", 1000)) == ["트리오드"]


def test_bars_are_not_only_izakaya(kakao):
    kakao([place("가온", "", "음식점 > 술집 > 일본식주점"), place("나루", "", "음식점 > 술집 > 와인바"),
           place("다온", "", "음식점 > 술집 > 칵테일바"), place("라온", "", "음식점 > 한식")])
    assert set(names(places.search(AREA, "술집", 1000))) == {"가온", "나루", "다온"}


@pytest.mark.parametrize("name, category, kind", [
    ("성서전시실", "문화,예술 > 문화시설 > 전시관", "전시"),
    ("두란노서원", "문화,예술 > 도서 > 서점", "서점"),
    ("룸카페 바니", "음식점 > 카페 > 테마카페", "카페"),
])
def test_places_that_do_not_suit_friends_are_excluded(kakao, name, category, kind):
    kakao([place(name, "", category)], {name: (50, 50)})
    assert places.search(AREA, kind, 1000) == []


def test_publisher_is_not_a_bookstore(kakao):
    book = "문화,예술 > 도서 > 서점"
    kakao([place("가온외국어사", "", book), place("나루책방", "", book)], {"가온외국어사": (3, 3), "나루책방": (44, 44)})
    assert names(places.search(AREA, "서점", 1000)) == ["나루책방"]


def test_craving_is_ordered_by_blog_posts_without_franchises(kakao):
    kakao([place("파리바게뜨 강남점", "", "음식점 > 간식 > 제과,베이커리"), place("가온베이커리", "", "음식점 > 간식 > 제과,베이커리"),
           place("나루커피", "", "음식점 > 카페 > 커피전문점")],
          {"파리바게뜨 강남점": (50, 50), "가온베이커리": (12, 20), "나루커피": (40, 49)})
    rows = places.search_craving(AREA, "소금빵", 1000)
    assert names(rows) == ["나루커피", "가온베이커리"] and {p["kind"] for p in rows} == {"카페"}


def test_craving_still_works_when_blog_search_fails(kakao, monkeypatch):
    kakao([place("가온베이커리", "", "음식점 > 간식 > 제과,베이커리")])

    def broken(name, word):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(places, "_blog_posts", broken)
    assert names(places.search_craving(AREA, "소금빵", 1000)) == ["가온베이커리"]


@pytest.mark.parametrize("category, kind", [
    ("간식 > 제과,베이커리", "카페"), ("카페 > 커피전문점", "카페"), ("술집 > 와인바", "술집"), ("한식 > 육류,고기", "식당"),
])
def test_food_category_leads_to_the_right_kind(category, kind):
    assert places.food_kind(category) == kind


def test_yakitori_stays_a_bar_after_a_restaurant_search(kakao):
    """AI가 술집으로 판단한 곳은 카카오에 일식으로 적혀 있고 식당 검색에 다시 나와도 술집으로 남는다."""
    debate = make_debate("한잔까지", craving="야키토리")
    shop = place("야키토리 가온", "", "음식점 > 일식")
    kakao([shop], {shop["name"]: (30, 30)})
    search = tools(debate.friend_tools(debate.meeting.friends[0]))["search_places"]
    search("강남역", d.CRAVING, food_category="술집 > 일본식주점")
    assert debate.found["민지"][shop["id"]]["kind"] == "술집"
    search("강남역", "식당")
    assert debate.found["민지"][shop["id"]]["kind"] == "술집"


def test_forgotten_craving_is_added_and_low_cost_is_raised(kakao):
    """AI가 찾아 놓고 빼먹은 음식은 코드가 넣고, 터무니없이 싼 값은 올린다."""
    debate = make_debate("저녁까지")
    bakery = place("가온베이커리", "", "음식점 > 간식 > 제과,베이커리", 50)
    kakao([bakery], {bakery["name"]: (30, 30)})
    friend_tools = tools(debate.friend_tools(debate.meeting.friends[0]))
    assert "가온베이커리" in names(json.loads(friend_tools["search_places"]("강남역", d.CRAVING, food_category="간식 > 제과")
                                          .replace('"이름"', '"name"')))
    debate.found["민지"].update({p["id"]: p for p in (MEAL, GAME)})
    friend_tools["submit_course"]("강남역", [d.StopInput(place_id=MEAL["id"], cost=1000), d.StopInput(place_id=GAME["id"], cost=8000)])
    stops = {p["id"]: p for p in debate.plans["민지"]["stops"]}
    assert bakery["id"] in stops
    assert stops[MEAL["id"]]["cost"] == d.LEAST_COST["식사"]
