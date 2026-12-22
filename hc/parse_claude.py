"""Claude Code 전사 jsonl → Event. 레코드를 순회하며 유형별로 분기해 이벤트로 바꾼다."""
from __future__ import annotations
import json, pathlib
from dataclasses import dataclass, field
from .events import Event, clip, error_signature
from .lines import read_complete_lines

# 알려진 꼴이지만 분석 대상이 아니다: CLI가 세션 파일에 함께 적는 API 요청 기록과 세션 메타.
# 이벤트로 바꾸지 않고 모르는 레코드로도 세지 않는다. 이름 전체가 같을 때만 여기에 든다.
#  - api-request·-blob·-route·-shape: 모델에 보낸 요청의 사본. 같은 발화·도구 결과가 user·assistant 레코드에 이미 있어
#    여기서도 읽으면 지시·오류가 두 번 세어진다
#  - data-flow-records·-incomplete, derived-from, session-owner, tools-used: 흐름 추적·세션 계보·소유자·도구 목록
NO_SIGNAL_TYPES = frozenset({
    "api-request", "api-request-blob", "api-request-route", "api-request-shape",
    "data-flow-records", "data-flow-incomplete", "derived-from", "session-owner", "tools-used",
})
# 도구 호출 시작 표지(toolUseId·name·input). 같은 호출이 assistant 레코드의 tool_use 로도 남는다
CALL_STARTED = "call-started"

KNOWN_TYPES = frozenset({
    "user", "assistant", "system", "attachment", "queue-operation", "last-prompt", "atis-latch",
    "mode", "permission-mode", "ai-title", "pr-link", "custom-title", "file-history-snapshot",
    "file-history-delta", "cost-state", "frame-link", "relocated", "worktree-state",
    "artifact-autoreact-ledger", "artifact-comment-monitor", "agent-setting", "summary",
    CALL_STARTED,
}) | NO_SIGNAL_TYPES

@dataclass
class ParseResult:
    events: list = field(default_factory=list)
    end: int = 0
    records: int = 0
    unknown: int = 0
    malformed: int = 0   # 개행으로 끝났지만 JSON 객체가 아닌 줄. 다시 읽어도 고쳐지지 않으므로 커서는 넘긴다

def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
    return ""

def _brief_input(name: str, inp: dict) -> str:
    if name == "Bash":
        return str(inp.get("command", ""))
    for key in ("file_path", "path", "skill", "subagent_type", "pattern"):
        if inp.get(key):
            return str(inp[key])
    return ""

def _call_started_ok(d: dict) -> bool:
    """겹침 판정(toolUseId)과 이벤트(name)에 쓸 값이 비어 있지 않은 문자열인가."""
    return all(isinstance(d.get(k), str) and d.get(k) for k in ("toolUseId", "name"))

def parse(path: pathlib.Path, start: int = 0) -> ParseResult:
    path = pathlib.Path(path)
    lines, end = read_complete_lines(path, start)
    res = ParseResult(end=end)
    tool_names: dict[str, str] = {}
    started: dict[str, Event] = {}   # call-started 로만 본 도구 호출(toolUseId → 이벤트)
    used: set[str] = set()           # assistant tool_use 로 이미 이벤트를 낸 도구 호출 id
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            res.malformed += 1
            continue
        if not isinstance(d, dict):
            res.malformed += 1
            continue
        res.records += 1
        t = d.get("type")
        if t not in KNOWN_TYPES:
            res.unknown += 1
            continue
        if t in NO_SIGNAL_TYPES:
            continue
        if t == CALL_STARTED and not _call_started_ok(d):
            res.unknown += 1     # 이름만 같고 읽을 수 없는 꼴: 조용히 버리지 않고 모르는 레코드로 센다
            continue
        sid = d.get("sessionId") or path.stem
        ts, cwd = d.get("timestamp", ""), d.get("cwd", "")
        mk = lambda kind, text="", tool="", sig="": Event("claude", sid, ts, cwd, kind, clip(text), tool, sig)
        for h in d.get("hookErrors") or []:
            res.events.append(mk("hook_error", str(h), sig=error_signature(str(h))))
        if t == CALL_STARTED:
            tid, name, inp = d["toolUseId"], d["name"], d.get("input")
            tool_names.setdefault(tid, name)   # assistant 레코드가 읽은 범위에 없어도 뒤의 오류에 도구 이름이 붙는다
            started.setdefault(tid, mk("tool_call", _brief_input(name, inp if isinstance(inp, dict) else {}), name))
            continue
        msg = d.get("message") or {}
        content = msg.get("content")
        if t == "assistant" and isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    name = b.get("name", "")
                    tool_names[b.get("id", "")] = name
                    used.add(b.get("id", ""))
                    res.events.append(mk("tool_call", _brief_input(name, b.get("input") or {}), name))
        elif t == "user":
            if d.get("toolDenialKind"):
                kind_txt = str(d["toolDenialKind"])
                tool = ""
                if isinstance(content, list):
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "tool_result":
                            tool = tool_names.get(b.get("tool_use_id", ""), "")
                res.events.append(mk("permission_denied", kind_txt, tool, error_signature(kind_txt + tool)))
                continue
            if isinstance(content, str):
                if not d.get("isMeta") and not d.get("isSidechain"):
                    res.events.append(mk("user_msg", content))
            elif isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error"):
                        txt = _text_of(b.get("content"))
                        res.events.append(mk("tool_error", txt, tool_names.get(b.get("tool_use_id", ""), ""), error_signature(txt)))
    # 같은 호출을 두 번 세지 않는다: assistant tool_use 로 이미 낸 호출의 시작 표지는 버린다(두 레코드의 순서는 섞여 나온다).
    # 단순화: 겹침은 이번에 읽은 범위 안에서만 가린다. 커서 경계에 걸친 한 쌍은 tool_call 이 한 번 더 남을 수 있다
    # → 정밀하게 하려면 커서에 미결 toolUseId 를 싣는다(tool_call 은 정정 신호의 직전 맥락으로만 쓰이고 그쪽에서 중복을 뺀다).
    res.events.extend(ev for tid, ev in started.items() if tid not in used)
    return res
