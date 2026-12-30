"""토론에 쓸 AI 모델을 고른다. .env의 MODEL이 비어 있으면 OpenAI를 쓴다."""

import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.rate_limiters import InMemoryRateLimiter

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
load_dotenv(ROOT.parent / ".env")  # 로컬용. Vercel에서는 환경변수를 쓴다.

MODEL = os.environ.get("MODEL", "").strip() or "gpt-5.4-mini"
GEMINI = MODEL.startswith("gemini")
PROFILE = f"google_genai:{MODEL}" if GEMINI else f"openai:{MODEL}"

# Gemini 무료 사용량은 1분에 부를 수 있는 횟수가 적다. 친구 셋이 한꺼번에 부르지 않게 간격을 둔다. 유료로 쓰면 MODEL_RPM=0으로 끈다.
RPM = float(os.environ.get("MODEL_RPM", "").strip() or (12 if GEMINI else 0))
_limiter = InMemoryRateLimiter(requests_per_second=RPM / 60, check_every_n_seconds=0.2, max_bucket_size=1) if RPM else None


def make_llm(light: bool = False):
    """토론용 모델. light면 짧게만 생각한다(대사 검토용)."""
    if GEMINI:
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=MODEL, google_api_key=os.environ["GOOGLE_API_KEY"].strip(), timeout=90, max_retries=6,
            thinking_level="low" if light else "medium", rate_limiter=_limiter,
        )
    from langchain_openai import ChatOpenAI

    llm = ChatOpenAI(model=MODEL, api_key=os.environ["OPENAI_API_KEY"], use_responses_api=True,
                     timeout=60, max_retries=2, rate_limiter=_limiter)
    return llm.model_copy(update={"reasoning": {"effort": "low"}}) if light else llm
