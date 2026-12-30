<p align="center"><a href="https://no-more-anything.vercel.app"><img src="docs/images/banner.png" width="100%" alt="아무거나 금지. 모임 약속 루트, 이대로만 따라오세요. 바로 써 보기"></a></p>

### 약속을 잡을 때마다 "아무거나~"라고 말하고 루트를 정하기 어려워하는 친구들을 위한 웹 서비스입니다.
친구 3명의 MBTI와 취향을 닮은 세 에이전트가 각자 코스를 주장하고 서로 반박하면, 진행자 에이전트가 최종 약속 루트를 정해 줍니다.

👉 **바로 써 보기:** https://no-more-anything.vercel.app

## 🎮 사용 방법

1. 만나는 시간, 노는 시간, 1인 예산, 토론 레벨(순한맛, 중간맛, 매운맛)을 정합니다.
2. 친구 3명의 이름, 출발 동네, MBTI, 스타일을 고릅니다. 땡기는 음식은 있을 때만 씁니다. 마라탕은 식당, 소금빵은 카페, 와인은 주점처럼 무엇을 쓰느냐에 따라 알맞게 분류됩니다.
3. **토론 시작**을 누르고 주장과 반박을 구경합니다. `gpt-5.4-mini`는 1분 안팎, Gemini 무료 사용량은 3~4분 걸립니다.
4. 1~3위 코스의 시간표, 점수, 근거를 봅니다. 마음에 안 들면 **이의 있음!** 으로 다시 토론합니다.

<img src="docs/images/form.png" width="100%" alt="약속 정보와 친구 카드 3장을 입력하는 화면">

자세한 화면 흐름은 [사용자 흐름도](아무거나금지_사용자흐름도.md)에 있습니다.

## 📸 실제 결과

**오후 5시에 만나 술까지 한잔하는 약속**으로 배포한 사이트에서 돌린 토론 결과입니다(2026년 12월 30일). 땡기는 음식은 소금빵, 삼겹살, 야키토리로 적었습니다. 모델은 `gemini-3.5-flash-lite`이고 212초 걸렸습니다.

**💬 토론:** 친구마다 코스를 하나씩 주장하고, 상대 코스의 약점을 골라 반박합니다.

<img src="docs/images/debate.png" width="100%" alt="세 친구가 코스를 주장하고 거리, 날씨, 비용으로 서로 반박하는 화면">

**🔨 판결:** 1위 코스의 시간표와 항목별 점수를 보여 줍니다.

<img src="docs/images/verdict.png" width="100%" alt="1위 양재역 코스의 시간표와 항목별 점수, 접혀 있는 2위와 3위">

| 순위 | 5시부터 도는 코스 | 총점 | 1인 비용 |
|---|---|---|---|
| 👑 민지 | 양재역: 17:00 **빵집(소금빵)** → 18:40 쭈꾸미 → 20:15 꼬치 주점 | 63.0 | 37,000원 |
| 2위 서연 | 강남역: 17:00 미술관 → 18:30 국밥 → 20:15 **야키토리 주점** | 53.4 | 38,000원 |
| 3위 준호 | 판교: 17:00 **삼겹살** → 18:40 서점 → 19:25 카페 → 20:45 맥줏집 | 40.6 | 50,000원 |

굵은 글씨가 땡기는 음식입니다. 준호의 판교는 민지가 24.3km를 가야 해서 이동 점수가 1.9점에 그쳤습니다. AI가 쓰고 채점하므로 같은 설정이어도 결과는 매번 다릅니다.

`gpt-5.4-mini`와 말투를 비교한 내용은 [모델 비교](docs/모델_비교.md)에 있습니다.

## 🗺️ 어떻게 돌아가나요

<img src="docs/images/flow.png" width="100%" alt="작동 순서를 준비, 1라운드, 2라운드, 판결로 나누고 사용자, AI 에이전트, 코드, 외부 API를 색으로 구분한 그림. 1 사용자가 약속 정보와 친구 카드를 입력한다. 2 코드가 카카오 로컬로 출발 동네의 위치를 찾아 만날 동네를 추린다. 3 진행자 에이전트가 Open-Meteo로 날씨를 확인하고 토론을 시작한다. 4 친구 에이전트 셋이 카카오 로컬과 블로그 검색으로 장소를 찾는다. 5 코드가 시간, 예산, 거리에 맞게 코스를 짠다. 6 친구 셋이 주장한다. 7 코드가 상대 코스의 약점을 사실로 찾는다. 8 친구 셋이 반박한다. 9 대사 검토 담당 에이전트가 다듬는다. 10 진행자가 취향과 날씨를 채점한다. 11 코드가 이동과 예산 점수를 더해 순위를 계산한다. 12 사용자가 1~3위 코스를 본다. 이의가 있으면 처음부터 다시 한다.">

번호 순서대로 진행됩니다. 파란 칸은 AI 에이전트(LLM), 점선 칸은 코드, 초록 칸은 외부 API입니다. **이의 있음!** 을 누르면 이의를 반영해 처음부터 다시 토론합니다.

> **정답이 있는 일은 코드가, 취향과 말투는 AI가 맡습니다.**
> 이렇게 나눈 이유는 [개발 이슈 문서](docs/개발_이슈.md)에 정리했습니다.

### 🤖 AI 에이전트(LLM)가 하는 일

[deepagents](https://github.com/langchain-ai/deepagents)로 만든 에이전트 5명입니다. **상위 에이전트**인 진행자가 토론을 이끌고, **하위 에이전트** 4명에게 일을 나눠 맡깁니다.

```
🔨 진행자 (상위)
├─ 💬 friend_1  친구 1 (하위)
├─ 💬 friend_2  친구 2 (하위)
├─ 💬 friend_3  친구 3 (하위)
└─ 🔍 editor    검토 담당 (하위)
```

<table>
<tr><th width="140">에이전트</th><th width="270">스스로 판단하는 것</th><th>쓰는 도구</th></tr>
<tr><td width="140"><b>🔨 진행자</b></td><td>누구에게 일을 맡길지,<br>취향과 날씨 점수, 순위 근거</td><td><code>get_weather</code> <code>read_debate</code></td></tr>
<tr><td width="140"><b>💬 친구 셋</b></td><td>만날 동네, 가고 싶은 곳,<br>땡기는 음식의 분류,<br>주장과 반박의 말투</td><td><code>my_turn</code> <code>search_places</code> <code>submit_course</code> <code>submit_claim</code> <code>submit_rebuttal</code></td></tr>
<tr><td width="140"><b>🔍 검토 담당</b></td><td>반박이 사실과 맞고 자연스러운지</td><td><code>read_lines</code> <code>submit_lines</code></td></tr>
</table>

#### 코드에서는 이렇게 만듭니다

[debate.py](debate.py)의 `run()`에서 하위 에이전트의 이름, 설명, 지시문, 도구를 `subagents` 목록에 담고, `create_deep_agent()`로 상위 에이전트를 만들 때 넘겨줍니다. 아래는 핵심만 줄인 코드입니다.

```python
subagents = [
    {"name": "friend_1", "description": ...,
     "system_prompt": FRIEND_PROMPT, "tools": friend_tools, "model": llm},
    # friend_2, friend_3도 같은 지시문에 이름, 동네, MBTI, 스타일만 다르게 채운다
    {"name": "editor", "description": ...,
     "system_prompt": EDITOR_PROMPT, "tools": editor_tools, "model": light_llm},
]

agent = create_deep_agent(
    model=llm,
    tools=moderator_tools,                  # 날씨 확인, 토론 읽기
    system_prompt=MODERATOR_PROMPT,         # 진행 순서와 채점 기준
    subagents=subagents,                    # 하위 에이전트 4명
    response_format=ToolStrategy(Verdict),  # 점수를 정해진 형식으로 제출
)
```

#### 상위와 하위는 이렇게 이어집니다

1. 코드는 `agent.invoke()`로 **진행자만** 실행합니다.
2. 진행자는 deepagents가 자동으로 붙여 주는 `task` 도구로 하위 에이전트에게 일을 맡깁니다. 친구 셋에게는 한 번에 맡겨 동시에 움직이게 합니다.
3. 하위 에이전트끼리는 직접 대화하지 않습니다. 각자 제출한 코스와 대사를 코드(`Debate`)가 모아 두고, 다른 에이전트가 도구로 읽습니다.
4. 빠진 주장, 반박, 검토가 있으면 코드가 진행자에게 다시 시킵니다.

파일 읽기와 쓰기, 할 일 목록 같은 deepagents의 기본 도구는 토론에 필요 없어 껐습니다.

### ⚙️ 코드가 하는 일

| 하는 일 | 위치 |
|---|---|
| 셋이 오기에 공평한 동네 후보 추리기 | [debate.py](debate.py)의 `fair_areas` |
| 카카오 분류로 장소를 거르고, 땡기는 음식을 식당, 카페, 주점 중 알맞은 자리에 넣기 | [places.py](places.py)의 `search` `search_craving` |
| 시간, 예산, 식사 시간, 걷는 거리에 맞는 코스 짜기 | [debate.py](debate.py)의 `best_plan` |
| 상대 코스의 약점을 사실로만 찾기 | [debate.py](debate.py)의 `all_weaknesses` |
| 없는 가게, 틀린 숫자, 주인이 바뀐 버릇과 거리, 확인할 수 없는 가게 험담을 말한 대사 돌려보내기 | [debate.py](debate.py)의 `rebuttal_problem` |
| 이동, 예산 점수를 계산하고 총점으로 순위 정하기 | [debate.py](debate.py)의 `rank` |

### 🔌 연결한 외부 API

| API | 가져오는 것 | 부르는 단계 | 키 |
|---|---|---|---|
| [OpenAI](https://platform.openai.com) 또는 [Gemini](https://aistudio.google.com) | 에이전트 5명의 판단과 대사 | 3, 4, 6, 8, 9, 10 | 쓰는 쪽만 필요 |
| [카카오 로컬](https://developers.kakao.com/docs/ko/local/dev-guide) | 동네 위치, 실제 가게와 분류 | 2, 4 | 필요 |
| [카카오(Daum)<br>블로그 검색](https://developers.kakao.com/docs/ko/daum-search/dev-guide) | 땡기는 음식의 후기 글 수. 출판사 같은 곳을 서점에서 걸러 낼 때도 사용 | 4 | 위와 같음 |
| [Open-Meteo](https://open-meteo.com) | 약속 시간의 날씨 예보 | 3 | 필요 없음 |

### 🏆 순위를 정하는 기준

| 항목 | 기본 배점 | 맡은 쪽 | 계산 방법 |
|---|---|---|---|
| 이동 | 40 | ⚙️ 코드 | 가장 멀리 오는 친구의 직선거리로 계산 |
| 취향 | 30 | 🤖 진행자 | 0~10점으로 채점 |
| 예산 | 15 | ⚙️ 코드 | 예산 대비 예상 비용으로 계산 |
| 날씨 | 15 | 🤖 진행자 | 0~10점으로 채점 |

## 🧰 구현에 쓴 도구

### 구현 단계별 기술

<table>
<tr><th width="150">단계</th><th width="300">쓴 도구</th><th>맡은 일</th></tr>
<tr><td><b>🖥️ 화면</b></td><td>HTML, CSS, JavaScript<br>(프레임워크 없음)</td><td>입력 카드, 토론 말풍선, 순위와 점수 표시</td></tr>
<tr><td><b>🔁 실시간 전달</b></td><td>FastAPI <code>StreamingResponse</code>, 브라우저 <code>fetch</code></td><td>토론이 끝나길 기다리지 않고 주장과 반박이 나오는 대로 화면에 표시</td></tr>
<tr><td><b>🌐 서버</b></td><td>FastAPI, Pydantic</td><td>토론 요청을 받고 입력값 확인</td></tr>
<tr><td><b>🤖 에이전트</b></td><td>deepagents <code>create_deep_agent()</code></td><td>상위, 하위 에이전트 구성과 일 맡기기</td></tr>
<tr><td><b>🧾 채점 형식</b></td><td>LangChain <code>ToolStrategy</code>, Pydantic</td><td>진행자의 점수를 정해진 형식으로 받기</td></tr>
<tr><td><b>🧠 AI 모델</b></td><td>langchain-openai,<br>langchain-google-genai</td><td>OpenAI와 Gemini 연결. <code>MODEL</code> 설정으로 선택</td></tr>
<tr><td><b>📍 장소, 날씨</b></td><td>httpx로 카카오 로컬, 카카오 블로그 검색, Open-Meteo 호출</td><td>실제 가게, 후기 글 수, 날씨 예보</td></tr>
<tr><td><b>📄 설정, 기록</b></td><td>CSV, python-dotenv</td><td>배점과 제외 목록 수정,<br>토론 기록, API 키 읽기</td></tr>
<tr><td><b>🚀 배포</b></td><td>GitHub, Vercel</td><td><code>main</code>에 올리면 자동 배포</td></tr>
</table>

### 에이전트가 부르는 도구 9개

모두 [debate.py](debate.py)에 Python 함수로 직접 만들었습니다.

| 도구 | 담당 | 하는 일 | 외부 API |
|---|---|---|---|
| `get_weather` | 🔨 진행자 | 약속 시간의 날씨 확인 | Open-Meteo |
| `read_debate` | 🔨 진행자 | 나온 코스와 반박, 다음 할 일 읽기 | 없음 |
| `my_turn` | 💬 친구 | 지금 할 일과 상대 코스의 약점 확인 | 없음 |
| `search_places` | 💬 친구 | 동네 주변의 실제 장소 찾기 | 카카오 로컬,<br>블로그 검색 |
| `submit_course` | 💬 친구 | 가고 싶은 후보 4~7곳 제출. 코드가 코스로 조합 | 카카오 로컬 |
| `submit_claim` | 💬 친구 | 내 코스에 대한 주장 제출 | 없음 |
| `submit_rebuttal` | 💬 친구 | 상대 코스에 대한 반박 제출 | 없음 |
| `read_lines` | 🔍 검토 담당 | 반박과 사실을 함께 읽기 | 없음 |
| `submit_lines` | 🔍 검토 담당 | 다듬은 대사 제출 | 없음 |

## 💸 비용

토론을 1회 돌릴 때 OpenAI 비용이 **약 0.1\~0.25달러(150\~350원)** 드는 것으로 추정합니다. 토론 1회에 모델을 35번 넘게 부르고 입력으로 약 20만 토큰을 씁니다. 카카오와 Open-Meteo에는 따로 돈을 내지 않았습니다.

계산 근거와 Gemini, Claude와의 비교는 [모델 비교](docs/모델_비교.md)에 있습니다.

## 💻 내 컴퓨터에서 실행하기

**1. 설치하기.** Python 3.12가 필요합니다.

```bash
git clone https://github.com/SojeongShin/no-more-anything.git
cd no-more-anything
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt uvicorn
```

**2. 키 준비하기**

- **OpenAI:** [결제 화면](https://platform.openai.com/account/billing)에서 크레딧을 사고(최소 5달러) [API 키](https://platform.openai.com/api-keys)를 만듭니다. ChatGPT 구독과 요금이 따로이고, 크레딧이 남아 있어도 키에 정한 사용 한도에 걸리면 토론이 멈춥니다.
- **카카오:** [카카오 디벨로퍼스](https://developers.kakao.com)에서 앱을 만들고 **REST API 키**를 복사합니다. 앱 설정에서 **카카오맵** 사용을 켜야 합니다.

폴더 안에 `.env` 파일을 만들고 넣습니다.

```
OPENAI_API_KEY=본인_키
KAKAO_REST_API_KEY=본인_키
```

**3. 켜기.** 서버를 켜고 http://localhost:8000 을 엽니다.

```bash
uvicorn app:app --port 8000
```

### 다른 모델로 돌려 보기

기본 모델은 `gpt-5.4-mini`입니다. `.env`에 `MODEL`을 적고 서버를 다시 켜면 다른 모델로 토론합니다. 줄을 지우면 기본 모델로 돌아옵니다. 배포한 사이트는 2026년 12월 30일부터 `gemini-3.5-flash-lite`로 운영합니다.

```
MODEL=gemini-3.5-flash-lite
GOOGLE_API_KEY=본인_키
```

- 이름이 `gemini`로 시작하면 Gemini를, 아니면 OpenAI를 씁니다. 직접 돌려 확인한 모델은 `gpt-5.4-mini`와 `gemini-3.5-flash-lite`입니다.
- Gemini는 무료 한도에 맞춰 1분에 12번까지만 불러 토론 1회에 3~4분 걸립니다. 유료로 쓴다면 `MODEL_RPM=0`으로 끕니다.
- 어떤 모델로 돌렸는지는 `logs/priorities.csv`의 **모델** 열에 남습니다.

### Vercel에 배포하기

Vercel에서 이 저장소를 불러온 뒤, 환경변수에 `OPENAI_API_KEY`와 `KAKAO_REST_API_KEY`를 넣고 배포합니다. Gemini를 쓰려면 `MODEL`과 `GOOGLE_API_KEY`도 넣습니다. 환경변수를 바꾼 뒤에는 다시 배포해야 적용됩니다. `.env`는 Vercel에 전달되지 않습니다. 주소를 아는 사람은 누구나 토론을 돌릴 수 있으므로 OpenAI 사용 한도를 먼저 정해 두세요.

## 🎛️ 설정 바꾸기

`settings` 폴더의 CSV를 고치면 다음 토론부터 반영됩니다. 배포한 서비스에는 다시 배포해야 반영됩니다.

| 파일 | 바꿀 수 있는 것 |
|---|---|
| [keywords.csv](settings/keywords.csv) | MBTI와 스타일(파일에는 "버릇"으로 표시)별 성향, 좋아하는 장소 종류, 반박 소재 |
| [categories.csv](settings/categories.csv) | 장소 종류마다 어떤 카카오 분류를 쓰고 몇 분 머물지 |
| [weights.csv](settings/weights.csv) | 순위 배점 |
| [hubs.csv](settings/hubs.csv) | 만날 동네 후보 |
| [exclude.csv](settings/exclude.csv) | 추천에서 뺄 장소 이름 |

내 컴퓨터에서 돌린 토론은 `logs/priorities.csv`에 순위마다 한 줄씩 남습니다. Vercel에서는 기록하지 않습니다.

## 🧪 테스트

대사의 사실 검사, 장소 고르기, 코스 짜기, 점수 계산, 끝나지 않는 토론 막기를 확인합니다. [개발하면서 만난 이슈](docs/개발_이슈.md)가 다시 생기지 않는지 보는 테스트입니다. AI와 외부 API를 부르지 않아 키 없이 몇 초 만에 끝납니다.

```bash
pip install -r requirements-dev.txt
pytest
```

`main`에 올릴 때마다 [GitHub Actions](.github/workflows/test.yml)가 코드 검사(`ruff`)와 테스트를 자동으로 돌립니다.

## 📁 파일 구성

| 파일 | 하는 일 |
|---|---|
| [debate.py](debate.py) | 에이전트, 토론 규칙, 시간표, 점수, 로그 |
| [models.py](models.py) | 토론에 쓸 AI 모델 고르기 |
| [places.py](places.py) | 장소 검색, 날씨, 거리 계산 |
| [app.py](app.py) | 화면과 에이전트를 잇는 웹 서버 |
| [public/](public/) | 화면 |
| [tests/](tests/) | 대사 규칙, 장소 고르기, 코스 짜기, 점수 계산 테스트 |
| [docs/개발_이슈.md](docs/개발_이슈.md) | 개발하면서 만난 문제와 해결 과정 |
| [docs/모델_비교.md](docs/모델_비교.md) | 모델별 비용과 Gemini로 바꿔 돌려 본 결과 |

## ⚠️ 한계

- 배포한 사이트는 Gemini 무료 사용량을 씁니다. 입력한 내용이 Google 제품 개선에 쓰일 수 있으니 이름은 별명으로 적으세요. 여러 명이 동시에 쓰면 느려지거나 멈출 수 있습니다.
- 비용과 머무는 시간은 AI와 규칙으로 정한 어림값입니다.
- 영업시간, 리뷰, 실제 가격은 확인하지 않습니다. 가기 전에 결과의 지도 링크로 확인하세요.
- 땡기는 음식은 블로그 글의 수로 고르므로, 글이 많다고 꼭 맛있는 곳은 아닙니다. 광고 글이 섞이거나 이름이 흔한 가게가 실제보다 앞에 나올 수 있습니다.
- 서점은 제목에 "서점"이 들어간 블로그 글이 10개 이상인 곳을 먼저 추천하므로, 후기가 적은 동네 서점은 빠질 수 있습니다.
- 거리는 직선거리라 실제 이동 시간과 다를 수 있습니다.
- 대사는 AI가 쓰므로 가끔 어색하거나 사실과 다를 수 있습니다.
