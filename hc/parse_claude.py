"""Claude Code 전사 jsonl → Event. 레코드를 순회하며 유형별로 분기해 이벤트로 바꾼다."""
from __future__ import annotations
import json, pathlib
from dataclasses import dataclass, field
from .events import Event, clip, error_signature
from .lines import read_complete_lines

# 알려진 꼴이지만 분석 대상이 아니다: CLI가 세션 파일에 함께 적는 API 요청 기록, 세션 메타, 도구 호출 시작 표지.
# 이벤트로 바꾸지 않고 모르는 레코드로도 세지 않는다. 이름 전체가 같을 때만 여기에 든다.
#  - api-request·-blob·-route·-shape: 모델에 보낸 요청의 사본. 같은 발화·도구 결과가 user·assistant 레코드에 이미 있어
#    여기서도 읽으면 지시·오류가 두 번 세어진다
#  - data-flow-records·-incomplete, derived-from, session-owner, tools-used: 흐름 추적·세션 계보·소유자·도구 목록
#  - call-started: 도구 호출 시작 표지(toolUseId·name·input). 같은 호출이 assistant 레코드의 tool_use 로 남고 tool_call 은
#    그쪽에서만 낸다. 두 레코드는 순서가 섞여 적히고 수집 커서가 그 사이에 걸릴 수 있어, 여기서도 내면 호출이 두 번 남는다.
#    단순화: assistant tool_use 가 끝내 없는 시작 표지는 tool_call 이 되지 않는다(실측 표본 1,957건 중 0건)
#    → 그런 꼴이 생기면 toolUseId 로 수집 회차를 넘어 겹침을 가려야 한다(커서에 미결 id 를 싣는다).
NO_SIGNAL_TYPES = frozenset({
    "api-request", "api-request-blob", "api-request-route", "api-request-shape",
    "data-flow-records", "data-flow-incomplete", "derived-from", "session-owner", "tools-used", "call-started",
})

KNOWN_TYPES = frozenset({
    "user", "assistant", "system", "attachment", "queue-operation", "last-prompt", "atis-latch",
    "mode", "permission-mode", "ai-title", "pr-link", "custom-title", "file-history-snapshot",
    "file-history-delta", "cost-state", "frame-link", "relocated", "worktree-state",
    "artifact-autoreact-ledger", "artifact-comment-monitor", "agent-setting", "summary",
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

def _user_events(d: dict, content, mk, tool_names: dict) -> list:
    """user 레코드 하나가 내는 이벤트: 도구 거부, 사람 발화, 도구 오류."""
    if d.get("toolDenialKind"):
        kind_txt = str(d["toolDenialKind"])
        tool = ""
        if isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    tool = tool_names.get(b.get("tool_use_id", ""), "")
        return [mk("permission_denied", kind_txt, tool, error_signature(kind_txt + tool))]
    if isinstance(content, str):
        return [mk("user_msg", content)] if not d.get("isMeta") and not d.get("isSidechain") else []
    out = []
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error"):
                txt = _text_of(b.get("content"))
                out.append(mk("tool_error", txt, tool_names.get(b.get("tool_use_id", ""), ""), error_signature(txt)))
    return out

def parse(path: pathlib.Path, start: int = 0) -> ParseResult:
    path = pathlib.Path(path)
    lines, end = read_complete_lines(path, start)
    res = ParseResult(end=end)
    tool_names: dict[str, str] = {}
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
        sid = d.get("sessionId") or path.stem
        ts, cwd = d.get("timestamp", ""), d.get("cwd", "")
        mk = lambda kind, text="", tool="", sig="": Event("claude", sid, ts, cwd, kind, clip(text), tool, sig)
        for h in d.get("hookErrors") or []:
            res.events.append(mk("hook_error", str(h), sig=error_signature(str(h))))
        msg = d.get("message") or {}
        content = msg.get("content")
        if t == "assistant" and isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    name = b.get("name", "")
                    tool_names[b.get("id", "")] = name
                    res.events.append(mk("tool_call", _brief_input(name, b.get("input") or {}), name))
        elif t == "user":
            res.events.extend(_user_events(d, content, mk, tool_names))
    return res
