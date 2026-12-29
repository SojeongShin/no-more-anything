# 아무거나 금지

> 모임 약속 루트, 이대로만 따라오세요

약속을 잡을 때마다 "아무거나"만 나오는 친구들을 위한 웹 서비스입니다. 친구 3명의 MBTI와 버릇을 닮은 AI 셋이 각자 코스를 주장하고 서로 반박하면, 진행자 AI가 1~3위를 근거와 함께 정해 줍니다.

## 사용 방법

1. 만나는 시간, 노는 시간, 1인 예산, 토론 맛(순한맛, 중간맛, 매운맛)을 정합니다.
2. 친구 3명의 이름, 출발 동네, MBTI, 버릇을 고릅니다. 땡기는 음식은 있을 때만 씁니다.
3. **토론 시작**을 누르고 주장과 반박을 구경합니다. 보통 1분 안팎 걸립니다.
4. 1~3위 코스의 시간표, 점수, 근거를 봅니다. 마음에 안 들면 **이의 있음!** 으로 다시 토론합니다.

자세한 화면 흐름은 [사용자 흐름도](아무거나금지_사용자흐름도.md)에 있습니다.

## 에이전트 구조

[deepagents](https://github.com/langchain-ai/deepagents)의 `create_deep_agent()`로 만들었고, 모델은 OpenAI `gpt-5.4-mini`입니다. 진행자가 메인 에이전트이고, 나머지 넷은 진행자가 일을 맡기는 하위 에이전트입니다.

```
진행자 (메인 에이전트)
 ├─ 친구 1, 2, 3   1라운드: 장소를 찾아 코스를 주장
 │                2라운드: 다른 친구의 코스를 반박
 └─ 대사 검토 담당  반박이 사실과 맞고 뜻이 통하는지 확인해 다듬기
```

| 에이전트 | 도구 | 하는 일 |
|---|---|---|
| 진행자 | `get_weather` | 약속 시간의 날씨 확인 |
| 진행자 | `read_debate` | 지금까지 나온 코스와 반박 읽기 |
| 친구 | `my_turn` | 지금 할 일과, 코드가 사실로 찾아 둔 상대 코스의 약점 확인 |
| 친구 | `search_places` | 가게 이름이 아니라 카카오 분류로 실제 장소 검색 |
| 친구 | `submit_course` | 가고 싶은 후보 제출. 예산, 거리, 식사 시간에 맞는 조합과 순서는 코드가 정함 |
| 친구 | `submit_claim` | 확정된 코스에 대한 주장 제출 |
| 친구 | `submit_rebuttal` | 반박 제출 |
| 대사 검토 담당 | `read_lines`, `submit_lines` | 반박과 사실을 대조하고 다듬은 대사 제출 |

### 외부 API

| API | 쓰는 곳 | 키 |
|---|---|---|
| [OpenAI](https://platform.openai.com) | 토론, 채점, 대사 검토 | 필요 |
| [카카오 로컬](https://developers.kakao.com/docs/ko/local/dev-guide) | 동네와 장소 검색 | 필요 |
| [Open-Meteo](https://open-meteo.com) | 시간별 날씨 예보 | 필요 없음 |

## 순위를 정하는 기준

| 항목 | 기본 배점 | 계산 방법 |
|---|---|---|
| 이동 | 40 | 가장 멀리 오는 친구의 직선거리로 계산 |
| 취향 | 30 | 진행자가 0~10점으로 채점 |
| 예산 | 15 | 예산 대비 예상 비용으로 계산 |
| 날씨 | 15 | 진행자가 0~10점으로 채점 |

## 내 컴퓨터에서 실행하기

Python 3.12가 필요합니다.

```bash
git clone https://github.com/SojeongShin/no-more-anything.git
cd no-more-anything
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt uvicorn
```

폴더 안에 `.env` 파일을 만들고 키를 넣습니다. 카카오 키는 앱의 **REST API 키**이고, 앱 설정에서 **카카오맵** 사용을 켜야 합니다.

```
OPENAI_API_KEY=본인_키
KAKAO_REST_API_KEY=본인_키
```

서버를 켜고 http://localhost:8000 을 엽니다.

```bash
uvicorn app:app --port 8000
```

## Vercel에 배포하기

Vercel에서 이 저장소를 불러온 뒤, 환경변수에 `OPENAI_API_KEY`와 `KAKAO_REST_API_KEY`를 넣고 배포합니다. 주소를 아는 사람은 누구나 토론을 돌릴 수 있으므로 OpenAI 사용 한도를 먼저 정해 두세요.

## 설정 바꾸기

`settings` 폴더의 CSV를 고치면 다음 토론부터 반영됩니다. 배포한 서비스에는 다시 배포해야 반영됩니다.

| 파일 | 바꿀 수 있는 것 |
|---|---|
| [keywords.csv](settings/keywords.csv) | MBTI와 버릇별 성향, 좋아하는 장소 종류, 반박 소재 |
| [categories.csv](settings/categories.csv) | 장소 종류마다 어떤 카카오 분류를 쓰고 몇 분 머물지 |
| [weights.csv](settings/weights.csv) | 순위 배점 |
| [hubs.csv](settings/hubs.csv) | 만날 동네 후보 |
| [exclude.csv](settings/exclude.csv) | 추천에서 뺄 장소 이름 |

내 컴퓨터에서 돌린 토론은 `logs/priorities.csv`에 순위마다 한 줄씩 남습니다. Vercel에서는 기록하지 않습니다.

## 파일 구성

| 파일 | 하는 일 |
|---|---|
| [debate.py](debate.py) | 에이전트, 토론 규칙, 시간표, 점수, 로그 |
| [places.py](places.py) | 장소 검색, 날씨, 거리 계산 |
| [app.py](app.py) | 화면과 에이전트를 잇는 웹 서버 |
| [public/](public/) | 화면 |

## 한계

- 비용과 머무는 시간은 AI와 규칙으로 정한 어림값입니다.
- 영업시간, 리뷰, 실제 가격은 확인하지 않습니다. 가기 전에 결과의 지도 링크로 확인하세요.
- 거리는 직선거리라 실제 이동 시간과 다를 수 있습니다.
- 대사는 AI가 쓰므로 가끔 어색하거나 사실과 다를 수 있습니다.
