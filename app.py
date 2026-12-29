"""웹 서버. 로컬 실행: ../.venv/bin/uvicorn app:app --port 8000"""

import json
import logging
import queue
import threading
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
load_dotenv(ROOT.parent / ".env")  # 로컬용. Vercel에서는 환경변수를 쓴다.

from debate import KST, Meeting, UserError, run  # noqa: E402

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def check(meeting: Meeting) -> None:
    if len({f.name for f in meeting.friends}) < 3:
        raise UserError("친구 이름이 겹쳐요. 서로 다르게 적어 주세요.")
    if meeting.when < datetime.now(KST).replace(tzinfo=None):
        raise UserError("약속 시간이 이미 지났어요. 앞으로 만날 시간으로 바꿔 주세요.")
    if meeting.length == "한잔까지" and 4 <= meeting.when.hour < 13:
        raise UserError("한잔까지 놀려면 오후 1시 이후에 만나야 해요. 시간을 늦추거나 '저녁까지'를 골라 주세요.")


@app.post("/api/debate")
def debate(meeting: Meeting):
    """토론에서 생기는 일을 한 줄에 하나씩 JSON으로 흘려보낸다."""
    meeting.when = meeting.when.replace(tzinfo=None)  # 화면에서 고른 시각을 한국 시간으로 본다.
    events: queue.Queue = queue.Queue()

    def work():
        try:
            check(meeting)
            events.put({"type": "result", **run(meeting, events.put)})
        except UserError as e:
            events.put({"type": "error", "message": str(e)})
        except Exception:
            logging.exception("debate failed")
            events.put({"type": "error", "message": "토론이 중간에 멈췄어요. 잠시 뒤 다시 시작해 주세요."})
        events.put(None)

    threading.Thread(target=work, daemon=True).start()
    return StreamingResponse(
        (json.dumps(e, ensure_ascii=False) + "\n" for e in iter(events.get, None)),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# Vercel은 public/을 직접 서비스한다. 로컬에서는 여기서 서비스한다.
if (ROOT / "public").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "public", html=True))
