"""하위 호환 래퍼: `ask.py 질문` == `pai.py ask 질문`. AI_ACCESS_TOKEN 또는 pai.py login 토큰 사용."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pai  # noqa: E402

if len(sys.argv) < 2:
    raise SystemExit("Usage: ask.py QUESTION")
pai.main(["ask", *sys.argv[1:]])
